"""Malformed numeric fields in untrusted serial text must never interrupt the reader."""

from __future__ import annotations

import pytest

from src.protocols.base import ParsedEvent
from src.protocols.events import Event
from src.protocols.ghost_esp import GhostESPProtocol
from src.protocols.flipper import FlipperProtocol, Lookalike


_MALFORMED_GPS = [
    "GPS: Lat=1.2.3 Lon=0",   # multi-dot
    "GPS: Lat=. Lon=.",       # dot only
    "GPS: Lat=- Lon=-",       # sign only
    "GPS: Lat=1-2 Lon=3",     # embedded sign
]


@pytest.mark.parametrize("line", _MALFORMED_GPS)
def test_malformed_gps_does_not_raise(line: str) -> None:
    ev = GhostESPProtocol().parse_line(line)
    assert isinstance(ev, Event)
    # A malformed coordinate can be displayed as text but cannot establish a GPS fix.
    assert ev.event_type != "gps_fix"
    assert ev.event_type == "info"


def test_valid_gps_still_parses_to_floats() -> None:
    ev = GhostESPProtocol().parse_line("GPS: Lat=37.7749 Lon=-122.4194")
    assert isinstance(ev, Event)
    assert ev.event_type == "gps_fix"
    assert ev.data == {"lat": 37.7749, "lon": -122.4194}


_SUBGHZ_BASE = "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92 MHz | RSSI: "

_MALFORMED_RSSI = ["1.2.3", ".", "-."]


@pytest.mark.parametrize("rssi", _MALFORMED_RSSI)
def test_malformed_subghz_rssi_does_not_raise(rssi: str) -> None:
    ev = FlipperProtocol().parse_line(_SUBGHZ_BASE + rssi)
    assert isinstance(ev, Lookalike)
    # The parser reads no number from the line, so none can fail to convert.
    assert ev.event_type == "info" and ev.data["looks_like"] == "subghz"
    assert "rssi" not in ev.data
