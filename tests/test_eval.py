from __future__ import annotations

import json
import time

import pytest

from vates.evaluation import SCENARIOS, pass_at_k, run_suite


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
