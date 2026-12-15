from __future__ import annotations

import asyncio

from vates.async_api import AsyncRuntime, acomplete, areplay
from vates.demo import demo_registry
from vates.models import ScriptedModel
from vates.plan import Plan
from vates.runtime import Budgets, Runtime
from vates.store import Store


def _plan() -> Plan:
    return Plan.from_dict(
        {
            "name": "async-demo",
            "steps": [
                {"id": "count", "tool": "text.word_count", "args": {"text": "one two three"}},
                {
                    "id": "loud",
                    "tool": "text.upper",
                    "args": {"text": "loud"},
                    "depends_on": ["count"],
                },
            ],
        }
    )


def test_async_runtime_run_resume_and_cancel(tmp_path):
    store = Store(tmp_path / "runs.db")
    try:
        runtime = Runtime(store=store, tools=demo_registry(), trace_dir=tmp_path / "traces")
        aruntime = AsyncRuntime(runtime)
        assert aruntime.sync_runtime is runtime

        async def scenario():
            first = await aruntime.run(_plan(), budgets=Budgets(max_steps=1))
            assert first.status == "budget_exhausted"
            aruntime.cancel(first.run_id)
            assert store.cancel_requested(first.run_id) is True
            store.clear_cancel(first.run_id)
            second = await aruntime.resume(first.run_id, budgets=Budgets(max_steps=10))
            assert second.status == "completed"
            assert second.outputs["count"] == {"words": 3, "chars": 13}
            return second

        result = asyncio.run(scenario())
        assert result.stats.steps_completed == 2
    finally:
        store.close()


def test_acomplete_and_areplay(tmp_path):
    store = Store(tmp_path / "runs.db")
    try:
        runtime = Runtime(
            store=store,
            tools=demo_registry(),
            model=ScriptedModel(["async answer"]),
            trace_dir=tmp_path / "traces",
        )
        aruntime = AsyncRuntime(runtime)
        plan = Plan.from_dict(
            {
                "name": "async-model",
                "steps": [{"id": "ask", "kind": "model", "args": {"prompt": "hello"}}],
            }
        )

        async def scenario():
            response = await acomplete(ScriptedModel(["direct"]), "hi", step_id="ask")
            assert response.text == "direct"
            result = await aruntime.run(plan)
            assert result.status == "completed"
            report = await areplay(result.trace_path or "")
            assert report.replayable is True
            assert report.matched is True
            return result

        asyncio.run(scenario())
    finally:
        store.close()
