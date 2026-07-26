"""The Offensive category includes arm and disarm, which don't transmit. Requiring an armed device
for the whole category would make it impossible to arm. Each active command needs its own danger
label or a match in its name or description to trigger confirmation.
"""
from __future__ import annotations

from src.core import safety
from src.protocols import PROTOCOLS, get_protocol

_GATE_VERBS = {"arm", "disarm"}


def _is_gate_or_cease(name: str) -> bool:
    """arm/disarm (the gate) or any stop/clear/disable cease action. A cease verb that stops an
    attack (e.g. `stopscan`) legitimately belongs in the Offensive group and is legitimately SAFE —
    safety.py never escalates a cease action, so the guard excepts it too, not just arm/disarm."""
    return name.strip().lower() in _GATE_VERBS or safety._is_cease(name)


def _offensive_commands():
    for fw in sorted(PROTOCOLS):
        for ci in get_protocol(fw).get_commands():
            if (ci.category or "").strip().lower() == "offensive":
                yield fw, ci


def test_every_offensive_category_command_engages_the_gate():
    slipped = [
        f"{fw}:{ci.name!r} (danger={ci.danger!r})"
        for fw, ci in _offensive_commands()
        if not _is_gate_or_cease(ci.name)
        and safety.classify(ci.name, ci) == safety.SAFE
    ]
    assert not slipped, (
        "Offensive-category command(s) classify SAFE and would SKIP the arm+confirm gate — "
        "give each an explicit danger= (_OFFENSIVE_CATEGORIES omits 'offensive' by design, "
        f"since arm/disarm live there): {slipped}"
    )


def test_offensive_cease_action_is_excepted():
    from src.protocols.base import CommandInfo

    stop = CommandInfo("stopscan", "Offensive", "Stop the current offensive op")
    assert safety.classify(stop.name, stop) == safety.SAFE
    assert _is_gate_or_cease(stop.name)


def test_the_guard_actually_sees_the_offensive_category():
    """An empty catalog would let the safety check pass without testing a command."""
    found = [ci.name for _fw, ci in _offensive_commands()]
    assert found, "no Offensive-category commands found — enumeration or category name drifted"
