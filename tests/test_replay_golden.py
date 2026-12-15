"""Deterministic replay golden fixture.

Runs a fixed scripted-model scenario twice and asserts the two traces are
byte-identical after removing the volatile fields (``ts``, ``run_id``,
``duration_ms``, ``elapsed_s``), and that both match the committed golden
fixture. The golden fixture itself must also replay with a MATCH, so a
silent change to the trace record shape — which would break replay of
previously recorded traces — fails this suite.

Regenerate the fixture after an intentional trace-shape change with:

    uv run python -c "import importlib.util, pathlib; \
        spec = importlib.util.spec_from_file_location('g', 'tests/test_replay_golden.py'); \
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); \
        m.write_golden_fixture()"
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from vates.models import ScriptedModel
from vates.plan import Plan
from vates.replay import replay
from vates.runtime import RunResult, Runtime
from vates.store import Store
from vates.tools import Tool, ToolContext, ToolRegistry

FIXTURE = Path(__file__).parent / "fixtures" / "golden_replay_trace.jsonl"
_VOLATILE_KEYS = {"ts", "run_id", "duration_ms", "elapsed_s"}


def _registry() -> ToolRegistry:
    def count(args: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
        text = str(args["text"])
        return {"words": len(text.split()), "chars": len(text)}

    def upper(args: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
        return {"text": str(args["text"]).upper()}

    registry = ToolRegistry()
    for name, handler in (("text.word_count", count), ("text.upper", upper)):
        registry.register(
            Tool(
                name=name,
                description=f"golden {name}",
                handler=handler,
                input_schema={"type": "object"},
            )
        )
    return registry


def _plan() -> Plan:
    return Plan.from_dict(
        {
            "name": "golden-replay",
            "steps": [
                {
                    "id": "count",
                    "tool": "text.word_count",
                    "args": {"text": "{{ inputs.text }}"},
                },
                {
                    "id": "shout",
                    "tool": "text.upper",
                    "depends_on": ["count"],
                    "args": {"text": "{{ steps.count.output.words }}"},
                },
                {
                    "id": "answer",
                    "kind": "model",
                    "depends_on": ["shout"],
                    "args": {"prompt": "Answer about {{ steps.shout.output.text }}"},
                },
            ],
        }
    )


def run_golden_scenario(workdir: Path) -> RunResult:
    store = Store(":memory:")
    try:
        runtime = Runtime(
            store=store,
            tools=_registry(),
            model=ScriptedModel(["final answer"]),
            trace_dir=workdir / "traces",
            sleep=lambda _seconds: None,
        )
        return runtime.run(_plan(), inputs={"text": "one two"})
    finally:
        store.close()


def _normalize(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items() if key not in _VOLATILE_KEYS}
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def canonical_trace_bytes(trace_path: str | Path) -> bytes:
    """Trace records with volatile fields removed, one sorted JSON object per line."""
    lines = []
    for line in Path(trace_path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            lines.append(json.dumps(_normalize(json.loads(line)), sort_keys=True))
    return ("\n".join(lines) + "\n").encode("utf-8")


def write_golden_fixture() -> Path:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="vates-golden-") as tmp:
        result = run_golden_scenario(Path(tmp))
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_bytes(canonical_trace_bytes(result.trace_path or ""))
    return FIXTURE


def test_golden_scenario_is_byte_identical_across_runs(tmp_path: Path) -> None:
    first = run_golden_scenario(tmp_path / "first")
    second = run_golden_scenario(tmp_path / "second")
    assert first.status == second.status == "completed"
    assert first.outputs == second.outputs
    assert first.run_id != second.run_id

    first_bytes = canonical_trace_bytes(first.trace_path or "")
    second_bytes = canonical_trace_bytes(second.trace_path or "")
    assert first_bytes == second_bytes
    assert hashlib.sha256(first_bytes).hexdigest() == hashlib.sha256(second_bytes).hexdigest()

    golden = FIXTURE.read_bytes()
    assert first_bytes == golden


def test_golden_scenario_replays_match(tmp_path: Path) -> None:
    result = run_golden_scenario(tmp_path)
    report = replay(result.trace_path or "")
    assert report.replayable
    assert report.matched is True
    assert report.steps_compared == 3
    assert report.plan_hash_verified


def test_committed_golden_fixture_replays_match() -> None:
    report = replay(FIXTURE)
    assert report.replayable
    assert report.matched is True
    assert report.status_expected == "completed"
    assert report.steps_compared == 3
    assert report.divergences == []
