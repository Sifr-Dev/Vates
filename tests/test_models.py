from __future__ import annotations

import pytest

from vates.models import (
    CallableModel,
    ModelError,
    OpenAICompatibleModel,
    ReplayModel,
    ScriptedModel,
)


def test_scripted_model_consumes_responses_in_order():
    model = ScriptedModel(["first", "second"])
    assert model.complete("a").text == "first"
    assert model.complete("b").text == "second"
    assert model.calls == 2


def test_scripted_model_fallback_is_deterministic():
    first = ScriptedModel().complete("same prompt")
    second = ScriptedModel().complete("same prompt")
    assert first.text == second.text
    assert first.text.startswith("[scripted:")


def test_scripted_model_strict_exhaustion():
    model = ScriptedModel(["only"], strict=True)
    model.complete("a")
    with pytest.raises(ModelError, match="exhausted"):
        model.complete("b")


def test_scripted_usage_counts_words_not_tokens():
    response = ScriptedModel(["one two three"]).complete("alpha beta")
    assert response.usage == {"prompt_words": 2, "completion_words": 3}


def test_callable_model_uses_function():
    model = CallableModel(lambda prompt: prompt.upper())
    assert model.complete("hello").text == "HELLO"
    assert model.calls == 1


def test_replay_model_raises_when_script_exhausted():
    model = ReplayModel([])
    with pytest.raises(ModelError, match="no recorded model response"):
        model.complete("x", step_id="s")


def test_openai_compatible_payload_and_parse():
    captured = {}

    def transport(url, payload, headers):
        captured["url"] = url
        captured["payload"] = payload
        captured["headers"] = headers
        return {
            "model": "test-model",
            "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 1},
        }

    model = OpenAICompatibleModel(
        base_url="https://example.invalid/v1/",
        api_key="secret-key",
        model="test-model",
        transport=transport,
    )
    response = model.complete("hi")
    assert captured["url"] == "https://example.invalid/v1/chat/completions"
    assert captured["payload"]["temperature"] == 0
    assert captured["payload"]["messages"][0]["content"] == "hi"
    assert captured["headers"]["Authorization"] == "Bearer secret-key"
    assert response.text == "hello"
    assert response.usage == {"prompt_tokens": 4, "completion_tokens": 1}


def test_openai_compatible_malformed_response():
    model = OpenAICompatibleModel(
        base_url="https://example.invalid",
        api_key="k",
        model="m",
        transport=lambda url, payload, headers: {"choices": []},
    )
    with pytest.raises(ModelError, match="malformed"):
        model.complete("hi")


def test_openai_compatible_requires_configuration():
    with pytest.raises(ValueError):
        OpenAICompatibleModel(base_url="", api_key="k", model="m")
