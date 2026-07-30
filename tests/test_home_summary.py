"""Home reads session counts from the same hub as the shell. Target and capture events refresh the
summary between polls.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _no_blocking_sd_probe(monkeypatch):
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
    yield w
    try:
        w.close()
    except Exception:  # noqa: BLE001
        pass
    w.deleteLater()
    qapp.processEvents()


def _target():
    from src.models.target import Target, TargetType
    return Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM3")


def test_summary_shows_on_grid_and_hides_inside_a_domain(win):
    from src.ui.qt.operate_home import OperateHome
    home = OperateHome()                         # bare: wifi/ble build in-place screens
    home.show_home()
    assert not home._summary.isHidden()          # the landing header belongs to the grid
    home.show_domain("wifi")                     # an in-place domain (gps/subghz are roadmap now)
    assert home._summary.isHidden()              # gone inside a domain screen (full height)
    home.show_home()
    assert not home._summary.isHidden()          # back on the grid -> back on screen


def test_set_summary_updates_the_metric_strip(win):
    m = win._operate_home._summary._metrics
    win._operate_home.set_summary(2, 3, 1, "armed")
    assert m["devices"].text() == "2 devices"
    assert m["targets"].text() == "3 targets"
    assert m["captures"].text() == "1 capture"
    assert m["armed"].text() == "ARMED"
    win._operate_home.set_summary(1, 0, 0, "")
    assert m["devices"].text() == "1 device"
    assert m["targets"].text() == "0 targets"
    assert m["armed"].text() == ""


def test_refresh_reads_live_hub_counts(win):
    win._pool.add(_target())
    win._refresh_home_summary()
    assert win._operate_home._summary._metrics["targets"].text() == "1 target"


def test_target_bus_event_refreshes_the_summary(win):
    win._pool.add(_target())
    win._bus.publish("target.added", {})
    assert win._operate_home._summary._metrics["targets"].text() == "1 target"


def test_last_capture_shows_the_most_recent_from_the_store(win):
    from src.models.capture import CaptureRecord
    win._hub.captures.add(
        CaptureRecord(bssid="AA:BB:CC:DD:EE:FF", ssid="HomeNet", capture_type="eapol"))
    win._refresh_home_summary()
    text = win._operate_home._summary._last.text()
    assert "HomeNet" in text and "eapol" in text


def test_last_capture_is_optional_and_empty_by_default(win):
    m = win._operate_home._summary._last
    win._operate_home.set_summary(1, 0, 0, "")
    assert m.text() == ""
    win._operate_home.set_summary(1, 0, 1, "", "HomeNet (eapol)")
    assert "HomeNet (eapol)" in m.text()
