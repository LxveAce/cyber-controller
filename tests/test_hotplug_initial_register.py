"""Qt relies on HotPlugMonitor for its initial device list. A board plugged in before launch needs
a connection event even if the set of ports never changes.
"""
from __future__ import annotations

from src.core.device_manager import DeviceManager, HotPlugMonitor
from src.models.device import Device


def _run_once(dm: DeviceManager) -> HotPlugMonitor:
    """Setting stop before run isolates registration from polling."""
    mon = HotPlugMonitor(dm, interval=0.01)
    mon._stop_event.set()
    mon.run()
    return mon


def test_devices_present_at_start_are_registered(monkeypatch):
    dm = DeviceManager()
    present = [
        Device(port="COM_HP1", name="Marauder", firmware="marauder"),
        Device(port="COM_HP2", name="Flipper", firmware="flipper"),
    ]
    monkeypatch.setattr(dm, "scan_ports", lambda: list(present))

    fired: list[str] = []
    dm.on_device_connected(lambda d: fired.append(d.port))

    assert dm.list_devices() == []
    _run_once(dm)

    ports = {d.port for d in dm.list_devices()}
    assert ports == {"COM_HP1", "COM_HP2"}, "pre-launch devices must be registered, not just seeded"
    assert dm.get_device("COM_HP1") is not None
    assert sorted(fired) == ["COM_HP1", "COM_HP2"], "each initial device must fire connected"


def test_no_devices_at_start_registers_nothing(monkeypatch):
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [])
    fired: list[str] = []
    dm.on_device_connected(lambda d: fired.append(d.port))
    _run_once(dm)
    assert dm.list_devices() == []
    assert fired == []


def test_already_registered_device_is_not_double_fired(monkeypatch):
    # If another path already registered a port, the initial pass must not re-fire connected for it.
    dm = DeviceManager()
    dm.add_device(Device(port="COM_HP3", name="Marauder", firmware="marauder"))
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM_HP3", name="Marauder")])
    fired: list[str] = []
    dm.on_device_connected(lambda d: fired.append(d.port))
    _run_once(dm)
    assert fired == [], "an already-registered device must not re-fire on_device_connected"
    assert dm.get_device("COM_HP3") is not None


def test_known_ports_seeded_so_the_first_poll_sees_no_spurious_new_device(monkeypatch):
    # The first poll must not report the same devices again.
    dm = DeviceManager()
    monkeypatch.setattr(dm, "scan_ports", lambda: [Device(port="COM_HP4", name="Marauder")])
    mon = _run_once(dm)
    assert mon._known_ports == {"COM_HP4"}
