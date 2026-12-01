"""LxveOS's table of what it is asked and what it runs that prints what other devices send.

Each value is read from the firmware's own source (lxveos_cli.c of 3b1c401, kept): the gate is
asked by `arm`, `disarm` and `status` (cmd_arm, cmd_disarm, cmd_status); `evilportal stop` ends
the portal and the karma access point and says so (:1965-1969), `badble stop` ends the keyboard
and says so (:2048-2051); a running portal logs what its visitors submit, at any time (:2028),
and the karma access point is that portal under a probed name; nothing runs at connect that the
board does not say, and no command prints from the air by being written alone: each start is
read from its own line. `reboot` restarts the board (cmd_reboot, :270-280: esp_restart()).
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
