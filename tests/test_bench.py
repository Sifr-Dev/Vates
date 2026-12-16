from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_bench():
    path = Path(__file__).resolve().parent.parent / "scripts" / "bench.py"
    spec = importlib.util.spec_from_file_location("vates_bench", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bench_script_runs_and_reports_all_paths(capsys):
    bench = _load_bench()
    code = bench.main(
        [
            "--k",
            "1",
            "--guard-iterations",
            "30",
            "--redact-iterations",
            "30",
            "--replay-iterations",
            "3",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "bench k=1" in out
    assert "guard_scan iterations=30" in out
    assert "redact iterations=30" in out
    assert "replay iterations=3 matched=True" in out
