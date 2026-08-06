"""The main window must mount the dashboard first under Device. Most controls come from the
host tabs. Selected Device uses separate widgets with the host formatters so its readouts
remain legible.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication, QPushButton  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _no_blocking_sd_probe(monkeypatch):
    """Stub Get-Disk so constructing SoftwareTab never queries local disks."""
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def _quiesce(win) -> None:
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for timer in win.findChildren(QTimer):
        timer.stop()


@pytest.fixture
def win(qapp):
    w = _make_window()
    _quiesce(w)
    w._show_subtab(w._rig_surface, w._device_dashboard)
    qapp.processEvents()
    yield w
    try:
        w.close()
    except Exception:  # noqa: BLE001
        pass
    w.deleteLater()
    qapp.processEvents()


# Check widget identity here. A copy would lose the host's live updates.
_REHOMED = [
    ("_device_tab", "_device_list",     "device list"),
    ("_device_tab", "_btn_connect",     "connect button"),
    ("_device_tab", "_firmware_combo",  "firmware combo"),
    ("_health_tab", "_cpu_gauge",       "CPU gauge"),
    ("_health_tab", "_ram_gauge",       "RAM gauge"),
    ("_health_tab", "_disk_gauge",      "disk gauge"),
    ("_health_tab", "_batt_gauge",      "battery gauge"),
    ("_health_tab", "_gps_status",      "GPS status"),
    ("_device_tab", "_terminal",        "serial terminal"),
    ("_device_tab", "_cmd_input",       "command input"),
    ("_device_tab", "_btn_send",        "send button"),
    ("_device_tab", "_bj_panel",        "BlueJammer panel"),
    ("_device_tab", "_mesh_panel",      "Meshtastic panel"),
]

# Each Selected Device readout, including the ARM/SAFE lamp, must be mounted.
_MIRRORED = [
    ("_sd_arm",    "ARM/SAFE lamp"),
    ("_sd_health", "health chip"),
    ("_sd_caps",   "capabilities readout"),
    ("_sd_telem",  "telemetry readout"),
    ("_sd_alert",  "alert readout"),
    ("_sd_snap",   "airspace snapshot"),
]


def test_dashboard_is_the_first_device_subtab(win):
    assert win._rig_surface.widget(0) is win._device_dashboard


@pytest.mark.parametrize("host_attr,widget_attr,label", _REHOMED,
                         ids=[c[2] for c in _REHOMED])
def test_rehomed_widget_is_live_and_under_dashboard(win, host_attr, widget_attr, label):
    host = getattr(win, host_attr)
    widget = getattr(host, widget_attr, None)
    assert widget is not None, f"host lost {widget_attr} — density source gone ({label})"
    assert win._device_dashboard.isAncestorOf(widget), (
        f"{label} exists but is NOT under the mounted Dashboard — front door dropped it")


@pytest.mark.parametrize("dash_attr,label", _MIRRORED, ids=[c[1] for c in _MIRRORED])
def test_selected_device_field_is_surfaced_fresh(win, dash_attr, label):
    widget = getattr(win._device_dashboard, dash_attr, None)
    assert widget is not None, f"Selected Device mirror {dash_attr} missing — dropped ({label})"
    assert win._device_dashboard.isAncestorOf(widget), (
        f"{label} mirror exists but is NOT under the mounted Dashboard — front door dropped it")


def test_bluejammer_stop_is_mounted_and_ungated(win):
    # The BlueJammer STOP control must stay enabled and ungated on the dashboard.
    bj = getattr(win._device_tab, "_bj_panel", None)
    assert bj is not None and win._device_dashboard.isAncestorOf(bj)
    stops = [b for b in bj.findChildren(QPushButton)
             if "stop" in (b.text() or "").lower() or "stop" in (b.objectName() or "").lower()]
    assert stops, "no STOP-labelled control inside the re-homed BlueJammer panel"
    assert any(b.isEnabled() for b in stops), "every BlueJammer STOP control is disabled (gated)"


def test_selected_device_refreshes_live_per_serial_line(win):
    # The ARM lamp and alert must update on each serial line. The three-second poll is too slow.
    dash = win._device_dashboard
    line_signal = getattr(win._device_tab, "_line_signal", None)
    assert line_signal is not None and hasattr(line_signal, "line_received"), \
        "device_tab lost _line_signal.line_received — the liveness hook has no signal"
    calls = []
    dash._render_selected_device = lambda: calls.append(1)
    line_signal.line_received.emit("COM3", "status tx=1")
    assert calls, "a serial line did not refresh the Selected Device readouts — liveness lost"
