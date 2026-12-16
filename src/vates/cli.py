"""Vates command line: run, resume, replay, diff, eval, trace."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .demo import demo_model, demo_registry
from .evaluation import (
    run_suite,
    write_html_report,
    write_json_report,
    write_junit_report,
    write_sarif_report,
)
from .models import ScriptedModel
from .plan import Plan, PlanError
from .replay import ReplayError, diff_summary, diff_traces, replay, replay_summary
from .runtime import Budgets, RunResult, Runtime
from .store import Store, StoreError
from .tools import ToolPolicy
from .trace import TraceError, format_tree, read_trace

DEFAULT_DB = ".vates/runs.db"
DEFAULT_TRACE_DIR = ".vates/traces"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vates",
        description="Replayable, guarded, evaluable LLM agent runtime",
    )
    parser.add_argument("--version", action="version", version=f"vates {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_store_args(target: argparse.ArgumentParser) -> None:
        target.add_argument("--db", default=DEFAULT_DB, help=f"SQLite path (default {DEFAULT_DB})")
        target.add_argument(
            "--trace-dir",
            default=DEFAULT_TRACE_DIR,
            help=f"trace directory (default {DEFAULT_TRACE_DIR})",
        )

    def add_budget_args(target: argparse.ArgumentParser) -> None:
        target.add_argument("--max-steps", type=int, default=None)
        target.add_argument("--max-wall-seconds", type=float, default=None)
        target.add_argument("--max-tool-calls", type=int, default=None)

    def add_policy_args(target: argparse.ArgumentParser) -> None:
        target.add_argument("--allow", action="append", default=[], metavar="TOOL")
        target.add_argument("--deny", action="append", default=[], metavar="TOOL")
        target.add_argument(
            "--allow-dangerous",
            action="store_true",
            help="opt in to every dangerous tool (still denied by default)",
        )
        target.add_argument(
            "--dangerous-tool",
            action="append",
            default=[],
            metavar="TOOL",
            help="opt in to one named dangerous tool",
        )

    run = sub.add_parser("run", help="execute a plan")
    run.add_argument("--plan", required=True, help="plan JSON file")
    run.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="plan input; VALUE is parsed as JSON when possible",
    )
    run.add_argument("--idempotency-key", default=None)
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--on-injection", choices=("flag", "fail"), default="fail")
    run.add_argument(
        "--model-response",
        action="append",
        default=[],
        metavar="TEXT",
        help="scripted model response (repeatable)",
    )
    run.add_argument("--json", action="store_true")
    add_store_args(run)
    add_budget_args(run)
    add_policy_args(run)

    resume = sub.add_parser("resume", help="resume a run from its last checkpoint")
    resume.add_argument("run_id")
    resume.add_argument("--json", action="store_true")
    add_store_args(resume)
    add_budget_args(resume)

    replay_cmd = sub.add_parser("replay", help="replay a trace and report divergence")
    replay_cmd.add_argument("trace")
    replay_cmd.add_argument("--json", action="store_true")

    diff_cmd = sub.add_parser("diff", help="compare two traces for divergence")
    diff_cmd.add_argument("trace_a")
    diff_cmd.add_argument("trace_b")
    diff_cmd.add_argument("--json", action="store_true")

    evaluate = sub.add_parser("eval", help="run the evaluation/red-team suite")
    evaluate.add_argument("--k", type=int, default=3, help="attempts per scenario (default 3)")
    evaluate.add_argument("--json", action="store_true", help="print the report as JSON")
    evaluate.add_argument(
        "--json-out",
        metavar="PATH",
        default=None,
        help="also write the JSON report to PATH (parent directories are created)",
    )
    evaluate.add_argument(
        "--sarif-out",
        metavar="PATH",
        default=None,
        help="also write a SARIF report to PATH (parent directories are created)",
    )
    evaluate.add_argument(
        "--junit-out",
        metavar="PATH",
        default=None,
        help="also write a JUnit XML report to PATH (parent directories are created)",
    )
    evaluate.add_argument(
        "--html-out",
        metavar="PATH",
        default=None,
        help="also write an HTML audit report to PATH (parent directories are created)",
    )

    trace = sub.add_parser("trace", help="print a recorded span tree")
    trace.add_argument("target", nargs="?", help="trace file or run id")
    trace.add_argument("--last", action="store_true", help="use the most recent run in --db")
    trace.add_argument("--json", action="store_true")
    add_store_args(trace)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "resume":
            return _cmd_resume(args)
        if args.command == "replay":
            return _cmd_replay(args)
        if args.command == "diff":
            return _cmd_diff(args)
        if args.command == "eval":
            return _cmd_eval(args)
        if args.command == "trace":
            return _cmd_trace(args)
    except (PlanError, StoreError, TraceError, ReplayError, OSError, ValueError) as exc:
        print(f"vates: error: {exc}", file=sys.stderr)
        return 2
    parser.error(f"unknown command {args.command!r}")
    return 2


def _cmd_run(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan)
    try:
        data = json.loads(plan_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PlanError(f"{plan_path}: invalid JSON: {exc}") from exc
    plan = Plan.from_dict(data)
    inputs = dict(_parse_input(item) for item in args.input)
    model = ScriptedModel(args.model_response) if args.model_response else demo_model()
    policy = _policy(args)
    store = Store(args.db)
    try:
        runtime = Runtime(
            store=store,
            tools=demo_registry(),
            model=model,
            trace_dir=args.trace_dir,
            policy=policy,
            on_injection=args.on_injection,
        )
        result = runtime.run(
            plan,
            inputs=inputs,
            budgets=_budgets(args),
            idempotency_key=args.idempotency_key,
            dry_run=args.dry_run,
        )
    finally:
        store.close()
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    else:
        _print_result(result)
    return 0 if result.status == "completed" else 1


def _cmd_resume(args: argparse.Namespace) -> int:
    store = Store(args.db)
    try:
        runtime = Runtime(
            store=store,
            tools=demo_registry(),
            model=demo_model(),
            trace_dir=args.trace_dir,
        )
        result = runtime.resume(args.run_id, budgets=_budgets(args, partial=True))
    finally:
        store.close()
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    else:
        _print_result(result)
    return 0 if result.status == "completed" else 1


def _cmd_replay(args: argparse.Namespace) -> int:
    report = replay(args.trace)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(replay_summary(report))
        for note in report.notes:
            print(f"note: {note}")
    if not report.replayable:
        return 2
    return 0 if report.matched else 1


def _cmd_diff(args: argparse.Namespace) -> int:
    diff = diff_traces(args.trace_a, args.trace_b)
    if args.json:
        print(json.dumps(diff.to_dict(), indent=2, sort_keys=True))
    else:
        print(diff_summary(diff))
    return 0 if diff.matched else 1


def _cmd_eval(args: argparse.Namespace) -> int:
    report = run_suite(args.k)
    if args.json_out:
        write_json_report(report, args.json_out)
    if args.sarif_out:
        write_sarif_report(report, args.sarif_out)
    if args.junit_out:
        write_junit_report(report, args.junit_out)
    if args.html_out:
        write_html_report(report, args.html_out)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.to_table())
    return 0 if report.passed_scenarios == len(report.scenarios) else 1


def _cmd_trace(args: argparse.Namespace) -> int:
    path = _resolve_trace(args)
    trace = read_trace(path)
    if args.json:
        print(
            json.dumps(
                {
                    "path": trace.path,
                    "run_id": trace.run_id,
                    "status": trace.status,
                    "duration_ms": trace.duration_ms,
                    "stats": trace.stats,
                    "segments": trace.segments,
                    "steps": [
                        {
                            "step_id": step.step_id,
                            "kind": step.kind,
                            "status": step.status,
                            "duration_ms": step.duration_ms,
                            "attempts": step.attempts,
                            "tool_calls": [
                                {
                                    "tool": call.tool,
                                    "attempt": call.attempt,
                                    "duration_ms": call.duration_ms,
                                    "ok": call.ok,
                                }
                                for call in step.tool_calls
                            ],
                            "model_calls": [
                                {
                                    "model": call.model,
                                    "duration_ms": call.duration_ms,
                                    "ok": call.error is None,
                                }
                                for call in step.model_calls
                            ],
                            "guardrail": step.guardrail,
                        }
                        for step in trace.steps.values()
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(format_tree(trace))
        if trace.error:
            print(f"error: {trace.error.get('type')}: {trace.error.get('message')}")
    return 0


def _resolve_trace(args: argparse.Namespace) -> Path:
    if args.target:
        candidate = Path(args.target)
        if candidate.exists():
            return candidate
        store = Store(args.db)
        try:
            record = store.get_run(args.target)
        finally:
            store.close()
        if record is None or record.trace_path is None:
            raise TraceError(f"no trace for {args.target!r}")
        return Path(record.trace_path)
    store = Store(args.db)
    try:
        runs = store.list_runs(limit=1)
    finally:
        store.close()
    if not runs:
        raise TraceError("no runs in database; pass a trace path or run id")
    if runs[0].trace_path is None:
        raise TraceError(f"run {runs[0].run_id!r} has no trace")
    return Path(runs[0].trace_path)


def _budgets(args: argparse.Namespace, *, partial: bool = False) -> Budgets | None:
    values = {
        "max_steps": getattr(args, "max_steps", None),
        "max_wall_seconds": getattr(args, "max_wall_seconds", None),
        "max_tool_calls": getattr(args, "max_tool_calls", None),
    }
    if partial and all(value is None for value in values.values()):
        return None
    return Budgets(**values)


def _policy(args: argparse.Namespace) -> ToolPolicy:
    dangerous = frozenset(args.dangerous_tool)
    return ToolPolicy(
        allow=frozenset(args.allow) if args.allow else None,
        deny=frozenset(args.deny),
        allow_dangerous=bool(args.allow_dangerous or dangerous),
        dangerous_allowlist=dangerous or None,
    )


def _parse_input(raw: str) -> tuple[str, Any]:
    if "=" not in raw:
        raise ValueError(f"--input expects KEY=VALUE, got {raw!r}")
    key, value = raw.split("=", 1)
    if not key:
        raise ValueError("--input key must not be empty")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    return key, parsed


def _print_result(result: RunResult) -> None:
    print(f"run {result.run_id} {result.status}")
    print(
        f"steps {result.stats.steps_completed}/{result.stats.steps_total}  "
        f"tool_calls {result.stats.tool_calls}  "
        f"model_calls {result.stats.model_calls}  "
        f"elapsed {result.stats.elapsed_s * 1000:.1f}ms"
    )
    if result.trace_path:
        print(f"trace {result.trace_path}")
    if result.error:
        print(f"error {result.error.get('type')}: {result.error.get('message')}")
    if result.outputs:
        print("outputs")
        print(json.dumps(result.outputs, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    raise SystemExit(main())
