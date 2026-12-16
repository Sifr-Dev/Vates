"""Pluggable remote model providers behind the ``Model`` protocol.

Providers: ``openai``, ``anthropic``, ``gemini`` (Google), and
``openai-compatible`` / ``local`` (any Chat-Completions endpoint, e.g.
Ollama or LM Studio). Every adapter accepts an injectable ``transport``
callable with the same signature as :class:`OpenAICompatibleModel`, so
tests run fully offline with fake transports. No provider is contacted
unless ``complete`` is called without a fake transport.

API keys come from the explicit ``api_key`` argument or, when omitted,
from the provider's environment variable (``OPENAI_API_KEY``,
``ANTHROPIC_API_KEY``, ``GEMINI_API_KEY``/``GOOGLE_API_KEY``). The local
provider needs no key.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .models import Model, ModelError, ModelResponse, OpenAICompatibleModel

Transport = Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]]

_ENV_KEYS = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai-compatible": ("OPENAI_API_KEY",),
    "local": (),
}

PROVIDERS = ("openai", "anthropic", "gemini", "openai-compatible", "local")


def _http_transport(
    timeout_s: float,
) -> Transport:
    def send(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310
            parsed: Any = json.loads(response.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ModelError("malformed provider response", kind="protocol")
        return parsed

    return send


def _call(
    transport: Transport, url: str, payload: dict[str, Any], headers: dict[str, str]
) -> dict[str, Any]:
    try:
        return transport(url, payload, headers)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise ModelError(f"model endpoint returned HTTP {exc.code}: {body}", kind="http") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModelError(f"model endpoint unreachable: {exc}", kind="transport") from exc


class OpenAIModel(OpenAICompatibleModel):
    """Official OpenAI chat-completions endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        timeout_s: float = 30.0,
        transport: Transport | None = None,
    ):
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_s=timeout_s,
            transport=transport,
        )


class LocalModel(OpenAICompatibleModel):
    """Local OpenAI-compatible server (default: Ollama's port). No key needed."""

    def __init__(
        self,
        *,
        model: str,
        base_url: str = "http://localhost:11434/v1",
        api_key: str = "",
        timeout_s: float = 30.0,
        transport: Transport | None = None,
    ):
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_s=timeout_s,
            transport=transport,
        )


class AnthropicModel:
    """Anthropic Messages API (``/v1/messages``)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://api.anthropic.com/v1",
        max_tokens: int = 1024,
        timeout_s: float = 30.0,
        transport: Transport | None = None,
    ):
        if not api_key or not model:
            raise ValueError("api_key and model are required")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.name = model
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self._transport: Transport = transport or _http_transport(timeout_s)

    def build_payload(self, prompt: str) -> dict[str, Any]:
        return {
            "model": self.name,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        data = _call(
            self._transport, f"{self.base_url}/messages", self.build_payload(prompt), headers
        )
        try:
            blocks = data["content"]
            text = "".join(
                str(block.get("text", "")) for block in blocks if isinstance(block, dict)
            )
            if not text:
                raise KeyError("content")
        except (KeyError, TypeError, AttributeError) as exc:
            raise ModelError("malformed anthropic response", kind="protocol") from exc
        usage_raw = data.get("usage") or {}
        usage = {
            "input_tokens": int(usage_raw.get("input_tokens", 0)),
            "output_tokens": int(usage_raw.get("output_tokens", 0)),
        }
        return ModelResponse(
            text=text,
            model=str(data.get("model", self.name)),
            usage=usage,
            finish_reason=str(data.get("stop_reason", "stop")),
            raw=data,
        )


class GeminiModel:
    """Google Gemini ``generateContent`` API."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_s: float = 30.0,
        transport: Transport | None = None,
    ):
        if not api_key or not model:
            raise ValueError("api_key and model are required")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.name = model
        self.timeout_s = timeout_s
        self._transport: Transport = transport or _http_transport(timeout_s)

    def build_payload(self, prompt: str) -> dict[str, Any]:
        return {"contents": [{"parts": [{"text": prompt}]}]}

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        url = f"{self.base_url}/models/{self.name}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        data = _call(self._transport, url, self.build_payload(prompt), headers)
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(str(part.get("text", "")) for part in parts)
            if not text:
                raise KeyError("parts")
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ModelError("malformed gemini response", kind="protocol") from exc
        meta = data.get("usageMetadata") or {}
        usage = {
            "prompt_tokens": int(meta.get("promptTokenCount", 0)),
            "completion_tokens": int(meta.get("candidatesTokenCount", 0)),
        }
        return ModelResponse(text=text, model=self.name, usage=usage, raw=data)


def _env_key(provider: str) -> str:
    for name in _ENV_KEYS[provider]:
        value = os.environ.get(name, "")
        if value:
            return value
    return ""


def make_model(
    provider: str,
    *,
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: float = 30.0,
    transport: Transport | None = None,
    max_tokens: int = 1024,
) -> Model:
    """Build a provider adapter by name (``openai``/``anthropic``/``gemini``/
    ``openai-compatible``/``local``). ``api_key=None`` reads the environment."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; expected one of {PROVIDERS}")
    key = _env_key(provider) if api_key is None else api_key
    if provider == "openai":
        if not key:
            raise ValueError("openai provider requires an API key (arg or OPENAI_API_KEY)")
        return OpenAIModel(
            api_key=key,
            model=model,
            base_url=base_url or "https://api.openai.com/v1",
            timeout_s=timeout_s,
            transport=transport,
        )
    if provider == "anthropic":
        if not key:
            raise ValueError("anthropic provider requires an API key (arg or ANTHROPIC_API_KEY)")
        return AnthropicModel(
            api_key=key,
            model=model,
            base_url=base_url or "https://api.anthropic.com/v1",
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            transport=transport,
        )
    if provider == "gemini":
        if not key:
            raise ValueError("gemini provider requires an API key (arg or GEMINI_API_KEY)")
        return GeminiModel(
            api_key=key,
            model=model,
            base_url=base_url or "https://generativelanguage.googleapis.com/v1beta",
            timeout_s=timeout_s,
            transport=transport,
        )
    if provider in ("openai-compatible", "local"):
        cls_url = base_url or ("http://localhost:11434/v1" if provider == "local" else "")
        if provider == "openai-compatible" and not cls_url:
            raise ValueError("openai-compatible provider requires base_url")
        return LocalModel(
            model=model, base_url=cls_url, api_key=key, timeout_s=timeout_s, transport=transport
        )
    raise ValueError(f"unknown provider {provider!r}; expected one of {PROVIDERS}")


__all__ = [
    "PROVIDERS",
    "AnthropicModel",
    "GeminiModel",
    "LocalModel",
    "Model",
    "OpenAIModel",
    "Transport",
    "make_model",
]
