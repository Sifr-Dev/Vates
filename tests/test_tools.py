from __future__ import annotations

import time
from typing import Any

import pytest

from vates.tools import (
    SchemaValidationError,
    ToolError,
    ToolPolicy,
    ToolPolicyError,
    ToolRegistry,
    ToolTimeout,
    validate_schema,
)


def invoke(registry: ToolRegistry, name: str, args: dict[str, Any], **kwargs: Any):
    kwargs.setdefault("run_id", "run-test")
    kwargs.setdefault("step_id", "step")
    return registry.invoke(name, args, **kwargs)


def test_schema_accepts_valid_object():
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string"}, "n": {"type": "integer"}},
        "required": ["text"],
        "additionalProperties": False,
    }
    validate_schema({"text": "hi", "n": 2}, schema)


@pytest.mark.parametrize(
    "value",
    [{"text": 1}, {"n": 1}, {"text": "x", "extra": True}, "not-an-object"],
)
def test_schema_rejects_invalid_objects(value):
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    }
    with pytest.raises(SchemaValidationError):
        validate_schema(value, schema)


def test_schema_integer_rejects_bool():
    with pytest.raises(SchemaValidationError, match="expected type 'integer'"):
        validate_schema(True, {"type": "integer"})


def test_schema_reports_json_path():
    with pytest.raises(SchemaValidationError, match=r"\$\.items\[0\]\.name"):
        validate_schema(
            {"items": [{"name": 5}]},
            {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"name": {"type": "string"}},
                        },
                    }
                },
            },
        )


def test_schema_enum_pattern_and_bounds():
    validate_schema("abc", {"type": "string", "enum": ["abc"], "minLength": 3})
    with pytest.raises(SchemaValidationError, match="not one of"):
        validate_schema("zzz", {"type": "string", "enum": ["abc"]})
    with pytest.raises(SchemaValidationError, match="pattern"):
        validate_schema("abc", {"type": "string", "pattern": "^z"})
    with pytest.raises(SchemaValidationError, match="below minimum"):
        validate_schema(-1, {"type": "integer", "minimum": 0})


def test_schema_type_union_and_anyof():
    validate_schema(None, {"type": ["string", "null"]})
    validate_schema(3, {"anyOf": [{"type": "string"}, {"type": "integer"}]})
    with pytest.raises(SchemaValidationError):
        validate_schema(3.5, {"anyOf": [{"type": "string"}, {"type": "integer"}]})


def test_registry_rejects_duplicate_tool(tool_factory):
    registry = ToolRegistry()
    registry.register(tool_factory("a", lambda args, ctx: 1))
    with pytest.raises(ValueError, match="already registered"):
        registry.register(tool_factory("a", lambda args, ctx: 1))


def test_unknown_tool(tool_factory):
    registry = ToolRegistry()
    with pytest.raises(ToolError, match="unknown tool"):
        invoke(registry, "missing", {})


def test_allowlist_denies_unlisted_tool(tool_factory):
    registry = ToolRegistry()
    registry.register(tool_factory("ok", lambda args, ctx: {"ok": True}))
    with pytest.raises(ToolPolicyError, match="allowlist"):
        invoke(registry, "ok", {}, policy=ToolPolicy(allow=frozenset({"other"})))


def test_denylist_wins(tool_factory):
    registry = ToolRegistry()
    registry.register(tool_factory("ok", lambda args, ctx: {"ok": True}))
    with pytest.raises(ToolPolicyError, match="explicitly denied"):
        invoke(registry, "ok", {}, policy=ToolPolicy(deny=frozenset({"ok"})))


def test_dangerous_tool_denied_by_default(tool_factory):
    registry = ToolRegistry()
    registry.register(
        tool_factory("danger", lambda args, ctx: {"ran": True}, side_effect="dangerous")
    )
    with pytest.raises(ToolPolicyError, match="fail-closed"):
        invoke(registry, "danger", {})


def test_dangerous_tool_requires_opt_in_allowlist(tool_factory):
    registry = ToolRegistry()
    registry.register(
        tool_factory("danger", lambda args, ctx: {"ran": True}, side_effect="dangerous")
    )
    policy = ToolPolicy(allow_dangerous=True, dangerous_allowlist=frozenset({"other"}))
    with pytest.raises(ToolPolicyError, match="dangerous_allowlist"):
        invoke(registry, "danger", {}, policy=policy)


def test_dangerous_tool_runs_when_explicitly_allowed(tool_factory):
    registry = ToolRegistry()
    registry.register(
        tool_factory("danger", lambda args, ctx: {"ran": True}, side_effect="dangerous")
    )
    policy = ToolPolicy(allow_dangerous=True, dangerous_allowlist=frozenset({"danger"}))
    assert invoke(registry, "danger", {}, policy=policy) == {"ran": True}


def test_policy_is_checked_before_argument_validation(tool_factory):
    registry = ToolRegistry()
    registry.register(
        tool_factory(
            "danger",
            lambda args, ctx: {},
            side_effect="dangerous",
            input_schema={"type": "object", "required": ["needed"]},
        )
    )
    with pytest.raises(ToolPolicyError):
        invoke(registry, "danger", {})


def test_input_schema_validated_before_handler(tool_factory):
    calls = {"n": 0}

    def handler(args, ctx):
        calls["n"] += 1
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        tool_factory(
            "strict",
            handler,
            input_schema={"type": "object", "required": ["text"]},
        )
    )
    with pytest.raises(SchemaValidationError, match="missing required property"):
        invoke(registry, "strict", {})
    assert calls["n"] == 0


def test_output_schema_violation_is_terminal(tool_factory):
    registry = ToolRegistry()
    registry.register(
        tool_factory(
            "bad",
            lambda args, ctx: {"n": "not-an-int"},
            output_schema={"type": "object", "properties": {"n": {"type": "integer"}}},
        )
    )
    with pytest.raises(ToolError) as info:
        invoke(registry, "bad", {})
    assert info.value.kind == "invalid_result"
    assert not info.value.retryable


def test_dry_run_does_not_call_handler(tool_factory):
    calls = {"n": 0}

    def handler(args, ctx):
        calls["n"] += 1
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(tool_factory("read", handler))
    result = invoke(registry, "read", {"x": 1}, dry_run=True)
    assert calls["n"] == 0
    assert result["dry_run"] is True
    assert result["side_effect"] == "read"
    assert result["args"] == {"x": 1}


def test_dry_run_still_applies_policy(tool_factory):
    registry = ToolRegistry()
    registry.register(tool_factory("danger", lambda args, ctx: {}, side_effect="dangerous"))
    with pytest.raises(ToolPolicyError):
        invoke(registry, "danger", {}, dry_run=True)


def test_handler_exception_is_wrapped(tool_factory):
    def handler(args, ctx):
        raise RuntimeError("kaboom")

    registry = ToolRegistry()
    registry.register(tool_factory("boom", handler))
    with pytest.raises(ToolError) as info:
        invoke(registry, "boom", {})
    assert info.value.kind == "handler_error"
    assert "kaboom" in str(info.value)


def test_timeout_is_enforced(tool_factory):
    def slow(args, ctx):
        time.sleep(0.2)
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(tool_factory("slow", slow, timeout_s=0.05))
    started = time.perf_counter()
    with pytest.raises(ToolTimeout):
        invoke(registry, "slow", {})
    assert time.perf_counter() - started < 0.18


def test_retry_with_exponential_backoff(tool_factory):
    attempts = {"n": 0}

    def flaky(args, ctx):
        attempts["n"] += 1
        if ctx.attempt < 3:
            raise ToolError("try again", retryable=True, kind="upstream")
        return {"attempt": ctx.attempt}

    delays: list[float] = []
    registry = ToolRegistry()
    registry.register(tool_factory("flaky", flaky, max_attempts=3, backoff_s=0.01))
    result = invoke(registry, "flaky", {}, sleep=delays.append)
    assert result == {"attempt": 3}
    assert attempts["n"] == 3
    assert delays == [0.01, 0.02]


def test_non_retryable_error_is_not_retried(tool_factory):
    attempts = {"n": 0}

    def fail(args, ctx):
        attempts["n"] += 1
        raise ToolError("no", retryable=False, kind="upstream")

    registry = ToolRegistry()
    registry.register(tool_factory("fail", fail, max_attempts=3))
    with pytest.raises(ToolError):
        invoke(registry, "fail", {}, sleep=lambda _: None)
    assert attempts["n"] == 1


def test_step_attempt_override_is_honoured(tool_factory):
    attempts = {"n": 0}

    def flaky(args, ctx):
        attempts["n"] += 1
        raise ToolError("nope", retryable=True, kind="upstream")

    registry = ToolRegistry()
    registry.register(tool_factory("flaky", flaky, max_attempts=5))
    with pytest.raises(ToolError):
        invoke(registry, "flaky", {}, max_attempts=2, sleep=lambda _: None)
    assert attempts["n"] == 2


def test_attempt_records_and_idempotency_key(tool_factory):
    seen = []

    def handler(args, ctx):
        seen.append((ctx.attempt, ctx.idempotency_key))
        return {"ok": True}

    records = []
    registry = ToolRegistry()
    registry.register(tool_factory("read", handler))
    invoke(registry, "read", {}, after_attempt=records.append)
    assert seen == [(1, "run-test:step:1")]
    assert records[0].ok
    assert records[0].to_dict()["tool"] == "read"


def test_timeout_cap_limits_tool_timeout(tool_factory):
    def slow(args, ctx):
        time.sleep(0.2)
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(tool_factory("slow", slow, timeout_s=5.0))
    with pytest.raises(ToolTimeout):
        invoke(registry, "slow", {}, timeout_cap=0.05)


def test_before_attempt_exception_bypasses_retry(tool_factory):
    attempts = {"n": 0}

    def handler(args, ctx):
        attempts["n"] += 1
        return {"ok": True}

    def stop():
        raise RuntimeError("budget")

    registry = ToolRegistry()
    registry.register(tool_factory("read", handler, max_attempts=3))
    with pytest.raises(RuntimeError, match="budget"):
        invoke(registry, "read", {}, before_attempt=stop)
    assert attempts["n"] == 0
