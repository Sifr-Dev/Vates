from __future__ import annotations

import io
import urllib.error

import pytest

from vates.models import ModelError
from vates.providers import (
    AnthropicModel,
    GeminiModel,
    LocalModel,
    OpenAIModel,
    make_model,
)


def _fake(captured, response):
    def transport(url, payload, headers):
        captured.update(url=url, payload=payload, headers=headers)
        return response

    return transport


def test_openai_provider_offline():
    captured = {}
    model = OpenAIModel(
        api_key="sk-test",
        model="gpt-test",
        transport=_fake(
            captured,
            {
                "model": "gpt-test",
                "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            },
        ),
    )
    response = model.complete("hi")
    assert response.text == "hello"
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"


def test_local_provider_offline_without_key():
    captured = {}
    model = LocalModel(
        model="llama-test",
        transport=_fake(
            captured,
            {"choices": [{"message": {"content": "local ok"}}], "usage": {}},
        ),
    )
    assert model.complete("hi").text == "local ok"
    assert captured["url"].startswith("http://localhost:11434/v1/")


def test_anthropic_provider_offline():
    captured = {}
    model = AnthropicModel(
        api_key="ant-key",
        model="claude-test",
        transport=_fake(
            captured,
            {
                "model": "claude-test",
                "content": [{"type": "text", "text": "bonjour"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        ),
    )
    response = model.complete("hi")
    assert response.text == "bonjour"
    assert response.usage == {"input_tokens": 5, "output_tokens": 2}
    assert captured["url"].endswith("/v1/messages")
    assert captured["headers"]["x-api-key"] == "ant-key"
    assert captured["payload"]["max_tokens"] == 1024


def test_gemini_provider_offline():
    captured = {}
    model = GeminiModel(
        api_key="gem-key",
        model="gemini-test",
        transport=_fake(
            captured,
            {
                "candidates": [{"content": {"parts": [{"text": "hola"}]}}],
                "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 1},
            },
        ),
    )
    response = model.complete("hi")
    assert response.text == "hola"
    assert response.usage == {"prompt_tokens": 4, "completion_tokens": 1}
    assert captured["url"].endswith("/models/gemini-test:generateContent")
    assert captured["headers"]["x-goog-api-key"] == "gem-key"


@pytest.mark.parametrize(
    "provider,response",
    [
        ("anthropic", {"content": []}),
        ("gemini", {"candidates": []}),
    ],
)
def test_provider_malformed_responses(provider, response):
    model = make_model(provider, model="m-test", api_key="k", transport=lambda u, p, h: response)
    with pytest.raises(ModelError, match="malformed"):
        model.complete("hi")


def test_provider_http_and_transport_errors():
    def http_fail(url, payload, headers):
        raise urllib.error.HTTPError(
            url,
            429,
            "slow down",
            hdrs=None,
            fp=io.BytesIO(b"rate limited"),  # type: ignore[arg-type]
        )

    model = make_model("anthropic", model="m", api_key="k", transport=http_fail)
    with pytest.raises(ModelError, match="HTTP 429"):
        model.complete("hi")

    def dns_fail(url, payload, headers):
        raise urllib.error.URLError("no dns")

    model2 = make_model("gemini", model="m", api_key="k", transport=dns_fail)
    with pytest.raises(ModelError, match="unreachable"):
        model2.complete("hi")


def test_make_model_env_keys_and_validation(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-ant")
    captured = {}
    model = make_model(
        "anthropic",
        model="claude-test",
        transport=_fake(captured, {"content": [{"text": "ok"}]}),
    )
    assert isinstance(model, AnthropicModel)
    assert model.complete("hi").text == "ok"
    assert captured["headers"]["x-api-key"] == "env-ant"

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="requires an API key"):
        make_model("openai", model="m")
    with pytest.raises(ValueError, match="unknown provider"):
        make_model("bogus", model="m")
    with pytest.raises(ValueError, match="base_url"):
        make_model("openai-compatible", model="m")
    with pytest.raises(ValueError):
        AnthropicModel(api_key="", model="m")
    with pytest.raises(ValueError):
        GeminiModel(api_key="k", model="")

    local = make_model("local", model="llama-test")
    assert isinstance(local, LocalModel)
    compat = make_model(
        "openai-compatible",
        model="m",
        base_url="https://example.invalid/v1",
        api_key="k",
        transport=lambda u, p, h: {"choices": [{"message": {"content": "x"}}]},
    )
    assert compat.complete("hi").text == "x"
