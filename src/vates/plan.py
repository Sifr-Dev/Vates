"""Typed plan DAG: deterministic topological execution and template binding."""

from __future__ import annotations

import hashlib
import heapq
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

STEP_KINDS = ("tool", "model")
STEP_FIELDS = {
    "id",
    "kind",
    "tool",
    "args",
    "depends_on",
    "output_schema",
    "max_attempts",
}
PLAN_FIELDS = {"name", "version", "steps"}
_TEMPLATE = re.compile(r"^\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}$")
_TEMPLATE_ANY = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")


class PlanError(ValueError):
    """The plan is malformed (missing dependency, cycle, duplicate id, ...)."""


class TemplateError(PlanError):
    """A step argument template could not be resolved."""


@dataclass(frozen=True, slots=True)
class Step:
    """One unit of work. ``tool`` steps call a registered tool, ``model`` steps
    call the model adapter with ``args["prompt"]``."""

    id: str
    kind: str = "tool"
    tool: str | None = None
    args: Mapping[str, Any] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    output_schema: Mapping[str, Any] | None = None
    max_attempts: int | None = None

    def validate(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise PlanError("step id must be a non-empty string")
        if self.kind not in STEP_KINDS:
            raise PlanError(f"step {self.id!r}: kind must be one of {STEP_KINDS}")
        if not isinstance(self.args, Mapping):
            raise PlanError(f"step {self.id!r}: args must be an object")
        if self.kind == "tool":
            if not self.tool:
                raise PlanError(f"step {self.id!r}: tool steps require a 'tool' name")
        else:
            if self.tool is not None:
                raise PlanError(f"step {self.id!r}: model steps must not set 'tool'")
            if not isinstance(self.args.get("prompt"), str):
                raise PlanError(f"step {self.id!r}: model steps require args.prompt (string)")
        if self.output_schema is not None and not isinstance(self.output_schema, Mapping):
            raise PlanError(f"step {self.id!r}: output_schema must be an object")
        if self.max_attempts is not None and (
            not isinstance(self.max_attempts, int) or self.max_attempts < 1
        ):
            raise PlanError(f"step {self.id!r}: max_attempts must be a positive integer")
        deps = self.depends_on
        if isinstance(deps, str):
            raise PlanError(f"step {self.id!r}: depends_on must be a list of step ids")
        if len(set(deps)) != len(deps):
            raise PlanError(f"step {self.id!r}: duplicate dependency")
        if self.id in deps:
            raise PlanError(f"step {self.id!r}: step depends on itself")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "kind": self.kind, "args": dict(self.args)}
        if self.tool is not None:
            data["tool"] = self.tool
        if self.depends_on:
            data["depends_on"] = list(self.depends_on)
        if self.output_schema is not None:
            data["output_schema"] = dict(self.output_schema)
        if self.max_attempts is not None:
            data["max_attempts"] = self.max_attempts
        return data


@dataclass(frozen=True, slots=True)
class Plan:
    """An immutable, validated DAG of steps."""

    name: str
    steps: tuple[Step, ...]
    version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise PlanError("plan name must be a non-empty string")
        if not self.steps:
            raise PlanError("plan must contain at least one step")
        seen: set[str] = set()
        for step in self.steps:
            step.validate()
            if step.id in seen:
                raise PlanError(f"duplicate step id {step.id!r}")
            seen.add(step.id)
        for step in self.steps:
            for dep in step.depends_on:
                if dep not in seen:
                    raise PlanError(f"step {step.id!r} depends on missing step {dep!r}")
        # Raises PlanError with a concrete cycle when the order is incomplete.
        self.topo_order()

    def step_map(self) -> dict[str, Step]:
        return {step.id: step for step in self.steps}

    def topo_order(self) -> tuple[Step, ...]:
        """Kahn's algorithm with a min-heap on step id: stable output order."""
        steps = self.step_map()
        indegree = {sid: len(step.depends_on) for sid, step in steps.items()}
        children: dict[str, list[str]] = {sid: [] for sid in steps}
        for step in self.steps:
            for dep in step.depends_on:
                children[dep].append(step.id)
        ready = [sid for sid, degree in indegree.items() if degree == 0]
        heapq.heapify(ready)
        order: list[Step] = []
        while ready:
            sid = heapq.heappop(ready)
            order.append(steps[sid])
            for child in children[sid]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, child)
        if len(order) != len(steps):
            cycle = _find_cycle(steps)
            raise PlanError(f"plan contains a cycle: {' -> '.join(cycle)}")
        return tuple(order)

    def layers(self) -> tuple[tuple[str, ...], ...]:
        """Group step ids into dependency layers (fan-out width per layer)."""
        steps = self.step_map()
        depth: dict[str, int] = {}

        def visit(sid: str, trail: tuple[str, ...] = ()) -> int:
            if sid in depth:
                return depth[sid]
            if sid in trail:
                raise PlanError("plan contains a cycle")
            step = steps[sid]
            value = 0
            for dep in step.depends_on:
                value = max(value, visit(dep, (*trail, sid)) + 1)
            depth[sid] = value
            return value

        for sid in steps:
            visit(sid)
        width = max(depth.values()) + 1
        groups: list[list[str]] = [[] for _ in range(width)]
        for sid in sorted(depth):
            groups[depth[sid]].append(sid)
        return tuple(tuple(group) for group in groups)

    def upstream(self, step_id: str) -> tuple[str, ...]:
        """All transitive dependencies of ``step_id``, sorted."""
        steps = self.step_map()
        if step_id not in steps:
            raise PlanError(f"unknown step {step_id!r}")
        found: set[str] = set()
        stack = list(steps[step_id].depends_on)
        while stack:
            sid = stack.pop()
            if sid in found:
                continue
            found.add(sid)
            stack.extend(steps[sid].depends_on)
        return tuple(sorted(found))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "steps": [step.to_dict() for step in self.steps],
        }

    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Plan:
        if not isinstance(data, Mapping):
            raise PlanError("plan must be a JSON object")
        unknown = set(data) - PLAN_FIELDS
        if unknown:
            raise PlanError(f"unknown plan fields: {sorted(unknown)}")
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list):
            raise PlanError("plan.steps must be a list")
        steps: list[Step] = []
        for index, raw in enumerate(raw_steps):
            if not isinstance(raw, Mapping):
                raise PlanError(f"step {index}: must be an object")
            unknown = set(raw) - STEP_FIELDS
            if unknown:
                raise PlanError(f"step {index}: unknown fields: {sorted(unknown)}")
            deps = raw.get("depends_on", [])
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                raise PlanError(f"step {index}: depends_on must be a list of strings")
            steps.append(
                Step(
                    id=raw.get("id"),  # type: ignore[arg-type]
                    kind=raw.get("kind", "tool"),
                    tool=raw.get("tool"),
                    args=raw.get("args", {}),
                    depends_on=tuple(deps),
                    output_schema=raw.get("output_schema"),
                    max_attempts=raw.get("max_attempts"),
                )
            )
        return cls(
            name=data.get("name", ""),
            steps=tuple(steps),
            version=data.get("version", 1),
        )


def _find_cycle(steps: Mapping[str, Step]) -> list[str]:
    """Return one concrete cycle path for the error message."""
    state: dict[str, int] = {}
    stack: list[str] = []
    path: list[str] = []

    def visit(sid: str) -> bool:
        state[sid] = 1
        stack.append(sid)
        for dep in steps[sid].depends_on:
            if state.get(dep) == 1:
                start = stack.index(dep)
                path.extend(stack[start:] + [dep])
                return True
            if state.get(dep, 0) == 0 and visit(dep):
                return True
        stack.pop()
        state[sid] = 2
        return False

    for sid in sorted(steps):
        if state.get(sid, 0) == 0 and visit(sid):
            break
    return path or ["?"]


def resolve_args(
    args: Mapping[str, Any],
    *,
    inputs: Mapping[str, Any],
    outputs: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve ``{{ steps.<id>.output[.path] }}`` and ``{{ inputs.<key> }}``.

    Templates must occupy the whole string; partial interpolation is rejected on
    purpose so argument types survive resolution.
    """
    return {
        key: _resolve_value(value, inputs=inputs, outputs=outputs) for key, value in args.items()
    }


def _resolve_value(value: Any, *, inputs: Mapping[str, Any], outputs: Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        match = _TEMPLATE.match(value.strip())
        if match:
            return _lookup(match.group(1), inputs=inputs, outputs=outputs)
        if "{{" not in value:
            return value

        def replace(found: re.Match[str]) -> str:
            resolved = _lookup(found.group(1), inputs=inputs, outputs=outputs)
            if isinstance(resolved, (Mapping, list)):
                return json.dumps(resolved, sort_keys=True, default=str)
            return str(resolved)

        return _TEMPLATE_ANY.sub(replace, value)
    if isinstance(value, Mapping):
        return {
            key: _resolve_value(item, inputs=inputs, outputs=outputs) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_resolve_value(item, inputs=inputs, outputs=outputs) for item in value]
    return value


def _lookup(path: str, *, inputs: Mapping[str, Any], outputs: Mapping[str, Any]) -> Any:
    parts = path.split(".")
    if parts[0] == "inputs":
        key = ".".join(parts[1:])
        if key not in inputs:
            raise TemplateError(f"unknown input {key!r}")
        return inputs[key]
    if parts[0] == "steps":
        if len(parts) < 3 or parts[2] != "output":
            raise TemplateError(f"template {path!r} must use steps.<id>.output[.<field>]")
        sid = parts[1]
        if sid not in outputs:
            raise TemplateError(f"step {sid!r} has no output yet")
        value: Any = outputs[sid]
        rest = parts[3:]
        for key in rest:
            if isinstance(value, Mapping) and key in value:
                value = value[key]
            elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
                value = value[int(key)]
            else:
                raise TemplateError(f"template {path!r}: no field {key!r}")
        return value
    raise TemplateError(f"unknown template root in {path!r}")
