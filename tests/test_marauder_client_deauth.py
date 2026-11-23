"""A client record has no index. If its access point is absent from the board's list, the app must
never guess a number.
"""

from __future__ import annotations

import types

from src.core.action_resolver import ActionResolver
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol
from tests.marauder_lines import start_scanall


def _resolve(port: str, target):
    dev = types.SimpleNamespace(port=port, firmware="marauder", name="marauder")
    dm = types.SimpleNamespace(list_connected=lambda: [dev])
    return ActionResolver(dm).resolve(target)


def test_client_deauth_offered_after_ap_seen():
    proto = start_scanall(get_protocol("marauder"))
    proto.parse_line("AP: HomeNet BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -40")
    ev = proto.parse_line("Client: 11:22:33:44:55:66 AP: AA:BB:CC:DD:EE:FF")
    t = TargetIngestor._event_to_target(ev, "COM3")
    assert t.extra.get("index") == 0
    actions = _resolve("COM3", t)["COM3"]
    deauth = next(a for a in actions if a.name == "Deauth Client's AP")
    assert deauth.pre_commands == ["select -a 0"]


def test_client_deauth_dropped_when_ap_unseen():
    proto = get_protocol("marauder")
    # Client whose AP was never scanned -> no index -> action dropped, not fired on a guessed AP.
    ev = proto.parse_line("Client: 99:88:77:66:55:44 AP: 12:34:56:78:9A:BC")
    t = TargetIngestor._event_to_target(ev, "COM3")
    assert "index" not in t.extra
    names = [a.name for a in _resolve("COM3", t).get("COM3", [])]
    assert "Deauth Client's AP" not in names
    assert "Track Client" in names
