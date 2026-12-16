from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from vates.cli import main
from vates.evaluation import (
    AttemptOutcome,
    ScenarioOutcome,
    SuiteReport,
    run_suite,
    write_html_report,
    write_junit_report,
)
from vates.plan import Plan
from vates.replay import diff_summary, diff_traces
from vates.runtime import Runtime
from vates.store import Store
from vates.tools import Tool, ToolContext, ToolRegistry


def _run_trace(tmp_path: Path, name: str, value: Any = "one two") -> Path:
    store = Store(tmp_path / f"{name}.db")

    def count(args, ctx: ToolContext):
        text = str(args["text"])
        return {"words": len(text.split())}

    registry = ToolRegistry()
    registry.register(
        Tool(name="count", description="count", handler=count, input_schema={"type": "object"})
    )
    try:
        runtime = Runtime(store=store, tools=registry, trace_dir=tmp_path / name)
        plan = Plan.from_dict(
            {"name": "p", "steps": [{"id": "s", "tool": "count", "args": {"text": value}}]}
        )
        result = runtime.run(plan)
        assert result.status == "completed"
        return Path(result.trace_path or "")
    finally:
        store.close()


def test_diff_identical_traces_match(tmp_path):
    first = _run_trace(tmp_path, "a")
    second = _run_trace(tmp_path, "b")
    diff = diff_traces(first, first)
    assert diff.matched is True
    assert diff.steps_compared == 1
    assert diff.to_dict()["matched"] is True
    assert diff_summary(diff).startswith("MATCH")
    # Same behaviour, different run: also matches (volatile fields ignored).
    assert diff_traces(first, second).matched is True


def test_diff_tampered_output_and_missing_step(tmp_path):
    trace = _run_trace(tmp_path, "a")
    records = [json.loads(line) for line in trace.read_text().splitlines()]

    def write(name, mutate):
        rows = [dict(r) for r in records]
        mutate(rows)
        path = tmp_path / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    tampered = write(
        "tampered.jsonl",
        lambda rows: [r.update(output={"words": 99}) for r in rows if r["type"] == "step_end"],
    )
    diff = diff_traces(trace, tampered)
    assert diff.matched is False
    assert {d["kind"] for d in diff.divergences} == {"step_output"}
    assert diff_summary(diff).startswith("DIFF")

    missing = write(
        "missing.jsonl",
        lambda rows: rows.__setitem__(
            slice(None), [r for r in rows if r.get("step_id") != "s" or r["type"] == "run_start"]
        ),
    )
    diff2 = diff_traces(trace, missing)
    assert diff2.matched is False
    assert "step_missing" in {d["kind"] for d in diff2.divergences}


def test_cli_diff_exit_codes(tmp_path, capsys):
    first = _run_trace(tmp_path, "a")
    assert main(["diff", str(first), str(first)]) == 0
    assert "MATCH" in capsys.readouterr().out
    records = [json.loads(line) for line in first.read_text().splitlines()]
    for record in records:
        if record["type"] == "run_end":
            record["status"] = "failed"
    other = tmp_path / "other.jsonl"
    other.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    assert main(["diff", str(first), str(other)]) == 1
    assert "DIFF" in capsys.readouterr().out
    assert main(["diff", str(first), str(other), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["matched"] is False


def _failed_report() -> SuiteReport:
    return SuiteReport(
        k=1,
        duration_ms=4.0,
        scenarios=[
            ScenarioOutcome(
                name="ok_scen",
                description="passes <fine>",
                attempts=[AttemptOutcome(True, "fine")],
                mean_ms=1.0,
                pass_at_k=1.0,
            ),
            ScenarioOutcome(
                name="bad_scen",
                description='fails "loudly" & <often>',
                attempts=[AttemptOutcome(False, "expected <boom> & bust")],
                mean_ms=2.0,
                pass_at_k=0.0,
            ),
        ],
        pass_at_1=0.5,
        pass_at_k=0.5,
        p50_ms=1.5,
        p95_ms=2.0,
    )


def test_junit_xml_structure_and_escaping(tmp_path):
    path = write_junit_report(_failed_report(), tmp_path / "reports" / "eval.xml")
    root = ET.parse(path).getroot()
    assert root.tag == "testsuites"
    assert root.attrib["tests"] == "2"
    assert root.attrib["failures"] == "1"
    cases = root.iter("testcase")
    names = [c.attrib["name"] for c in cases]
    assert names == ["ok_scen", "bad_scen"]
    failures = list(root.iter("failure"))
    assert len(failures) == 1
    assert "expected <boom> & bust" in failures[0].text
    # Passing suite has no failures.
    passing = write_junit_report(run_suite(1), tmp_path / "ok.xml")
    assert ET.parse(passing).getroot().attrib["failures"] == "0"


def test_html_report_escapes_and_lists_scenarios(tmp_path):
    path = write_html_report(_failed_report(), tmp_path / "reports" / "eval.html")
    text = path.read_text(encoding="utf-8")
    assert "<title>Vates evaluation audit report</title>" in text
    assert "ok_scen" in text and "bad_scen" in text
    assert "&lt;boom&gt;" in text
    assert "&lt;often&gt;" in text
    assert "<script" not in text
    assert "1/2 scenarios passed" in text


def test_cli_eval_writes_all_report_formats(tmp_path):
    json_out = tmp_path / "r" / "eval.json"
    sarif_out = tmp_path / "r" / "eval.sarif"
    junit_out = tmp_path / "r" / "eval.xml"
    html_out = tmp_path / "r" / "eval.html"
    code = main(
        [
            "eval",
            "--k",
            "1",
            "--json-out",
            str(json_out),
            "--sarif-out",
            str(sarif_out),
            "--junit-out",
            str(junit_out),
            "--html-out",
            str(html_out),
        ]
    )
    assert code == 0
    for path in (json_out, sarif_out, junit_out, html_out):
        assert path.exists(), path
    assert ET.parse(junit_out).getroot().tag == "testsuites"


def test_examples_run_offline():
    repo = Path(__file__).resolve().parent.parent
    for name in ("quickstart.py", "guardrails_demo.py", "providers_offline.py"):
        completed = subprocess.run(
            [sys.executable, str(repo / "examples" / name)],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=repo,
        )
        assert completed.returncode == 0, (name, completed.stdout, completed.stderr)


def test_github_actions_template_exists():
    repo = Path(__file__).resolve().parent.parent
    template = repo / "examples" / "github-actions" / "validate-vates.yml.example"
    text = template.read_text(encoding="utf-8")
    assert "--junit-out" in text
    assert "--html-out" in text
    assert "--sarif-out" in text
    assert "uv run pytest" in text
