from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import pytest

from vates.models import ScriptedModel
from vates.runtime import Runtime
from vates.store import Store
from vates.tools import Tool, ToolContext, ToolRegistry


@pytest.fixture
def store():
    store = Store(":memory:")
    yield store
    store.close()


@pytest.fixture
def tool_factory() -> Callable[..., Tool]:
    def make(
        name: str,
        handler: Callable[[Mapping[str, Any], ToolContext], Any],
        **kwargs: Any,
    ) -> Tool:
        kwargs.setdefault("input_schema", {"type": "object"})
        kwargs.setdefault("description", f"test tool {name}")
        return Tool(name=name, handler=handler, **kwargs)

    return make


@pytest.fixture
def registry() -> ToolRegistry:
    return ToolRegistry()


@pytest.fixture
def runtime_factory(store, registry, tmp_path):
    def make(**kwargs: Any) -> Runtime:
        kwargs.setdefault("model", ScriptedModel())
        kwargs.setdefault("trace_dir", tmp_path / "traces")
        kwargs.setdefault("sleep", lambda _seconds: None)
        return Runtime(store=store, tools=registry, **kwargs)

    return make


@pytest.fixture
def make_plan():
    from vates.plan import Plan

    def factory(steps: list[dict[str, Any]], name: str = "test") -> Plan:
        return Plan.from_dict({"name": name, "steps": steps})

    return factory
