import struct
from threading import Event, current_thread
from types import SimpleNamespace

import pytest

from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.hostradio import service, wifi_inventory, wifi_sweep


ADAPTER = {"interface": "wifi0", "bands": ["2.4", "6"], "external": False}
NMCLI = r"02\:ab\:00\:00\:00\:01:Lab\: East:1:5955 MHz:80:WPA2 WPA3"


def test_inventory_reads_stay_cached_until_an_explicit_refresh(monkeypatch):
    host = service.build(SimpleNamespace())
    answers = iter([[], [dict(ADAPTER, bands=["6"])]])
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: next(answers))

    assert host.adapters() == []
    assert host.status()["adapters_checked"] is False
    assert host.adapters(refresh=True) == []
    assert host.status()["adapters_checked"] is True
    assert host.adapters() == []

    found = host.adapters(refresh=True)
    found[0]["interface"] = "changed"
    cached = host.adapters()
    cached[0]["bands"].append("5")
    assert host.adapters() == [dict(ADAPTER, bands=["6"])]
    assert host.status()["adapters_checked"] is True


def test_drive_tracks_inventory_changes_on_refresh(monkeypatch):
    host = service.build(SimpleNamespace())
    usb = dict(ADAPTER, interface="usb1", external=True)
    answers = iter([[ADAPTER], [usb]])
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: next(answers))
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", lambda self: [])
    try:
        assert host.start("drive", {})["selected"] == ["wifi0"]
        assert host.adapters() == [ADAPTER]
        assert host.adapters(refresh=True) == [usb]
        assert host.status()["selected"] == ["usb1"]
    finally:
        host.stop()
    assert host.adapters() == [usb]
    assert not host.status()["running"]


def test_inventory_reports_only_enabled_bands_and_radio_state():
    assert wifi_inventory.parse_phy("""
        * monitor
        * 2412 MHz [1] (20.0 dBm)
        * 5180 MHz [36] (disabled)
        * 5955 MHz [1] (20.0 dBm)
    """) == (["2.4", "6"], True)
    adapter, = wifi_inventory.parse_interfaces("""
        Name : Wi-Fi
        Description : USB Wireless
        GUID : {abc}
        Radio status : Hardware On
                       Software Off
    """, "Interface name: Wi-Fi\nRadio types supported : 802.11g 802.11ac")
    assert adapter["bands"] == ["2.4", "5"]
    assert adapter["external"] and adapter["guid"] == "abc" and adapter["reason"]


def test_windows_native_signal_and_security():
    ies = bytes.fromhex("30 12 0100 000fac04 0100 000fac04 0100 000fac08")
    data = bytearray(8 + 360 + len(ies))
    struct.pack_into("<III3s", data, 0, len(data), 1, 3, b"Lab")
    struct.pack_into("6s", data, 8 + 40, bytes.fromhex("02ab00000001"))
    struct.pack_into("<i", data, 8 + 56, -51)
    struct.pack_into("<H2xI", data, 8 + 88, 0x11, 5955000)
    struct.pack_into("<II", data, 8 + 352, 360, len(ies))
    data[368:] = ies
    batch = wifi_sweep._Batch("Wi-Fi", 5, {})
    wifi_sweep._wlan(batch, data)
    row, = batch.rows
    assert (row.name_hex, row.auth, row.rssi) == ("4c6162", "[RSN-SAE-CCMP][ESS]", -51)
    assert (row.channel, row.band, row.rssi_estimated) == (1, "6", False)
    with pytest.raises(wifi_sweep.ScanError):
        wifi_sweep._wlan(batch, data[:100])


def test_windows_fallback_keeps_band_uncertainty(monkeypatch):
    def read(self, method):
        if method == "wlanapi":
            raise wifi_sweep.ScanError("Scan denied")
        return """SSID 1 : Lab
            Authentication : WPA2-Personal
            BSSID 1 : 02:ab:00:00:00:01
                Signal : 60%
                Band : 2.4 GHz
                Channel : 1
            BSSID 2 : 02:ab:00:00:00:02
                Signal : 70%
                Channel : 1"""

    monkeypatch.setattr(wifi_sweep, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(wifi_sweep.Scanner, "_read", read)
    scanner = wifi_sweep.Scanner(ADAPTER, Event())
    known, unknown = scanner.sweep()
    assert scanner.method == "netsh" and "denied" in scanner.fallback
    assert (known.frequency_mhz, known.rssi, known.rssi_estimated) == (2412, -70, True)
    assert unknown.frequency_mhz is None and unknown.band == ""


def test_linux_fallback_drops_expired_and_duplicate_readings(monkeypatch):
    def read(self, method):
        if method == "nmcli":
            raise wifi_sweep.ScanError("Program unavailable")
        return r"""BSS 02:ab:00:00:00:01(on wifi0)
            last seen: 100.5s [boottime]
            last seen: 12 ms ago
            freq: 5955
            signal: -47.00 dBm
            SSID: Lab\x20East
            DS Parameter set: channel 11
            RSN:
                * Pairwise ciphers: CCMP TKIP
                * Authentication suites: PSK SAE
BSS 02:ab:00:00:00:02(on wifi0)
            freq: 2412
            signal: -55.00 dBm
            last seen: 60000 ms ago"""

    monkeypatch.setattr(wifi_sweep, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(wifi_sweep.Scanner, "_read", read)
    scanner = wifi_sweep.Scanner(ADAPTER, Event())
    row, = scanner.sweep()
    assert (row.name, row.channel, row.band, row.rssi) == ("Lab East", 1, "6", -47)
    assert row.auth == "[WPA2-PSK-CCMP+TKIP][RSN-SAE-CCMP+TKIP][ESS]"
    assert scanner.stale == 1 and scanner.sweep() == [] and scanner.stale == 2


def test_selected_adapter_publishes_once_and_reports_missing_sources(monkeypatch):
    def capture(argv, *, whole):
        assert argv[0] == "nmcli" and argv[argv.index("ifname") + 1] == "wifi0"
        assert 0 < whole <= 12
        return SimpleNamespace(code=0, stdout=NMCLI)

    ctx = SimpleNamespace(hub=FieldHub(), service=lambda key: None)
    host = service.build(ctx)
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: [ADAPTER])
    monkeypatch.setattr(wifi_sweep, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(wifi_sweep, "shutil", SimpleNamespace(which=lambda name: name))
    monkeypatch.setattr(wifi_sweep.tool_process, "capture", capture)
    rows = []
    ctx.hub.subscribe("observation", rows.append)
    assert host.sweep_now("missing")["reason"]
    assert host.adapters() == [ADAPTER]
    with pytest.raises(wifi_sweep.ScanError):
        wifi_sweep.sweep_once("missing")
    assert "not built" in host.start(None, {"wifi": False, "ble": True})["reason"]
    result = host.sweep_now("wifi0")
    assert result["count"] == 1 and result["method"] == "nmcli"
    assert result["freshness"] == "unknown"
    row, = rows
    assert Observation.from_json(row.to_json()) == row
    assert row.name == "Lab: East" and row.address == "02:AB:00:00:00:01"
    assert (row.frequency_mhz, row.rssi, row.rssi_estimated) == (5955, -60, True)


def test_stopping_a_drive_prevents_late_delivery(monkeypatch):
    started = Event()
    workers = []
    rows = []
    ctx = SimpleNamespace(hub=FieldHub())
    ctx.hub.subscribe("observation", rows.append)
    host = service.build(ctx)
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: [ADAPTER])

    def sweep(self):
        batch = wifi_sweep._Batch("wifi0", 5, {})
        wifi_sweep._nmcli(batch, NMCLI)
        workers.append(current_thread())
        started.set()
        self.stop.wait(3)
        return batch.rows

    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", sweep)
    try:
        state = host.start("drive", {"wifi_adapters": "external"})
        assert state["active"] and state["selected"] == ["wifi0"] and state["fallback"]
        assert started.wait(2)
        assert host.start("other", {})["session_id"] == "drive"
        assert not host.sweep_now("wifi0")["ok"]
    finally:
        host.close()
    workers[0].join(2)
    assert not workers[0].is_alive() and not rows and not host.status()["running"]


def test_deep_scan_gets_all_adapters_and_reserves_only_live_radios(monkeypatch):
    adapters = [
        ADAPTER,
        dict(ADAPTER, interface="usb1", phy="phy1", external=True),
        dict(ADAPTER, interface="alias1", phy="phy1", external=True),
        dict(ADAPTER, interface="usb2", phy="phy2", external=True),
    ]
    calls = []
    deep = SimpleNamespace(
        status=lambda: {"running": False},
        start=lambda plan, inventory: calls.append((plan, inventory)) or {
            "ok": True, "running": True,
            "listeners": [{"original": "usb1", "interface": "mon1"},
                          {"interface": "usb2", "error": "Unavailable"}],
        },
        readers=list,
        stop=lambda run: calls.append("stop"),
    )
    host = service.build(SimpleNamespace(service=lambda key: deep))
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: adapters)
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", lambda self: [])
    try:
        state = host.start("drive", {"deep_scan": True, "deep_scan_plan": "flock"})
        assert calls == [("flock", adapters)]
        assert state["selected"] == ["wifi0", "usb2"]
        assert not host.sweep_now("alias1")["ok"]
    finally:
        host.close()
    assert calls[-1] == "stop"


@pytest.mark.parametrize("already_running", [False, True])
def test_listener_conflict_stops_only_new_services(monkeypatch, already_running):
    calls = []
    status = {"ok": True, "running": True, "listeners": [{"interface": "usb1"}]}
    deep = SimpleNamespace(
        status=lambda: status if already_running else {"running": False},
        start=lambda plan, inventory: calls.append("start") or status,
        readers=list,
        stop=lambda run: calls.append("stop"),
    )
    host = service.build(SimpleNamespace(service=lambda key: deep))
    adapters = [ADAPTER, dict(ADAPTER, interface="usb1", external=True)]
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: adapters)
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", lambda self: [])
    try:
        state = host.start("drive", {"deep_scan": True, "wifi_adapters": ["usb1"]})
        assert not state["ok"] and state["reason"]
        assert not host.status()["running"]
    finally:
        host.close()
    assert calls == ([] if already_running else ["start", "stop"])
