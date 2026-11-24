"""Which firmware wants its port's DTR line held high.

A Flipper's command line listens only while DTR is high. Every other firmware the app knows runs
on a board whose DTR can pull a reset or boot pin, so its port keeps DTR low.
"""
from __future__ import annotations

import pytest

from src.protocols import PROTOCOLS, holds_dtr_for


def test_a_flipper_holds_dtr_high():
    assert holds_dtr_for("flipper") is True


@pytest.mark.parametrize("name", sorted(set(PROTOCOLS) - {"flipper"}))
def test_every_other_registered_firmware_keeps_dtr_low(name):
    assert holds_dtr_for(name) is False


@pytest.mark.parametrize("name", ["", "no-such-firmware", "flipper zero"])
def test_an_unknown_or_empty_name_keeps_dtr_low(name):
    assert holds_dtr_for(name) is False
