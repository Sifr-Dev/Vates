"""Append-only JSONL tracing and trace reconstruction."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .guardrails import Redactor


class TraceError(RuntimeError):
    pass


class Tracer:
    """Append-only JSONL writer.

    The whole record is passed through the redactor, so a trace can never
    contain PII or a secret even if a caller forgets to redact a field.
    """

    def __init__(self, path: str | Path, redactor: Redactor | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a", encoding="utf-8")
        self.redactor = redactor or Redactor()

    def emit(self, record: dict[str, Any]) -> None:
        payload = dict(record)
        payload.setdefault("ts", time.time())
        safe = self.redactor.redact_value(payload)
        self._handle.write(json.dumps(safe, sort_keys=True, default=str) + "\n")
        self._handle.flush()

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> Tracer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


@dataclass(slots=True)
class TraceCall:
    tool: str
    attempt: int
    duration_ms: float
    output: Any = None
    error: dict[str, Any] | None = None
    args: dict[str, Any] | None = None
    side_effect: str = "read"
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(slots=True)
class TraceModelCall:
    model: str
    duration_ms: float
    prompt: str
    output: Any = None
    error: dict[str, Any] | None = None


@dataclass(slots=True)
class TraceStep:
    step_id: str
    kind: str = "tool"
    status: str = "running"
    output: Any = None
    error: dict[str, Any] | None = None
    guardrail: dict[str, Any] | None = None
    attempts: int = 0
    duration_ms: float = 0.0
    started_ts: float = 0.0
    tool_calls: list[TraceCall] = field(default_factory=list)
    model_calls: list[TraceModelCall] = field(default_factory=list)


@dataclass(slots=True)
class TraceRun:
    run_id: str
    plan: dict[str, Any]
    plan_hash: str
    budgets: dict[str, Any]
    inputs: dict[str, Any]
    tools: dict[str, Any]
    model: str
    policy: dict[str, Any]
    dry_run: bool
    resumed: bool
    started_ts: float
    on_injection: str = "flag"
    steps: dict[str, TraceStep] = field(default_factory=dict)
    status: str = "incomplete"
    error: dict[str, Any] | None = None
    stats: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    path: str = ""
    segments: int = 1

    @property
    def finished(self) -> bool:
        return self.status != "incomplete"


def read_trace(path: str | Path) -> TraceRun:
    trace = Path(path)
    if not trace.exists():
        raise TraceError(f"trace not found: {trace}")
    run: TraceRun | None = None
    try:
        lines = trace.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise TraceError(f"cannot read trace: {exc}") from exc
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TraceError(f"{trace}:{number}: invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise TraceError(f"{trace}:{number}: record must be an object")
        kind = record.get("type")
        if kind == "run_start":
            if run is not None and record.get("run_id") != run.run_id:
                raise TraceError(f"{trace}:{number}: multiple runs in one trace file")
            if run is None:
                run = TraceRun(
                    run_id=record.get("run_id", ""),
                    plan=record.get("plan", {}),
                    plan_hash=record.get("plan_hash", ""),
                    budgets=record.get("budgets", {}),
                    inputs=record.get("inputs", {}),
                    tools=record.get("tools", {}),
                    model=record.get("model", ""),
                    policy=record.get("policy", {}),
                    dry_run=bool(record.get("dry_run", False)),
                    resumed=bool(record.get("resumed", False)),
                    started_ts=float(record.get("ts", 0.0)),
                    on_injection=record.get("on_injection", "flag"),
                    path=str(trace),
                )
            else:
                # A resume appends a new segment to the same trace file.
                run.segments += 1
                run.resumed = True
                run.budgets = record.get("budgets", run.budgets)
                run.inputs = record.get("inputs", run.inputs)
                run.tools = record.get("tools", run.tools)
                run.model = record.get("model", run.model)
                run.policy = record.get("policy", run.policy)
            continue
        if run is None:
            raise TraceError(f"{trace}:{number}: record before run_start")
        if record.get("run_id") not in (None, run.run_id):
            raise TraceError(f"{trace}:{number}: run_id mismatch")
        if kind == "step_start":
            step_id = str(record["step_id"])
            # A resumed run may re-execute a step. Keep only the last execution.
            run.steps[step_id] = TraceStep(
                step_id=step_id,
                kind=record.get("kind", "tool"),
                started_ts=float(record.get("ts", 0.0)),
            )
        elif kind == "tool_call":
            step = _step_for(run, record, trace, number)
            step.tool_calls.append(
                TraceCall(
                    tool=record.get("tool", ""),
                    attempt=int(record.get("attempt", 1)),
                    duration_ms=float(record.get("duration_ms", 0.0)),
                    output=record.get("output"),
                    error=record.get("error"),
                    args=record.get("args"),
                    side_effect=record.get("side_effect", "read"),
                    dry_run=bool(record.get("dry_run", False)),
                )
            )
        elif kind == "model_call":
            step = _step_for(run, record, trace, number)
            step.model_calls.append(
                TraceModelCall(
                    model=record.get("model", ""),
                    duration_ms=float(record.get("duration_ms", 0.0)),
                    prompt=record.get("prompt", ""),
                    output=record.get("output"),
                    error=record.get("error"),
                )
            )
        elif kind == "step_end":
            step = _step_for(run, record, trace, number)
            step.status = record.get("status", "failed")
            step.output = record.get("output")
            step.error = record.get("error")
            step.guardrail = record.get("guardrail")
            step.attempts = int(record.get("attempts", 0))
            step.duration_ms = float(record.get("duration_ms", 0.0))
        elif kind == "run_end":
            run.status = record.get("status", "failed")
            run.error = record.get("error")
            run.stats = record.get("stats", {})
            run.duration_ms = float(record.get("duration_ms", 0.0))
        else:
            # Unknown event types are tolerated for forward compatibility.
            continue
    if run is None:
        raise TraceError(f"{trace}: no run_start record")
    return run


def _step_for(run: TraceRun, record: dict[str, Any], trace: Path, number: int) -> TraceStep:
    step_id = str(record.get("step_id"))
    if step_id not in run.steps:
        raise TraceError(f"{trace}:{number}: call for step {step_id!r} before step_start")
    return run.steps[step_id]


def format_tree(trace: TraceRun) -> str:
    """Human-readable span tree for the CLI."""
    lines = [
        f"run {trace.run_id} [{trace.status}] {trace.duration_ms:.1f}ms "
        f"steps={len(trace.steps)} tools={trace.stats.get('tool_calls', 0)}"
    ]
    steps = sorted(trace.steps.values(), key=lambda step: step.started_ts)
    for index, step in enumerate(steps):
        last = index == len(steps) - 1
        branch = "└─" if last else "├─"
        lines.append(f"{branch} step {step.step_id} [{step.status}] {step.duration_ms:.1f}ms")
        child_prefix = "   " if last else "│  "
        for call in step.tool_calls:
            state = "ok" if call.ok else f"error:{(call.error or {}).get('type', '?')}"
            lines.append(
                f"{child_prefix}└─ tool {call.tool} attempt={call.attempt} "
                f"[{state}] {call.duration_ms:.1f}ms"
            )
        for model_call in step.model_calls:
            state = "ok" if model_call.error is None else "error"
            lines.append(
                f"{child_prefix}└─ model {model_call.model} [{state}] "
                f"{model_call.duration_ms:.1f}ms"
            )
        if step.guardrail and step.guardrail.get("injection"):
            lines.append(
                f"{child_prefix}   guardrail: "
                f"{len(step.guardrail['injection'])} injection finding(s)"
            )
    return "\n".join(lines)
