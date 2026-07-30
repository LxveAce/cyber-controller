"""The console reads shared device state on a timer. All writes go through the guarded send path."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _FakeConn:

    def __init__(self) -> None:
        self.writes: list = []

    def write(self, data: str) -> None:
        self.writes.append(data)


class _FakeDM:

    def __init__(self, dev, conn=None) -> None:
        self._dev = dev
        self._conn = conn

    def list_devices(self):
        return [self._dev]

    def get_device(self, port: str):
        return self._dev if self._dev.port == port else None

    def get_connection(self, port: str):
        return self._conn if (self._conn is not None and self._dev.port == port) else None


def _tab(dev, conn=None, dms_seen=None):
    from src.ui.qt.operate_tab import OperateTab

    tab = OperateTab(_FakeDM(dev, conn), dms_seen=dms_seen)
    tab._active_port = dev.port
    tab._grid_fw = ""          # force a grid (re)build for the device firmware on the next refresh
    tab._refresh()
    return tab


def test_console_uses_the_shared_arm_lamp_render():
    # The console and Devices tab share the same arm indicator.
    from src.ui.qt.arm_lamp import arm_lamp_render
    from src.ui.qt.device_tab import DeviceTab

    for state in ("safe", "pending", "armed", "tx_disabled", "", "future_state"):
        assert arm_lamp_render(state) == DeviceTab._arm_lamp_render(state)


def test_tx_buttons_disabled_until_armed(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev)
    assert tab._tx_buttons, "lxveos catalog must contribute at least one offensive-TX button"
    assert all(not b.isEnabled() for b in tab._tx_buttons)
    assert all(b.isEnabled() for b in tab._safe_buttons)


def test_tx_buttons_enable_when_armed(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev)
    assert all(not b.isEnabled() for b in tab._tx_buttons)

    dev.arm_state = "armed"
    tab.on_line_received("COM23", "LXVEOS/1 arm state=armed")
    assert all(b.isEnabled() for b in tab._tx_buttons)
    assert "ARMED" in tab._arm_label.text()


def test_tx_buttons_stay_locked_when_disconnected(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=False)
    dev.arm_state = "armed"  # even a stale ARMED must not enable TX on a disconnected device
    tab = _tab(dev)
    assert all(not b.isEnabled() for b in tab._tx_buttons)
    assert all(not b.isEnabled() for b in tab._safe_buttons)


def test_confirm_token_sends_arm_with_token(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "pending"
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._token_edit.setText("428913")
    tab._on_confirm_token()
    assert conn.writes == ["arm 428913"]


def test_arm_and_disarm_buttons_send_bare_verbs(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._send("arm")
    tab._send("disarm")
    assert conn.writes == ["arm", "disarm"]


def test_send_without_connection_is_a_no_op(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev, conn=None)
    tab._send("arm")
    assert "no connection" in tab._log.toPlainText()


def test_poll_sends_status_for_a_connected_lxveos_port(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._poll_tick()
    assert "status" in conn.writes  # lxveos defines a poll-safe `status` verb


def test_poll_skips_dms_gated_port(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    conn = _FakeConn()
    tab = _tab(dev, conn, dms_seen={"COM23"})  # a Dead-Man's-Switch prompt was seen here
    tab._poll_tick()
    assert conn.writes == []  # never auto-write to a DMS-gated port (could trip a wipe)


def test_poll_skips_disconnected_port(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=False)
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._poll_tick()
    assert conn.writes == []


def test_poll_skips_firmware_without_a_status_verb(qapp):
    # A firmware whose catalog has no `status` must never get a stray auto-`status` write.
    from src.models.device import Device

    dev = Device(port="COM23", firmware="marauder", connected=True)
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._poll_tick()
    assert "status" not in conn.writes


def test_send_blocks_offensive_verb_when_not_armed(qapp, monkeypatch):
    # The buttons can lag a disarm by two seconds. Check the current arm state again at send
    # time.
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    from src.ui.qt import operate_tab

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    conn = _FakeConn()
    tab = _tab(dev, conn)
    ci = CommandInfo("evilportal", "Offensive", "rogue AP + captive portal", danger="lab-only")
    tab._send("evilportal karma", ci)
    assert conn.writes == []
    assert "needs the device ARMED" in tab._log.toPlainText()
    monkeypatch.setattr(operate_tab.safety, "should_confirm", lambda *a, **k: False)
    dev.arm_state = "armed"
    tab._send("evilportal karma", ci)
    assert conn.writes == ["evilportal karma"]


class _MultiDM:

    def __init__(self, devices, conns=None) -> None:
        self._devices = {d.port: d for d in devices}
        self._conns = conns or {}

    def list_devices(self):
        return list(self._devices.values())

    def get_device(self, port: str):
        return self._devices.get(port)

    def get_connection(self, port: str):
        return self._conns.get(port)


def test_tx_buttons_relock_on_switch_from_armed_to_safe(qapp):
    from src.models.device import Device
    from src.ui.qt.operate_tab import OperateTab

    armed = Device(port="COM23", firmware="lxveos", connected=True)
    armed.arm_state = "armed"
    safe = Device(port="COM99", firmware="lxveos", connected=True)
    safe.arm_state = "safe"
    tab = OperateTab(_MultiDM([armed, safe]))
    tab._active_port = "COM23"
    tab._grid_fw = ""
    tab._refresh()
    assert tab._tx_buttons and all(b.isEnabled() for b in tab._tx_buttons)
    # Both devices use the same firmware, so switching devices reuses the buttons.
    tab._active_port = "COM99"
    tab._refresh()
    assert all(not b.isEnabled() for b in tab._tx_buttons)


def test_on_line_received_from_other_port_does_not_repaint(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev)
    assert all(not b.isEnabled() for b in tab._tx_buttons)
    # A line from another port must not trigger a refresh that enables transmission here.
    dev.arm_state = "armed"
    tab.on_line_received("COM99", "LXVEOS/1 arm state=armed")
    assert all(not b.isEnabled() for b in tab._tx_buttons)


# Firmware without arming still requires confirmation for dangerous commands.

def test_non_arming_firmware_tx_buttons_enabled_when_connected(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="marauder", connected=True)
    tab = _tab(dev)
    assert tab._tx_buttons, "marauder has offensive verbs -> classify() must flag them as TX buttons"
    assert all(b.isEnabled() for b in tab._tx_buttons)
    assert all(b.isEnabled() for b in tab._safe_buttons)
    # isHidden() reports an explicit hide even when the parent window is offscreen.
    assert tab._arm_box.isHidden()


def test_non_arming_firmware_dangerous_send_confirms_then_sends(qapp, monkeypatch):
    from PyQt5.QtWidgets import QMessageBox

    from src.models.device import Device

    dev = Device(port="COM23", firmware="marauder", connected=True)
    conn = _FakeConn()
    tab = _tab(dev, conn)
    seen = {"asked": False}

    def _fake_warning(*_a, **_k):
        seen["asked"] = True
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(_fake_warning))
    tab._send("attack -t deauth")
    assert seen["asked"], "a dangerous command on non-arming firmware must confirm, not hard-block"
    assert conn.writes == ["attack -t deauth"]


def test_arming_firmware_still_shows_arm_box_and_gates_tx(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    tab = _tab(dev)
    assert not tab._arm_box.isHidden()
    assert all(not b.isEnabled() for b in tab._tx_buttons)


def test_link_strip_hidden_when_device_has_no_link(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev)
    assert tab._link_label.isHidden()


def test_link_strip_shows_tier_when_a_relay_link_is_reported(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev)
    dev.apply_link_state({"link_event": "link", "tier": "lora", "rssi": -104,
                          "dr": "sf9bw125", "up": True})
    tab._refresh()
    assert not tab._link_label.isHidden()
    assert "LoRa" in tab._link_label.text()
    assert "sf9bw125" in tab._link_label.text()


def test_poll_interval_is_base_without_a_link(qapp):
    from src.models.device import Device
    from src.ui.qt.link_strip import POLL_BASE_MS

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev)
    assert tab._timer.interval() == POLL_BASE_MS


def test_poll_interval_throttles_on_a_lora_link_and_recovers(qapp):
    from src.models.device import Device
    from src.ui.qt.link_strip import POLL_BASE_MS, POLL_THROTTLED_MS

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev)
    dev.apply_link_state({"link_event": "link", "tier": "lora", "up": True})
    tab._refresh()
    assert tab._timer.interval() == POLL_THROTTLED_MS
    # The tier frame's destination determines the poll interval after failover.
    dev.apply_link_state({"link_event": "tier", "from": "lora", "to": "wifi", "reason": "rssi"})
    tab._refresh()
    assert tab._timer.interval() == POLL_BASE_MS


def test_stream_buttons_disabled_on_a_lora_link(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev)
    assert tab._stream_buttons, "lxveos marks sniff/capture/wardrive as stream verbs"
    dev.apply_link_state({"link_event": "link", "tier": "wifi", "up": True})
    tab._refresh()
    assert all(b.isEnabled() for b in tab._stream_buttons)
    # LoRa can't carry a live capture or monitor stream.
    dev.apply_link_state({"link_event": "tier", "from": "wifi", "to": "lora", "reason": "rssi"})
    tab._refresh()
    assert all(not b.isEnabled() for b in tab._stream_buttons)
    assert "LoRa link" in tab._stream_buttons[0].toolTip()


def test_stream_gate_does_not_touch_non_stream_verbs(qapp):
    from src.models.device import Device

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev)
    dev.apply_link_state({"link_event": "link", "tier": "lora", "up": True})
    tab._refresh()
    # A scan doesn't require a continuous stream.
    non_stream_safe = [b for b in tab._safe_buttons if b not in tab._stream_buttons]
    assert non_stream_safe and all(b.isEnabled() for b in non_stream_safe)


def test_selecting_a_command_builds_an_oppanel_on_the_real_send(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    from src.ui.qt.operate_tab import OperateTab

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._on_command_selected(CommandInfo("scan", "Recon", "Passive Wi-Fi AP scan"))
    panel = tab._op_panel
    assert panel is not None
    # Binding to a different console could check the wrong device.
    assert panel._send == tab._send
    assert panel._send.__self__ is tab
    assert panel._send.__func__ is OperateTab._send
    panel.detail.start_requested.emit()
    assert conn.writes == ["scan"]


def test_selecting_an_offensive_command_cannot_one_tap_on_the_console(qapp, monkeypatch):
    from src.models.device import Device
    from src.protocols.base import CommandInfo
    from src.ui.qt import operate_tab

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    dev.arm_state = "safe"
    conn = _FakeConn()
    tab = _tab(dev, conn)
    tab._on_command_selected(CommandInfo("evilportal", "Offensive", "rogue AP", danger="lab-only"))
    panel = tab._op_panel
    assert not panel.detail._btn.isEnabled()
    # A forced Start still has to pass the arm check.
    panel.detail.start_requested.emit()
    assert conn.writes == []
    monkeypatch.setattr(operate_tab.safety, "should_confirm", lambda *a, **k: False)
    dev.arm_state = "armed"
    tab._refresh()
    assert panel.detail._btn.isEnabled()
    panel.detail.start_requested.emit()
    assert conn.writes == ["evilportal"]


def test_selecting_a_new_command_replaces_the_previous_op_panel(qapp):
    from src.models.device import Device
    from src.protocols.base import CommandInfo

    dev = Device(port="COM23", firmware="lxveos", connected=True)
    tab = _tab(dev, _FakeConn())
    tab._on_command_selected(CommandInfo("scan", "Recon", "scan"))
    first = tab._op_panel
    tab._on_command_selected(CommandInfo("blescan", "Recon", "ble scan", args="[seconds]"))
    assert tab._op_panel is not first
    assert tab._op_arg_edit is not None
