"""Quickstart: run a small plan with the demo tools and a scripted model,
then replay the trace and diff it against itself.

Run it with:  uv run python examples/quickstart.py
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from vates.demo import demo_registry
from vates.models import ScriptedModel
from vates.plan import Plan
from vates.replay import diff_traces, replay
from vates.runtime import Runtime
from vates.store import Store


def main() -> int:
    plan = Plan.from_dict(
        {
            "name": "quickstart",
            "steps": [
                {"id": "count", "tool": "text.word_count", "args": {"text": "{{ inputs.notes }}"}},
                {"id": "loud", "tool": "text.upper", "args": {"text": "{{ inputs.notes }}"}},
                {
                    "id": "summary",
                    "kind": "model",
                    "depends_on": ["count", "loud"],
                    "args": {"prompt": "Summarise {{ steps.loud.output.text }}"},
                },
            ],
        }
    )
    with tempfile.TemporaryDirectory(prefix="vates-quickstart-") as tmp:
        workdir = Path(tmp)
        store = Store(workdir / "runs.db")
        try:
            runtime = Runtime(
                store=store,
                tools=demo_registry(),
                model=ScriptedModel(["three words, shouted"]),
                trace_dir=workdir / "traces",
            )
            result = runtime.run(plan, inputs={"notes": "one two three"})
        finally:
            store.close()
        print(f"status: {result.status}")
        print(f"outputs: {result.outputs}")
        assert result.trace_path is not None
        report = replay(result.trace_path)
        print(f"replay: replayable={report.replayable} matched={report.matched}")
        diff = diff_traces(result.trace_path, result.trace_path)
        print(f"self-diff matched: {diff.matched} steps={diff.steps_compared}")
        return 0 if result.status == "completed" and report.matched and diff.matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
