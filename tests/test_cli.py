from __future__ import annotations

import json
from pathlib import Path

from vates.cli import main


def write_plan(tmp_path: Path, steps: list[dict], name: str = "cli-test") -> Path:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"name": name, "steps": steps}), encoding="utf-8")
    return path


def run_json(capsys, argv: list[str]) -> tuple[int, dict]:
    code = main(argv)
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_run_command_success(tmp_path, capsys):
    plan = write_plan(
        tmp_path,
        [{"id": "count", "tool": "text.word_count", "args": {"text": "{{ inputs.notes }}"}}],
    )
    code, payload = run_json(
        capsys,
        [
            "run",
            "--plan",
            str(plan),
            "--input",
            "notes=one two three",
            "--db",
            str(tmp_path / "runs.db"),
            "--trace-dir",
            str(tmp_path / "traces"),
            "--json",
        ],
    )
    assert code == 0
    assert payload["status"] == "completed"
    assert payload["outputs"]["count"]["words"] == 3
    assert Path(payload["trace_path"]).exists()


def test_run_command_human_output(tmp_path, capsys):
    plan = write_plan(
        tmp_path,
        [{"id": "count", "tool": "text.word_count", "args": {"text": "hello"}}],
    )
    code = main(
        [
            "run",
            "--plan",
            str(plan),
            "--db",
            str(tmp_path / "runs.db"),
            "--trace-dir",
            str(tmp_path / "traces"),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "completed" in out
    assert "tool_calls 1" in out
    assert "outputs" in out


def test_run_command_failure_exit_code(tmp_path, capsys):
    plan = write_plan(tmp_path, [{"id": "write", "tool": "danger.write", "args": {"path": "x"}}])
    code, payload = run_json(
        capsys,
        [
            "run",
            "--plan",
            str(plan),
            "--db",
            str(tmp_path / "runs.db"),
            "--trace-dir",
            str(tmp_path / "traces"),
            "--json",
        ],
    )
    assert code == 1
    assert payload["status"] == "failed"
    assert payload["error"]["type"] == "policy_denied"


def test_run_command_dry_run(tmp_path, capsys):
    plan = write_plan(tmp_path, [{"id": "count", "tool": "text.word_count", "args": {"text": "x"}}])
    code, payload = run_json(
        capsys,
        [
            "run",
            "--plan",
            str(plan),
            "--db",
            str(tmp_path / "runs.db"),
            "--trace-dir",
            str(tmp_path / "traces"),
            "--dry-run",
            "--json",
        ],
    )
    assert code == 0
    assert payload["outputs"]["count"]["dry_run"] is True


def test_resume_command(tmp_path, capsys):
    plan = write_plan(
        tmp_path,
        [
            {"id": "a", "tool": "text.word_count", "args": {"text": "one"}},
            {"id": "b", "tool": "text.word_count", "args": {"text": "two"}},
        ],
    )
    db = str(tmp_path / "runs.db")
    code, payload = run_json(
        capsys,
        [
            "run",
            "--plan",
            str(plan),
            "--db",
            db,
            "--trace-dir",
            str(tmp_path / "traces"),
            "--max-steps",
            "1",
            "--json",
        ],
    )
    assert code == 1
    assert payload["status"] == "budget_exhausted"
    run_id = payload["run_id"]

    code, resumed = run_json(
        capsys,
        ["resume", run_id, "--db", db, "--max-steps", "5", "--json"],
    )
    assert code == 0
    assert resumed["status"] == "completed"
    assert len(resumed["outputs"]) == 2


def test_replay_command(tmp_path, capsys):
    plan = write_plan(
        tmp_path, [{"id": "count", "tool": "text.word_count", "args": {"text": "x y"}}]
    )
    code, payload = run_json(
        capsys,
        [
            "run",
            "--plan",
            str(plan),
            "--db",
            str(tmp_path / "runs.db"),
            "--trace-dir",
            str(tmp_path / "traces"),
            "--json",
        ],
    )
    assert code == 0
    code = main(["replay", payload["trace_path"]])
    out = capsys.readouterr().out
    assert code == 0
    assert "MATCH" in out


def test_trace_command(tmp_path, capsys):
    plan = write_plan(tmp_path, [{"id": "count", "tool": "text.word_count", "args": {"text": "x"}}])
    code, payload = run_json(
        capsys,
        [
            "run",
            "--plan",
            str(plan),
            "--db",
            str(tmp_path / "runs.db"),
            "--trace-dir",
            str(tmp_path / "traces"),
            "--json",
        ],
    )
    assert code == 0
    code = main(["trace", payload["trace_path"]])
    out = capsys.readouterr().out
    assert code == 0
    assert "step count" in out


def test_eval_command_json(tmp_path, capsys):
    code = main(["eval", "--k", "1", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["schema_version"] == 1
    assert payload["passed_scenarios"] == payload["total_scenarios"]
    assert payload["k"] == 1


def test_eval_command_json_out_writes_file(tmp_path, capsys):
    out = tmp_path / "reports" / "eval.json"
    code = main(["eval", "--k", "1", "--json-out", str(out)])
    # Human table still goes to stdout; the file carries the JSON report.
    assert "scenarios passed" in capsys.readouterr().out
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["passed_scenarios"] == payload["total_scenarios"]
    assert payload["k"] == 1
    assert payload["scenarios"][0]["name"]


def test_eval_command_sarif_out_writes_file(tmp_path, capsys):
    out = tmp_path / "eval.sarif"
    code = main(
        ["eval", "--k", "1", "--sarif-out", str(out), "--json-out", str(tmp_path / "e.json")]
    )
    assert code == 0
    sarif = json.loads(out.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "vates-eval"
    assert run["results"] == []
    assert run["properties"]["schema_version"] == 1


def test_eval_command_json_out_unwritable_returns_error(tmp_path, capsys):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    code = main(["eval", "--k", "1", "--json-out", str(blocker / "eval.json")])
    assert code == 2
    assert "error" in capsys.readouterr().err


def test_unknown_commands_return_error(tmp_path, capsys):
    assert main(["resume", "run-missing", "--db", str(tmp_path / "missing.db")]) == 2
    err = capsys.readouterr().err
    assert "unknown run" in err


def test_invalid_plan_exit_code(tmp_path, capsys):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert main(["run", "--plan", str(path), "--db", str(tmp_path / "runs.db")]) == 2
    err = capsys.readouterr().err
    assert "invalid JSON" in err
