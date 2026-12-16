"""Providers offline: OpenAI / Anthropic / Gemini / local adapters driven by
fake transports (no network, no real keys), plus a model step in a real run.

Run it with:  uv run python examples/providers_offline.py
"""

from __future__ import annotations

from typing import Any

from vates.providers import make_model


def _fake(response: dict[str, Any]):
    def transport(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        print(f"  POST {url}")
        return response

    return transport


def main() -> int:
    ok = True

    openai = make_model(
        "openai",
        model="gpt-offline-demo",
        api_key="sk-demo-not-real",
        transport=_fake({"choices": [{"message": {"content": "openai says hi"}}], "usage": {}}),
    )
    text = openai.complete("hi").text
    print(f"openai: {text}")
    ok &= text == "openai says hi"

    anthropic = make_model(
        "anthropic",
        model="claude-offline-demo",
        api_key="demo-not-real",
        transport=_fake({"content": [{"type": "text", "text": "anthropic says hi"}]}),
    )
    text = anthropic.complete("hi").text
    print(f"anthropic: {text}")
    ok &= text == "anthropic says hi"

    gemini = make_model(
        "gemini",
        model="gemini-offline-demo",
        api_key="demo-not-real",
        transport=_fake({"candidates": [{"content": {"parts": [{"text": "gemini says hi"}]}}]}),
    )
    text = gemini.complete("hi").text
    print(f"gemini: {text}")
    ok &= text == "gemini says hi"

    local = make_model(
        "local",
        model="llama-offline-demo",
        transport=_fake({"choices": [{"message": {"content": "local says hi"}}]}),
    )
    text = local.complete("hi").text
    print(f"local: {text}")
    ok &= text == "local says hi"

    try:
        make_model("openai", model="gpt-offline-demo", api_key="")
    except ValueError as exc:
        print(f"missing key refused: {exc}")
    else:
        ok = False

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
