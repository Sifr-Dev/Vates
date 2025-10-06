from __future__ import annotations

import pytest

from vates.plan import Plan, PlanError, Step, TemplateError, resolve_args


def plan(steps, name="p"):
    return Plan.from_dict({"name": name, "steps": steps})


def test_topo_order_respects_dependencies():
    dag = plan(
        [
            {"id": "c", "tool": "t", "args": {}, "depends_on": ["b"]},
            {"id": "b", "tool": "t", "args": {}, "depends_on": ["a"]},
            {"id": "a", "tool": "t", "args": {}},
        ]
    )
    assert [step.id for step in dag.topo_order()] == ["a", "b", "c"]


def test_topo_order_is_deterministic_for_independent_steps():
    dag = plan(
        [
            {"id": "c", "tool": "t", "args": {}},
            {"id": "a", "tool": "t", "args": {}},
            {"id": "b", "tool": "t", "args": {}},
        ]
    )
    first = [step.id for step in dag.topo_order()]
    second = [step.id for step in dag.topo_order()]
    assert first == second == ["a", "b", "c"]


def test_fan_out_and_fan_in_layers():
    dag = plan(
        [
            {"id": "root", "tool": "t", "args": {}},
            {"id": "left", "tool": "t", "args": {}, "depends_on": ["root"]},
            {"id": "right", "tool": "t", "args": {}, "depends_on": ["root"]},
            {
                "id": "join",
                "tool": "t",
                "args": {},
                "depends_on": ["left", "right"],
            },
        ]
    )
    assert dag.layers() == (("root",), ("left", "right"), ("join",))
    assert dag.upstream("join") == ("left", "right", "root")


def test_cycle_is_detected_with_path():
    with pytest.raises(PlanError, match="cycle"):
        plan(
            [
                {"id": "a", "tool": "t", "args": {}, "depends_on": ["b"]},
                {"id": "b", "tool": "t", "args": {}, "depends_on": ["a"]},
            ]
        )


def test_self_dependency_is_rejected():
    with pytest.raises(PlanError, match="itself"):
        plan([{"id": "a", "tool": "t", "args": {}, "depends_on": ["a"]}])


def test_missing_dependency_is_rejected():
    with pytest.raises(PlanError, match="missing step"):
        plan([{"id": "a", "tool": "t", "args": {}, "depends_on": ["nope"]}])


def test_duplicate_step_id_is_rejected():
    with pytest.raises(PlanError, match="duplicate step id"):
        plan(
            [
                {"id": "a", "tool": "t", "args": {}},
                {"id": "a", "tool": "t", "args": {}},
            ]
        )


def test_empty_plan_is_rejected():
    with pytest.raises(PlanError, match="at least one step"):
        Plan(name="empty", steps=())


def test_unknown_field_is_rejected():
    with pytest.raises(PlanError, match="unknown fields"):
        Plan.from_dict(
            {
                "name": "p",
                "steps": [{"id": "a", "tool": "t", "args": {}, "typo": 1}],
            }
        )


def test_model_step_requires_prompt():
    with pytest.raises(PlanError, match="args.prompt"):
        Plan.from_dict({"name": "p", "steps": [{"id": "m", "kind": "model", "args": {}}]})


def test_invalid_kind_is_rejected():
    with pytest.raises(PlanError, match="kind"):
        Plan.from_dict({"name": "p", "steps": [{"id": "a", "kind": "shell", "args": {}}]})


def test_from_dict_roundtrip_preserves_digest():
    dag = plan(
        [
            {"id": "a", "tool": "t", "args": {"n": 1}},
            {
                "id": "b",
                "kind": "model",
                "args": {"prompt": "hi"},
                "depends_on": ["a"],
                "output_schema": {"type": "object"},
                "max_attempts": 2,
            },
        ]
    )
    restored = Plan.from_dict(dag.to_dict())
    assert restored.digest() == dag.digest()
    assert restored.to_dict() == dag.to_dict()


def test_digest_is_stable_across_dict_ordering():
    first = Plan.from_dict(
        {"name": "p", "steps": [{"id": "a", "tool": "t", "args": {"x": 1, "y": 2}}]}
    )
    second = Plan.from_dict(
        {"name": "p", "steps": [{"id": "a", "tool": "t", "args": {"y": 2, "x": 1}}]}
    )
    assert first.digest() == second.digest()


def test_template_whole_value_preserves_type():
    resolved = resolve_args(
        {"n": "{{ steps.a.output.count }}", "text": "{{ inputs.text }}"},
        inputs={"text": "hello"},
        outputs={"a": {"count": 3}},
    )
    assert resolved == {"n": 3, "text": "hello"}


def test_template_interpolates_inside_string():
    resolved = resolve_args(
        {"prompt": "Found {{ steps.a.output.count }} items for {{ inputs.who }}"},
        inputs={"who": "alice"},
        outputs={"a": {"count": 2}},
    )
    assert resolved["prompt"] == "Found 2 items for alice"


def test_template_resolves_nested_and_indexed_values():
    resolved = resolve_args(
        {"first": "{{ steps.a.output.items.0.name }}", "n": "{{ steps.a.output.items.1 }}"},
        inputs={},
        outputs={"a": {"items": [{"name": "x"}, {"name": "y"}]}},
    )
    assert resolved["first"] == "x"
    assert resolved["n"] == {"name": "y"}


def test_template_unknown_output_raises():
    with pytest.raises(TemplateError, match="no output yet"):
        resolve_args({"x": "{{ steps.ghost.output }}"}, inputs={}, outputs={})


def test_template_unknown_input_raises():
    with pytest.raises(TemplateError, match="unknown input"):
        resolve_args({"x": "{{ inputs.missing }}"}, inputs={}, outputs={})


def test_template_bad_path_shape_raises():
    with pytest.raises(TemplateError, match="steps.<id>.output"):
        resolve_args({"x": "{{ steps.a.count }}"}, inputs={}, outputs={"a": {"count": 1}})


def test_step_requires_non_empty_id():
    with pytest.raises(PlanError, match="non-empty"):
        Step(id="", kind="tool", tool="t").validate()


def test_invalid_max_attempts_rejected():
    with pytest.raises(PlanError, match="max_attempts"):
        plan([{"id": "a", "tool": "t", "args": {}, "max_attempts": 0}])
