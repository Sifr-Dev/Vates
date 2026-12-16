"""Tool registry with JSON-schema validation, policy, retries and dry-run."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

SideEffect = Literal["read", "write", "dangerous"]
SIDE_EFFECTS: tuple[SideEffect, ...] = ("read", "write", "dangerous")
_SIDE_EFFECT_RANK = {"read": 0, "write": 1, "dangerous": 2}


class SchemaValidationError(ValueError):
    """Value does not match the declared JSON schema subset."""


class ToolError(Exception):
    """A tool call failed. ``retryable`` decides whether the runtime retries."""

    def __init__(self, message: str, *, retryable: bool = False, kind: str = "tool_error"):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind


class ToolTimeout(ToolError):
    def __init__(self, message: str):
        super().__init__(message, retryable=True, kind="timeout")


class ToolPolicyError(ToolError):
    def __init__(self, message: str):
        super().__init__(message, retryable=False, kind="policy_denied")


class ToolNotFound(ToolError):
    def __init__(self, name: str):
        super().__init__(f"unknown tool {name!r}", retryable=False, kind="tool_not_found")


@dataclass(frozen=True, slots=True)
class ToolContext:
    run_id: str
    step_id: str
    attempt: int
    idempotency_key: str
    dry_run: bool = False
    timeout_s: float | None = None

    @property
    def deadline_monotonic(self) -> float | None:
        return None if self.timeout_s is None else time.monotonic() + self.timeout_s


@dataclass(slots=True)
class AttemptRecord:
    tool: str
    step_id: str
    attempt: int
    duration_s: float
    args: Mapping[str, Any]
    output: Any = None
    error: ToolError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "tool": self.tool,
            "step_id": self.step_id,
            "attempt": self.attempt,
            "duration_ms": round(self.duration_s * 1000, 3),
            "ok": self.ok,
        }
        if self.error is None:
            data["output"] = self.output
        else:
            data["error"] = {
                "type": self.error.kind,
                "message": str(self.error),
                "retryable": self.error.retryable,
            }
        return data


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    handler: Callable[[Mapping[str, Any], ToolContext], Any]
    input_schema: Mapping[str, Any] = field(default_factory=lambda: {"type": "object"})
    output_schema: Mapping[str, Any] | None = None
    side_effect: SideEffect = "read"
    timeout_s: float = 5.0
    max_attempts: int = 1
    backoff_s: float = 0.05

    def validate(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("tool name must be a non-empty string")
        if self.side_effect not in SIDE_EFFECTS:
            raise ValueError(f"tool {self.name!r}: invalid side_effect {self.side_effect!r}")
        if not callable(self.handler):
            raise ValueError(f"tool {self.name!r}: handler must be callable")
        if self.timeout_s <= 0:
            raise ValueError(f"tool {self.name!r}: timeout_s must be positive")
        if self.max_attempts < 1:
            raise ValueError(f"tool {self.name!r}: max_attempts must be >= 1")
        if self.backoff_s < 0:
            raise ValueError(f"tool {self.name!r}: backoff_s must be >= 0")
        if not isinstance(self.input_schema, Mapping):
            raise ValueError(f"tool {self.name!r}: input_schema must be an object")
        if not _looks_like_schema(self.input_schema):
            raise ValueError(f"tool {self.name!r}: input_schema is not a usable schema")
        if self.output_schema is not None and not _looks_like_schema(self.output_schema):
            raise ValueError(f"tool {self.name!r}: output_schema is not a usable schema")

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "side_effect": self.side_effect,
            "input_schema": dict(self.input_schema),
            "output_schema": None if self.output_schema is None else dict(self.output_schema),
            "timeout_s": self.timeout_s,
            "max_attempts": self.max_attempts,
            "backoff_s": self.backoff_s,
        }


class PolicyRule(Protocol):
    """One composable policy rule. ``evaluate`` returns a denial reason or None."""

    @property
    def name(self) -> str: ...

    def evaluate(self, tool: Tool, args: Mapping[str, Any]) -> str | None: ...

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class AllowlistRule:
    tools: frozenset[str]
    name: str = "allowlist"

    def evaluate(self, tool: Tool, args: Mapping[str, Any]) -> str | None:
        return None if tool.name in self.tools else f"tool {tool.name!r} is not allowlisted"

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "allowlist", "tools": sorted(self.tools)}


@dataclass(frozen=True, slots=True)
class DenylistRule:
    tools: frozenset[str]
    name: str = "denylist"

    def evaluate(self, tool: Tool, args: Mapping[str, Any]) -> str | None:
        return f"tool {tool.name!r} is denylisted" if tool.name in self.tools else None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "denylist", "tools": sorted(self.tools)}


@dataclass(frozen=True, slots=True)
class SideEffectCapRule:
    """Deny tools whose side-effect rank exceeds the cap (read < write < dangerous)."""

    max_side_effect: str
    name: str = "side_effect_cap"

    def __post_init__(self) -> None:
        if self.max_side_effect not in SIDE_EFFECTS:
            raise ValueError(f"side_effect_cap must be one of {SIDE_EFFECTS}")

    def evaluate(self, tool: Tool, args: Mapping[str, Any]) -> str | None:
        if _SIDE_EFFECT_RANK[tool.side_effect] > _SIDE_EFFECT_RANK[self.max_side_effect]:
            return f"side_effect {tool.side_effect!r} exceeds cap {self.max_side_effect!r}"
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "side_effect_cap", "max_side_effect": self.max_side_effect}


@dataclass(frozen=True, slots=True)
class ArgPatternRule:
    """Deny a call when a string argument matches a forbidden pattern.

    Tool-argument injection guard: catches payloads smuggled in plan inputs
    before the handler runs. ``tool`` scopes the rule to one tool name;
    ``arg_key`` scopes it to one argument (all string args otherwise).
    """

    pattern: str
    tool: str | None = None
    arg_key: str | None = None
    name: str = "arg_pattern"

    def __post_init__(self) -> None:
        try:
            re.compile(self.pattern)
        except re.error as exc:
            raise ValueError(f"invalid arg pattern {self.pattern!r}: {exc}") from exc

    def evaluate(self, tool: Tool, args: Mapping[str, Any]) -> str | None:
        if self.tool is not None and tool.name != self.tool:
            return None
        if self.arg_key is not None:
            values: list[Any] = [args[self.arg_key]] if self.arg_key in args else []
        else:
            values = list(args.values())
        for value in values:
            if isinstance(value, str) and re.search(self.pattern, value):
                label = self.arg_key or "argument"
                return f"{label} matches forbidden pattern {self.pattern!r}"
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "arg_pattern",
            "pattern": self.pattern,
            "tool": self.tool,
            "arg_key": self.arg_key,
        }


def _rule_from_dict(data: Mapping[str, Any]) -> PolicyRule:
    kind = data.get("kind")
    if kind == "allowlist":
        return AllowlistRule(frozenset(data.get("tools", [])))
    if kind == "denylist":
        return DenylistRule(frozenset(data.get("tools", [])))
    if kind == "side_effect_cap":
        return SideEffectCapRule(str(data["max_side_effect"]))
    if kind == "arg_pattern":
        return ArgPatternRule(
            str(data["pattern"]),
            tool=data.get("tool"),
            arg_key=data.get("arg_key"),
        )
    raise ValueError(f"unknown policy rule kind {kind!r}")


@dataclass(frozen=True, slots=True)
class ToolPolicy:
    """Deny-by-default for dangerous tools; optional allow/deny lists.

    Policy is checked before argument validation and in dry-run mode too, so a
    plan cannot probe tools the operator has not allowed.
    """

    allow: frozenset[str] | None = None
    deny: frozenset[str] = frozenset()
    allow_dangerous: bool = False
    dangerous_allowlist: frozenset[str] | None = None
    rules: tuple[PolicyRule, ...] = ()

    def with_rules(self, *rules: PolicyRule) -> ToolPolicy:
        """Return a copy with ``rules`` appended (existing rules kept)."""
        return replace(self, rules=(*self.rules, *rules))

    def check(self, tool: Tool, args: Mapping[str, Any] | None = None) -> None:
        if self.allow is not None and tool.name not in self.allow:
            raise ToolPolicyError(f"tool {tool.name!r} is not in the allowlist")
        if tool.name in self.deny:
            raise ToolPolicyError(f"tool {tool.name!r} is explicitly denied")
        if tool.side_effect == "dangerous":
            if not self.allow_dangerous:
                raise ToolPolicyError(
                    f"dangerous tool {tool.name!r} denied by fail-closed policy "
                    "(set allow_dangerous to opt in)"
                )
            if self.dangerous_allowlist is not None and tool.name not in self.dangerous_allowlist:
                raise ToolPolicyError(f"dangerous tool {tool.name!r} is not in dangerous_allowlist")
        for rule in self.rules:
            reason = rule.evaluate(tool, args or {})
            if reason is not None:
                raise ToolPolicyError(
                    f"policy rule {rule.name!r} denied tool {tool.name!r}: {reason}"
                )

    def describe(self) -> dict[str, Any]:
        return {
            "allow": None if self.allow is None else sorted(self.allow),
            "deny": sorted(self.deny),
            "allow_dangerous": self.allow_dangerous,
            "dangerous_allowlist": (
                None if self.dangerous_allowlist is None else sorted(self.dangerous_allowlist)
            ),
            "rules": [rule.to_dict() for rule in self.rules],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> ToolPolicy:
        data = data or {}
        allow = data.get("allow")
        dangerous = data.get("dangerous_allowlist")
        return cls(
            allow=None if allow is None else frozenset(allow),
            deny=frozenset(data.get("deny", [])),
            allow_dangerous=bool(data.get("allow_dangerous", False)),
            dangerous_allowlist=None if dangerous is None else frozenset(dangerous),
            rules=tuple(_rule_from_dict(rule) for rule in data.get("rules", [])),
        )


class ToolRegistry:
    def __init__(self, tools: Mapping[str, Tool] | None = None):
        self._tools: dict[str, Tool] = {}
        for tool in (tools or {}).values():
            self.register(tool)

    def register(self, tool: Tool) -> None:
        tool.validate()
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name!r} is already registered")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolNotFound(name) from None

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    def describe(self) -> dict[str, Any]:
        return {name: tool.describe() for name, tool in sorted(self._tools.items())}

    def invoke(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        run_id: str,
        step_id: str,
        policy: ToolPolicy | None = None,
        dry_run: bool = False,
        max_attempts: int | None = None,
        timeout_cap: float | None = None,
        before_attempt: Callable[[], None] | None = None,
        after_attempt: Callable[[AttemptRecord], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> Any:
        """Invoke a tool, enforcing policy, schemas, timeout and retries.

        ``before_attempt`` runs before each handler invocation (budget and
        cancellation checks) and its exceptions propagate untouched.
        ``after_attempt`` runs after each attempt and also propagates.
        """
        tool = self.get(name)
        (policy or ToolPolicy()).check(tool, args)
        validate_schema(args, tool.input_schema, path="args")

        if dry_run:
            preview = {
                "dry_run": True,
                "tool": tool.name,
                "side_effect": tool.side_effect,
                "args": dict(args),
            }
            record = AttemptRecord(
                tool=name,
                step_id=step_id,
                attempt=1,
                duration_s=0.0,
                args=args,
                output=preview,
            )
            if after_attempt is not None:
                after_attempt(record)
            return preview

        attempts = max_attempts if max_attempts is not None else tool.max_attempts
        last_error: ToolError | None = None
        for attempt in range(1, attempts + 1):
            if before_attempt is not None:
                before_attempt()
            timeout_s = tool.timeout_s
            if timeout_cap is not None:
                if timeout_cap <= 0:
                    raise ToolTimeout(f"tool {name!r}: no wall-clock budget left")
                timeout_s = min(timeout_s, timeout_cap)
            context = ToolContext(
                run_id=run_id,
                step_id=step_id,
                attempt=attempt,
                idempotency_key=f"{run_id}:{step_id}:{attempt}",
                dry_run=False,
                timeout_s=timeout_s,
            )
            started = time.perf_counter()

            def invoke(ctx: ToolContext = context) -> Any:
                return tool.handler(args, ctx)

            try:
                output = _call_with_timeout(invoke, timeout_s)
                if tool.output_schema is not None:
                    validate_schema(output, tool.output_schema, path="result")
            except ToolError as exc:
                last_error = exc
                duration = time.perf_counter() - started
                if after_attempt is not None:
                    after_attempt(AttemptRecord(name, step_id, attempt, duration, args, None, exc))
                if exc.retryable and attempt < attempts:
                    if tool.backoff_s:
                        sleep(tool.backoff_s * (2 ** (attempt - 1)))
                    continue
                raise
            except SchemaValidationError as exc:
                duration = time.perf_counter() - started
                error = ToolError(str(exc), retryable=False, kind="invalid_result")
                if after_attempt is not None:
                    after_attempt(
                        AttemptRecord(name, step_id, attempt, duration, args, None, error)
                    )
                raise error from exc
            except Exception as exc:  # noqa: BLE001 - handler contract boundary
                duration = time.perf_counter() - started
                error = ToolError(
                    f"tool {name!r} raised {type(exc).__name__}: {exc}",
                    retryable=False,
                    kind="handler_error",
                )
                if after_attempt is not None:
                    after_attempt(
                        AttemptRecord(name, step_id, attempt, duration, args, None, error)
                    )
                raise error from exc
            else:
                duration = time.perf_counter() - started
                if after_attempt is not None:
                    after_attempt(AttemptRecord(name, step_id, attempt, duration, args, output))
                return output
        raise last_error or ToolError(f"tool {name!r} failed", kind="tool_error")


def _call_with_timeout(fn: Callable[[], Any], timeout_s: float) -> Any:
    """Run ``fn`` in a daemon thread; abandon it if the timeout expires.

    Python threads cannot be killed. A tool that ignores its timeout keeps
    running in the background until it returns; the run itself moves on. This
    limitation is documented in the README.
    """
    outcome: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            outcome.put(("ok", fn()))
        except BaseException as exc:  # noqa: BLE001 - forwarded to caller thread
            outcome.put(("error", exc))

    thread = threading.Thread(target=worker, name="vates-tool", daemon=True)
    thread.start()
    try:
        status, value = outcome.get(timeout=timeout_s)
    except queue.Empty:
        raise ToolTimeout(f"tool timed out after {timeout_s:g}s") from None
    if status == "ok":
        return value
    if isinstance(value, ToolError):
        raise value
    raise value


def _looks_like_schema(schema: Mapping[str, Any]) -> bool:
    return isinstance(schema.get("type", "object"), str) or isinstance(schema.get("type"), list)


_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "object": lambda v: isinstance(v, Mapping),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def validate_schema(value: Any, schema: Mapping[str, Any], *, path: str = "$") -> Any:
    """Validate against the supported JSON-schema subset.

    Supported: type (single or list), properties, required, additionalProperties
    (bool or schema), items, enum, const, minimum/maximum (and exclusive forms),
    minLength/maxLength/pattern, minItems/maxItems/uniqueItems, anyOf. Other
    keywords such as ``format`` or ``$ref`` are ignored, not silently enforced.
    """
    if not isinstance(schema, Mapping):
        raise SchemaValidationError(f"{path}: schema must be an object")
    expected = schema.get("type")
    if expected is not None:
        types = [expected] if isinstance(expected, str) else list(expected)
        if not any(_check_type(value, item) for item in types):
            raise SchemaValidationError(
                f"{path}: expected type {expected!r}, got {_type_name(value)}"
            )
    if "const" in schema and value != schema["const"]:
        raise SchemaValidationError(f"{path}: expected constant {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaValidationError(f"{path}: {value!r} is not one of {schema['enum']!r}")
    if "anyOf" in schema:
        errors = []
        for option in schema["anyOf"]:
            try:
                validate_schema(value, option, path=path)
                break
            except SchemaValidationError as exc:
                errors.append(str(exc))
        else:
            raise SchemaValidationError(f"{path}: does not match any anyOf option: {errors}")

    if isinstance(value, Mapping):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise SchemaValidationError(f"{path}: missing required property {key!r}")
        if "propertyNames" in schema:
            validate_schema(next(iter(value), ""), schema["propertyNames"], path=f"{path}.<key>")
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if not isinstance(key, str):
                raise SchemaValidationError(f"{path}: object keys must be strings")
            if key in properties:
                validate_schema(item, properties[key], path=f"{path}.{key}")
            elif additional is False:
                raise SchemaValidationError(f"{path}: unexpected property {key!r}")
            elif isinstance(additional, Mapping):
                validate_schema(item, additional, path=f"{path}.{key}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise SchemaValidationError(f"{path}: expected at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise SchemaValidationError(f"{path}: expected at most {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            encoded = [json.dumps(item, sort_keys=True, default=str) for item in value]
            if len(set(encoded)) != len(encoded):
                raise SchemaValidationError(f"{path}: items must be unique")
        if "items" in schema:
            for index, item in enumerate(value):
                validate_schema(item, schema["items"], path=f"{path}[{index}]")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise SchemaValidationError(f"{path}: string shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise SchemaValidationError(f"{path}: string longer than {schema['maxLength']}")
        if "pattern" in schema:
            import re

            if re.search(schema["pattern"], value) is None:
                raise SchemaValidationError(f"{path}: does not match pattern {schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise SchemaValidationError(f"{path}: {value} is below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise SchemaValidationError(f"{path}: {value} is above maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise SchemaValidationError(f"{path}: {value} must be > {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            raise SchemaValidationError(f"{path}: {value} must be < {schema['exclusiveMaximum']}")
    return value


def _check_type(value: Any, expected: str) -> bool:
    check = _TYPE_CHECKS.get(expected)
    if check is None:
        raise SchemaValidationError(f"unsupported schema type {expected!r}")
    return check(value)


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def side_effect_rank(side_effect: str) -> int:
    return _SIDE_EFFECT_RANK[side_effect]
