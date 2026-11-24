"""GhostESP's one-line access point form is a whole line and carries no number.

`SSID: <ssid> | BSSID: <MAC> | CH: <c> | RSSI: <r>` is a form only an older GhostESP printed;
v2.2.2 prints none (its scans print the rows of ap_scan.c:147-151). The line holds no number of
the board's list, and a count kept by the app is no number the board knows, so `select -a` is
never offered for such a row. A name nearby can be any text, so the form counts only as a whole
line.
"""

from __future__ import annotations

import types

import pytest

from src.core.action_resolver import ActionResolver
from src.core.target_ingest import TargetIngestor
from src.protocols.ghost_esp import GhostESPProtocol

LINE = "SSID: CoffeeShop | BSSID: AA:BB:CC:DD:EE:FF | CH: 6 | RSSI: -40"


def test_the_whole_line_gives_an_access_point_with_no_number() -> None:
    ev = GhostESPProtocol().parse_line(LINE)
    assert ev is not None and ev.event_type == "ap_found"
    assert ev.data == {"ssid": "CoffeeShop", "bssid": "AA:BB:CC:DD:EE:FF", "channel": 6,
                       "rssi": -40}


@pytest.mark.parametrize("line", [
    "Probe Req: 11:22:33:44:55:66 -> ff:ff:ff:ff:ff:ff for "
    "SSID:x|BSSID:aa:bb:cc:dd:ee:ff|CH:1|RSSI:1",
    "x " + LINE,
    LINE + " x",
    LINE + "0|",
])
def test_the_form_inside_a_longer_line_gives_nothing(line: str) -> None:
    ev = GhostESPProtocol().parse_line(line)
    assert ev is None or ev.event_type != "ap_found"


def test_no_deauth_by_number_is_offered_for_it() -> None:
    target = TargetIngestor._event_to_target(GhostESPProtocol().parse_line(LINE), "COM4")
    assert "index" not in target.extra
    device = types.SimpleNamespace(port="COM4", firmware="ghost-esp", name="ghost-esp")
    manager = types.SimpleNamespace(list_connected=lambda: [device])
    actions = ActionResolver(manager).resolve(target).get("COM4", [])
    assert all(a.name != "Deauth AP" for a in actions)
    assert any(a.name == "Beacon Spam" for a in actions)


def test_a_station_of_such_an_access_point_gets_no_number() -> None:
    proto = GhostESPProtocol()
    proto.parse_line(LINE)
    lines = ["[0] Station MAC: 11:22:33:44:55:66,", "Station Vendor: Apple,",
             "Associated AP: CoffeeShop,", "AP BSSID: AA:BB:CC:DD:EE:FF,", "AP Vendor: Cisco"]
    client = [proto.parse_line(line) for line in lines][-1]
    assert client.event_type == "client_found"
    assert "index" not in client.data
