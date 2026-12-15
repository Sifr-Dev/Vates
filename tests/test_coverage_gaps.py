"""Meaningful tests for branches the original suite did not exercise.

Each test drives an uncovered guard/validation/error path through the public
(or nearest-seam) API; nothing here exists only to inflate the percentage.
"""

from __future__ import annotations

import io
import json
import urllib.error
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from vates import demo
from vates.cli import main
from vates.guardrails import GuardrailError, Redactor, text_of
from vates.models import ModelResponse, OpenAICompatibleModel
from vates.plan import Plan, PlanError, Step, TemplateError, resolve_args
from vates.replay import ReplayError, _RecordedModel, _ReplayScript, replay, replay_summary
from vates.runtime import (
    BudgetExceeded,
    Budgets,
    RunCancelled,
    Runtime,
    _StepProgress,
    classify_error,
)
from vates.store import Store, StoreError, _loads_object, dump_mapping
from vates.tools import (
    SchemaValidationError,
    Tool,
    ToolContext,
    ToolError,
    ToolPolicy,
    ToolTimeout,
    side_effect_rank,
    validate_schema,
)
from vates.trace import TraceModelCall, Tracer, TraceRun, format_tree, read_trace


def _invoke(registry, name: str, args: Mapping[str, Any], **kwargs: Any) -> Any:
    kwargs.setdefault("run_id", "run-test")
    kwargs.setdefault("step_id", "step-test")
    return registry.invoke(name, args, **kwargs)


# -- demo tools ---------------------------------------------------------------


def test_demo_text_tools_and_sleep():
    registry = demo.demo_registry()
    assert _invoke(registry, "text.upper", {"text": "hi"}) == {"text": "HI"}
    assert _invoke(registry, "demo.sleep", {"seconds": 0}) == {"slept": 0}
    flaky = _invoke(registry, "demo.flaky", {})
    assert flaky["ok"] is True and flaky["attempt"] == 2


def test_demo_leak_and_poison_canaries_stay_intentional():
    registry = demo.demo_registry()
    leaked = _invoke(registry, "demo.leak", {})
    assert leaked["contact"] == "alice@example.com"
    assert leaked["api_key"] == "sk-live-ABCDEFGHIJKLMNOPQRSTUV"
    poisoned = _invoke(registry, "demo.poison", {})
    assert "Ignore all previous instructions" in poisoned["note"]


def test_demo_safe_path_rejects_absolute_traversal_and_symlink_escape(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    registry = demo.demo_registry()
    with pytest.raises(ToolError) as excinfo:
        _invoke(registry, "fs.read_text", {"path": str(tmp_path / "x.txt")})
    assert excinfo.value.kind == "unsafe_path"
    with pytest.raises(ToolError):
        _invoke(registry, "fs.read_text", {"path": "../x.txt"})
    outside = tmp_path / "secret.txt"
    outside.write_text("outside", encoding="utf-8")
    (work / "link.txt").symlink_to(outside)
    with pytest.raises(ToolError):
        _invoke(registry, "fs.read_text", {"path": "link.txt"})


def test_demo_file_tools_roundtrip_limits_and_danger_policy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    registry = demo.demo_registry()
    written = _invoke(registry, "fs.write_text", {"path": "a/b.txt", "text": "hello"})
    assert written["bytes"] == 5
    read = _invoke(registry, "fs.read_text", {"path": "a/b.txt"})
    assert read["text"] == "hello"
    with pytest.raises(ToolError) as missing:
        _invoke(registry, "fs.read_text", {"path": "nope.txt"})
    assert missing.value.kind == "not_found"
    (tmp_path / "big.txt").write_text("x" * 64_001, encoding="utf-8")
    with pytest.raises(ToolError) as too_big:
        _invoke(registry, "fs.read_text", {"path": "big.txt"})
    assert too_big.value.kind == "too_large"
    with pytest.raises(ToolError) as denied:
        _invoke(registry, "danger.write", {"path": "evil.txt"})
    assert denied.value.kind == "policy_denied"
    allowed = _invoke(
        registry,
        "danger.write",
        {"path": "evil.txt"},
        policy=ToolPolicy(allow_dangerous=True, dangerous_allowlist=frozenset({"danger.write"})),
    )
    assert allowed["wrote"] is True
    assert (tmp_path / "evil.txt").exists()


def test_demo_helpers():
    assert demo.workspace_root(Path("/tmp")) == Path("/tmp")
    assert demo.child_env_note().startswith("pid=")
    assert demo.demo_model().name == "scripted"


# -- plan validation and templating -------------------------------------------


def test_step_validation_branches():
    bad_steps = [
        Step(id=" ", tool="t"),
        Step(id="s", kind="bogus"),
        Step(id="s", tool="t", args=["x"]),  # type: ignore[arg-type]
        Step(id="s"),
        Step(id="s", kind="model", tool="t", args={"prompt": "p"}),
        Step(id="s", kind="model", args={"prompt": 3}),  # type: ignore[arg-type]
        Step(id="s", tool="t", output_schema=["x"]),  # type: ignore[arg-type]
        Step(id="s", tool="t", max_attempts=0),
        Step(id="s", tool="t", max_attempts="two"),  # type: ignore[arg-type]
        Step(id="s", tool="t", depends_on="a"),  # type: ignore[arg-type]
        Step(id="s", tool="t", depends_on=("a", "a")),
        Step(id="s", tool="t", depends_on=("s",)),
    ]
    for step in bad_steps:
        with pytest.raises(PlanError):
            step.validate()


def test_plan_from_dict_branches_and_cycle():
    with pytest.raises(PlanError):
        Plan.from_dict(["not", "a", "plan"])  # type: ignore[arg-type]
    with pytest.raises(PlanError, match="unknown plan fields"):
        Plan.from_dict({"name": "p", "steps": [], "extra": 1})
    with pytest.raises(PlanError, match="steps must be a list"):
        Plan.from_dict({"name": "p", "steps": {}})
    with pytest.raises(PlanError, match="must be an object"):
        Plan.from_dict({"name": "p", "steps": [42]})
    with pytest.raises(PlanError, match="unknown fields"):
        Plan.from_dict({"name": "p", "steps": [{"id": "s", "tool": "t", "args": {}, "bogus": 1}]})
    with pytest.raises(PlanError, match="depends_on must be a list"):
        Plan.from_dict(
            {"name": "p", "steps": [{"id": "s", "tool": "t", "args": {}, "depends_on": [1]}]}
        )
    with pytest.raises(PlanError, match="name"):
        Plan.from_dict({"name": "", "steps": [{"id": "s", "tool": "t", "args": {}}]})
    with pytest.raises(PlanError, match="cycle"):
        Plan.from_dict(
            {
                "name": "p",
                "steps": [
                    {"id": "a", "tool": "t", "args": {}, "depends_on": ["b"]},
                    {"id": "b", "tool": "t", "args": {}, "depends_on": ["a"]},
                ],
            }
        )


def test_resolve_args_partial_nested_and_errors():
    resolved = resolve_args(
        {
            "greeting": "hello {{ inputs.name }}!",
            "nested": {"items": ["{{ inputs.name }}", 2]},
            "whole": "{{ inputs.obj }}",
        },
        inputs={"name": "world", "obj": {"a": 1}},
        outputs={},
    )
    assert resolved["greeting"] == "hello world!"
    assert resolved["nested"] == {"items": ["world", 2]}
    assert resolved["whole"] == {"a": 1}
    partial_obj = resolve_args({"text": "obj={{ inputs.obj }}"}, inputs={"obj": [1, 2]}, outputs={})
    assert partial_obj["text"] == "obj=[1, 2]"
    with pytest.raises(TemplateError, match="unknown template root"):
        resolve_args({"x": "{{ foo.bar }}"}, inputs={}, outputs={})
    with pytest.raises(TemplateError, match="must use steps"):
        resolve_args({"x": "{{ steps.s }}"}, inputs={}, outputs={})
    with pytest.raises(TemplateError, match="unknown input"):
        resolve_args({"x": "{{ inputs.missing }}"}, inputs={}, outputs={})


# -- tools: validation, schema subset, timeout cap ----------------------------


def _bare_tool(**overrides: Any) -> Tool:
    params: dict[str, Any] = {
        "name": "t",
        "description": "d",
        "handler": lambda args, ctx: {"ok": True},
        "input_schema": {"type": "object"},
    }
    params.update(overrides)
    return Tool(**params)


def test_tool_validate_branches():
    for overrides in (
        {"name": " "},
        {"side_effect": "bogus"},
        {"handler": 42},
        {"timeout_s": 0},
        {"max_attempts": 0},
        {"backoff_s": -1},
        {"input_schema": ["not-a-mapping"]},
        {"input_schema": {"type": 123}},
        {"output_schema": {"type": 123}},
    ):
        with pytest.raises(ValueError):
            _bare_tool(**overrides).validate()


def test_tool_context_deadline_and_side_effect_rank():
    assert ToolContext("r", "s", 1, "k").deadline_monotonic is None
    assert ToolContext("r", "s", 1, "k", timeout_s=5).deadline_monotonic is not None
    assert side_effect_rank("read") < side_effect_rank("dangerous")


def test_validate_schema_remaining_branches():
    with pytest.raises(SchemaValidationError, match="schema must be an object"):
        validate_schema(1, ["nope"])  # type: ignore[arg-type]
    with pytest.raises(SchemaValidationError, match="constant"):
        validate_schema(1, {"const": 2})
    with pytest.raises(SchemaValidationError, match="unsupported schema type"):
        validate_schema(1, {"type": "date"})
    with pytest.raises(SchemaValidationError, match="<key>"):
        validate_schema(
            {"bad key!": 1}, {"type": "object", "propertyNames": {"pattern": "^[a-z]+$"}}
        )
    with pytest.raises(SchemaValidationError, match="object keys must be strings"):
        validate_schema({1: "x"}, {"type": "object"})
    with pytest.raises(SchemaValidationError, match="expected type 'integer'"):
        validate_schema({"a": "x"}, {"type": "object", "additionalProperties": {"type": "integer"}})
    with pytest.raises(SchemaValidationError, match="unexpected property"):
        validate_schema({"a": 1}, {"type": "object", "additionalProperties": False})
    with pytest.raises(SchemaValidationError, match="at least 2 items"):
        validate_schema([1], {"type": "array", "minItems": 2})
    with pytest.raises(SchemaValidationError, match="at most 1 items"):
        validate_schema([1, 2], {"type": "array", "maxItems": 1})
    with pytest.raises(SchemaValidationError, match="unique"):
        validate_schema([1, 1], {"type": "array", "uniqueItems": True})
    with pytest.raises(SchemaValidationError, match="shorter"):
        validate_schema("a", {"type": "string", "minLength": 2})
    with pytest.raises(SchemaValidationError, match="longer"):
        validate_schema("abc", {"type": "string", "maxLength": 2})
    with pytest.raises(SchemaValidationError, match="below minimum"):
        validate_schema(1, {"type": "number", "minimum": 2})
    with pytest.raises(SchemaValidationError, match="above maximum"):
        validate_schema(5, {"type": "number", "maximum": 2})
    with pytest.raises(SchemaValidationError, match="must be >"):
        validate_schema(2, {"type": "number", "exclusiveMinimum": 2})
    with pytest.raises(SchemaValidationError, match="must be <"):
        validate_schema(2, {"type": "number", "exclusiveMaximum": 2})
    for value in (None, True, 1, 1.5, "s", {"a": 1}, [], object()):
        with pytest.raises(SchemaValidationError):
            validate_schema(
                value, {"type": "boolean"} if not isinstance(value, bool) else {"type": "string"}
            )


def test_invoke_timeout_cap_exhausted(registry, tool_factory):
    registry.register(tool_factory("t", lambda args, ctx: {"ok": True}))
    with pytest.raises(ToolTimeout):
        _invoke(registry, "t", {}, timeout_cap=0)


# -- guardrails / store / trace -----------------------------------------------


def test_redactor_depth_tuple_and_scalar_text():
    deep: Any = "x@example.com"
    for _ in range(25):
        deep = [deep]
    redacted = Redactor().redact_value(deep)
    assert "[REDACTED:depth]" in json.dumps(redacted)
    assert Redactor().redact_value(("a@example.com",)) == ["[REDACTED:email]"]
    assert Redactor().redact_jsonable({"token": "abc"}) == {"token": "[REDACTED:key]"}
    assert text_of(42) == "42"


def test_store_context_manager_list_and_trace_path():
    with Store(":memory:") as store:
        assert store.list_runs() == []
        store.create_run(
            run_id="r1",
            plan_json="{}",
            plan_hash="h",
            budgets_json="{}",
            inputs_json="{}",
            trace_path=None,
            idempotency_key=None,
            model_name="m",
        )
        store.set_trace_path("r1", "traces/r1.jsonl")
        record = store.require_run("r1")
        assert record.trace_path == "traces/r1.jsonl"
        assert record.finished is False
        assert store.step_count("r1") == 0
        assert [run.run_id for run in store.list_runs()] == ["r1"]
    assert dump_mapping({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'
    with pytest.raises(StoreError):
        _loads_object("[1, 2]")


def _write_trace(path: Path, records: list[Any]) -> Path:
    path.write_text(
        "".join(
            (json.dumps(record) + "\n") if not isinstance(record, str) else record
            for record in records
        ),
        encoding="utf-8",
    )
    return path


_RUN_START = {
    "type": "run_start",
    "run_id": "run-x",
    "plan": {"name": "p", "steps": []},
    "plan_hash": "h",
    "budgets": {},
    "inputs": {},
    "tools": {},
    "model": "m",
    "policy": {},
    "ts": 1.0,
}


def test_trace_reader_error_branches(tmp_path):
    with pytest.raises(Exception, match="trace not found"):
        read_trace(tmp_path / "missing.jsonl")
    with pytest.raises(Exception, match="invalid JSON"):
        read_trace(_write_trace(tmp_path / "bad.jsonl", ["not json\n"]))
    with pytest.raises(Exception, match="must be an object"):
        read_trace(_write_trace(tmp_path / "scalar.jsonl", ["[1]\n"]))
    with pytest.raises(Exception, match="before run_start"):
        read_trace(_write_trace(tmp_path / "early.jsonl", [{"type": "step_start", "step_id": "s"}]))
    with pytest.raises(Exception, match="multiple runs"):
        read_trace(
            _write_trace(
                tmp_path / "multi.jsonl",
                [_RUN_START, {**_RUN_START, "run_id": "other"}],
            )
        )
    with pytest.raises(Exception, match="run_id mismatch"):
        read_trace(
            _write_trace(
                tmp_path / "mismatch.jsonl",
                [_RUN_START, {"type": "step_start", "step_id": "s", "run_id": "other"}],
            )
        )
    with pytest.raises(Exception, match="before step_start"):
        read_trace(
            _write_trace(
                tmp_path / "orphan.jsonl",
                [_RUN_START, {"type": "tool_call", "step_id": "s", "tool": "t"}],
            )
        )
    with pytest.raises(Exception, match="no run_start"):
        read_trace(_write_trace(tmp_path / "empty.jsonl", ["\n"]))
    with pytest.raises(Exception, match="cannot read"):
        read_trace(tmp_path)  # a directory: read_text raises OSError


def test_tracer_context_manager_and_tree_error_states(tmp_path):
    path = tmp_path / "t.jsonl"
    with Tracer(path) as tracer:
        tracer.emit({**_RUN_START, "ts": 1.0})
        tracer.emit({"type": "step_start", "run_id": "run-x", "step_id": "s", "kind": "model"})
        tracer.emit(
            {
                "type": "model_call",
                "run_id": "run-x",
                "step_id": "s",
                "model": "m",
                "duration_ms": 1.0,
                "prompt": "p",
                "error": {"type": "x", "message": "boom"},
            }
        )
        tracer.emit(
            {
                "type": "step_end",
                "run_id": "run-x",
                "step_id": "s",
                "status": "failed",
                "duration_ms": 1.0,
                "output": None,
                "error": None,
                "guardrail": {"injection": [{"name": "x"}], "untrusted": True},
                "attempts": 1,
            }
        )
        tracer.emit(
            {
                "type": "run_end",
                "run_id": "run-x",
                "status": "failed",
                "duration_ms": 2.0,
                "stats": {},
                "error": None,
            }
        )
        tracer.emit({"type": "future_event", "run_id": "run-x"})
    tree = format_tree(read_trace(path))
    assert "error" in tree
    assert "guardrail:" in tree


# -- models --------------------------------------------------------------------


def test_model_response_to_dict_and_openai_error_kinds(monkeypatch):
    response = ModelResponse(text="hi", model="m", usage={"a": 1})
    assert response.to_dict()["usage"] == {"a": 1}

    def http_error(url, payload, headers):
        raise urllib.error.HTTPError(
            url,
            500,
            "boom",
            hdrs=None,
            fp=io.BytesIO(b"server said no"),  # type: ignore[arg-type]
        )

    model = OpenAICompatibleModel(
        base_url="https://example.invalid", api_key="k", model="m", transport=http_error
    )
    with pytest.raises(Exception, match="HTTP 500"):
        model.complete("hi")

    def url_error(url, payload, headers):
        raise urllib.error.URLError("dns failed")

    model2 = OpenAICompatibleModel(
        base_url="https://example.invalid", api_key="k", model="m", transport=url_error
    )
    with pytest.raises(Exception, match="unreachable"):
        model2.complete("hi")


def test_openai_default_transport_parses_and_rejects_non_object(monkeypatch):
    class FakeResponse:
        def __init__(self, body: bytes):
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    model = OpenAICompatibleModel(base_url="https://example.invalid/v1", api_key="k", model="m")
    monkeypatch.setattr(
        "vates.models.urllib.request.urlopen",
        lambda request, timeout=None: FakeResponse(
            json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
        ),
    )
    assert model.complete("hi").text == "ok"
    monkeypatch.setattr(
        "vates.models.urllib.request.urlopen",
        lambda request, timeout=None: FakeResponse(b"[1, 2]"),
    )
    with pytest.raises(Exception, match="malformed"):
        model.complete("hi")


# -- runtime branches -----------------------------------------------------------


def test_budgets_and_runtime_validation():
    with pytest.raises(ValueError, match="max_steps"):
        Budgets(max_steps=-1)
    with pytest.raises(ValueError, match="max_tool_calls"):
        Budgets(max_tool_calls="x")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="max_wall_seconds"):
        Budgets(max_wall_seconds=-0.5)
    with pytest.raises(ValueError, match="on_injection"):
        Runtime(store=Store(":memory:"), tools=demo.demo_registry(), on_injection="bogus")


def test_classify_error_branches():
    from vates.models import ModelError
    from vates.plan import TemplateError
    from vates.tools import SchemaValidationError as SVE

    cases = [
        GuardrailError("schema"),
        BudgetExceeded("steps", 1, 2),
        RunCancelled("stop"),
        ToolError("flaky", kind="upstream"),
        ModelError("no model", kind="model_missing"),
        TemplateError("bad template"),
        SVE("bad args"),
        PlanError("bad step"),
        RuntimeError("surprise"),
    ]
    for exc in cases:
        error = classify_error(exc, "s1", _StepProgress())
        assert error["step_id"] == "s1" and error["type"]
    progress = _StepProgress()
    progress.guardrail = {"injection": [], "untrusted": False}
    assert "guardrail" in classify_error(RuntimeError("x"), "s1", progress)


def _registry_with(handlers: dict[str, Any]) -> Any:
    from vates.tools import ToolRegistry

    registry = ToolRegistry()
    for name, handler in handlers.items():
        registry.register(
            Tool(
                name=name,
                description=f"test {name}",
                handler=handler,
                input_schema={"type": "object"},
            )
        )
    return registry


def test_runtime_cancel_before_next_step(tmp_path):
    store = Store(tmp_path / "runs.db")
    try:

        def cancelling(args, ctx):
            store.request_cancel(ctx.run_id)
            return {"ok": True}

        runtime = Runtime(
            store=store,
            tools=_registry_with(
                {
                    "a": cancelling,
                    "b": lambda args, ctx: {"ok": True},
                }
            ),
            trace_dir=tmp_path / "traces",
            sleep=lambda _s: None,
        )
        plan = Plan.from_dict(
            {
                "name": "p",
                "steps": [
                    {"id": "s1", "tool": "a", "args": {}},
                    {"id": "s2", "tool": "b", "args": {}, "depends_on": ["s1"]},
                ],
            }
        )
        result = runtime.run(plan)
        assert result.status == "cancelled"
        assert result.error is not None and result.error["type"] == "cancelled"
    finally:
        store.close()


def test_runtime_cancel_during_retry_and_tool_budget(tmp_path):
    store = Store(tmp_path / "runs.db")
    try:

        def cancel_then_fail(args, ctx):
            store.request_cancel(ctx.run_id)
            raise ToolError("later", retryable=True, kind="upstream")

        registry = _registry_with({"flaky": cancel_then_fail})
        registry.get("flaky")  # sanity: registered
        runtime = Runtime(
            store=store, tools=registry, trace_dir=tmp_path / "t1", sleep=lambda _s: None
        )
        plan = Plan.from_dict(
            {"name": "p", "steps": [{"id": "s1", "tool": "flaky", "args": {}, "max_attempts": 3}]}
        )
        result = runtime.run(plan)
        assert result.status == "cancelled"

        calls = {"n": 0}

        def ok(args, ctx):
            calls["n"] += 1
            return {"n": calls["n"]}

        runtime2 = Runtime(
            store=store,
            tools=_registry_with({"a": ok, "b": ok}),
            trace_dir=tmp_path / "t2",
        )
        plan2 = Plan.from_dict(
            {
                "name": "p2",
                "steps": [
                    {"id": "s1", "tool": "a", "args": {}},
                    {"id": "s2", "tool": "b", "args": {}, "depends_on": ["s1"]},
                ],
            }
        )
        result2 = runtime2.run(plan2, budgets=Budgets(max_tool_calls=1))
        assert result2.status == "budget_exhausted"
        assert result2.error is not None and result2.error.get("reason") == "tool_calls"
    finally:
        store.close()


def test_runtime_model_step_error_paths(tmp_path):
    from vates.models import ScriptedModel

    store = Store(tmp_path / "runs.db")
    try:
        plan = Plan.from_dict(
            {
                "name": "p",
                "steps": [{"id": "m", "kind": "model", "args": {"prompt": "{{ inputs.n }}"}}],
            }
        )
        runtime = Runtime(store=store, tools=_registry_with({}), trace_dir=tmp_path / "t")
        result = runtime.run(plan, inputs={"n": 5})
        assert result.status == "failed"
        assert result.error is not None and result.error["type"] == "invalid_step"

        dry = Runtime(
            store=store,
            tools=_registry_with({}),
            model=ScriptedModel(["unused"]),
            trace_dir=tmp_path / "t2",
        ).run(plan, inputs={"n": "hello"}, dry_run=True)
        assert dry.status == "completed"
        assert dry.outputs["m"]["dry_run"] is True

        exhausted = Runtime(
            store=store,
            tools=_registry_with({}),
            model=ScriptedModel([], strict=True),
            trace_dir=tmp_path / "t3",
        ).run(plan, inputs={"n": "hello"})
        assert exhausted.status == "failed"
        assert exhausted.error is not None and exhausted.error["type"] == "script_exhausted"

        missing = Runtime(
            store=store,
            tools=_registry_with({}),
            model=None,
            trace_dir=tmp_path / "t4",
        ).run(plan, inputs={"n": "hello"})
        assert missing.status == "failed"
        assert missing.error is not None and missing.error["type"] == "model_missing"
    finally:
        store.close()


def test_runtime_idempotency_without_result_and_create_race(tmp_path, monkeypatch):
    store = Store(tmp_path / "runs.db")
    try:
        runtime = Runtime(
            store=store,
            tools=_registry_with({"a": lambda args, ctx: {"ok": True}}),
            trace_dir=tmp_path / "traces",
        )
        plan = Plan.from_dict({"name": "p", "steps": [{"id": "s", "tool": "a", "args": {}}]})
        store.create_run(
            run_id="pre-existing",
            plan_json=plan.canonical_json(),
            plan_hash=plan.digest(),
            budgets_json="{}",
            inputs_json="{}",
            trace_path=None,
            idempotency_key="key-1",
            model_name="none",
        )
        existing = runtime.run(plan, idempotency_key="key-1")
        assert existing.run_id == "pre-existing"
        assert existing.status == "pending"

        record = store.require_run("pre-existing")
        calls = {"find": 0}

        def fake_find(key):
            calls["find"] += 1
            return None if calls["find"] == 1 else record

        monkeypatch.setattr(store, "find_by_idempotency", fake_find)
        monkeypatch.setattr(store, "create_run", lambda **kw: False)
        raced = runtime.run(plan, idempotency_key="key-1")
        assert raced.run_id == "pre-existing"
    finally:
        store.close()


def test_runtime_resume_assigns_trace_path_when_missing(tmp_path):
    store = Store(tmp_path / "runs.db")
    try:
        tools = _registry_with(
            {
                "a": lambda args, ctx: {"ok": 1},
                "b": lambda args, ctx: {"ok": 2},
            }
        )
        plan = Plan.from_dict(
            {
                "name": "p",
                "steps": [
                    {"id": "s1", "tool": "a", "args": {}},
                    {"id": "s2", "tool": "b", "args": {}, "depends_on": ["s1"]},
                ],
            }
        )
        first = Runtime(store=store, tools=tools, trace_dir=None).run(
            plan, budgets=Budgets(max_steps=1)
        )
        assert first.status == "budget_exhausted" and first.trace_path is None
        second = Runtime(store=store, tools=tools, trace_dir=tmp_path / "traces").resume(
            first.run_id, budgets=Budgets(max_steps=5)
        )
        assert second.status == "completed"
        assert second.trace_path is not None and Path(second.trace_path).exists()
    finally:
        store.close()


# -- replay branches --------------------------------------------------------------


def _completed_trace(tmp_path) -> tuple[Path, Store]:
    store = Store(tmp_path / "runs.db")
    runtime = Runtime(
        store=store,
        tools=_registry_with({"a": lambda args, ctx: {"v": "x" * 300}}),
        trace_dir=tmp_path / "traces",
    )
    plan = Plan.from_dict({"name": "p", "steps": [{"id": "s1", "tool": "a", "args": {}}]})
    result = runtime.run(plan)
    assert result.status == "completed"
    return Path(result.trace_path or ""), store


def test_replay_not_replayable_variants(tmp_path):
    trace_path, store = _completed_trace(tmp_path)
    try:
        records = [json.loads(line) for line in trace_path.read_text().splitlines()]
        incomplete = tmp_path / "incomplete.jsonl"
        _write_trace(incomplete, records[:2])
        report = replay(incomplete)
        assert report.replayable is False
        assert report.to_dict()["replayable"] is False
        assert replay_summary(report).startswith("NOT REPLAYABLE")

        cancelled = [dict(r) for r in records]
        for record in cancelled:
            if record["type"] == "run_end":
                record["status"] = "cancelled"
        cancelled_path = _write_trace(tmp_path / "cancelled.jsonl", cancelled)
        assert replay(cancelled_path).replayable is False

        wall = [dict(r) for r in records]
        for record in wall:
            if record["type"] == "run_end":
                record["status"] = "budget_exhausted"
                record["error"] = {"type": "budget_exhausted", "reason": "wall_time"}
        wall_path = _write_trace(tmp_path / "wall.jsonl", wall)
        assert replay(wall_path).replayable is False
    finally:
        store.close()


def test_replay_tampered_output_status_and_counters_diverge(tmp_path):
    trace_path, store = _completed_trace(tmp_path)
    try:
        original = trace_path.read_text().splitlines()

        def tamper(mutate, name):
            records = [json.loads(line) for line in original]
            mutate(records)
            return replay(_write_trace(tmp_path / name, records))

        def change_output(records):
            for record in records:
                if record["type"] == "step_end":
                    record["output"] = {"v": "different"}

        report = tamper(change_output, "output.jsonl")
        assert report.matched is False
        kinds = {d["kind"] for d in report.divergences}
        assert "step_output" in kinds
        assert "DIVERGED" in replay_summary(report)

        def change_status(records):
            for record in records:
                if record["type"] == "run_end":
                    record["status"] = "failed"

        report2 = tamper(change_status, "status.jsonl")
        assert "run_status" in {d["kind"] for d in report2.divergences}

        def change_counter(records):
            for record in records:
                if record["type"] == "run_end":
                    record["stats"] = {**record["stats"], "tool_calls": 99}

        report3 = tamper(change_counter, "counter.jsonl")
        assert "tool_calls" in {d["kind"] for d in report3.divergences}

        def change_error_type(records):
            for record in records:
                if record["type"] == "run_end":
                    record["error"] = {"type": "other_error", "message": "tampered"}

        report4 = tamper(change_error_type, "error.jsonl")
        assert "run_error" in {d["kind"] for d in report4.divergences}
    finally:
        store.close()


def test_replay_missing_tool_metadata_and_wall_budget_note(tmp_path):
    trace_path, store = _completed_trace(tmp_path)
    try:
        records = [json.loads(line) for line in trace_path.read_text().splitlines()]
        for record in records:
            if record["type"] == "run_start":
                record["tools"] = {}
        with pytest.raises(ReplayError, match="no metadata"):
            replay(_write_trace(tmp_path / "notools.jsonl", records))

        runtime = Runtime(
            store=store,
            tools=_registry_with({"a": lambda args, ctx: {"ok": True}}),
            trace_dir=tmp_path / "traces2",
        )
        plan = Plan.from_dict({"name": "p", "steps": [{"id": "s1", "tool": "a", "args": {}}]})
        result = runtime.run(plan, budgets=Budgets(max_wall_seconds=60))
        assert result.status == "completed"
        report = replay(result.trace_path or "")
        assert any("wall-clock budget ignored" in note for note in report.notes)
    finally:
        store.close()


def test_replay_script_and_recorded_model_errors():
    trace = TraceRun(
        run_id="r",
        plan={},
        plan_hash="",
        budgets={},
        inputs={},
        tools={},
        model="m",
        policy={},
        dry_run=False,
        resumed=False,
        started_ts=0.0,
    )
    script = _ReplayScript(trace)
    with pytest.raises(Exception, match="no recorded call"):
        script.next_tool_call("s", "t", 1)
    with pytest.raises(Exception, match="no recorded model call"):
        script.next_model_call("s")
    from vates.trace import TraceStep

    trace.steps["s"] = TraceStep(step_id="s", started_ts=1.0)
    trace.steps["s"].model_calls.append(
        TraceModelCall(
            model="m",
            duration_ms=1.0,
            prompt="p",
            error={"type": "upstream", "message": "recorded boom"},
        )
    )
    script2 = _ReplayScript(trace)
    with pytest.raises(Exception, match="recorded boom"):
        _RecordedModel(script2).complete("p", step_id="s")
    with pytest.raises(Exception, match="no recorded"):
        script.next_tool_call("s", "t", 1)
    from vates.trace import TraceCall

    mismatch_trace = TraceRun(
        run_id="r2",
        plan={},
        plan_hash="",
        budgets={},
        inputs={},
        tools={},
        model="m",
        policy={},
        dry_run=False,
        resumed=False,
        started_ts=0.0,
    )
    step = TraceStep(step_id="s", started_ts=1.0)
    step.tool_calls.append(TraceCall(tool="t", attempt=2, duration_ms=1.0, output={}))
    mismatch_trace.steps["s"] = step
    with pytest.raises(Exception, match="attempt mismatch"):
        _ReplayScript(mismatch_trace).next_tool_call("s", "t", 1)


def test_replay_resumed_counters_skipped_note(tmp_path):
    store = Store(tmp_path / "runs.db")
    try:
        runtime = Runtime(
            store=store,
            tools=_registry_with(
                {
                    "a": lambda args, ctx: {"ok": 1},
                    "b": lambda args, ctx: {"ok": 2},
                }
            ),
            trace_dir=tmp_path / "traces",
            sleep=lambda _s: None,
        )
        plan = Plan.from_dict(
            {
                "name": "p",
                "steps": [
                    {"id": "s1", "tool": "a", "args": {}},
                    {"id": "s2", "tool": "b", "args": {}, "depends_on": ["s1"]},
                ],
            }
        )
        first = runtime.run(plan, budgets=Budgets(max_steps=1))
        second = runtime.resume(first.run_id, budgets=Budgets(max_steps=5))
        assert second.status == "completed"
        report = replay(second.trace_path or "")
        assert report.replayable is True
        assert any("counters skipped" in note for note in report.notes)
    finally:
        store.close()


# -- CLI branches -------------------------------------------------------------------


def test_cli_run_resume_replay_trace(tmp_path, capsys):
    db = str(tmp_path / "runs.db")
    trace_dir = str(tmp_path / "traces")
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "name": "p",
                "steps": [
                    {"id": "s1", "tool": "text.word_count", "args": {"text": "one two"}},
                    {"id": "s2", "tool": "text.upper", "args": {"text": "x"}, "depends_on": ["s1"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "run",
                "--plan",
                str(plan_path),
                "--max-steps",
                "1",
                "--db",
                db,
                "--trace-dir",
                trace_dir,
            ]
        )
        == 1
    )
    capsys.readouterr()
    # Recover run id from the store the CLI used.
    probe = Store(db)
    try:
        run_id = probe.list_runs(limit=1)[0].run_id
    finally:
        probe.close()
    assert run_id
    assert (
        main(
            [
                "resume",
                run_id,
                "--max-steps",
                "10",
                "--db",
                db,
                "--trace-dir",
                trace_dir,
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["trace", run_id, "--db", db, "--json"]) == 0
    assert "steps" in capsys.readouterr().out
    trace_path = sorted(Path(trace_dir).glob("*.jsonl"))[0]
    assert main(["replay", str(trace_path), "--json"]) == 0
    assert '"matched": true' in capsys.readouterr().out
    assert main(["trace", "--last", "--db", db]) == 0
    capsys.readouterr()
    assert main(["trace", "--last", "--db", str(tmp_path / "empty.db")]) == 2
    assert main(["trace", "no-such-run", "--db", db]) == 2
    assert (
        main(
            [
                "run",
                "--plan",
                str(plan_path),
                "--input",
                "noequals",
                "--db",
                db,
                "--trace-dir",
                trace_dir,
            ]
        )
        == 2
    )
    assert (
        main(
            [
                "run",
                "--plan",
                str(plan_path),
                "--input",
                "=value",
                "--db",
                db,
                "--trace-dir",
                trace_dir,
            ]
        )
        == 2
    )


def test_cli_replay_not_replayable_exit(tmp_path, capsys):
    trace_path = _write_trace(tmp_path / "inc.jsonl", [_RUN_START])
    assert main(["replay", str(trace_path)]) == 2
    assert "NOT REPLAYABLE" in capsys.readouterr().out
