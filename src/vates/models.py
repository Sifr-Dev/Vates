"""Model adapters: protocol, deterministic scripted model, OpenAI-compatible client."""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class ModelError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "model_error"):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class ModelResponse:
    text: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str = "stop"
    raw: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "model": self.model,
            "usage": dict(self.usage),
            "finish_reason": self.finish_reason,
        }


@runtime_checkable
class Model(Protocol):
    name: str

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse: ...


class ScriptedModel:
    """Deterministic model for tests and offline runs.

    Responses are consumed in order. When the script is exhausted the model
    returns a stable digest-based completion unless ``strict`` is set.
    ``usage`` counts words, not tokens; it is labelled accordingly so no
    token counts are invented.
    """

    def __init__(
        self,
        responses: Sequence[str] = (),
        *,
        name: str = "scripted",
        strict: bool = False,
    ):
        self.name = name
        self._responses = list(responses)
        self._strict = strict
        self.calls = 0

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        self.calls += 1
        if self._responses:
            text = self._responses.pop(0)
        elif self._strict:
            raise ModelError("scripted model exhausted", kind="script_exhausted")
        else:
            digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8]
            text = f"[scripted:{digest}] {prompt.strip()[:120]}"
        return ModelResponse(
            text=text,
            model=self.name,
            usage={
                "prompt_words": len(prompt.split()),
                "completion_words": len(text.split()),
            },
        )

    def reset(self, responses: Sequence[str] = ()) -> None:
        self._responses = list(responses)
        self.calls = 0


class CallableModel:
    """Adapter for a Python function; used by tests and local glue."""

    def __init__(self, fn: Callable[[str], str], *, name: str = "callable"):
        self.fn = fn
        self.name = name
        self.calls = 0

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        self.calls += 1
        text = self.fn(prompt)
        return ModelResponse(text=text, model=self.name)


class ReplayModel:
    """Returns recorded model responses one at a time."""

    def __init__(self, responses: Sequence[str], *, name: str = "replay"):
        self.name = name
        self._responses = list(responses)
        self.calls = 0

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        self.calls += 1
        if not self._responses:
            raise ModelError(
                f"replay has no recorded model response for step {step_id!r}",
                kind="replay_exhausted",
            )
        text = self._responses.pop(0)
        return ModelResponse(text=text, model=self.name)


class OpenAICompatibleModel:
    """Minimal chat-completions client for OpenAI-compatible endpoints.

    No paid API is required or used by the test suite. ``transport`` is
    injectable so the request shape can be tested without a network.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 30.0,
        transport: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
    ):
        if not base_url or not model:
            raise ValueError("base_url and model are required")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.name = model
        self.timeout_s = timeout_s
        self._transport = transport or self._http_transport

    def build_payload(self, prompt: str) -> dict[str, Any]:
        return {
            "model": self.name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
        }

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        try:
            data = self._transport(url, self.build_payload(prompt), headers)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            raise ModelError(
                f"model endpoint returned HTTP {exc.code}: {body}", kind="http"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ModelError(f"model endpoint unreachable: {exc}", kind="transport") from exc
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError("malformed chat-completions response", kind="protocol") from exc
        usage = data.get("usage") or {}
        return ModelResponse(
            text=str(text),
            model=str(data.get("model", self.name)),
            usage={key: int(value) for key, value in usage.items() if isinstance(value, int)},
            finish_reason=str(data["choices"][0].get("finish_reason", "stop")),
            raw=data,
        )

    def _http_transport(
        self, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:  # noqa: S310
            parsed: Any = json.loads(response.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ModelError("malformed chat-completions response", kind="protocol")
        return parsed
