"""The Offensive category includes arm and disarm, which don't transmit. Requiring an armed device
for the whole category would make it impossible to arm. Each active command needs its own danger
label or a match in its name or description to trigger confirmation.
"""
from __future__ import annotations

from src.core import safety
from src.protocols import PROTOCOLS, get_protocol

_GATE_VERBS = {"arm", "disarm"}


def _offensive_commands():
    for fw in sorted(PROTOCOLS):
        for ci in get_protocol(fw).get_commands():
            if (ci.category or "").strip().lower() == "offensive":
                yield fw, ci


def test_every_offensive_category_command_engages_the_gate():
    slipped = [
        f"{fw}:{ci.name!r} (danger={ci.danger!r})"
        for fw, ci in _offensive_commands()
        if ci.name.strip().lower() not in _GATE_VERBS
        and safety.classify(ci.name, ci) == safety.SAFE
    ]
    assert not slipped, (
        "Offensive-category command(s) classify SAFE and would SKIP the arm+confirm gate — "
        "give each an explicit danger= (_OFFENSIVE_CATEGORIES omits 'offensive' by design, "
        f"since arm/disarm live there): {slipped}"
    )


def test_the_guard_actually_sees_the_offensive_category():
    """An empty catalog would let the safety check pass without testing a command."""
    found = [ci.name for _fw, ci in _offensive_commands()]
    assert found, "no Offensive-category commands found — enumeration or category name drifted"
