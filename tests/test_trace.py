from __future__ import annotations

import json
from pathlib import Path

import pytest

from vates.models import ScriptedModel
from vates.replay import replay, replay_summary
from vates.runtime import Budgets, Runtime
from vates.tools import Tool, ToolError, ToolRegistry
from vates.trace import TraceError, format_tree, read_trace


def register_count(registry: ToolRegistry, handler=None, **kwargs):
    def count(args, ctx):
        text = str(args["text"])
        return {"words": len(text.split()), "chars": len(text)}

    registry.register(
        Tool(
            name="count",
            description="count",
            handler=handler or count,
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            **kwargs,
        )
    )


def test_trace_is_append_only_jsonl(store, registry, runtime_factory, make_plan):
    register_count(registry)
    runtime = runtime_factory()
    result = runtime.run(make_plan([{"id": "a", "tool": "count", "args": {"text": "x y"}}]))
    path = Path(result.trace_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    types = [record["type"] for record in records]
    assert types[0] == "run_start"
    assert types[-1] == "run_end"
    assert "step_start" in types and "step_end" in types and "tool_call" in types
    trace = read_trace(path)
    assert trace.run_id == result.run_id
    assert trace.status == "completed"
    assert trace.steps["a"].tool_calls


def test_trace_redacts_secrets_in_arguments_and_errors(store, registry, runtime_factory, make_plan):
    def leak(args, ctx):
        raise ToolError("failed with token sk-abcdefghijklmnopqrstuvwx", kind="upstream")

    registry.register(
        Tool(
            name="leak",
            description="leak",
            handler=leak,
            input_schema={"type": "object", "properties": {"key": {"type": "string"}}},
        )
    )
    runtime = runtime_factory()
    result = runtime.run(
        make_plan([{"id": "a", "tool": "leak", "args": {"key": "sk-abcdefghijklmnopqrstuvwx"}}])
    )
    raw = Path(result.trace_path).read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnopqrstuvwx" not in raw
    assert "[REDACTED:" in raw


def test_reader_rejects_malformed_json(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(TraceError, match="invalid JSON"):
        read_trace(path)


def test_reader_requires_run_start(tmp_path):
    path = tmp_path / "empty.jsonl"
    path.write_text(json.dumps({"type": "run_end", "run_id": "r"}) + "\n", encoding="utf-8")
    with pytest.raises(TraceError, match="before run_start"):
        read_trace(path)


def test_reader_merges_resume_segments(store, registry, runtime_factory, make_plan):
    register_count(registry)
    runtime = runtime_factory()
    plan = make_plan(
        [
            {"id": "a", "tool": "count", "args": {"text": "one"}},
            {"id": "b", "tool": "count", "args": {"text": "two"}},
        ]
    )
    first = runtime.run(plan, budgets=Budgets(max_steps=1))
    runtime.resume(first.run_id, budgets=Budgets(max_steps=5))
    trace = read_trace(first.trace_path or "")
    assert trace.segments == 2
    assert trace.status == "completed"
    assert trace.resumed is True
    assert set(trace.steps) == {"a", "b"}


def test_format_tree_mentions_steps_and_tools(store, registry, runtime_factory, make_plan):
    register_count(registry)
    runtime = runtime_factory()
    result = runtime.run(make_plan([{"id": "a", "tool": "count", "args": {"text": "x"}}]))
    text = format_tree(read_trace(result.trace_path or ""))
    assert "run " in text
    assert "step a" in text
    assert "tool count" in text


def test_replay_reproduces_run(store, registry, runtime_factory, make_plan, tmp_path):
    register_count(registry)
    runtime = runtime_factory(model=ScriptedModel(["answer"]))
    plan = make_plan(
        [
            {"id": "a", "tool": "count", "args": {"text": "one two"}},
            {
                "id": "m",
                "kind": "model",
                "depends_on": ["a"],
                "args": {"prompt": "about {{ steps.a.output.words }}"},
            },
        ]
    )
    result = runtime.run(plan)
    assert result.status == "completed"
    report = replay(result.trace_path or "")
    assert report.replayable
    assert report.matched is True
    assert report.divergences == []
    assert report.steps_compared == 2
    assert "MATCH" in replay_summary(report)


def test_replay_detects_tampered_output(store, registry, runtime_factory, make_plan, tmp_path):
    register_count(registry)
    runtime = runtime_factory()
    result = runtime.run(make_plan([{"id": "a", "tool": "count", "args": {"text": "x"}}]))
    path = Path(result.trace_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    for record in records:
        if record["type"] == "step_end":
            record["output"] = {"words": 999, "chars": 999}
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")
    report = replay(path)
    assert report.matched is False
    kinds = [item["kind"] for item in report.divergences]
    assert "step_output" in kinds
    assert "DIVERGED" in replay_summary(report)


def test_replay_reproduces_retry_attempts(store, make_plan, tmp_path):
    attempts = {"n": 0}

    def flaky(args, ctx):
        attempts["n"] += 1
        if ctx.attempt == 1:
            raise ToolError("transient", retryable=True, kind="upstream")
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        Tool(
            name="flaky",
            description="flaky",
            handler=flaky,
            input_schema={"type": "object"},
            max_attempts=2,
            backoff_s=0.01,
        )
    )
    runtime = Runtime(
        store=store, tools=registry, trace_dir=tmp_path / "traces", sleep=lambda _: None
    )
    result = runtime.run(make_plan([{"id": "a", "tool": "flaky", "args": {}}]))
    assert result.stats.tool_calls == 2
    report = replay(result.trace_path or "")
    assert report.matched is True
    assert report.steps_compared == 1


def test_replay_reports_cancelled_run_not_replayable(store, make_plan, tmp_path):
    def cancel(args, ctx):
        store.request_cancel(ctx.run_id)
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        Tool(name="cancel", description="cancel", handler=cancel, input_schema={"type": "object"})
    )
    runtime = Runtime(store=store, tools=registry, trace_dir=tmp_path / "traces")
    result = runtime.run(
        make_plan(
            [
                {"id": "a_stop", "tool": "cancel", "args": {}},
                {"id": "b_after", "tool": "cancel", "args": {}},
            ]
        )
    )
    assert result.status == "cancelled"
    report = replay(result.trace_path or "")
    assert report.replayable is False
    assert report.matched is None
    assert "cancelled" in report.notes[0]


def test_replay_missing_trace_raises():
    with pytest.raises(TraceError):
        replay("/tmp/does-not-exist-vates.jsonl")


def test_replay_wall_budget_is_flagged(store, make_plan, tmp_path):
    import time

    def slow(args, ctx):
        time.sleep(0.08)
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        Tool(name="slow", description="slow", handler=slow, input_schema={"type": "object"})
    )
    runtime = Runtime(store=store, tools=registry, trace_dir=tmp_path / "traces")
    result = runtime.run(
        make_plan(
            [{"id": "a", "tool": "slow", "args": {}}, {"id": "b", "tool": "slow", "args": {}}]
        ),
        budgets=Budgets(max_wall_seconds=0.02),
    )
    assert result.status == "budget_exhausted"
    report = replay(result.trace_path or "")
    assert report.replayable is False
    assert "wall-clock" in report.notes[0]
