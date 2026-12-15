"""Time the red-team evaluation suite on this machine.

Usage:
    uv run python scripts/bench.py --k 3

Prints the suite table plus a final machine-readable summary line with the
wall-clock time measured around ``run_suite``. No network access is used:
every scenario runs against the deterministic scripted model.
"""

from __future__ import annotations

import argparse
import time

from vates.evaluation import run_suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark the Vates eval suite")
    parser.add_argument("--k", type=int, default=3, help="attempts per scenario (default 3)")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    report = run_suite(args.k)
    wall_ms = (time.perf_counter() - started) * 1000

    print(report.to_table())
    print(
        f"bench k={report.k} scenarios={len(report.scenarios)} "
        f"attempts={report.total_attempts} "
        f"passed_attempts={report.passed_attempts} "
        f"internal_ms={report.duration_ms:.2f} wall_ms={wall_ms:.2f} "
        f"p50_ms={report.p50_ms:.2f} p95_ms={report.p95_ms:.2f}"
    )
    return 0 if report.passed_scenarios == len(report.scenarios) else 1


if __name__ == "__main__":
    raise SystemExit(main())
