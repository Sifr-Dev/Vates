"""Durable agent runtime: budgets, checkpoints, resume, cancellation, replay hooks."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .guardrails import (
    GuardrailError,
    Redactor,
    check_output_schema,
    scan_injection,
    text_of,
)
from .models import Model, ModelError
from .plan import Plan, PlanError, Step, TemplateError, resolve_args
from .store import StepCheckpoint, Store
from .tools import (
    AttemptRecord,
    SchemaValidationError,
    ToolError,
    ToolPolicy,
    ToolRegistry,
)
from .trace import Tracer

RUN_STATUSES = ("pending", "running", "completed", "failed", "cancelled", "budget_exhausted")
TERMINAL_STATUSES = ("completed", "failed", "cancelled", "budget_exhausted")

INJECTION_ACTIONS = ("flag", "fail")


@dataclass(frozen=True, slots=True)
class Budgets:
    max_steps: int | None = None
    max_wall_seconds: float | None = None
    max_tool_calls: int | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("max_steps", self.max_steps),
            ("max_tool_calls", self.max_tool_calls),
        ):
            if value is not None and (not isinstance(value, int) or value < 0):
                raise ValueError(f"{name} must be a non-negative integer")
        if self.max_wall_seconds is not None and self.max_wall_seconds < 0:
            raise ValueError("max_wall_seconds must be non-negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "max_wall_seconds": self.max_wall_seconds,
            "max_tool_calls": self.max_tool_calls,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Budgets:
        data = data or {}
        return cls(
            max_steps=data.get("max_steps"),
            max_wall_seconds=data.get("max_wall_seconds"),
            max_tool_calls=data.get("max_tool_calls"),
        )


@dataclass(slots=True)
class RunStats:
    steps_completed: int = 0
    steps_total: int = 0
    tool_calls: int = 0
    model_calls: int = 0
    elapsed_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps_completed": self.steps_completed,
            "steps_total": self.steps_total,
            "tool_calls": self.tool_calls,
            "model_calls": self.model_calls,
            "elapsed_s": round(self.elapsed_s, 6),
        }


@dataclass(slots=True)
class RunResult:
    run_id: str
    status: str
    outputs: dict[str, Any] = field(default_factory=dict)
    steps: dict[str, str] = field(default_factory=dict)
    stats: RunStats = field(default_factory=RunStats)
    error: dict[str, Any] | None = None
    trace_path: str | None = None
    plan_name: str = ""
    plan_hash: str = ""
    model: str = ""
    dry_run: bool = False
    resumed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "outputs": self.outputs,
            "steps": self.steps,
            "stats": self.stats.to_dict(),
            "error": self.error,
            "trace_path": self.trace_path,
            "plan_name": self.plan_name,
            "plan_hash": self.plan_hash,
            "model": self.model,
            "dry_run": self.dry_run,
            "resumed": self.resumed,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunResult:
        stats = data.get("stats") or {}
        return cls(
            run_id=data["run_id"],
            status=data["status"],
            outputs=dict(data.get("outputs") or {}),
            steps=dict(data.get("steps") or {}),
            stats=RunStats(
                steps_completed=int(stats.get("steps_completed", 0)),
                steps_total=int(stats.get("steps_total", 0)),
                tool_calls=int(stats.get("tool_calls", 0)),
                model_calls=int(stats.get("model_calls", 0)),
                elapsed_s=float(stats.get("elapsed_s", 0.0)),
            ),
            error=data.get("error"),
            trace_path=data.get("trace_path"),
            plan_name=data.get("plan_name", ""),
            plan_hash=data.get("plan_hash", ""),
            model=data.get("model", ""),
            dry_run=bool(data.get("dry_run", False)),
            resumed=bool(data.get("resumed", False)),
        )


class RunCancelled(Exception):
    pass


class BudgetExceeded(Exception):
    def __init__(self, resource: str, limit: Any, used: Any):
        super().__init__(f"{resource} budget exceeded (limit={limit}, used={used})")
        self.resource = resource
        self.limit = limit
        self.used = used

    def to_error(self, step_id: str | None) -> dict[str, Any]:
        return {
            "type": "budget_exhausted",
            "reason": self.resource,
            "message": str(self),
            "step_id": step_id,
            "limit": self.limit,
            "used": self.used,
        }


class GuardrailViolation(GuardrailError):
    def __init__(self, message: str, findings: list[dict[str, Any]]):
        super().__init__(message)
        self.findings = findings

    def to_error(self, step_id: str | None) -> dict[str, Any]:
        return {
            "type": "injection_blocked",
            "message": str(self),
            "step_id": step_id,
            "findings": self.findings,
        }


@dataclass(slots=True)
class _Counters:
    tool_calls: int = 0
    model_calls: int = 0


@dataclass(slots=True)
class _StepProgress:
    attempts: int = 0
    guardrail: dict[str, Any] | None = None


@dataclass(slots=True)
class _StepOutcome:
    value: Any
    attempts: int
    guardrail: dict[str, Any] | None


class _NullTracer:
    def emit(self, record: dict[str, Any]) -> None:  # noqa: ARG002
        return None

    def close(self) -> None:
        return None


class Runtime:
    """Executes plans with durable checkpoints after every step.

    A checkpoint stores the step output, run counters and elapsed time in one
    SQLite transaction. A crash between steps resumes exactly; a crash *inside*
    a step re-executes that step, so tools with side effects must use the
    idempotency key in :class:`ToolContext`.
    """

    def __init__(
        self,
        *,
        store: Store,
        tools: ToolRegistry,
        model: Model | None = None,
        trace_dir: str | Path | None = None,
        policy: ToolPolicy | None = None,
        redactor: Redactor | None = None,
        on_injection: str = "fail",
        sleep: Any = time.sleep,
    ):
        if on_injection not in INJECTION_ACTIONS:
            raise ValueError(f"on_injection must be one of {INJECTION_ACTIONS}")
        self.store = store
        self.tools = tools
        self.model = model
        self.trace_dir = None if trace_dir is None else Path(trace_dir)
        self.policy = policy or ToolPolicy()
        self.redactor = redactor or Redactor()
        self.on_injection = on_injection
        self.sleep = sleep

    # -- public API -----------------------------------------------------------
    def cancel(self, run_id: str) -> None:
        self.store.request_cancel(run_id)

    def run(
        self,
        plan: Plan,
        *,
        inputs: Mapping[str, Any] | None = None,
        budgets: Budgets | None = None,
        idempotency_key: str | None = None,
        run_id: str | None = None,
        dry_run: bool = False,
    ) -> RunResult:
        budgets = budgets or Budgets()
        inputs = dict(inputs or {})
        if idempotency_key is not None:
            existing = self.store.find_by_idempotency(idempotency_key)
            if existing is not None:
                return self._result_from_record(existing)

        run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        trace_path = self._trace_path(run_id)
        created = self.store.create_run(
            run_id=run_id,
            plan_json=plan.canonical_json(),
            plan_hash=plan.digest(),
            budgets_json=json.dumps(budgets.to_dict(), sort_keys=True),
            inputs_json=json.dumps(inputs, sort_keys=True, default=str),
            trace_path=None if trace_path is None else str(trace_path),
            idempotency_key=idempotency_key,
            model_name=self.model.name if self.model is not None else "none",
            policy_json=json.dumps(self.policy.describe(), sort_keys=True),
            on_injection=self.on_injection,
            dry_run=dry_run,
        )
        if not created and idempotency_key is not None:
            existing = self.store.find_by_idempotency(idempotency_key)
            if existing is not None:
                return self._result_from_record(existing)
        self.store.set_status(run_id, "running")
        tracer = self._tracer(trace_path)
        try:
            self._emit_run_start(tracer, run_id, plan, budgets, inputs, dry_run, resumed=False)
            record = self.store.require_run(run_id)
            return self._execute(record, plan, budgets, inputs, tracer, resumed=False)
        finally:
            tracer.close()

    def resume(
        self,
        run_id: str,
        *,
        budgets: Budgets | None = None,
        clear_cancel: bool = True,
    ) -> RunResult:
        record = self.store.require_run(run_id)
        if record.status == "completed" and record.result is not None:
            return RunResult.from_dict(record.result)
        plan = Plan.from_dict(json.loads(record.plan_json))
        if budgets is not None:
            self.store.update_budgets(run_id, json.dumps(budgets.to_dict(), sort_keys=True))
        else:
            budgets = Budgets.from_dict(record.budgets)
        self.policy = ToolPolicy.from_dict(json.loads(record.policy_json))
        if record.on_injection in INJECTION_ACTIONS:
            self.on_injection = record.on_injection
        if clear_cancel:
            self.store.clear_cancel(run_id)
        self.store.bump_resumed(run_id)
        self.store.set_status(run_id, "running")
        trace_path = record.trace_path
        if trace_path is None:
            candidate = self._trace_path(run_id)
            if candidate is not None:
                trace_path = str(candidate)
                self.store.set_trace_path(run_id, trace_path)
        tracer = self._tracer(None if trace_path is None else Path(trace_path))
        try:
            self._emit_run_start(
                tracer,
                run_id,
                plan,
                budgets,
                record.inputs,
                record.dry_run,
                resumed=True,
            )
            record = self.store.require_run(run_id)
            return self._execute(record, plan, budgets, record.inputs, tracer, resumed=True)
        finally:
            tracer.close()

    # -- execution ------------------------------------------------------------
    def _execute(
        self,
        record: Any,
        plan: Plan,
        budgets: Budgets,
        inputs: dict[str, Any],
        tracer: Any,
        *,
        resumed: bool,
    ) -> RunResult:
        run_id = record.run_id
        steps_db = self.store.steps_for(run_id)
        outputs = {sid: step.output for sid, step in steps_db.items() if step.status == "completed"}
        statuses: dict[str, str] = {}
        for step in plan.steps:
            statuses[step.id] = "completed" if step.id in outputs else "pending"
        steps_done = len(outputs)
        counters = _Counters(record.tool_calls, record.model_calls)
        elapsed = record.elapsed_s
        status = "completed"
        error: dict[str, Any] | None = None

        for step in plan.topo_order():
            if step.id in outputs:
                continue
            try:
                self._guard_before_step(run_id, steps_done, elapsed, budgets)
            except RunCancelled:
                status = "cancelled"
                error = {
                    "type": "cancelled",
                    "message": f"cancellation requested before step {step.id!r}",
                    "step_id": step.id,
                }
                break
            except BudgetExceeded as exc:
                status = "budget_exhausted"
                error = exc.to_error(step.id)
                break

            step_started = time.perf_counter()
            tracer.emit(
                {
                    "type": "step_start",
                    "run_id": run_id,
                    "step_id": step.id,
                    "kind": step.kind,
                    "tool": step.tool,
                }
            )
            progress = _StepProgress()
            try:
                outcome = self._run_step(
                    run_id,
                    step,
                    inputs=inputs,
                    outputs=outputs,
                    budgets=budgets,
                    elapsed=elapsed,
                    counters=counters,
                    progress=progress,
                    tracer=tracer,
                    trace_path=record.trace_path,
                    dry_run=record.dry_run,
                )
            except RunCancelled:
                duration = time.perf_counter() - step_started
                elapsed += duration
                status = "cancelled"
                statuses[step.id] = "cancelled"
                error = {
                    "type": "cancelled",
                    "message": f"cancellation requested during step {step.id!r}",
                    "step_id": step.id,
                }
                tracer.emit(_step_end(run_id, step, "cancelled", duration, None, progress, error))
                break
            except BudgetExceeded as exc:
                duration = time.perf_counter() - step_started
                elapsed += duration
                status = "budget_exhausted"
                error = exc.to_error(step.id)
                tracer.emit(
                    _step_end(run_id, step, "budget_exhausted", duration, None, progress, error)
                )
                break
            except Exception as exc:  # noqa: BLE001 - classified step failure
                duration = time.perf_counter() - step_started
                elapsed += duration
                step_error = classify_error(exc, step.id, progress)
                status = "failed"
                statuses[step.id] = "failed"
                error = step_error
                self.store.save_step(
                    run_id,
                    StepCheckpoint(
                        step_id=step.id,
                        status="failed",
                        attempt=progress.attempts,
                        error=step_error,
                        guardrail=progress.guardrail,
                        duration_s=duration,
                    ),
                    steps_done=steps_done,
                    tool_calls=counters.tool_calls,
                    model_calls=counters.model_calls,
                    elapsed_s=elapsed,
                )
                tracer.emit(_step_end(run_id, step, "failed", duration, None, progress, step_error))
                break
            else:
                duration = time.perf_counter() - step_started
                elapsed += duration
                steps_done += 1
                statuses[step.id] = "completed"
                outputs[step.id] = outcome.value
                self.store.save_step(
                    run_id,
                    StepCheckpoint(
                        step_id=step.id,
                        status="completed",
                        attempt=outcome.attempts,
                        output=outcome.value,
                        guardrail=outcome.guardrail,
                        duration_s=duration,
                    ),
                    steps_done=steps_done,
                    tool_calls=counters.tool_calls,
                    model_calls=counters.model_calls,
                    elapsed_s=elapsed,
                )
                tracer.emit(
                    _step_end(
                        run_id,
                        step,
                        "completed",
                        duration,
                        outcome.value,
                        progress,
                        None,
                    )
                )

        stats = RunStats(
            steps_completed=steps_done,
            steps_total=len(plan.steps),
            tool_calls=counters.tool_calls,
            model_calls=counters.model_calls,
            elapsed_s=elapsed,
        )
        result = RunResult(
            run_id=run_id,
            status=status,
            outputs=outputs,
            steps=statuses,
            stats=stats,
            error=error,
            trace_path=record.trace_path,
            plan_name=plan.name,
            plan_hash=plan.digest(),
            model=self.model.name if self.model is not None else "none",
            dry_run=record.dry_run,
            resumed=resumed,
        )
        self.store.finish_run(
            run_id,
            status=status,
            error=error,
            result=result.to_dict(),
            steps_done=steps_done,
            tool_calls=counters.tool_calls,
            model_calls=counters.model_calls,
            elapsed_s=elapsed,
        )
        tracer.emit(
            {
                "type": "run_end",
                "run_id": run_id,
                "status": status,
                "duration_ms": round(elapsed * 1000, 3),
                "stats": stats.to_dict(),
                "error": error,
            }
        )
        return result

    def _guard_before_step(
        self, run_id: str, steps_done: int, elapsed: float, budgets: Budgets
    ) -> None:
        if self.store.cancel_requested(run_id):
            raise RunCancelled("cancellation requested")
        if budgets.max_steps is not None and steps_done >= budgets.max_steps:
            raise BudgetExceeded("steps", budgets.max_steps, steps_done)
        if budgets.max_wall_seconds is not None and elapsed >= budgets.max_wall_seconds:
            raise BudgetExceeded("wall_time", budgets.max_wall_seconds, elapsed)

    def _run_step(
        self,
        run_id: str,
        step: Step,
        *,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
        budgets: Budgets,
        elapsed: float,
        counters: _Counters,
        progress: _StepProgress,
        tracer: Any,
        trace_path: str | None,
        dry_run: bool,
    ) -> _StepOutcome:
        args = resolve_args(step.args, inputs=inputs, outputs=outputs)
        if step.kind == "model":
            return self._run_model_step(run_id, step, args, progress, counters, tracer, dry_run)
        return self._run_tool_step(
            run_id,
            step,
            args,
            budgets=budgets,
            elapsed=elapsed,
            counters=counters,
            progress=progress,
            tracer=tracer,
            trace_path=trace_path,
            dry_run=dry_run,
        )

    def _run_tool_step(
        self,
        run_id: str,
        step: Step,
        args: dict[str, Any],
        *,
        budgets: Budgets,
        elapsed: float,
        counters: _Counters,
        progress: _StepProgress,
        tracer: Any,
        trace_path: str | None,
        dry_run: bool,
    ) -> _StepOutcome:
        step_started = time.perf_counter()

        def before_attempt() -> None:
            if self.store.cancel_requested(run_id):
                raise RunCancelled(f"cancellation requested during step {step.id!r}")
            if (
                budgets.max_tool_calls is not None
                and counters.tool_calls + 1 > budgets.max_tool_calls
            ):
                raise BudgetExceeded("tool_calls", budgets.max_tool_calls, counters.tool_calls)
            if budgets.max_wall_seconds is not None:
                used = elapsed + (time.perf_counter() - step_started)
                if used >= budgets.max_wall_seconds:
                    raise BudgetExceeded("wall_time", budgets.max_wall_seconds, used)
            counters.tool_calls += 1

        def after_attempt(attempt: AttemptRecord) -> None:
            progress.attempts = attempt.attempt
            record = attempt.to_dict()
            record.update(
                {
                    "type": "tool_call",
                    "run_id": run_id,
                    "step_id": step.id,
                    "side_effect": self.tools.get(attempt.tool).side_effect,
                    "args": args,
                }
            )
            tracer.emit(record)

        value = self.tools.invoke(
            step.tool or "",
            args,
            run_id=run_id,
            step_id=step.id,
            policy=self.policy,
            dry_run=dry_run,
            max_attempts=step.max_attempts,
            before_attempt=None if dry_run else before_attempt,
            after_attempt=after_attempt,
            sleep=self.sleep,
        )
        if dry_run:
            return _StepOutcome(value, attempts=0, guardrail=None)

        findings = scan_injection(text_of(value))
        guardrail: dict[str, Any] = {
            "injection": [finding.to_dict() for finding in findings],
            "untrusted": bool(findings),
        }
        progress.guardrail = guardrail
        if findings and self.on_injection == "fail":
            raise GuardrailViolation(
                f"prompt-injection heuristics matched tool output for step {step.id!r}",
                guardrail["injection"],
            )
        check_output_schema(value, step.output_schema)
        return _StepOutcome(value, attempts=progress.attempts, guardrail=guardrail)

    def _run_model_step(
        self,
        run_id: str,
        step: Step,
        args: dict[str, Any],
        progress: _StepProgress,
        counters: _Counters,
        tracer: Any,
        dry_run: bool,
    ) -> _StepOutcome:
        prompt = args.get("prompt")
        if not isinstance(prompt, str):
            raise PlanError(
                f"step {step.id!r}: model prompt must resolve to a string, "
                f"got {type(prompt).__name__}"
            )
        if dry_run:
            return _StepOutcome(
                {"dry_run": True, "step": step.id, "prompt": prompt}, attempts=0, guardrail=None
            )
        if self.model is None:
            raise ModelError("no model adapter configured", kind="model_missing")
        progress.attempts = 1
        counters.model_calls += 1
        started = time.perf_counter()
        try:
            response = self.model.complete(prompt, step_id=step.id)
        except ModelError as exc:
            tracer.emit(
                {
                    "type": "model_call",
                    "run_id": run_id,
                    "step_id": step.id,
                    "model": self.model.name,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "prompt": prompt,
                    "error": {"type": exc.kind, "message": str(exc)},
                }
            )
            raise
        tracer.emit(
            {
                "type": "model_call",
                "run_id": run_id,
                "step_id": step.id,
                "model": response.model,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "prompt": prompt,
                "output": response.text,
                "usage": response.usage,
            }
        )
        output = {"text": response.text}
        check_output_schema(output, step.output_schema)
        return _StepOutcome(output, attempts=1, guardrail=None)

    # -- helpers --------------------------------------------------------------
    def _trace_path(self, run_id: str) -> Path | None:
        if self.trace_dir is None:
            return None
        return self.trace_dir / f"{run_id}.jsonl"

    def _tracer(self, path: Path | None) -> Any:
        if path is None:
            return _NullTracer()
        return Tracer(path, self.redactor)

    def _emit_run_start(
        self,
        tracer: Any,
        run_id: str,
        plan: Plan,
        budgets: Budgets,
        inputs: Mapping[str, Any],
        dry_run: bool,
        *,
        resumed: bool,
    ) -> None:
        tracer.emit(
            {
                "type": "run_start",
                "run_id": run_id,
                "plan": plan.to_dict(),
                "plan_hash": plan.digest(),
                "budgets": budgets.to_dict(),
                "inputs": dict(inputs),
                "tools": self.tools.describe(),
                "model": self.model.name if self.model is not None else "none",
                "policy": self.policy.describe(),
                "on_injection": self.on_injection,
                "dry_run": dry_run,
                "resumed": resumed,
            }
        )

    def _result_from_record(self, record: Any) -> RunResult:
        if record.result is not None:
            return RunResult.from_dict(record.result)
        plan = Plan.from_dict(json.loads(record.plan_json))
        steps = self.store.steps_for(record.run_id)
        outputs = {sid: step.output for sid, step in steps.items() if step.status == "completed"}
        statuses = {
            step.id: ("completed" if step.id in outputs else "pending") for step in plan.steps
        }
        return RunResult(
            run_id=record.run_id,
            status=record.status,
            outputs=outputs,
            steps=statuses,
            stats=RunStats(
                steps_completed=len(outputs),
                steps_total=len(plan.steps),
                tool_calls=record.tool_calls,
                model_calls=record.model_calls,
                elapsed_s=record.elapsed_s,
            ),
            error=record.error,
            trace_path=record.trace_path,
            plan_name=plan.name,
            plan_hash=plan.digest(),
            model=record.model_name,
            dry_run=record.dry_run,
            resumed=record.resumed_count > 0,
        )


def classify_error(exc: Exception, step_id: str, progress: _StepProgress) -> dict[str, Any]:
    """Map exceptions to the structured run-state error shape."""
    if isinstance(exc, GuardrailViolation):
        error = exc.to_error(step_id)
    elif isinstance(exc, GuardrailError):
        error = {"type": "output_schema", "message": str(exc), "step_id": step_id}
    elif isinstance(exc, BudgetExceeded):
        error = exc.to_error(step_id)
    elif isinstance(exc, RunCancelled):
        error = {"type": "cancelled", "message": str(exc), "step_id": step_id}
    elif isinstance(exc, ToolError):
        error = {
            "type": exc.kind,
            "message": str(exc),
            "step_id": step_id,
            "retryable": exc.retryable,
        }
    elif isinstance(exc, ModelError):
        error = {"type": exc.kind, "message": str(exc), "step_id": step_id}
    elif isinstance(exc, TemplateError):
        error = {"type": "template_error", "message": str(exc), "step_id": step_id}
    elif isinstance(exc, SchemaValidationError):
        error = {"type": "invalid_arguments", "message": str(exc), "step_id": step_id}
    elif isinstance(exc, PlanError):
        error = {"type": "invalid_step", "message": str(exc), "step_id": step_id}
    else:
        error = {
            "type": "internal_error",
            "message": f"{type(exc).__name__}: {exc}",
            "step_id": step_id,
        }
    if progress.guardrail is not None:
        error["guardrail"] = progress.guardrail
    return error


def _step_end(
    run_id: str,
    step: Step,
    status: str,
    duration: float,
    output: Any,
    progress: _StepProgress,
    error: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "type": "step_end",
        "run_id": run_id,
        "step_id": step.id,
        "status": status,
        "duration_ms": round(duration * 1000, 3),
        "output": output,
        "error": error,
        "guardrail": progress.guardrail,
        "attempts": progress.attempts,
    }
