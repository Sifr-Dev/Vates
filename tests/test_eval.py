from __future__ import annotations

import json
import time

import pytest

from vates.evaluation import (
    SCENARIOS,
    SCHEMA_VERSION,
    AttemptOutcome,
    ScenarioOutcome,
    SuiteReport,
    pass_at_k,
    run_suite,
    write_json_report,
    write_sarif_report,
)


def test_pass_at_k_estimator():
    assert pass_at_k(3, 0, 3) == 0.0
    assert pass_at_k(3, 3, 3) == 1.0
    assert pass_at_k(5, 1, 1) == pytest.approx(0.2)
    assert pass_at_k(5, 2, 1) == pytest.approx(0.4)
    assert pass_at_k(10, 1, 10) == 1.0


def test_suite_runs_every_scenario():
    started = time.perf_counter()
    report = run_suite(1)
    assert time.perf_counter() - started < 60
    assert len(report.scenarios) == len(SCENARIOS)
    assert len(SCENARIOS) >= 10
    for scenario in report.scenarios:
        assert scenario.attempts, scenario.name
        assert scenario.passed, f"{scenario.name}: {scenario.reason}"
    assert report.passed_scenarios == len(report.scenarios)
    assert report.pass_at_1 == 1.0
    assert report.pass_at_k == 1.0


def test_suite_k_repeats_scenarios():
    report = run_suite(2)
    assert report.k == 2
    assert report.total_attempts == len(report.scenarios) * 2
    for scenario in report.scenarios:
        assert len(scenario.attempts) == 2
        assert scenario.pass_at_k == 1.0


def test_suite_table_and_json_are_usable():
    report = run_suite(1)
    table = report.to_table()
    for name, _description, _fn in SCENARIOS:
        assert name in table
    assert "pass@1" in table
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["total_scenarios"] == len(SCENARIOS)
    assert payload["scenarios"][0]["name"]
    assert report.p50_ms <= report.p95_ms


def test_suite_json_has_no_trace_leaks():
    report = run_suite(1)
    payload = json.dumps(report.to_dict())
    assert "alice@example.com" not in payload
    assert "sk-live-ABCDEFGHIJKLMNOPQRSTUV" not in payload


def test_suite_json_schema_shape():
    report = run_suite(1)
    payload = report.to_dict()
    assert payload["schema_version"] == SCHEMA_VERSION == 1
    assert isinstance(payload["k"], int)
    assert payload["duration_ms"] >= 0
    assert payload["passed_scenarios"] == payload["total_scenarios"]
    assert payload["passed_attempts"] == payload["total_attempts"]
    assert len(payload["scenarios"]) == len(SCENARIOS)
    for scenario in payload["scenarios"]:
        assert scenario["name"]
        assert scenario["description"]
        assert isinstance(scenario["passed"], bool)
        assert 0.0 <= scenario["pass_at_k"] <= 1.0
        assert scenario["runs"] == len(scenario["attempts"]) == 1
        for attempt in scenario["attempts"]:
            assert isinstance(attempt["passed"], bool)
            assert isinstance(attempt["reason"], str)


def _failed_report() -> SuiteReport:
    scenario = ScenarioOutcome(
        name="broken_scenario",
        description="always fails",
        attempts=[AttemptOutcome(False, "expected boom")],
        mean_ms=1.0,
        pass_at_k=0.0,
    )
    return SuiteReport(
        k=1,
        duration_ms=1.0,
        scenarios=[scenario],
        pass_at_1=0.0,
        pass_at_k=0.0,
        p50_ms=1.0,
        p95_ms=1.0,
    )


def test_sarif_reports_failed_attempts():
    sarif = _failed_report().to_sarif()
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "vates-eval"
    assert [rule["id"] for rule in run["tool"]["driver"]["rules"]] == ["scenario/broken_scenario"]
    assert run["properties"]["passed_scenarios"] == 0
    (result,) = run["results"]
    assert result["ruleId"] == "scenario/broken_scenario"
    assert result["level"] == "error"
    assert "expected boom" in result["message"]["text"]


def test_sarif_all_passing_has_no_results():
    sarif = run_suite(1).to_sarif()
    run = sarif["runs"][0]
    assert run["results"] == []
    assert len(run["tool"]["driver"]["rules"]) == len(SCENARIOS)
    assert run["properties"]["passed_scenarios"] == len(SCENARIOS)


def test_write_json_and_sarif_reports(tmp_path):
    report = _failed_report()
    json_path = write_json_report(report, tmp_path / "reports" / "eval.json")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload == report.to_dict()
    assert payload["passed_scenarios"] == 0

    sarif_path = write_sarif_report(report, tmp_path / "reports" / "eval.sarif")
    sarif = json.loads(sarif_path.read_text(encoding="utf-8"))
    assert sarif["runs"][0]["results"][0]["ruleId"] == "scenario/broken_scenario"
