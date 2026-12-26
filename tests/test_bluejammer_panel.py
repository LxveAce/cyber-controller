"""Stock BlueJammer firmware has no serial command channel. The Devices tab must disable
serial sends. Check isHidden() because an offscreen parent hides all its children.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _tab():
    from src.core.device_manager import DeviceManager
    from src.ui.qt.device_tab import DeviceTab
    return DeviceTab(DeviceManager())


def _combo_index(combo, needle):
    for i in range(combo.count()):
        if needle in combo.itemText(i).lower():
            return i
    return -1


def _drain_bj(tab, qapp):
    """A single worker keeps blocking requests in order. Process queued signals until
    the final status reaches the UI.
    """
    import time
    q = tab._bj_queue
    if q is not None:
        # The worker is idle a moment before its result arrives. Its last signal ends the wait.
        for _ in range(5000):
            qapp.processEvents()
            if not tab._bj_queue_busy:
                break
            time.sleep(0.002)
    qapp.processEvents()


def test_panel_hidden_by_default(qapp):
    tab = _tab()
    assert tab._bj_panel.isHidden()


def test_panel_shows_and_disables_send_for_bluejammer(qapp):
    tab = _tab()
    idx = _combo_index(tab._firmware_combo, "jammer")
    assert idx >= 0, "BlueJammer should be a firmware choice"
    tab._firmware_combo.setCurrentIndex(idx)
    assert not tab._bj_panel.isHidden()
    assert not tab._btn_send.isEnabled()      # no serial command channel
    assert not tab._cmd_input.isEnabled()
    assert not tab._cmd_palette.isEnabled()


def test_panel_hides_for_other_firmware(qapp):
    tab = _tab()
    bj = _combo_index(tab._firmware_combo, "jammer")
    tab._firmware_combo.setCurrentIndex(bj)
    assert not tab._bj_panel.isHidden()
    mar = _combo_index(tab._firmware_combo, "marauder")
    assert mar >= 0
    tab._firmware_combo.setCurrentIndex(mar)
    assert tab._bj_panel.isHidden()
    assert tab._cmd_input.isEnabled()
    assert tab._cmd_palette.isEnabled()


def test_open_webui_does_not_raise(qapp, monkeypatch):
    tab = _tab()
    called = {}
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: called.setdefault("url", url))
    tab._open_bj_webui()
    assert called.get("url") == "http://192.168.1.1"


def test_full_control_surface_present(qapp):
    tab = _tab()
    assert tab._bj_stop_btn is not None
    assert len(tab._bj_arm_btns) == 4
    assert not tab._bj_attest.isChecked()
    assert all(not b.isEnabled() for b in tab._bj_arm_btns)


def test_attestation_enables_arming(qapp):
    tab = _tab()
    tab._bj_attest.setChecked(True)
    assert all(b.isEnabled() for b in tab._bj_arm_btns)
    tab._bj_attest.setChecked(False)
    assert all(not b.isEnabled() for b in tab._bj_arm_btns)


def test_stop_without_map_is_safe_and_guides(qapp):
    """STOP must still offer safety guidance without a validated map."""
    tab = _tab()
    tab._bj_stop()
    _drain_bj(tab, qapp)
    assert "unavailable" in tab._bj_status.text().lower()
    assert "web ui" in tab._bj_status.text().lower()


def test_arm_blocked_without_attestation(qapp, monkeypatch):
    from PyQt5.QtWidgets import QMessageBox
    from src.core.bluejammer_control import Mode
    tab = _tab()
    # confirm dialog should never even be reached without attestation
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: pytest.fail("must not confirm un-attested"))
    tab._bj_set_mode(Mode.WIFI)
    assert "confirmation" in tab._bj_status.text().lower()


def test_arm_unavailable_without_validated_map(qapp, monkeypatch):
    from PyQt5.QtWidgets import QMessageBox
    from src.core.bluejammer_control import Mode
    tab = _tab()
    tab._bj_attest.setChecked(True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Yes)
    tab._bj_set_mode(Mode.WIFI)
    _drain_bj(tab, qapp)
    assert "unavailable" in tab._bj_status.text().lower()


def test_parse_map_file_roundtrip(qapp, tmp_path):
    from src.core.bluejammer_control import Mode
    import json
    p = tmp_path / "map.json"
    p.write_text(json.dumps({
        "validated": True,
        "http_calls": {"Idle": ["POST", "/mode", "idle"], "WiFi": ["POST", "/mode", "wifi"]},
    }), encoding="utf-8")
    from src.ui.qt.device_tab import DeviceTab
    cmap = DeviceTab._bj_parse_map_file(str(p))
    assert cmap.validated
    assert cmap.http_calls[Mode.IDLE] == ("POST", "/mode", "idle")
    assert cmap.has_http(Mode.WIFI)


def test_parse_map_without_validated_key_defaults_unvalidated(qapp, tmp_path):
    """Missing validation cannot establish that a control map is safe."""
    from src.ui.qt.device_tab import DeviceTab
    import json
    p = tmp_path / "map.json"
    p.write_text(json.dumps({
        "http_calls": {"Idle": ["POST", "/mode", "idle"]},
    }), encoding="utf-8")
    cmap = DeviceTab._bj_parse_map_file(str(p))
    assert cmap.validated is False


def test_shipped_scaffolding_is_inert(qapp):
    """The app ships without control frames, so the default controller must never
    transmit.
    """
    tab = _tab()
    tab._bj_build_controller()
    assert tab._bj_controller is not None
    assert tab._bj_controller.available is False
    assert not tab._bj_map.validated
    assert not tab._bj_map.uart_frames and not tab._bj_map.http_calls


def test_loaded_validated_map_sends_stop(qapp, monkeypatch):
    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt.device_tab import DeviceTab
    sent = []
    monkeypatch.setattr(
        DeviceTab, "_bj_http_request",
        staticmethod(lambda method, url, body: sent.append((method, url, body)) or 200),
    )
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    tab._bj_build_controller()
    tab._bj_stop()
    _drain_bj(tab, qapp)
    assert sent and sent[0][0] == "POST" and sent[0][1].endswith("/mode")
    assert "stop sent" in tab._bj_status.text().lower()


def test_bj_http_request_translates_transport_error_to_control_unavailable(qapp, monkeypatch):
    """Uncaught exceptions in Qt slots can abort the app. Transport failures must
    surface as ControlUnavailable just like HTTP error responses.
    """
    import urllib.error
    import urllib.request
    from src.core.bluejammer_control import ControlUnavailable
    from src.ui.qt.device_tab import DeviceTab

    def _boom(*a, **k):
        raise urllib.error.URLError("Network is unreachable")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    with pytest.raises(ControlUnavailable):
        DeviceTab._bj_http_request("POST", "http://192.168.1.1/mode", "idle")


def test_stop_with_validated_map_but_unreachable_device_is_safe(qapp, monkeypatch):
    """When STOP cannot reach the device, show the power and web UI fallback guidance."""
    import urllib.error
    import urllib.request
    from src.core.bluejammer_control import ControlMap, Mode

    def _boom(*a, **k):
        raise urllib.error.URLError("Network is unreachable")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    tab._bj_build_controller()
    tab._bj_stop()
    _drain_bj(tab, qapp)
    assert "unavailable" in tab._bj_status.text().lower()
    assert "web ui" in tab._bj_status.text().lower()


def test_arm_with_validated_map_but_unreachable_device_is_safe(qapp, monkeypatch):
    """A timeout must leave the panel usable and report the failure."""
    import socket
    import urllib.request
    from PyQt5.QtWidgets import QMessageBox
    from src.core.bluejammer_control import ControlMap, Mode

    def _timeout(*a, **k):
        raise socket.timeout("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", _timeout)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Yes)
    tab = _tab()
    tab._bj_attest.setChecked(True)
    tab._bj_map = ControlMap(http_calls={Mode.WIFI: ("POST", "/mode", "wifi")}, validated=True)
    tab._bj_build_controller()
    tab._bj_set_mode(Mode.WIFI)
    _drain_bj(tab, qapp)
    assert "unavailable" in tab._bj_status.text().lower()


def test_bj_stop_runs_off_the_gui_thread(qapp, monkeypatch):
    """Blocking requests can take four seconds. Keep the GUI responsive during STOP."""
    import threading

    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt.device_tab import DeviceTab

    gui_ident = threading.get_ident()
    seen: dict = {}

    def _fake_req(method, url, body):
        seen.setdefault("ident", threading.get_ident())
        return 200

    monkeypatch.setattr(DeviceTab, "_bj_http_request", staticmethod(_fake_req))
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    tab._bj_build_controller()

    tab._bj_stop()
    assert tab._bj_queue is not None, "STOP should have started the serializing worker"
    assert "stop…" in tab._bj_status.text().lower()

    _drain_bj(tab, qapp)
    assert seen.get("ident") is not None
    assert seen["ident"] != gui_ident
    assert "stop sent" in tab._bj_status.text().lower()


def test_bj_shutdown_joins_workers(qapp, monkeypatch):
    """shutdown() (called from MainWindow.closeEvent) must join in-flight BJ workers so no QThread is
    destroyed mid-run on exit."""
    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt.device_tab import DeviceTab

    monkeypatch.setattr(DeviceTab, "_bj_http_request", staticmethod(lambda *a, **k: 200))
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    tab._bj_build_controller()

    tab._bj_stop()
    tab.shutdown()
    qapp.processEvents()
    assert tab._bj_queue is not None and not tab._bj_queue.isRunning()


def test_bj_shutdown_parks_worker_that_outlasts_the_wait(qapp, monkeypatch):
    """If shutdown times out, keep a reference until the worker exits. Destroying a
    running QThread aborts the process.
    """
    import threading
    import time

    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt import device_tab as dt

    release = threading.Event()

    def _blocking_req(method, url, body):
        release.wait(10)   # block until the test releases it (hard cap so it can never hang CI)
        return 200

    monkeypatch.setattr(dt.DeviceTab, "_bj_http_request", staticmethod(_blocking_req))
    dt._BJ_KEEPALIVE_WORKERS.clear()
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    tab._bj_build_controller()

    tab._bj_stop()
    q = tab._bj_queue
    assert q is not None
    in_flight = False
    for _ in range(400):
        qapp.processEvents()
        with q._cond:
            in_flight = q._processing
        if in_flight:
            break
        time.sleep(0.005)
    assert in_flight, "the blocking op should be running before we shut down"

    tab.shutdown(wait_ms=50)
    assert q in dt._BJ_KEEPALIVE_WORKERS
    assert q.isRunning()

    release.set()
    q.wait(5000)
    dt._BJ_KEEPALIVE_WORKERS.discard(q)


def test_arm_then_stop_last_payload_is_idle(qapp, monkeypatch):
    """A stale request must never undo STOP. Check the final state on the mock
    transport.
    """
    from PyQt5.QtWidgets import QMessageBox

    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt.device_tab import DeviceTab

    sent = []
    monkeypatch.setattr(
        DeviceTab, "_bj_http_request",
        staticmethod(lambda method, url, body: sent.append(body) or 200),
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Yes)
    tab = _tab()
    tab._bj_map = ControlMap(
        http_calls={Mode.IDLE: ("POST", "/mode", "idle"), Mode.WIFI: ("POST", "/mode", "wifi")},
        validated=True,
    )
    tab._bj_build_controller()
    tab._bj_attest.setChecked(True)

    tab._bj_set_mode(Mode.WIFI)
    tab._bj_stop()
    _drain_bj(tab, qapp)

    assert sent, "something should have reached the device"
    assert sent[-1] == "idle", f"last payload must be the Idle/STOP frame, got {sent!r}"
    assert "stop sent" in tab._bj_status.text().lower()


def test_queue_stop_purges_pending_arms_but_keeps_stop(qapp):
    """Inspect the queue before starting the worker. STOP must survive and supersede
    pending arm requests regardless of scheduling.
    """
    from src.ui.qt.device_tab import _BjCommandQueue

    q = _BjCommandQueue()
    q.enqueue(1, "arm", lambda: "a1")
    q.enqueue(2, "arm", lambda: "a2")
    q.enqueue(3, "stop", lambda: "stop")
    assert [op[1] for op in q._deque] == ["stop"]
    assert q._deque[0][0] == 3
    q.enqueue(4, "arm", lambda: "a4")
    assert [op[1] for op in q._deque] == ["stop", "arm"]


def test_arm_disabled_while_op_pending_reenabled_when_idle(qapp, monkeypatch):
    """Disable arming while work is pending to prevent a race with STOP. STOP must
    remain available.
    """
    from PyQt5.QtWidgets import QMessageBox

    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt.device_tab import DeviceTab

    monkeypatch.setattr(DeviceTab, "_bj_http_request", staticmethod(lambda *a, **k: 200))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Yes)
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.WIFI: ("POST", "/mode", "wifi")}, validated=True)
    tab._bj_build_controller()
    tab._bj_attest.setChecked(True)
    assert all(b.isEnabled() for b in tab._bj_arm_btns)

    tab._bj_set_mode(Mode.WIFI)   # enqueue emits busy_changed(True) synchronously on the GUI thread
    assert all(not b.isEnabled() for b in tab._bj_arm_btns)
    assert tab._bj_stop_btn.isEnabled()

    _drain_bj(tab, qapp)
    assert all(b.isEnabled() for b in tab._bj_arm_btns)


def test_the_terminal_is_written_on_the_gui_thread(qapp, monkeypatch):
    """The controller reports from the worker, and a text box may be touched on the GUI
    thread only."""
    import threading

    from src.core.bluejammer_control import ControlMap, Mode
    from src.ui.qt.device_tab import DeviceTab

    monkeypatch.setattr(DeviceTab, "_bj_http_request", staticmethod(lambda *a: 200))
    tab = _tab()
    tab._bj_map = ControlMap(http_calls={Mode.IDLE: ("POST", "/mode", "idle")}, validated=True)
    tab._bj_build_controller()
    ran_on = []
    append = tab._terminal.append

    def noted(text):
        if text.startswith("[BlueJammer"):
            ran_on.append(threading.get_ident())
        append(text)

    monkeypatch.setattr(tab._terminal, "append", noted)
    tab._bj_stop()
    _drain_bj(tab, qapp)
    assert ran_on == [threading.get_ident()]
    assert "[BlueJammer sent: Idle" in tab._terminal.toPlainText()
