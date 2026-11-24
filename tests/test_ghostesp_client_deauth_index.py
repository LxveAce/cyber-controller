"""GhostESP "Deauth Client" selects the access point by the access point's own list position.

`select -a <n>` addresses GhostESP's AP list. The station list has its own numbering, so a
station's `[n]` handed to `select -a` picks whichever AP happens to sit at that position and the
deauth lands on the wrong network. The parser reports the position of the station's AP instead,
and reports nothing when it has not seen that AP, so the action is not offered on a guess.
"""
from __future__ import annotations

import types

from src.core.action_resolver import ActionResolver
from src.core.cross_comm import TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.target import Target, TargetType
from src.protocols.ghost_esp import GhostESPProtocol

AP_BSSID = "B4:BF:E9:11:19:AD"


def _ap(index, bssid=AP_BSSID, ssid="HomeNet"):
    return [f"[{index}] SSID: {ssid},", f"BSSID: {bssid},", "RSSI: -21,", "Channel: 1,"]


def _station(index, mac="AA:BB:CC:DD:EE:F0", ap_bssid=AP_BSSID):
    return [f"[{index}] Station MAC: {mac},", "Station Vendor: Apple,", "Associated AP: HomeNet,",
            f"AP BSSID: {ap_bssid},", "AP Vendor: Espressif"]


def _parse(proto, lines):
    events = [proto.parse_line(line) for line in lines]
    return [event for event in events if event is not None]


def _client_actions(event, port="COM4"):
    target = TargetIngestor._event_to_target(event, port)
    device = types.SimpleNamespace(port=port, firmware="ghost-esp", name="ghost-esp")
    manager = types.SimpleNamespace(list_connected=lambda: [device])
    return ActionResolver(manager).resolve(target).get(port, [])


def test_client_deauth_builds_its_command_from_the_access_point_index():
    proto = GhostESPProtocol()
    _parse(proto, _ap(0, bssid="00:11:22:33:44:55", ssid="Other") + _ap(3))
    client = _parse(proto, _station(0))[-1]

    assert client.event_type == "client_found"
    assert client.data["index"] == 3
    assert client.data["station_index"] == 0
    deauth = next(a for a in _client_actions(client) if a.name == "Deauth Client")
    assert deauth.pre_commands == ["select -a 3"]
    assert deauth.command_template == "attack -d"


def test_no_client_deauth_is_offered_when_the_access_point_is_not_in_the_list():
    proto = GhostESPProtocol()
    client = _parse(proto, _station(2))[-1]

    assert "index" not in client.data
    assert client.data["station_index"] == 2
    assert all(a.name != "Deauth Client" for a in _client_actions(client))


def test_the_access_point_is_matched_whatever_the_letter_case():
    proto = GhostESPProtocol()
    _parse(proto, _ap(1))
    client = _parse(proto, _station(0, ap_bssid=AP_BSSID.lower()))[-1]
    assert client.data["index"] == 1


def test_single_line_scan_results_give_no_position():
    # The one-line form holds no number of the board's list, so its access point has no place a
    # station could be selected through.
    proto = GhostESPProtocol()
    _parse(proto, [
        "SSID: First | BSSID: 00:11:22:33:44:55 | CH: 1 | RSSI: -40",
        f"SSID: HomeNet | BSSID: {AP_BSSID} | CH: 6 | RSSI: -40",
    ])
    client = _parse(proto, _station(0))[-1]
    assert "index" not in client.data
    assert all(a.name != "Deauth Client" for a in _client_actions(client))


def test_clearing_the_access_point_list_forgets_the_positions():
    proto = GhostESPProtocol()
    _parse(proto, _ap(3))
    proto.reset_scan_index()
    client = _parse(proto, _station(0))[-1]
    assert "index" not in client.data


def test_a_cleared_access_point_list_withdraws_the_index_from_known_clients():
    # The pool keeps clients seen before the clear. Their index pointed into the old AP list.
    pool = TargetPool()
    client = Target(mac="aa:bb:cc:dd:ee:f0", target_type=TargetType.CLIENT,
                    device_source="COM4", extra={"index": 3})
    pool.add(client)
    ingestor = TargetIngestor(pool)
    ingestor._parsers["COM4"] = GhostESPProtocol()

    ingestor.note_command_sent("COM4", "clearlist -a")
    assert "index" not in pool.get(client.key).extra
