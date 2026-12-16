"""Static diagnostics for saved, nested step plans.

Plans contain ``steps`` and optional ``parameters`` and ``devices`` declarations.
Each step may contain ``id``, ``steps``, ``command``, ``requires``, ``device`` (or
``device_port``), ``capability``, ``depends_on``, and ``enabled``. Dependencies
refer to step IDs anywhere in the plan. No command or parameter value is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping


_VARIABLE = re.compile(r"\{\{(\w+)\}\}")


@dataclass(frozen=True)
class Diagnostic:
    path: str
    code: str
    message: str


def _names(value: object) -> set[str]:
    if isinstance(value, Mapping):
        return {key for key in value if isinstance(key, str)}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {item for item in value if isinstance(item, str)}
    return set()


def _references(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str))
    return ()


def lint_plan(plan: Mapping[str, object]) -> tuple[Diagnostic, ...]:
    """Inspect declarations and step links without expanding or running a plan.

    The return order follows step order, then diagnostic code. A dependency cycle
    marks each member; disabled steps and steps blocked by them are unreachable.
    """
    parameters = _names(plan.get("parameters"))
    declared_devices = plan.get("devices")
    devices: dict[str, set[str]] = {}
    if isinstance(declared_devices, Mapping):
        devices = {name: _names(caps) for name, caps in declared_devices.items()
                   if isinstance(name, str)}
    else:
        devices = {name: set() for name in _names(declared_devices)}

    steps: dict[str, Mapping[str, object]] = {}
    order: list[str] = []
    ids: dict[str, str] = {}
    parents: dict[str, str] = {}
    found: list[Diagnostic] = []

    def walk(items: object, prefix: str, parent: str = "") -> None:
        if not isinstance(items, (list, tuple)):
            return
        for index, item in enumerate(items):
            path = f"{prefix}[{index}]"
            if not isinstance(item, Mapping):
                found.append(Diagnostic(path, "invalid_step", "A step must be an object."))
                continue
            steps[path] = item
            order.append(path)
            if parent:
                parents[path] = parent
            step_id = item.get("id")
            if isinstance(step_id, str) and step_id:
                if step_id in ids:
                    found.append(Diagnostic(path, "duplicate_id", f"Step ID '{step_id}' is repeated."))
                else:
                    ids[step_id] = path
            walk(item.get("steps"), f"{path}.steps", path)

    walk(plan.get("steps"), "steps")
    links: dict[str, tuple[str, ...]] = {}
    for path in order:
        step = steps[path]
        command = step.get("command")
        needed = list(dict.fromkeys((tuple(_VARIABLE.findall(command)) if isinstance(command, str)
                                     else ()) + _references(step.get("requires"))))
        for name in needed:
            if name not in parameters:
                found.append(Diagnostic(path, "missing_parameter", f"Parameter '{name}' is not declared."))
        device = step.get("device", step.get("device_port"))
        if isinstance(device, str) and device:
            if device not in devices:
                found.append(Diagnostic(path, "unknown_device", f"Device '{device}' is not declared."))
            else:
                for capability in _references(step.get("capability")):
                    if capability not in devices[device]:
                        found.append(Diagnostic(path, "unsupported_capability",
                                                f"Device '{device}' does not declare '{capability}'."))
        elif step.get("capability"):
            found.append(Diagnostic(path, "unknown_device", "A capability requires a device."))
        dependencies: list[str] = []
        for step_id in _references(step.get("depends_on")):
            target = ids.get(step_id)
            if target is None:
                found.append(Diagnostic(path, "unknown_dependency",
                                        f"Dependency '{step_id}' does not name a step."))
            else:
                dependencies.append(target)
        links[path] = tuple(dependencies)

    state: dict[str, int] = {}
    stack: list[str] = []
    cyclic: set[str] = set()

    def visit(path: str) -> None:
        state[path] = 1
        stack.append(path)
        for target in links[path]:
            if state.get(target) == 1:
                cyclic.update(stack[stack.index(target):])
            elif state.get(target, 0) == 0:
                visit(target)
        stack.pop()
        state[path] = 2

    for path in order:
        if state.get(path, 0) == 0:
            visit(path)
    for path in cyclic:
        found.append(Diagnostic(path, "dependency_cycle", "Step is in a dependency cycle."))

    blocked = {path for path in order if steps[path].get("enabled") is False} | cyclic
    blocked.update(path for path in order if any(d.code == "unknown_dependency" and d.path == path
                                               for d in found))
    changed = True
    while changed:
        before = len(blocked)
        blocked.update(path for path in order
                       if parents.get(path) in blocked or any(target in blocked for target in links[path]))
        changed = len(blocked) != before
    for path in blocked:
        found.append(Diagnostic(path, "unreachable_step", "Step cannot be reached."))

    position = {path: index for index, path in enumerate(order)}
    return tuple(sorted(found, key=lambda item: (position.get(item.path, len(order)), item.code,
                                                item.message)))
