import ast
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef
from src.core.hostradio import deepscan, wifi_sweep
from src.core.qmnode.feed import NodeFeed
from src.core.qmnode.wire import BleSeen, WifiSeen
from src.ui.web.workspace.handlers import input_roles, parity_alert_policy

MAC = "02:00:00:00:00:0A"


def test_site_json(monkeypatch):
    monkeypatch.setattr(deepscan.time, "time", lambda: 100.0)
    monkeypatch.setattr(input_roles, "time", lambda: 100.0)
    frame = {
        "subtype": 0x80, "addr3": MAC.lower(), "ssid": "Lab", "capability": 0, "ies": b"",
        "channel": 6, "freq_mhz": 2437, "rssi": -45,
        "source": SourceRef("deepscan", "wifi0", "", None, True),
    }
    deep = deepscan._observation(frame, 99.0)
    batch = wifi_sweep._Batch("wifi0", 10, {})
    batch.add(MAC, b"Lab", "WPA2", mhz=5180, quality=80, age=2, flags=4)
    hub = Mock()
    feed = NodeFeed(hub, None)
    wifi = WifiSeen(1, 500, MAC, -48, 6, 2437, 3, 4, 4, 2, "Lab")
    ble = BleSeen(2, 250, MAC, 1, -63, 1, 76, "Tag")
    feed.on_record("aabbccddeeff", wifi, 100.0)
    feed.on_record("aabbccddeeff", ble, 100.0)
    node_wifi, node_ble = (call.args[1] for call in hub.publish.call_args_list)
    sample = input_roles._observation("beacon 97 10 2437 -42")
    sweep = batch.rows[0]
    example = parity_alert_policy._EXAMPLE

    assert deep.to_json() == {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Lab",
        "name_hex": None, "auth": "[ESS]", "auth_raw": None, "channel": 6, "frequency_mhz": 2437,
        "band": "2.4", "rssi": -45, "rssi_estimated": False, "flags": None, "mfgr_id": None,
        "rcois": "", "heard_at": 99.0, "received_at": 100.0, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "deepscan", "id": "wifi0", "via": "", "hops": None, "air": True},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    }
    assert sweep.to_json() == {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Lab",
        "name_hex": "4c6162", "auth": "WPA2", "auth_raw": None, "channel": 36,
        "frequency_mhz": 5180, "band": "5", "rssi": -60, "rssi_estimated": True, "flags": 4,
        "mfgr_id": None, "rcois": "", "heard_at": 98.0, "received_at": 100.0, "lat": None,
        "lon": None, "alt_m": None, "accuracy_m": None,
        "source": {"family": "host_wifi", "id": "wifi0", "via": "", "hops": None, "air": True},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    }
    assert node_wifi.to_json() == {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Lab",
        "name_hex": "4c6162", "auth": "[WPA2-PSK-CCMP][WPS][ESS]",
        "auth_raw": {"auth": 3, "pairwise": 4, "group": 4}, "channel": 6, "frequency_mhz": 2437,
        "band": "2.4", "rssi": -48, "rssi_estimated": False, "flags": 2, "mfgr_id": None,
        "rcois": "", "heard_at": 99.5, "received_at": 100.0, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "qm_node", "id": "aabbccddeeff", "via": "", "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    }
    assert node_ble.to_json() == {
        "kind": "ble", "address": "02:00:00:00:00:0A", "address_type": "random", "name": "Tag",
        "name_hex": "546167", "auth": "Misc [LE]", "auth_raw": None, "channel": None,
        "frequency_mhz": None, "band": "", "rssi": -63, "rssi_estimated": False, "flags": 1,
        "mfgr_id": 76, "rcois": "", "heard_at": 99.75, "received_at": 100.0, "lat": None,
        "lon": None, "alt_m": None, "accuracy_m": None,
        "source": {"family": "qm_node", "id": "aabbccddeeff", "via": "", "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    }
    assert sample.to_json() == {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Sample 10",
        "name_hex": None, "auth": "", "auth_raw": None, "channel": 6, "frequency_mhz": 2437,
        "band": "2.4", "rssi": -42, "rssi_estimated": False, "flags": None, "mfgr_id": None,
        "rcois": "", "heard_at": 97.0, "received_at": 100.0, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "deepscan", "id": "synthetic", "via": "", "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    }
    assert example.to_json() == {
        "kind": "ble", "address": "C2:00:00:00:00:01", "address_type": "random",
        "name": "Axon example", "name_hex": None, "auth": "", "auth_raw": None, "channel": None,
        "frequency_mhz": None, "band": "", "rssi": -68, "rssi_estimated": False, "flags": None,
        "mfgr_id": 845, "rcois": "", "heard_at": 100, "received_at": 100, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "import", "id": "example", "via": "", "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    }


def test_wifi_fields():
    source = SourceRef("board", "COM9", "", None, False)
    raw = {"auth": 3, "pairwise": 4, "group": 4}
    obs = Observation.wifi(
        address=MAC, name="Lab", name_hex="4c6162", security=SecurityLabel.of(" WPA2 "),
        auth_raw=raw, channel=6, frequency_mhz=2437, band="2.4", rssi=-50, rssi_estimated=True,
        flags=4, heard_at=90.0, received_at=91.0, source=source,
        lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0,
    )
    assert obs == Observation(
        kind="wifi", address=MAC, address_type="", name="Lab", name_hex="4c6162",
        auth=" WPA2 ", auth_raw=raw, channel=6, frequency_mhz=2437, band="2.4", rssi=-50,
        rssi_estimated=True, flags=4, mfgr_id=None, rcois="", heard_at=90.0, received_at=91.0,
        lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0, source=source,
        session_id=None, seq=None, advertisement_hex=None, label=None,
    )


def test_ble_fields():
    source = SourceRef("board", "COM9", "", None, False)
    obs = Observation.ble(
        address=None, address_type="public", name="Tag", name_hex="546167", auth="Misc [LE]",
        rssi=None, flags=1, mfgr_id=76, heard_at=90.0, received_at=91.0, source=source,
        lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0,
    )
    assert obs == Observation(
        kind="ble", address=None, address_type="public", name="Tag", name_hex="546167",
        auth="Misc [LE]", auth_raw=None, channel=None, frequency_mhz=None, band="", rssi=None,
        rssi_estimated=False, flags=1, mfgr_id=76, rcois="", heard_at=90.0, received_at=91.0,
        lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0, source=source,
        session_id=None, seq=None, advertisement_hex=None, label=None,
    )


def test_placed_changes_only_position():
    obs = parity_alert_policy._EXAMPLE
    original = obs.to_json()
    placed = obs.placed(lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0)
    assert placed.to_json() == dict(original, lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0)
    assert obs.to_json() == original


def test_kept_as_changes_only_row_identity():
    obs = parity_alert_policy._EXAMPLE
    original = obs.to_json()
    kept = obs.kept_as(session_id="drive", seq=7)
    assert kept.to_json() == dict(original, session_id="drive", seq=7)
    assert obs.to_json() == original


def test_source_defaults():
    assert SourceRef("board", "COM9") == SourceRef("board", "COM9", "", None, False)


def test_security_preserves_auth():
    obs = replace(parity_alert_policy._EXAMPLE, auth=" WPA2 ")
    assert obs.security == SecurityLabel.of(obs.auth)


def test_only_observation_module_calls_constructor():
    src = Path(__file__).resolve().parents[1] / "src"
    calls = []
    for path in sorted(src.rglob("*.py")):
        if path == src / "core/field/observation.py":
            continue
        code = path.read_bytes()
        if b"Observation" not in code:
            continue
        for node in ast.walk(ast.parse(code)):
            if not isinstance(node, ast.Call):
                continue
            match node.func:
                case ast.Name(id="Observation") | ast.Attribute(attr="Observation"):
                    calls.append(f"{path.relative_to(src).as_posix()}:{node.lineno}")
    assert not calls, calls
