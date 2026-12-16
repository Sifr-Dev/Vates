"""Replay a recorded run against deterministic mocks and report divergence."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import ModelError, ModelResponse
from .plan import Plan
from .runtime import Budgets, Runtime
from .store import Store
from .tools import Tool, ToolError, ToolPolicy, ToolRegistry
from .trace import TraceCall, TraceModelCall, TraceRun, read_trace


class ReplayError(RuntimeError):
    pass


class _ReplayScriptError(RuntimeError):
    pass


@dataclass(slots=True)
class ReplayReport:
    source: str
    run_id: str
    replay_run_id: str | None = None
    replayable: bool = True
    matched: bool | None = None
    status_expected: str = ""
    status_actual: str = ""
    steps_compared: int = 0
    divergences: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    plan_hash_verified: bool = False
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "run_id": self.run_id,
            "replay_run_id": self.replay_run_id,
            "replayable": self.replayable,
            "matched": self.matched,
            "status_expected": self.status_expected,
            "status_actual": self.status_actual,
            "steps_compared": self.steps_compared,
            "divergences": self.divergences,
            "notes": self.notes,
            "plan_hash_verified": self.plan_hash_verified,
            "duration_ms": round(self.duration_ms, 3),
        }


class _ReplayScript:
    """Recorded tool attempts and model calls, consumed in order."""

    def __init__(self, trace: TraceRun):
        self.tool_queues: dict[tuple[str, str], list[TraceCall]] = {}
        self.model_queue: list[TraceModelCall] = []
        ordered_steps = sorted(trace.steps.values(), key=lambda step: step.started_ts)
        for step in ordered_steps:
            for call in step.tool_calls:
                self.tool_queues.setdefault((step.step_id, call.tool), []).append(call)
            self.model_queue.extend(step.model_calls)

    def next_tool_call(self, step_id: str, tool: str, attempt: int) -> TraceCall:
        queue = self.tool_queues.get((step_id, tool))
        if not queue:
            raise _ReplayScriptError(
                f"no recorded call for step {step_id!r} tool {tool!r} attempt {attempt}"
            )
        call = queue.pop(0)
        if call.attempt != attempt:
            raise _ReplayScriptError(
                f"attempt mismatch for step {step_id!r}: recorded {call.attempt}, "
                f"replayed {attempt}"
            )
        return call

    def next_model_call(self, step_id: str) -> TraceModelCall:
        if not self.model_queue:
            raise _ReplayScriptError(f"no recorded model call for step {step_id!r}")
        return self.model_queue.pop(0)


def _make_tool(name: str, meta: Mapping[str, Any], script: _ReplayScript) -> Tool:
    def handler(args: Mapping[str, Any], context: Any) -> Any:
        call = script.next_tool_call(context.step_id, name, context.attempt)
        if call.error is not None:
            raise ToolError(
                str(call.error.get("message", "recorded tool error")),
                retryable=bool(call.error.get("retryable", False)),
                kind=str(call.error.get("type", "tool_error")),
            )
        return call.output

    return Tool(
        name=name,
        description=f"replay mock for {name}",
        handler=handler,
        input_schema=meta.get("input_schema") or {"type": "object"},
        output_schema=meta.get("output_schema"),
        side_effect=meta.get("side_effect", "read"),
        timeout_s=float(meta.get("timeout_s", 30.0)),
        max_attempts=int(meta.get("max_attempts", 1)),
        backoff_s=0.0,
    )


class _RecordedModel:
    name = "replay"

    def __init__(self, script: _ReplayScript):
        self.script = script

    def complete(self, prompt: str, *, step_id: str = "") -> ModelResponse:
        call = self.script.next_model_call(step_id)
        if call.error is not None:
            raise ModelError(
                str(call.error.get("message", "recorded model error")),
                kind=str(call.error.get("type", "model_error")),
            )
        output = call.output
        text = output if isinstance(output, str) else str(output)
        return ModelResponse(text=text, model=call.model or "replay")


def replay(trace_path: str | Path) -> ReplayReport:
    started = time.perf_counter()
    trace = read_trace(trace_path)
    report = ReplayReport(source=str(trace_path), run_id=trace.run_id)
    report.status_expected = trace.status
    report.plan_hash_verified = _plan_digest(trace.plan) == trace.plan_hash
    if not trace.finished:
        report.replayable = False
        report.notes.append("trace has no run_end record (incomplete or crashed run)")
        report.duration_ms = (time.perf_counter() - started) * 1000
        return report
    if trace.status == "cancelled":
        report.replayable = False
        report.notes.append("cancelled runs depend on external cancellation timing")
        report.duration_ms = (time.perf_counter() - started) * 1000
        return report
    if trace.error and trace.error.get("reason") == "wall_time":
        report.replayable = False
        report.notes.append("run ended on a wall-clock budget; wall time is not reproducible")
        report.duration_ms = (time.perf_counter() - started) * 1000
        return report

    plan = Plan.from_dict(trace.plan)
    script = _ReplayScript(trace)
    registry = ToolRegistry(
        {name: _make_tool(name, meta, script) for name, meta in trace.tools.items()}
    )
    missing = sorted({step.tool for step in plan.steps if step.tool} - set(registry.names()))
    if missing:
        raise ReplayError(f"trace has no metadata for tools: {missing}")
    policy = ToolPolicy.from_dict(trace.policy)
    budgets_data = dict(trace.budgets)
    if budgets_data.get("max_wall_seconds") is not None:
        report.notes.append("wall-clock budget ignored during replay")
        budgets_data["max_wall_seconds"] = None
    budgets = Budgets.from_dict(budgets_data)
    store = Store(":memory:")
    runtime = Runtime(
        store=store,
        tools=registry,
        model=_RecordedModel(script),
        trace_dir=None,
        policy=policy,
        on_injection=trace.on_injection,
        sleep=lambda _seconds: None,
    )
    try:
        result = runtime.run(
            plan,
            inputs=trace.inputs,
            budgets=budgets,
            dry_run=trace.dry_run,
        )
    finally:
        store.close()
    report.replay_run_id = result.run_id
    report.status_actual = result.status
    _compare(trace, result, report)
    report.matched = not report.divergences
    report.duration_ms = (time.perf_counter() - started) * 1000
    return report


def _compare(trace: TraceRun, result: Any, report: ReplayReport) -> None:
    if result.status != trace.status:
        report.divergences.append(
            {"kind": "run_status", "expected": trace.status, "actual": result.status}
        )
    if trace.error and result.error:
        expected_type = trace.error.get("type")
        actual_type = result.error.get("type")
        if expected_type != actual_type:
            report.divergences.append(
                {
                    "kind": "run_error",
                    "expected": expected_type,
                    "actual": actual_type,
                }
            )
    elif bool(trace.error) != bool(result.error):
        report.divergences.append(
            {
                "kind": "run_error",
                "expected": trace.error,
                "actual": result.error,
            }
        )

    for step_id, step in trace.steps.items():
        if step.status == "running":
            continue
        report.steps_compared += 1
        actual_status = result.steps.get(step_id)
        if actual_status != step.status:
            report.divergences.append(
                {
                    "kind": "step_status",
                    "step_id": step_id,
                    "expected": step.status,
                    "actual": actual_status,
                }
            )
            continue
        if step.status != "completed":
            continue
        expected = _normalize(step.output)
        actual = _normalize(result.outputs.get(step_id))
        if expected != actual:
            report.divergences.append(
                {
                    "kind": "step_output",
                    "step_id": step_id,
                    "expected": _preview(step.output),
                    "actual": _preview(result.outputs.get(step_id)),
                }
            )

    if not trace.resumed:
        expected_tools = trace.stats.get("tool_calls")
        if expected_tools is not None and expected_tools != result.stats.tool_calls:
            report.divergences.append(
                {
                    "kind": "tool_calls",
                    "expected": expected_tools,
                    "actual": result.stats.tool_calls,
                }
            )
        expected_models = trace.stats.get("model_calls")
        if expected_models is not None and expected_models != result.stats.model_calls:
            report.divergences.append(
                {
                    "kind": "model_calls",
                    "expected": expected_models,
                    "actual": result.stats.model_calls,
                }
            )
    else:
        report.notes.append("resumed run: tool/model counters skipped (discarded attempts)")


def _plan_digest(plan: Mapping[str, Any]) -> str:
    try:
        return Plan.from_dict(plan).digest()
    except ValueError:
        return ""


def _normalize(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _preview(value: Any, limit: int = 160) -> str:
    text = _normalize(value)
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def replay_summary(report: ReplayReport) -> str:
    if not report.replayable:
        return f"NOT REPLAYABLE: {report.notes[0] if report.notes else 'unknown reason'}"
    if report.matched:
        return (
            f"MATCH run={report.run_id} steps={report.steps_compared} "
            f"status={report.status_expected} ({report.duration_ms:.1f}ms)"
        )
    lines = [f"DIVERGED run={report.run_id} ({len(report.divergences)} divergence(s))"]
    for item in report.divergences:
        step = f" step={item['step_id']}" if "step_id" in item else ""
        lines.append(
            f"  - {item['kind']}{step}: expected={item.get('expected')!r} "
            f"actual={item.get('actual')!r}"
        )
    return "\n".join(lines)


@dataclass(slots=True)
class TraceDiff:
    """Normalized comparison of two recorded traces (``vates diff``)."""

    source_a: str
    source_b: str
    run_id_a: str
    run_id_b: str
    matched: bool
    steps_compared: int
    divergences: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_a": self.source_a,
            "source_b": self.source_b,
            "run_id_a": self.run_id_a,
            "run_id_b": self.run_id_b,
            "matched": self.matched,
            "steps_compared": self.steps_compared,
            "divergences": self.divergences,
        }


def diff_traces(trace_a: str | Path, trace_b: str | Path) -> TraceDiff:
    """Compare two traces on run/step status, step outputs, plan hash and counters.

    Volatile fields (``ts``, durations, run ids) are ignored by ``read_trace``
    reconstruction, so two runs with identical behaviour compare as matching.
    """
    left = read_trace(trace_a)
    right = read_trace(trace_b)
    divergences: list[dict[str, Any]] = []
    if left.status != right.status:
        divergences.append({"kind": "run_status", "expected": left.status, "actual": right.status})
    if left.plan_hash and right.plan_hash and left.plan_hash != right.plan_hash:
        divergences.append(
            {"kind": "plan_hash", "expected": left.plan_hash, "actual": right.plan_hash}
        )
    for key in ("tool_calls", "model_calls"):
        expected = left.stats.get(key)
        actual = right.stats.get(key)
        if expected is not None and actual is not None and expected != actual:
            divergences.append({"kind": key, "expected": expected, "actual": actual})
    compared = 0
    for step_id in sorted(set(left.steps) | set(right.steps)):
        compared += 1
        lstep = left.steps.get(step_id)
        rstep = right.steps.get(step_id)
        if lstep is None or rstep is None:
            divergences.append(
                {
                    "kind": "step_missing",
                    "step_id": step_id,
                    "expected": None if lstep is None else lstep.status,
                    "actual": None if rstep is None else rstep.status,
                }
            )
            continue
        if lstep.status != rstep.status:
            divergences.append(
                {
                    "kind": "step_status",
                    "step_id": step_id,
                    "expected": lstep.status,
                    "actual": rstep.status,
                }
            )
            continue
        if _normalize(lstep.output) != _normalize(rstep.output):
            divergences.append(
                {
                    "kind": "step_output",
                    "step_id": step_id,
                    "expected": _preview(lstep.output),
                    "actual": _preview(rstep.output),
                }
            )
    return TraceDiff(
        source_a=str(trace_a),
        source_b=str(trace_b),
        run_id_a=left.run_id,
        run_id_b=right.run_id,
        matched=not divergences,
        steps_compared=compared,
        divergences=divergences,
    )


def diff_summary(diff: TraceDiff) -> str:
    if diff.matched:
        return f"MATCH {diff.run_id_a} == {diff.run_id_b} steps={diff.steps_compared} divergences=0"
    lines = [f"DIFF {diff.run_id_a} != {diff.run_id_b} ({len(diff.divergences)} divergence(s))"]
    for item in diff.divergences:
        step = f" step={item['step_id']}" if "step_id" in item else ""
        lines.append(
            f"  - {item['kind']}{step}: expected={item.get('expected')!r} "
            f"actual={item.get('actual')!r}"
        )
    return "\n".join(lines)


__all__ = [
    "ReplayReport",
    "ReplayError",
    "TraceDiff",
    "diff_summary",
    "diff_traces",
    "replay",
    "replay_summary",
]
