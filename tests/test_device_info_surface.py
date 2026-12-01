"""LxveOS reports radios in the status bitmask. The ingestor must carry those capabilities
through to the connected device even when the static map is empty.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol


@pytest.fixture
def still(monkeypatch):
    """Freeze the parser clock and skip the quiet interval."""
    monkeypatch.setattr(lxveos, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(lxveos, "QUIET_S", 0.0)

# Captured LxveOS 0.1.0-m0 output from bare_esp32_headless.
_STATUS = (
    "LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
    "panel=none caps=0x007 ops=12/3/6 ops_attach=2 heap=184988"
)
_INFO = [
    "fw    : LxveOS 0.1.0-m0", "board : bare_esp32_headless", "chip  : esp32", "ui    : headless",
]


def _status_data() -> dict:
    return LxveOSProtocol().parse_line(_STATUS).data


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


def test_apply_device_info_from_status_sets_runtime_caps_and_telemetry():
    dev = Device(port="COM23", firmware="lxveos")
    assert dev.runtime_capabilities == frozenset()
    assert dev.capabilities == frozenset()  # static lxveos map declares none (caps are runtime)

    changed = dev.apply_device_info(_status_data())
    assert changed is True
    assert dev.runtime_capabilities == frozenset({"wifi", "ble", "bt_classic"})
    assert dev.capabilities == frozenset({"wifi", "ble", "bt_classic"})
    assert dev.telemetry["fw"] == "0.1.0-m0"
    assert dev.telemetry["board"] == "bare_esp32_headless"
    assert dev.telemetry["chip"] == "esp32"
    assert dev.telemetry["ui"] == "headless"
    assert dev.telemetry["panel"] == "none"
    assert dev.telemetry["ops"] == {"ready": 12, "planned": 3, "attachable_unavailable": 6}
    assert dev.telemetry["ops_attach"] == 2
    assert dev.telemetry["heap"] == 184988
    assert dev.telemetry["proto_version"] == 1
    # The capability mask and tokens already drive the capability display.
    assert "caps" not in dev.telemetry and "caps_tokens" not in dev.telemetry


def test_capabilities_prefers_runtime_over_static():
    # A firmware WITH a non-empty static map, then a device_info arrives: the runtime-reported
    # set must win, so a device is described by what it actually said over the wire.
    dev = Device(port="COM4", firmware="marauder")
    assert dev.capabilities  # marauder declares static capabilities
    dev.apply_device_info({"caps_tokens": ["only_runtime"]})
    assert dev.capabilities == frozenset({"only_runtime"})


def test_apply_device_info_from_info_block_fills_identity_without_caps():
    # The 4-line info block carries identity but no caps= bitmask -> telemetry fills, runtime caps
    # untouched (a capability-less report must not clear an already-known set).
    p = LxveOSProtocol()
    for line in _INFO[:-1]:
        p.parse_line(line)
    ev = p.parse_line(_INFO[-1])  # closing `ui :` emits the device_info
    dev = Device(port="COM23", firmware="lxveos")
    dev.runtime_capabilities = frozenset({"wifi"})  # pretend a prior status set this
    changed = dev.apply_device_info(ev.data)
    assert changed is True
    assert dev.telemetry["board"] == "bare_esp32_headless" and dev.telemetry["fw"] == "0.1.0-m0"
    assert dev.runtime_capabilities == frozenset({"wifi"})  # not cleared by a caps-less info block


def test_apply_device_info_is_idempotent_and_rejects_non_dict():
    dev = Device(port="COM23", firmware="lxveos")
    assert dev.apply_device_info(_status_data()) is True
    assert dev.apply_device_info(_status_data()) is False   # nothing changed the second time
    assert dev.apply_device_info(None) is False             # tolerant of a non-dict
    assert dev.apply_device_info("nope") is False


def test_status_arm_field_corrects_stale_arm_state(still):
    # arm_state is set only by an explicit arm/disarm EVENT, so a firmware that disarms or reboots
    # WITHOUT a disarm event (watchdog, brown-out, auto-timeout) would leave CC stale-"armed". The
    # arm= of the status line corrects it when the board gives it in answer to the app's status.
    # A name another device chose can print a status line too (lxveos_cli.c:474), so one nobody
    # asked for lowers nothing.
    status = LxveOSProtocol()
    unasked = status.parse_line(_STATUS + " arm=safe tx=1").data
    status.note_command("status")
    safe = status.parse_line(_STATUS + " arm=safe tx=1").data
    status.note_command("status")
    armed = status.parse_line(_STATUS + " arm=armed tx=1").data
    dev = Device(port="COM23", firmware="lxveos")
    dev.apply_arm_state({"state": "armed"})
    dev.apply_device_info(unasked)
    assert dev.arm_state == "armed", "a status line nobody asked for lowers nothing"
    changed = dev.apply_device_info(safe)
    assert dev.arm_state == "safe", "status arm= must correct a stale armed state (TX-lockout)"
    assert changed is True
    # And a later status reporting arm=armed re-arms.
    dev.apply_device_info(armed)
    assert dev.arm_state == "armed"


def test_device_info_without_arm_field_never_clears_live_armed():
    # A status line without arm= must never clear a reported armed state.
    dev = Device(port="COM23", firmware="lxveos")
    dev.apply_arm_state({"state": "armed"})
    assert dev.apply_device_info(_status_data()) is True   # caps/telemetry change, arm untouched
    assert dev.arm_state == "armed"


def test_device_info_round_trips_through_dict():
    dev = Device(port="COM23", firmware="lxveos")
    dev.apply_device_info(_status_data())
    restored = Device.from_dict(dev.to_dict())
    assert restored.runtime_capabilities == frozenset({"wifi", "ble", "bt_classic"})
    assert restored.telemetry["heap"] == 184988
    assert restored.capabilities == frozenset({"wifi", "ble", "bt_classic"})


def test_apply_arm_state_transitions_and_never_clears_on_a_blank(still):
    # A firmware's arm/disarm lifecycle (real LXVEOS/1 arm lines, from the parser) drives the stored
    # arm_state; a malformed line carrying no state must leave the live state intact.
    p = LxveOSProtocol()
    p.note_command("arm status")
    dev = Device(port="COM23", firmware="lxveos")
    assert dev.arm_state == ""
    pending = p.parse_line("LXVEOS/1 arm state=pending token=428913 window=30").data
    assert dev.apply_arm_state(pending) is True
    assert dev.arm_state == "pending"
    assert dev.apply_arm_state(p.parse_line("LXVEOS/1 arm state=armed").data) is True
    assert dev.arm_state == "armed"
    assert dev.apply_arm_state(p.parse_line("LXVEOS/1 arm state=armed").data) is False  # idempotent
    p.note_command("disarm")
    assert dev.apply_arm_state(p.parse_line("LXVEOS/1 arm state=safe").data) is True
    assert dev.arm_state == "safe"
    # Malformed input must preserve the last known arm state.
    assert dev.apply_arm_state({"proto_version": 1}) is False and dev.arm_state == "safe"
    assert dev.apply_arm_state(None) is False and dev.arm_state == "safe"


def test_arm_state_round_trips_through_dict():
    dev = Device(port="COM23", firmware="lxveos")
    dev.apply_arm_state({"state": "armed"})
    restored = Device.from_dict(dev.to_dict())
    assert restored.arm_state == "armed"


def test_ingestor_routes_arm_state_to_the_ports_device(still):
    from src.core.target_ingest import TargetIngestor

    dev = Device(port="COM23", firmware="lxveos")
    ingest = TargetIngestor(pool=_NullPool(), devices=_FakeDM({"COM23": dev}))
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    conn.feed("LXVEOS/1 arm state=armed")  # a real arm line over the wire
    assert dev.arm_state == "armed"
    ingest.note_command_writing("COM23", "disarm")
    conn.feed("LXVEOS/1 arm state=safe")   # the board's answer to the disarm
    assert dev.arm_state == "safe"
    assert ingest is not None  # (an arm line is not a Target/capture; only the arm state changed)


def test_apply_alert_stores_latest_and_counts():
    p = LxveOSProtocol()
    dev = Device(port="COM23", firmware="lxveos")
    assert dev.alert_count == 0 and dev.last_alert == {}
    deauth = p.parse_line("LXVEOS/1 alert kind=deauth bssid=de:ad:be:ef:00:01 count=27").data
    assert dev.apply_alert(deauth)
    assert dev.alert_count == 1
    assert dev.last_alert["kind"] == "deauth" and dev.last_alert["count"] == 27
    watch = p.parse_line("LXVEOS/1 alert kind=watch mac=11:22:33:44:55:66 band=ble rssi=-70").data
    assert dev.apply_alert(watch)
    assert dev.alert_count == 2
    assert dev.last_alert["kind"] == "watch" and dev.last_alert["band"] == "ble"
    # a non-dict is ignored (count unchanged)
    assert dev.apply_alert(None) is False and dev.alert_count == 2


def test_alert_round_trips_through_dict():
    dev = Device(port="COM23", firmware="lxveos")
    dev.apply_alert({"kind": "tracker", "vendor": "AirTag"})
    restored = Device.from_dict(dev.to_dict())
    assert restored.alert_count == 1 and restored.last_alert["vendor"] == "AirTag"


def test_ingestor_routes_alert_to_the_ports_device():
    from src.core.target_ingest import TargetIngestor

    dev = Device(port="COM23", firmware="lxveos")
    pool = _NullPool()
    ingest = TargetIngestor(pool=pool, devices=_FakeDM({"COM23": dev}))
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    conn.feed("LXVEOS/1 alert kind=tracker addr=11:22:33:44:55:66 vendor=AirTag rssi=-40")
    assert dev.alert_count == 1 and dev.last_alert["kind"] == "tracker"
    assert pool.added == []  # an alert is not a pool Target


def test_apply_snapshot_stores_latest_with_change_detect():
    # Unlike an alert (a counted stream), the `airspace` snapshot is latest-wins situational state:
    # store it, but return False when it's unchanged (no counter, no needless UI repaint).
    p = LxveOSProtocol()
    dev = Device(port="COM23", firmware="lxveos")
    assert dev.last_snapshot == {}
    first = p.parse_line("LXVEOS/1 snapshot aps=14 open=3 wps=2 bles=8 trackers=1").data
    assert dev.apply_snapshot(first) is True
    assert dev.last_snapshot["aps"] == 14 and dev.last_snapshot["open"] == 3
    # Repeated summaries have no counter to update.
    same = p.parse_line("LXVEOS/1 snapshot aps=14 open=3 wps=2 bles=8 trackers=1").data
    assert dev.apply_snapshot(same) is False
    assert dev.last_snapshot["aps"] == 14
    moved = p.parse_line("LXVEOS/1 snapshot aps=15 open=3 wps=2 bles=8 trackers=1").data
    assert dev.apply_snapshot(moved) is True
    assert dev.last_snapshot["aps"] == 15
    assert dev.apply_snapshot(None) is False and dev.last_snapshot["aps"] == 15


def test_snapshot_round_trips_through_dict():
    dev = Device(port="COM23", firmware="lxveos")
    dev.apply_snapshot({"aps": 9, "open": 1, "bles": 4})
    restored = Device.from_dict(dev.to_dict())
    assert restored.last_snapshot == {"aps": 9, "open": 1, "bles": 4}


def test_forced_firmware_survives_a_dict_round_trip():
    # A manual firmware choice (firmware_forced=True) must persist through to_dict/from_dict, else a
    # later post-probe re-autodetect could silently overwrite the operator's choice.
    dev = Device(port="COM23", firmware="marauder", firmware_forced=True)
    restored = Device.from_dict(dev.to_dict())
    assert restored.firmware == "marauder" and restored.firmware_forced is True


def test_ingestor_routes_snapshot_to_the_ports_device():
    from src.core.target_ingest import TargetIngestor

    dev = Device(port="COM23", firmware="lxveos")
    pool = _NullPool()
    ingest = TargetIngestor(pool=pool, devices=_FakeDM({"COM23": dev}))
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    conn.feed("LXVEOS/1 snapshot aps=2 open=1 wps=0 bles=1 trackers=1")
    assert dev.last_snapshot["aps"] == 2 and dev.last_snapshot["trackers"] == 1
    assert pool.added == []  # a snapshot is not a pool Target


def test_ingestor_routes_device_info_to_the_ports_device():
    from src.core.target_ingest import TargetIngestor

    dev = Device(port="COM23", firmware="lxveos")
    ingest = TargetIngestor(pool=_NullPool(), devices=_FakeDM({"COM23": dev}))
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    conn.feed(_STATUS)  # a real status line over the wire
    assert dev.runtime_capabilities == frozenset({"wifi", "ble", "bt_classic"})
    assert dev.telemetry["heap"] == 184988


def test_ingestor_without_a_registry_drops_device_info_safely():
    # Backward compat: the Targets-only ingestor (no device registry) must ignore a device_info
    # line without error and without inventing a pool target.
    from src.core.target_ingest import TargetIngestor

    pool = _NullPool()
    ingest = TargetIngestor(pool=pool)  # devices defaults to None
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    conn.feed(_STATUS)  # must not raise
    assert pool.added == []  # a status line is not a Target


def test_cross_comm_hub_end_to_end_populates_device_runtime_caps():
    # The real path: DeviceManager opens a link -> CrossCommHub auto-attaches its ingestor (wired
    # with devices=self.dm) -> a real LxveOS status line refreshes the Device's runtime caps.
    from src.core.cross_comm_hub import CrossCommHub
    from src.core.device_manager import DeviceManager

    dm = DeviceManager()
    hub = CrossCommHub(dm)  # subscribes to on_connection_opened, wires the ingestor with devices=dm
    try:
        dev = Device(port="COM23", name="LxveOS board", firmware="lxveos")
        conn = _FakeConn("COM23")
        conn.is_connected = True  # a real attached link is connected; the hub's attach guard requires it
        dm.attach_connection(dev, conn)  # fires the hook -> hub attaches the lxveos-parsing ingestor
        conn.feed(_STATUS)
        assert dev.runtime_capabilities == frozenset({"wifi", "ble", "bt_classic"})
        assert dev.capabilities == frozenset({"wifi", "ble", "bt_classic"})
    finally:
        hub.close()  # close the retained hub so its bus subscriptions don't leak into later tests


class _NullPool:
    """Record target additions. Device info alone should produce none."""

    def __init__(self) -> None:
        self.added: list = []

    def add(self, target) -> None:
        self.added.append(target)
