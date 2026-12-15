"""Async wrappers around the synchronous runtime, models, and replay.

The sync core (SQLite checkpoints, tool threads, traces) stays the single
implementation. These wrappers run it in a worker thread via
``asyncio.to_thread`` so async callers can ``await`` without blocking the
event loop, while checkpoint/replay semantics remain identical. One
``AsyncRuntime`` serialises its calls with a lock: the underlying SQLite
connection is shared, so concurrent runs on one store are not supported.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .models import Model, ModelResponse
from .plan import Plan
from .replay import ReplayReport, replay
from .runtime import Budgets, RunResult, Runtime


class AsyncRuntime:
    """Awaitable mirror of :class:`Runtime` (``run`` / ``resume`` / ``cancel``)."""

    def __init__(self, runtime: Runtime):
        self._runtime = runtime
        self._lock = asyncio.Lock()

    @property
    def sync_runtime(self) -> Runtime:
        return self._runtime

    async def run(
        self,
        plan: Plan,
        *,
        inputs: Mapping[str, Any] | None = None,
        budgets: Budgets | None = None,
        idempotency_key: str | None = None,
        run_id: str | None = None,
        dry_run: bool = False,
    ) -> RunResult:
        async with self._lock:
            return await asyncio.to_thread(
                self._runtime.run,
                plan,
                inputs=dict(inputs or {}),
                budgets=budgets,
                idempotency_key=idempotency_key,
                run_id=run_id,
                dry_run=dry_run,
            )

    async def resume(
        self,
        run_id: str,
        *,
        budgets: Budgets | None = None,
        clear_cancel: bool = True,
    ) -> RunResult:
        async with self._lock:
            return await asyncio.to_thread(
                self._runtime.resume,
                run_id,
                budgets=budgets,
                clear_cancel=clear_cancel,
            )

    def cancel(self, run_id: str) -> None:
        """Sync pass-through (a single SQLite update); safe to call from a loop."""
        self._runtime.cancel(run_id)


async def acomplete(model: Model, prompt: str, *, step_id: str = "") -> ModelResponse:
    """Await a sync model's ``complete`` in a worker thread."""
    return await asyncio.to_thread(model.complete, prompt, step_id=step_id)


async def areplay(trace_path: str | Path) -> ReplayReport:
    """Await :func:`vates.replay.replay` in a worker thread."""
    return await asyncio.to_thread(replay, trace_path)


__all__ = ["AsyncRuntime", "acomplete", "areplay"]
