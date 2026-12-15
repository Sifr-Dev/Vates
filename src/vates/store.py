"""Durable run state in SQLite. One transaction per step checkpoint."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    plan_hash TEXT NOT NULL,
    budgets_json TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    trace_path TEXT,
    idempotency_key TEXT UNIQUE,
    model_name TEXT NOT NULL DEFAULT '',
    policy_json TEXT NOT NULL DEFAULT '{}',
    on_injection TEXT NOT NULL DEFAULT 'flag',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    steps_done INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    model_calls INTEGER NOT NULL DEFAULT 0,
    elapsed_s REAL NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    error_json TEXT,
    result_json TEXT,
    resumed_count INTEGER NOT NULL DEFAULT 0,
    dry_run INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS steps (
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    output_json TEXT,
    error_json TEXT,
    guardrail_json TEXT,
    duration_s REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (run_id, step_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
"""


class StoreError(RuntimeError):
    pass


def _loads_object(raw: str) -> dict[str, Any]:
    parsed: Any = json.loads(raw)
    if not isinstance(parsed, dict):
        raise StoreError("stored JSON value is not an object")
    return parsed


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    status: str
    plan_json: str
    plan_hash: str
    budgets_json: str
    inputs_json: str
    trace_path: str | None
    idempotency_key: str | None
    model_name: str
    policy_json: str
    on_injection: str
    created_at: float
    updated_at: float
    steps_done: int
    tool_calls: int
    model_calls: int
    elapsed_s: float
    cancel_requested: bool
    error_json: str | None
    result_json: str | None
    resumed_count: int
    dry_run: bool

    @property
    def error(self) -> dict[str, Any] | None:
        return None if self.error_json is None else _loads_object(self.error_json)

    @property
    def result(self) -> dict[str, Any] | None:
        return None if self.result_json is None else _loads_object(self.result_json)

    @property
    def budgets(self) -> dict[str, Any]:
        return _loads_object(self.budgets_json)

    @property
    def inputs(self) -> dict[str, Any]:
        return _loads_object(self.inputs_json)

    @property
    def finished(self) -> bool:
        return self.status in ("completed", "failed", "cancelled", "budget_exhausted")


@dataclass(frozen=True, slots=True)
class StepRecord:
    run_id: str
    step_id: str
    status: str
    attempt: int
    output: Any
    error: dict[str, Any] | None
    guardrail: dict[str, Any] | None
    duration_s: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class StepCheckpoint:
    step_id: str
    status: str
    attempt: int
    output: Any = None
    error: dict[str, Any] | None = None
    guardrail: dict[str, Any] | None = None
    duration_s: float = 0.0


class Store:
    """SQLite-backed checkpoint store.

    Each ``save_step`` writes the step output, run counters, elapsed time and
    (optionally) a terminal status in a single transaction, so a reader can
    never observe a step without its counters.
    """

    def __init__(self, path: str | Path = "vates.db"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    # -- runs -----------------------------------------------------------------
    def create_run(
        self,
        *,
        run_id: str,
        plan_json: str,
        plan_hash: str,
        budgets_json: str,
        inputs_json: str,
        trace_path: str | None,
        idempotency_key: str | None,
        model_name: str,
        policy_json: str = "{}",
        on_injection: str = "flag",
        dry_run: bool = False,
        status: str = "pending",
    ) -> bool:
        """Insert a run. Returns False when the idempotency key already exists."""
        now = time.time()
        try:
            with self._tx() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO runs (run_id, status, plan_json, plan_hash, budgets_json,
                        inputs_json, trace_path, idempotency_key, model_name, policy_json,
                        on_injection, created_at, updated_at, dry_run)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(idempotency_key) DO NOTHING
                    """,
                    (
                        run_id,
                        status,
                        plan_json,
                        plan_hash,
                        budgets_json,
                        inputs_json,
                        trace_path,
                        idempotency_key,
                        model_name,
                        policy_json,
                        on_injection,
                        now,
                        now,
                        int(dry_run),
                    ),
                )
                return cursor.rowcount == 1
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"run id {run_id!r} already exists") from exc

    def get_run(self, run_id: str) -> RunRecord | None:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return None if row is None else _run_from_row(row)

    def require_run(self, run_id: str) -> RunRecord:
        record = self.get_run(run_id)
        if record is None:
            raise StoreError(f"unknown run {run_id!r}")
        return record

    def find_by_idempotency(self, key: str) -> RunRecord | None:
        row = self.conn.execute("SELECT * FROM runs WHERE idempotency_key = ?", (key,)).fetchone()
        return None if row is None else _run_from_row(row)

    def list_runs(self, limit: int = 20) -> list[RunRecord]:
        rows = self.conn.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_run_from_row(row) for row in rows]

    def set_status(self, run_id: str, status: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                (status, time.time(), run_id),
            )

    def set_trace_path(self, run_id: str, trace_path: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET trace_path = ?, updated_at = ? WHERE run_id = ?",
                (trace_path, time.time(), run_id),
            )

    def update_budgets(self, run_id: str, budgets_json: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET budgets_json = ?, updated_at = ? WHERE run_id = ?",
                (budgets_json, time.time(), run_id),
            )

    def request_cancel(self, run_id: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET cancel_requested = 1, updated_at = ? WHERE run_id = ?",
                (time.time(), run_id),
            )

    def clear_cancel(self, run_id: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET cancel_requested = 0, updated_at = ? WHERE run_id = ?",
                (time.time(), run_id),
            )

    def cancel_requested(self, run_id: str) -> bool:
        row = self.conn.execute(
            "SELECT cancel_requested FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return bool(row and row["cancel_requested"])

    def bump_resumed(self, run_id: str) -> int:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET resumed_count = resumed_count + 1, updated_at = ? "
                "WHERE run_id = ?",
                (time.time(), run_id),
            )
            row = conn.execute(
                "SELECT resumed_count FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return int(row["resumed_count"])

    # -- steps ----------------------------------------------------------------
    def save_step(
        self,
        run_id: str,
        checkpoint: StepCheckpoint,
        *,
        steps_done: int,
        tool_calls: int,
        model_calls: int,
        elapsed_s: float,
        status: str | None = None,
        error: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        now = time.time()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO steps (run_id, step_id, status, attempt, output_json,
                    error_json, guardrail_json, duration_s, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, step_id) DO UPDATE SET
                    status = excluded.status,
                    attempt = excluded.attempt,
                    output_json = excluded.output_json,
                    error_json = excluded.error_json,
                    guardrail_json = excluded.guardrail_json,
                    duration_s = excluded.duration_s,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    checkpoint.step_id,
                    checkpoint.status,
                    checkpoint.attempt,
                    _dump(checkpoint.output),
                    _dump(checkpoint.error),
                    _dump(checkpoint.guardrail),
                    checkpoint.duration_s,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE runs SET steps_done = ?, tool_calls = ?, model_calls = ?,
                    elapsed_s = ?, updated_at = ?,
                    status = COALESCE(?, status),
                    error_json = COALESCE(?, error_json),
                    result_json = COALESCE(?, result_json)
                WHERE run_id = ?
                """,
                (
                    steps_done,
                    tool_calls,
                    model_calls,
                    elapsed_s,
                    now,
                    status,
                    _dump(error),
                    _dump(result),
                    run_id,
                ),
            )

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        error: dict[str, Any] | None,
        result: dict[str, Any] | None,
        steps_done: int,
        tool_calls: int,
        model_calls: int,
        elapsed_s: float,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE runs SET status = ?, error_json = ?, result_json = ?,
                    steps_done = ?, tool_calls = ?, model_calls = ?, elapsed_s = ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    status,
                    _dump(error),
                    _dump(result),
                    steps_done,
                    tool_calls,
                    model_calls,
                    elapsed_s,
                    time.time(),
                    run_id,
                ),
            )

    def steps_for(self, run_id: str) -> dict[str, StepRecord]:
        rows = self.conn.execute(
            "SELECT * FROM steps WHERE run_id = ? ORDER BY step_id", (run_id,)
        ).fetchall()
        return {row["step_id"]: _step_from_row(row) for row in rows}

    def step_count(self, run_id: str, status: str | None = None) -> int:
        if status is None:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM steps WHERE run_id = ?", (run_id,)
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM steps WHERE run_id = ? AND status = ?",
                (run_id, status),
            ).fetchone()
        return int(row["n"])


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, sort_keys=True, default=str)


def _run_from_row(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        run_id=row["run_id"],
        status=row["status"],
        plan_json=row["plan_json"],
        plan_hash=row["plan_hash"],
        budgets_json=row["budgets_json"],
        inputs_json=row["inputs_json"],
        trace_path=row["trace_path"],
        idempotency_key=row["idempotency_key"],
        model_name=row["model_name"],
        policy_json=row["policy_json"],
        on_injection=row["on_injection"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        steps_done=row["steps_done"],
        tool_calls=row["tool_calls"],
        model_calls=row["model_calls"],
        elapsed_s=row["elapsed_s"],
        cancel_requested=bool(row["cancel_requested"]),
        error_json=row["error_json"],
        result_json=row["result_json"],
        resumed_count=row["resumed_count"],
        dry_run=bool(row["dry_run"]),
    )


def _step_from_row(row: sqlite3.Row) -> StepRecord:
    return StepRecord(
        run_id=row["run_id"],
        step_id=row["step_id"],
        status=row["status"],
        attempt=row["attempt"],
        output=None if row["output_json"] is None else json.loads(row["output_json"]),
        error=None if row["error_json"] is None else json.loads(row["error_json"]),
        guardrail=None if row["guardrail_json"] is None else json.loads(row["guardrail_json"]),
        duration_s=row["duration_s"],
        updated_at=row["updated_at"],
    )


def dump_mapping(value: Mapping[str, Any]) -> str:
    return json.dumps(dict(value), sort_keys=True)
