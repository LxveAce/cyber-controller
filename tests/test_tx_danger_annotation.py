"""Keyword matching can miss transmit commands. Explicit danger labels ensure that replay
commands covered by the disclaimer require confirmation.
"""

from __future__ import annotations

import pytest

from src.core import safety


def _ci(fw, name):
    from src.protocols import get_protocol
    proto = get_protocol(fw)
    for ci in proto.get_commands():
        # Command names can include argument placeholders. The space keeps a short verb from
        # matching a longer one with the same prefix.
        if ci.name == name or ci.name.startswith(name + " "):
            return ci
    raise AssertionError(f"{fw}: command {name!r} not found")


@pytest.mark.parametrize("fw,name", [
    ("bruce", "subghz tx"),
    ("bruce", "subghz tx_from_file"),
    ("flipper", "subghz tx"),
    # The Flipper and Bruce infrared transmit commands both require lab-only confirmation.
    ("flipper", "ir tx"),
])
def test_rf_transmit_commands_are_gated(fw, name):
    ci = _ci(fw, name)
    assert safety.classify(ci.name, ci) == safety.LAB_ONLY, f"{fw}:{name} evades the safety gate"
    assert safety.should_confirm(safety.classify(ci.name, ci), {}) is True
