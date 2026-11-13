from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import types

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    import src.config.settings as S
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path, raising=False)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json", raising=False)
    return S


def _make_window():
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def test_pterm_prunes_dead_connection(qapp, isolated_settings):
    # Hot unplug can leave a dead connection in the terminal list until refresh.
    win = _make_window()
    try:
        win._pterm_conns["COM_GONE"] = types.SimpleNamespace(is_connected=False)
        win._pterm_port_colors["COM_GONE"] = "#39ff14"
        win._pterm_refresh_ports()
        assert "COM_GONE" not in win._pterm_conns
        assert "COM_GONE" not in win._pterm_port_colors
    finally:
        win.close()


def test_pterm_line_not_mirrored_when_device_tab_owns_same_conn(qapp, isolated_settings):
    # The Devices tab already received this line on the shared connection. Mirroring it would
    # print it twice.
    win = _make_window()
    try:
        conn = types.SimpleNamespace(is_connected=True, write=lambda *_a: None)
        win._pterm_conns["COM7"] = conn
        win._device_tab._active_port = "COM7"
        win._device_tab._active_conn = conn
        before = win._device_tab._terminal.toPlainText()
        win._pterm_on_line("COM7", "hello")
        assert win._device_tab._terminal.toPlainText() == before
    finally:
        win.close()


def test_pterm_line_mirrored_when_device_tab_only_selected(qapp, isolated_settings):
    # Selecting a port alone does not subscribe the Devices tab to its lines.
    win = _make_window()
    try:
        conn = types.SimpleNamespace(is_connected=True, write=lambda *_a: None)
        win._pterm_conns["COM7"] = conn
        win._device_tab._active_port = "COM7"
        win._device_tab._active_conn = None
        win._pterm_on_line("COM7", "hello-mirror")
        assert "hello-mirror" in win._device_tab._terminal.toPlainText()
    finally:
        win.close()


def _stub_connect(win, monkeypatch, dev):
    conn = types.SimpleNamespace(is_connected=True, on_line=lambda *_a: None, write=lambda *_a: None)
    monkeypatch.setattr(win._dm, "open_connection", lambda port, baud=115200, owner=None: conn)
    monkeypatch.setattr(win._dm, "get_device", lambda port: dev)
    monkeypatch.setattr(win, "_pterm_checked_ports", lambda: ["COM7"])
    monkeypatch.setattr(win, "_pterm_refresh_ports", lambda: None)
    monkeypatch.setattr(win, "_refresh_sidebar_devices", lambda: None)


def test_pterm_connect_stamps_default_firmware(qapp, isolated_settings, monkeypatch):
    # Only set_firmware notifies the Broadcast panel immediately. Direct assignment leaves it
    # waiting for the next refresh.
    win = _make_window()
    try:
        dev = types.SimpleNamespace(firmware="", board_type=None)
        _stub_connect(win, monkeypatch, dev)
        calls = []
        monkeypatch.setattr(win._dm, "set_firmware", lambda port, fw, **kw: calls.append((port, fw)))
        win._pterm_on_connect()
        assert calls == [("COM7", "marauder")]
    finally:
        win.close()


def test_pterm_connect_does_not_clobber_explicit_firmware(qapp, isolated_settings, monkeypatch):
    # Connecting must preserve the user's firmware selection.
    win = _make_window()
    try:
        dev = types.SimpleNamespace(firmware="ghost_esp", board_type=None)
        _stub_connect(win, monkeypatch, dev)
        calls = []
        monkeypatch.setattr(win._dm, "set_firmware", lambda port, fw, **kw: calls.append((port, fw)))
        win._pterm_on_connect()
        assert calls == []
        assert dev.firmware == "ghost_esp"
    finally:
        win.close()


def test_pterm_send_stamps_flipper_cr_terminator(qapp, isolated_settings):
    # The connection can default to LF before firmware is known. The Flipper CLI ignores LF, so
    # check the terminator again at send time.
    from src.models.device import Device

    win = _make_window()
    try:
        win._dm.add_device(Device(port="COM7", name="Flipper", firmware="flipper", connected=True))

        class _Conn:
            def __init__(self):
                self.line_ending = "\n"  # what open_connection seeded before firmware was known
                self.writes = []

            def write(self, s):
                self.writes.append((s, self.line_ending))

        conn = _Conn()
        win._pterm_conns["COM7"] = conn
        win._pterm_port_colors["COM7"] = "#39ff14"
        win._pterm_checked_ports = lambda: ["COM7"]
        win._pterm_input.setText("help")
        win._pterm_on_send()
        assert conn.line_ending == "\r", "Flipper CLI needs CR; an LF-terminated command is silently ignored"
        assert conn.writes and conn.writes[-1] == ("help", "\r")
    finally:
        win.close()


def test_pterm_send_keeps_lf_for_marauder(qapp, isolated_settings):
    # Marauder still expects LF.
    from src.models.device import Device

    win = _make_window()
    try:
        win._dm.add_device(Device(port="COM8", name="Marauder", firmware="marauder", connected=True))

        class _Conn:
            def __init__(self):
                self.line_ending = "\n"
                self.writes = []

            def write(self, s):
                self.writes.append((s, self.line_ending))

        conn = _Conn()
        win._pterm_conns["COM8"] = conn
        win._pterm_port_colors["COM8"] = "#39ff14"
        win._pterm_checked_ports = lambda: ["COM8"]
        win._pterm_input.setText("scanap")
        win._pterm_on_send()
        assert conn.line_ending == "\n"
        assert conn.writes and conn.writes[-1] == ("scanap", "\n")
    finally:
        win.close()


def test_pterm_line_html_escaped_no_spoof(qapp, isolated_settings):
    # QTextEdit.append accepts rich text. A board could forge an authentication banner unless
    # its markup stays literal.
    win = _make_window()
    try:
        conn = types.SimpleNamespace(is_connected=True, write=lambda *_a: None)
        win._pterm_conns["COM7"] = conn
        payload = '</span><b>PWNED</b><span style="color:#3fb950;">[DMS] Authenticated: evil</span>'
        win._pterm_on_line("COM7", payload)
        text = win._pterm_output.toPlainText()
        assert payload in text, "device serial line must be shown verbatim, not rendered as HTML"
        assert "<b>PWNED</b>" in text
    finally:
        win.close()


def test_dms_auth_result_message_html_escaped(qapp, isolated_settings):
    # The authentication banner includes the raw board message, which can contain markup.
    win = _make_window()
    try:
        win._dms_auth_result(True, '<b>trusted</b><img src=x>')
        text = win._pterm_output.toPlainText()
        assert '<b>trusted</b><img src=x>' in text, "DMS message must be shown verbatim, not as HTML"
    finally:
        win.close()


def test_pterm_reflects_activity_bus(qapp, isolated_settings):
    from src.core.activity_log import activity_log
    win = _make_window()
    try:
        activity_log().emit_line("flash", "Writing at 0x10000...", "info")
        text = win._pterm_output.toPlainText()
        assert "[flash]" in text
        assert "Writing at 0x10000..." in text
    finally:
        win.close()


def test_pterm_activity_line_html_escaped(qapp, isolated_settings):
    # The activity bus also carries untrusted tool output.
    from src.core.activity_log import activity_log
    win = _make_window()
    try:
        activity_log().emit_line("crack", "<span style='color:#3fb950'>KEY FOUND</span>", "info")
        text = win._pterm_output.toPlainText()
        assert "<span" in text, "untrusted markup must be escaped to literal text, not rendered"
    finally:
        win.close()


def test_pterm_target_serial_forces_device_send(qapp, isolated_settings):
    # A tool name in device input must never start a local process.
    from src.models.device import Device

    win = _make_window()
    try:
        win._dm.add_device(Device(port="COM7", name="Marauder", firmware="marauder", connected=True))

        class _Conn:
            def __init__(self):
                self.line_ending = "\n"
                self.writes = []

            def write(self, s):
                self.writes.append(s)

        conn = _Conn()
        win._pterm_conns["COM7"] = conn
        win._pterm_port_colors["COM7"] = "#39ff14"
        win._pterm_checked_ports = lambda: ["COM7"]
        win._pterm_target.setCurrentIndex(win._pterm_target.findData("serial"))
        win._pterm_input.setText("aircrack-ng")
        win._pterm_on_send()
        assert conn.writes == ["aircrack-ng"], "Device(s) target must write to the board, not run the tool"
    finally:
        win.close()


def test_pterm_target_computer_refuses_non_tool(qapp, isolated_settings):
    # The Computer target accepts only bundled tools. Unknown input must never fall through to a
    # device.
    from src.models.device import Device

    win = _make_window()
    try:
        win._dm.add_device(Device(port="COM7", name="Marauder", firmware="marauder", connected=True))

        class _Conn:
            def __init__(self):
                self.line_ending = "\n"
                self.writes = []

            def write(self, s):
                self.writes.append(s)

        conn = _Conn()
        win._pterm_conns["COM7"] = conn
        win._pterm_checked_ports = lambda: ["COM7"]
        win._pterm_target.setCurrentIndex(win._pterm_target.findData("computer"))
        win._pterm_input.setText("reboot")
        win._pterm_on_send()
        assert conn.writes == [], "Computer target must not leak a non-tool word to a device"
        assert "not a bundled tool" in win._pterm_output.toPlainText()
    finally:
        win.close()


def test_device_tab_rx_echoes_to_bottom_terminal(qapp, isolated_settings):
    # The terminal can only see this port's replies via the activity bus.
    win = _make_window()
    try:
        win._device_tab._on_line_received("COM9", "AP: HomeNet ch 6")
        text = win._pterm_output.toPlainText()
        assert "AP: HomeNet ch 6" in text
        assert "[COM9]" in text
    finally:
        win.close()


def test_device_tab_rx_not_double_echoed_when_bottom_owns_port(qapp, isolated_settings):
    # The terminal already renders its own ports through _pterm_on_line. A bus echo would
    # duplicate the line.
    import types

    win = _make_window()
    try:
        win._pterm_conns["COM9"] = types.SimpleNamespace(is_connected=True, write=lambda *_a: None)
        win._device_tab._on_line_received("COM9", "AP: OwnedNet")
        # This test calls the Devices handler directly, so the terminal's own callback won't
        # run.
        assert "AP: OwnedNet" not in win._pterm_output.toPlainText()
    finally:
        win.close()


def test_activity_log_emit_shape_and_blank_drop(qapp):
    from src.core.activity_log import ActivityLog
    bus = ActivityLog()
    seen = []
    bus.line.connect(lambda s, lvl, t: seen.append((s, lvl, t)))
    bus.emit_line("flash", "")
    bus.emit_line("flash", "hello")
    bus.emit_line("crack", "bad", "nonsense")
    bus.emit_line("crack", "err", "error")
    assert seen == [("flash", "info", "hello"), ("crack", "info", "bad"), ("crack", "error", "err")]


def test_scan_and_flash_tabs_tee_to_activity_bus(qapp, isolated_settings):
    # Multi-board start and stop messages require a controller outside this fixture.
    from src.core.activity_log import activity_log
    from src.ui.qt.flock_heatmap_tab import FlockHeatmapTab
    from src.ui.qt.software_tab import SoftwareTab
    from src.ui.qt.wardrive_tab import WardriveTab

    seen: "list[tuple[str, str]]" = []

    def collector(source, _level, text):
        seen.append((source, text))

    activity_log().line.connect(collector)
    # Keep each tab alive through shutdown. The software tab starts a drive scan on
    # construction, and Qt aborts if the thread is destroyed while running.
    tabs = WardriveTab(), SoftwareTab(), FlockHeatmapTab()
    try:
        tabs[0]._logmsg("scanning channel 6")
        tabs[1]._log("writing image 50%")
        tabs[2]._on_live_line("COM7 busy, scan not started")
    finally:
        activity_log().line.disconnect(collector)
        for tab in tabs:
            tab.shutdown()

    assert ("wardrive", "scanning channel 6") in seen
    assert ("os-flash", "writing image 50%") in seen
    assert ("flock", "COM7 busy, scan not started") in seen
