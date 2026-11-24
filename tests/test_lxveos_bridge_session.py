"""A single parser sees the whole synthetic session. Interleaved prompts and blank lines must leave
partial records intact. Fixtures follow EVENT-PROTOCOL.md and lxveos_cli.c.
"""
from __future__ import annotations

from types import SimpleNamespace

from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

_SESSION = [
    # Status is available before the bridge starts.
    "LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
    "panel=none caps=0x007 ops=12/3/6 heap=184988 arm=safe tx=1",
    "lxveos>",
    "LXVEOS/1 bridge state=on",
    "LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2",
    "LXVEOS/1 ap bssid=aa:bb:cc:dd:ee:ff ssid= ch=1 rssi=-70 auth=open",
    "LXVEOS/1 done of=scan n=2",
    "LXVEOS/1 sta mac=aa:bb:cc:00:11:22 ap=de:ad:be:ef:00:01 rssi=-58 frames=42 essid=4d794e6574",
    "LXVEOS/1 done of=stations n=1",
    "LXVEOS/1 ble addr=66:55:44:33:22:11 type=random rssi=-55 name=4d79 company=76 tracker=1",
    "LXVEOS/1 done of=blescan n=1",
    "LXVEOS/1 hs kind=pmkid line=WPA*01*0102030405060708090a0b0c0d0e0f10"
    "*deadbeef0001*aabbcc001122*4d794e6574***",
    "LXVEOS/1 alert kind=deauth bssid=de:ad:be:ef:00:01 count=27 deauth=20 disassoc=7",
    "LXVEOS/1 alert kind=watch mac=de:ad:be:ef:00:01 rssi=-42 band=wifi",
    "LXVEOS/1 snapshot aps=2 open=1 wps=0 bles=1 trackers=1",
    "LXVEOS/1 arm state=pending token=123456789 window=30",
    "LXVEOS/1 arm state=armed",
    "LXVEOS/1 arm state=safe",
]


def _run(lines):
    p = LxveOSProtocol()
    return [ev for ln in lines if (ev := p.parse_line(ln)) is not None]


def test_full_bridge_session_event_stream():
    events = _run(_SESSION)
    types = [ev.event_type for ev in events]
    assert types == [
        "device_info",
        "status",            # prompt (readiness signal)
        "bridge_state",      # bridge on
        "ap_found", "ap_found", "batch_done",         # scan
        "client_found", "batch_done",                 # stations
        "ble_found", "batch_done",                    # blescan
        "handshake_captured",                         # capture
        "alert", "alert",                             # defend (deauth) + watch scan (watchlist hit)
        "snapshot",                                   # airspace
        "arm_state", "arm_state", "arm_state",        # arm -> armed -> safe
    ]


def test_session_identity_and_tx_capability():
    events = _run(_SESSION)
    ident = events[0]
    assert ident.event_type == "device_info"
    assert ident.data["board"] == "bare_esp32_headless"
    assert ident.data["caps_tokens"] == ["wifi", "ble", "bt_classic"]
    assert ident.data["arm"] == "safe" and ident.data["tx"] is True


def test_session_recon_payloads_decode():
    events = _run(_SESSION)
    by_type: dict[str, list] = {}
    for ev in events:
        by_type.setdefault(ev.event_type, []).append(ev)
    aps = by_type["ap_found"]
    assert aps[0].data["ssid"] == "MyNet" and aps[0].data["ch"] == 6
    assert aps[1].data["ssid"] == "" and aps[1].data["auth"] == "open"
    assert by_type["client_found"][0].data["ap"] == "de:ad:be:ef:00:01"
    assert by_type["ble_found"][0].data["tracker"] == 1
    hs = by_type["handshake_captured"][0]
    assert hs.data["line"].startswith("WPA*01*") and hs.data["essid"] == "MyNet"
    al = by_type["alert"][0]
    assert al.data["kind"] == "deauth" and al.data["count"] == 27 and al.data["deauth"] == 20


def test_session_arm_state_progression():
    # The lamp relies on the order of arm events.
    arms = [ev for ev in _run(_SESSION) if ev.event_type == "arm_state"]
    assert [a.data["state"] for a in arms] == ["pending", "armed", "safe"]
    assert arms[0].data["token"] == 123456789 and arms[0].data["window"] == 30


def test_events_before_bridge_on_are_still_parsed():
    # The dashboard polls even before the bridge starts.
    events = _run(_SESSION[:2])
    assert [ev.event_type for ev in events] == ["device_info", "status"]


class _FakeConn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def feed(self, line: str) -> None:
        for cb in list(self._cbs):
            cb(line)


class _FakeDM:
    def __init__(self, devices: dict) -> None:
        self._devices = devices

    def get_device(self, port: str):
        return self._devices.get(port)


class _CountingPool:
    def __init__(self) -> None:
        self.added: list = []

    def add(self, target) -> None:
        self.added.append(target)


def test_full_session_through_ingestor_updates_device_state(monkeypatch):
    """A reply can relax the gate only if the app sent the corresponding question."""
    from src.core.target_ingest import TargetIngestor
    from src.models.device import Device

    monkeypatch.setattr(lxveos, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(lxveos, "QUIET_S", 0.0)
    asked = {"LXVEOS/1 arm state=pending token=123456789 window=30": "arm",
             "LXVEOS/1 arm state=armed": "arm 123456789", "LXVEOS/1 arm state=safe": "disarm"}
    dev = Device(port="COM23", firmware="lxveos")
    pool = _CountingPool()
    ingest = TargetIngestor(pool=pool, devices=_FakeDM({"COM23": dev}))
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    for ln in _SESSION:
        if ln in asked:
            ingest.note_command_writing("COM23", asked[ln])
        conn.feed(ln)

    assert dev.runtime_capabilities == frozenset({"wifi", "ble", "bt_classic"})
    assert dev.telemetry["board"] == "bare_esp32_headless" and dev.telemetry["heap"] == 184988
    assert dev.arm_state == "safe"
    assert dev.alert_count == 2
    assert dev.last_alert["kind"] == "watch" and dev.last_alert["band"] == "wifi"
    assert len(pool.added) >= 3  # 2 APs + 1 client (BLE may also map, depending on target policy)
