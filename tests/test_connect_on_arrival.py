from src.core.device_manager import DeviceManager, HotPlugMonitor, connect_on_arrival_enabled
from src.models.device import Device
from src.core.device_manager import Origin, PortState
from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from src.config import settings


class _StopAfterOnePoll:
    def __init__(self):
        self.done = False

    def is_set(self):
        return self.done

    def wait(self, _interval):
        self.done = True


def _poll(manager, scans):
    monitor = HotPlugMonitor(manager)
    iterator = iter(scans)
    manager.scan_ports = lambda: next(iterator)
    monitor._stop_event = _StopAfterOnePoll()
    monitor.run()


def test_only_a_new_arrival_uses_the_arrival_callback():
    manager = DeviceManager()
    arrived = []
    manager.on_device_arrived(lambda device: arrived.append(device.port))
    present = Device(port="COM1", name="present")
    new = Device(port="COM2", name="new")

    _poll(manager, [[present], [present, new]])

    assert arrived == ["COM2"]
    assert manager.get_device("COM1") is present


def test_hand_disconnect_is_suppressed_until_physical_departure():
    manager = DeviceManager()
    manager.add_device(Device(port="COM2", name="board"))
    manager.set_arrival_note("COM2", "Connected on arrival.")
    manager.close_connection("COM2", clear_gate=True)

    assert "Disconnected by hand" in manager.arrival_status("COM2")
    assert manager.arrival_note("COM2") == ""
    manager.remove_device("COM2", gone=True)
    assert manager.arrival_status("COM2") == ""


def test_held_port_is_not_admitted():
    manager = DeviceManager()
    manager._held.add("COM2")
    assert "held" in manager.arrival_status("COM2")


def test_setting_requires_literal_true(monkeypatch):
    for value in (None, False, 1, "true"):
        monkeypatch.setattr(settings, "load_settings", lambda value=value: {"safety": {"connect_on_arrival": value}})
        assert connect_on_arrival_enabled() is False
    monkeypatch.setattr(settings, "load_settings", lambda: {"safety": {"connect_on_arrival": True}})
    assert connect_on_arrival_enabled() is True


class _Audit:
    def __init__(self):
        self.rows = []

    def record(self, action, details):
        self.rows.append((action, details))


def _web_arrival(monkeypatch, *, enabled=True, identify=False, state=PortState.UNKNOWN, fail=False):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    manager = DeviceManager()
    device = Device(port="COM2", name="board")
    manager.add_device(device)
    audit = _Audit()
    create_app(manager, FlashEngine(), EventBus(), TargetPool(), audit=audit)
    monkeypatch.setattr(settings, "load_settings", lambda: {
        "safety": {"connect_on_arrival": enabled, "identify_on_connect": identify},
        "serial": {"default_baud": 57600},
    })
    opened = []
    identified = []

    def open_fake(port, baud, owner):
        opened.append((port, baud, owner))
        if fail:
            raise OSError("port unavailable")
        device.connected = True

    monkeypatch.setattr(manager, "open_connection", open_fake)
    monkeypatch.setattr(manager, "listen", lambda port: state)

    def identify_fake(port, *, origin):
        assert origin is Origin.IDENTIFY_ON_CONNECT
        if identify:
            identified.append(port)

    monkeypatch.setattr(manager, "identify", identify_fake)
    manager._fire_arrived(device)
    return manager, device, opened, identified, audit.rows


def test_web_arrival_is_opt_in_and_opens_once_at_saved_baud(monkeypatch):
    _, _, off, _, off_records = _web_arrival(monkeypatch, enabled=False)
    assert off == [] and off_records == []
    manager, device, opened, identified, records = _web_arrival(monkeypatch)
    assert opened == [("COM2", 57600, "web")]
    assert identified == []
    assert records == [("device_connect", {"port": "COM2", "on_arrival": True})]
    assert "Connected on arrival" in manager.arrival_note(device.port)


def test_web_arrival_keeps_identification_separate_and_respects_gate(monkeypatch):
    _, _, opened, identified, _ = _web_arrival(monkeypatch, identify=True)
    assert len(opened) == 1 and identified == ["COM2"]
    manager, _, opened, identified, _ = _web_arrival(
        monkeypatch, identify=True, state=PortState.GATED,
    )
    assert len(opened) == 1 and identified == []
    assert "Connected on arrival" in manager.arrival_note("COM2")


def test_web_arrival_failure_is_recorded_once_without_retry(monkeypatch):
    manager, _, opened, _, records = _web_arrival(monkeypatch, fail=True)
    assert len(opened) == 1
    assert records == [("device_connect_failed", {"port": "COM2", "on_arrival": True})]
    assert "failed" in manager.arrival_note("COM2")
