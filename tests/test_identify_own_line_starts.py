"""Keep Identify's owned line starts aligned with the protocol registry."""

import pytest

from src.core.handshake import OWN_LINE_STARTS, _own_line
from src.protocols import PROTOCOLS, driver_type_for

WIRE_LINES = {
    "halehound": "HaleHound",
    "bluejammer": "BlueJammer",
    "bluej-v2": "BlueJ-V2",
    "noconn1337": "NoConn1337",
    "drone:": "drone:rssi:",
    "toradio": "ToRadio",
    "fromradio": "FromRadio",
    "lxveos/": "LXVEOS/1 status tx=0",
    "ghostesp": "GhostESP",
    "ghost esp": "Ghost ESP",
    "rtl_halblemacinit": "RTL_HalBleMacInit",
    "amebad": "AmebaD",
}


def test_every_owned_line_name_is_registered():
    assert set(OWN_LINE_STARTS) <= set(PROTOCOLS)


@pytest.mark.parametrize(
    "firmware,start",
    [(name, start) for name, starts in OWN_LINE_STARTS.items() for start in starts],
)
def test_each_owned_start_has_a_line_its_protocol_claims(firmware, start):
    protocol = PROTOCOLS[firmware]()
    examples = (
        (WIRE_LINES[start],) if start in WIRE_LINES else (start, start.upper(), start.title())
    )
    assert any(
        line.lower().startswith(start) and protocol.identify(line) and _own_line(line) == firmware
        for line in examples
    ), (firmware, start)


def test_every_firmware_without_a_command_line_has_an_entry():
    no_cli = {
        name for name in PROTOCOLS if name not in ("generic", "raw")
        and driver_type_for(name) != "text-cli"
    }
    assert no_cli <= set(OWN_LINE_STARTS)


def test_the_firmware_with_no_identifiable_text_has_an_explicit_empty_entry():
    assert {name for name, starts in OWN_LINE_STARTS.items() if not starts} == {
        "nrf-bluenullifier2"
    }
