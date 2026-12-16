"""Saved plan diagnostics use declarations, never a playback surface."""

from copy import deepcopy

from src.core.toolkit.plan_lint import lint_plan


def test_nested_paths_and_independent_findings():
    plan = {
        "parameters": {"KNOWN": "private value is irrelevant"},
        "devices": {"board-a": ["read"]},
        "steps": [
            {"id": "group", "steps": [
                {"id": "a", "command": "show {{MISSING}}", "device": "board-a",
                 "capability": "read", "depends_on": ["b"]},
                {"id": "b", "command": "show {{KNOWN}}", "device": "board-b",
                 "depends_on": ["a"]},
            ]},
            {"id": "c", "device": "board-a", "capability": "write",
             "depends_on": ["a"]},
        ],
    }
    before = deepcopy(plan)

    assert [(d.path, d.code) for d in lint_plan(plan)] == [
        ("steps[0].steps[0]", "dependency_cycle"),
        ("steps[0].steps[0]", "missing_parameter"),
        ("steps[0].steps[0]", "unreachable_step"),
        ("steps[0].steps[1]", "dependency_cycle"),
        ("steps[0].steps[1]", "unknown_device"),
        ("steps[0].steps[1]", "unreachable_step"),
        ("steps[1]", "unreachable_step"),
        ("steps[1]", "unsupported_capability"),
    ]
    assert plan == before


def test_disabled_parent_and_missing_dependency_block_descendants():
    plan = {"steps": [
        {"id": "off", "enabled": False, "steps": [{"id": "child"}]},
        {"id": "lost", "depends_on": "absent"},
    ]}
    assert [(d.path, d.code) for d in lint_plan(plan)] == [
        ("steps[0]", "unreachable_step"),
        ("steps[0].steps[0]", "unreachable_step"),
        ("steps[1]", "unknown_dependency"),
        ("steps[1]", "unreachable_step"),
    ]


def test_valid_plan_and_existing_saved_field_names_are_unchanged():
    plan = {"parameters": ["TARGET"], "devices": ["board-a"], "steps": [
        {"id": "first", "command": "status {{TARGET}}", "device_port": "board-a"},
        {"id": "second", "command": "status", "device_port": "board-a",
         "depends_on": "first"},
    ]}
    before = deepcopy(plan)
    assert lint_plan(plan) == ()
    assert plan == before


def test_static_module_has_no_playback_imports():
    import ast
    import inspect
    from src.core.toolkit import plan_lint

    tree = ast.parse(inspect.getsource(plan_lint))
    imported = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert set(imported) == {"__future__", "dataclasses", "typing"}
