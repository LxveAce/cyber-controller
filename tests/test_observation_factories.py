import ast
import inspect
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from src.core.field.geo import Fix, FixHistory
from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef
from src.core.hostradio import deepscan, wifi_sweep
from src.core.qmnode.feed import NodeFeed
from src.core.qmnode.wire import BleSeen, Relayed, WifiSeen
from src.ui.web.workspace.handlers import input_roles, parity_alert_policy

MAC = "02:00:00:00:00:0A"


def _assert_site_json(obs, expected):
    assert json.dumps(obs.to_json(), sort_keys=True) == json.dumps(expected, sort_keys=True)


def test_site_json(monkeypatch):
    monkeypatch.setattr(deepscan.time, "time", lambda: 100.0)
    monkeypatch.setattr(input_roles, "time", lambda: 100.0)
    radiotap = bytes.fromhex("0000080000000000")
    beacon = b"\x80" + bytes(23) + bytes(12)
    line = "\t".join(("99", "0x08", "FF:FF:FF:FF:FF:FF", MAC, MAC.lower(), "2437", "-45",
                      "Lab", "0", (radiotap + beacon).hex()))
    frame, stamp = deepscan._parse_line(line, "wifi0")
    assert frame["source"].air is True
    deep = deepscan._observation(frame, stamp)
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

    _assert_site_json(deep, {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Lab",
        "name_hex": None, "auth": "[ESS]", "auth_raw": None, "channel": 6, "frequency_mhz": 2437,
        "band": "2.4", "rssi": -45, "rssi_estimated": False, "flags": None, "mfgr_id": None,
        "rcois": "", "heard_at": 99.0, "received_at": 100.0, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "deepscan", "id": "wifi0", "via": "", "hops": None, "air": True},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    })
    _assert_site_json(sweep, {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Lab",
        "name_hex": "4c6162", "auth": "WPA2", "auth_raw": None, "channel": 36,
        "frequency_mhz": 5180, "band": "5", "rssi": -60, "rssi_estimated": True, "flags": 4,
        "mfgr_id": None, "rcois": "", "heard_at": 98.0, "received_at": 100.0, "lat": None,
        "lon": None, "alt_m": None, "accuracy_m": None,
        "source": {"family": "host_wifi", "id": "wifi0", "via": "", "hops": None, "air": True},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    })
    _assert_site_json(node_wifi, {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Lab",
        "name_hex": "4c6162", "auth": "[WPA2-PSK-CCMP][WPS][ESS]",
        "auth_raw": {"auth": 3, "pairwise": 4, "group": 4}, "channel": 6, "frequency_mhz": 2437,
        "band": "2.4", "rssi": -48, "rssi_estimated": False, "flags": 2, "mfgr_id": None,
        "rcois": "", "heard_at": 99.5, "received_at": 100.0, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "qm_node", "id": "aabbccddeeff", "via": "",
                   "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    })
    _assert_site_json(node_ble, {
        "kind": "ble", "address": "02:00:00:00:00:0A", "address_type": "random", "name": "Tag",
        "name_hex": "546167", "auth": "Misc [LE]", "auth_raw": None, "channel": None,
        "frequency_mhz": None, "band": "", "rssi": -63, "rssi_estimated": False, "flags": 1,
        "mfgr_id": 76, "rcois": "", "heard_at": 99.75, "received_at": 100.0, "lat": None,
        "lon": None, "alt_m": None, "accuracy_m": None,
        "source": {"family": "qm_node", "id": "aabbccddeeff", "via": "",
                   "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    })
    _assert_site_json(sample, {
        "kind": "wifi", "address": "02:00:00:00:00:0A", "address_type": "", "name": "Sample 10",
        "name_hex": None, "auth": "", "auth_raw": None, "channel": 6, "frequency_mhz": 2437,
        "band": "2.4", "rssi": -42, "rssi_estimated": False, "flags": None, "mfgr_id": None,
        "rcois": "", "heard_at": 97.0, "received_at": 100.0, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "deepscan", "id": "synthetic", "via": "", "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    })
    _assert_site_json(example, {
        "kind": "ble", "address": "C2:00:00:00:00:01", "address_type": "random",
        "name": "Axon example", "name_hex": None, "auth": "", "auth_raw": None, "channel": None,
        "frequency_mhz": None, "band": "", "rssi": -68, "rssi_estimated": False, "flags": None,
        "mfgr_id": 845, "rcois": "", "heard_at": 100, "received_at": 100, "lat": None, "lon": None,
        "alt_m": None, "accuracy_m": None,
        "source": {"family": "import", "id": "example", "via": "", "hops": None, "air": False},
        "session_id": None, "seq": None, "advertisement_hex": None, "label": None,
    })


def test_relayed_ble_keeps_hops_and_position():
    positions = FixHistory()
    positions.add(Fix(
        time_utc=99.75, lat=12.5, lon=-42.0, alt_m=8.0, speed_mps=None, track_deg=None,
        hdop=None, accuracy_m=6.5, quality="3d", satellites=7, source="gpsd", sure=True,
    ))
    hub = Mock()
    feed = NodeFeed(hub, positions)
    relay = SourceRef("qm_node", "112233445566", hops=2)
    ble = BleSeen(2, 250, MAC, 1, -63, 1, 76, "Tag")
    feed.on_record(relay, Relayed("aabbccddeeff", ble), 100.0)
    obs = hub.publish.call_args.args[1]
    assert obs.source.hops == 2
    assert (obs.lat, obs.lon, obs.alt_m, obs.accuracy_m) == (12.5, -42.0, 8.0, 56.5)


def test_factory_parameters():
    assert tuple(inspect.signature(Observation.wifi).parameters) == (
        "address", "name", "security", "channel", "frequency_mhz", "band", "rssi", "heard_at",
        "received_at", "source", "name_hex", "auth_raw", "rssi_estimated", "flags", "lat", "lon",
        "alt_m", "accuracy_m",
    )
    assert tuple(inspect.signature(Observation.ble).parameters) == (
        "address", "address_type", "name", "rssi", "heard_at", "received_at", "source", "auth",
        "name_hex", "mfgr_id", "flags", "lat", "lon", "alt_m", "accuracy_m",
    )


def test_wifi_fields():
    source = SourceRef("board", "COM9", via="", hops=None, air=False)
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
    source = SourceRef("board", "COM9", via="", hops=None, air=False)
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


def test_ble_without_manufacturer():
    obs = Observation.ble(
        address=MAC, address_type="random", name="Tag", rssi=-63,
        heard_at=90.0, received_at=91.0, source=SourceRef("board", "COM9"),
    )
    assert obs.mfgr_id is None


def _full_observation():
    return Observation(
        kind="ble", address=MAC, address_type="random", name="Lab", name_hex="4c6162",
        auth="WPA2", auth_raw={"auth": 3, "pairwise": 4, "group": 4}, channel=6,
        frequency_mhz=2437, band="2.4", rssi=-50, rssi_estimated=True, flags=4, mfgr_id=76,
        rcois="5a03ba", heard_at=90.0, received_at=91.0, lat=5.0, lon=6.0, alt_m=7.0,
        accuracy_m=8.0, source=SourceRef("qm_node", "aa", via="bb", hops=2, air=True),
        session_id="before", seq=3, advertisement_hex="0201", label="ble:1",
    )


def test_placed_changes_only_position():
    obs = _full_observation()
    original = obs.to_json()
    placed = obs.placed(lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0)
    assert placed.to_json() == dict(original, lat=1.0, lon=2.0, alt_m=3.0, accuracy_m=4.0)
    assert obs.to_json() == original


def test_kept_as_changes_only_row_identity():
    obs = _full_observation()
    original = obs.to_json()
    kept = obs.kept_as(session_id="drive", seq=7)
    assert kept.to_json() == dict(original, session_id="drive", seq=7)
    assert obs.to_json() == original


def test_source_defaults():
    assert SourceRef("board", "COM9") == SourceRef("board", "COM9", via="", hops=None, air=False)


def test_security_preserves_auth():
    obs = replace(parity_alert_policy._EXAMPLE, auth=" wpa2 ")
    assert obs.security.text == " wpa2 "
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
