"""The table follows lxveos_cli.c at 3b1c401. A running portal can log visitor input at any time
(:2028), including when it runs under a probed name. Only a board reply establishes a start. One
stop covers both portal modes (:1965-1969), while the keyboard has its own stop (:2048-2051). A
reboot restarts the board (:270-280).
"""
from __future__ import annotations

from src.core.hearing import Hears, Stop
from src.protocols.lxveos import HEARS, LxveOSProtocol

PORTAL, KARMA, KEYBOARD = "the evil portal", "the karma access point", "the BLE keyboard"


def test_lxveos_hands_its_table():
    assert LxveOSProtocol.HEARS is HEARS
    assert HEARS == Hears(
        questions={("arm",): "the arm gate", ("disarm",): "the arm gate",
                   ("status",): "the arm gate"},
        stops={("evilportal", "stop"): Stop(frozenset({PORTAL, KARMA}), by_writing=False),
               ("badble", "stop"): Stop(frozenset({KEYBOARD}), by_writing=False)},
        from_air=frozenset({PORTAL, KARMA}), starts={}, at_connect="",
        quiet_s=1.0, wait_s=1.5, air_writes=True, restarts=frozenset({("reboot",)}))


def test_each_thing_lxveos_runs_is_stopped_by_its_own_line():
    assert HEARS.stop_lines == {PORTAL: "evilportal stop", KARMA: "evilportal stop",
                                KEYBOARD: "badble stop"}
