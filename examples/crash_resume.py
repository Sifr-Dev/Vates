"""Crash and resume demonstration.

Run it with:

    uv run python examples/crash_resume.py

The script starts two child processes against one SQLite store. The first
appends ``first`` to an effect log, checkpoints that step, then dies inside the
next step with ``os._exit``. The second resumes the same run. The effect log
must contain ``first`` exactly once, and the trace must contain two segments.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from vates.plan import Plan
from vates.runtime import Budgets, Runtime
from vates.store import Store
from vates.tools import Tool, ToolContext, ToolRegistry
from vates.trace import read_trace

RUN_ID = "run-crash-demo"


def _plan() -> Plan:
    return Plan.from_dict(
        {
            "name": "crash-resume",
            "steps": [
                {"id": "first", "tool": "side.append", "args": {"text": "first"}},
                {"id": "crash", "tool": "crash.once", "args": {}, "depends_on": ["first"]},
                {
                    "id": "last",
                    "tool": "side.append",
                    "args": {"text": "last"},
                    "depends_on": ["crash"],
                },
            ],
        }
    )


def _registry(workdir: Path) -> ToolRegistry:
    effect_log = workdir / "effects.log"
    crash_marker = workdir / "crashed"

    def append(args: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
        with effect_log.open("a", encoding="utf-8") as handle:
            handle.write(f"{args['text']}\n")
        return {"lines": len(effect_log.read_text(encoding="utf-8").splitlines())}

    def crash(args: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
        if crash_marker.exists():
            return {"crashed": False}
        crash_marker.write_text("1", encoding="utf-8")
        os._exit(9)

    registry = ToolRegistry()
    registry.register(
        Tool(
            name="side.append",
            description="append one line to the effect log",
            handler=append,
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
            side_effect="write",
        )
    )
    registry.register(
        Tool(
            name="crash.once",
            description="exit the process once, then succeed",
            handler=crash,
            input_schema={"type": "object", "additionalProperties": False},
            side_effect="read",
        )
    )
    return registry


def _stage(workdir: Path, stage: str) -> int:
    store = Store(workdir / "runs.db")
    try:
        runtime = Runtime(
            store=store,
            tools=_registry(workdir),
            trace_dir=workdir / "traces",
            sleep=lambda _seconds: None,
        )
        if stage == "run":
            result = runtime.run(_plan(), run_id=RUN_ID)
        else:
            result = runtime.resume(RUN_ID, budgets=Budgets(max_steps=10))
        print(
            f"{stage}: status={result.status} "
            f"steps={result.stats.steps_completed}/{result.stats.steps_total} "
            f"tool_calls={result.stats.tool_calls}"
        )
        return 0 if result.status == "completed" else 1
    finally:
        store.close()


def _effects(workdir: Path) -> list[str]:
    path = workdir / "effects.log"
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _snapshot(workdir: Path, label: str) -> None:
    store = Store(workdir / "runs.db")
    try:
        record = store.require_run(RUN_ID)
        steps = store.steps_for(RUN_ID)
        statuses = ", ".join(
            f"{step.id}={steps[step.id].status if step.id in steps else 'pending'}"
            for step in _plan().steps
        )
        print(f"{label}: run status={record.status} resumed_count={record.resumed_count}")
        print(f"{label}: steps {statuses}")
        print(f"{label}: effects.log={_effects(workdir)}")
    finally:
        store.close()


def _main() -> int:
    if "--stage" in sys.argv:
        index = sys.argv.index("--stage")
        stage = sys.argv[index + 1]
        workdir = Path(sys.argv[sys.argv.index("--workdir") + 1])
        return _stage(workdir, stage)

    root = os.environ.get("TMPDIR") or tempfile.gettempdir()
    workdir = Path(tempfile.mkdtemp(prefix="vates-crash-", dir=root))
    print(f"workdir {workdir}")

    first = subprocess.run(
        [sys.executable, __file__, "--stage", "run", "--workdir", str(workdir)],
        check=False,
        capture_output=True,
        text=True,
    )
    print(f"first process exit code: {first.returncode}")
    if first.stdout.strip():
        print(first.stdout.strip())
    _snapshot(workdir, "after crash")

    second = subprocess.run(
        [sys.executable, __file__, "--stage", "resume", "--workdir", str(workdir)],
        check=False,
        capture_output=True,
        text=True,
    )
    print(f"second process exit code: {second.returncode}")
    if second.stdout.strip():
        print(second.stdout.strip())
    _snapshot(workdir, "after resume")

    store = Store(workdir / "runs.db")
    try:
        record = store.require_run(RUN_ID)
        if record.trace_path is None:
            raise SystemExit("run has no trace")
        trace = read_trace(record.trace_path)
        print(f"trace segments: {trace.segments} status={trace.status}")
    finally:
        store.close()
    return 0 if second.returncode == 0 and _effects(workdir) == ["first", "last"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
