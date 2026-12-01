"""FlowIntent loads the selected capture offscreen. Loading never starts recovery or sends
commands. Each run requires consent.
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


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    # Use a temporary capture store to protect the user's records.
    import src.core.install as _install
    monkeypatch.setattr(_install, "captures_dir", lambda: tmp_path)
    w = _make_window()
    try:
        w._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for t in w.findChildren(QTimer):
        t.stop()
    yield w
    try:
        w.close()
    except Exception:  # noqa: BLE001
        pass
    w.deleteLater()
    qapp.processEvents()


def _add_capture(win, bssid, hashfile="/tmp/hs.hc22000"):
    from src.models.capture import CaptureRecord
    rec = CaptureRecord(bssid=bssid, capture_type="eapol", ssid="TargetNet")
    rec.hc22000_path = hashfile
    win._hub.captures.add(rec)
    return rec


def test_slice_b_sends_capture_to_crack_lab(win):
    if win._wifi_analyzer is None:
        pytest.skip("WifiAnalyzerTab unavailable")
    bssid = "AA:BB:CC:DD:EE:FF"
    rec = _add_capture(win, bssid)
    win._wifi_analyzer.crack_capture_requested.emit(bssid)
    assert win._tabs.currentWidget() is win._crack_surface
    assert win._crack_surface.currentWidget() is win._crack_lab_tab
    assert win._crack_lab_tab._capture_edit.text() == "/tmp/hs.hc22000"
    assert win._crack_lab_tab._active_capture_key == rec.key
    assert win._crack_lab_tab._bssid_edit.text() == bssid


def test_slice_b_prefers_a_crackable_record(win):
    # If a BSSID has multiple capture records, the resolve picks one with a crackable artifact.
    if win._wifi_analyzer is None:
        pytest.skip("WifiAnalyzerTab unavailable")
    from src.models.capture import CaptureRecord
    bssid = "00:11:22:33:44:55"
    bare = CaptureRecord(bssid=bssid, capture_type="pmkid", ssid="N")   # not crackable (no file)
    win._hub.captures.add(bare)
    good = _add_capture(win, bssid, hashfile="/tmp/good.hc22000")       # eapol with a file
    win._wifi_analyzer.crack_capture_requested.emit(bssid)
    assert win._crack_lab_tab._active_capture_key == good.key
    assert win._crack_lab_tab._capture_edit.text() == "/tmp/good.hc22000"


def test_slice_b_does_not_take_a_board_s_path_for_a_file(win, monkeypatch):
    # A record whose only path is the one a board named is not the crackable one: the record
    # with an inline line is loaded, from a file the app wrote, and the board's path never is.
    if win._wifi_analyzer is None:
        pytest.skip("WifiAnalyzerTab unavailable")
    from PyQt5.QtWidgets import QMessageBox

    from src.models.capture import CaptureRecord
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr("src.ui.qt.crack_lab_tab.inform", lambda *a, **k: None)
    bssid = "aa:bb:cc:dd:ee:ff"
    board = "\\\\no-such-host.invalid\\share\\hs.pcap"
    win._hub.captures.add(CaptureRecord(bssid=bssid, capture_type="eapol", pcap_path=board))
    line = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"
    inline = CaptureRecord(bssid=bssid, capture_type="pmkid", hc22000_line=line,
                           pcap_path=board)
    win._hub.captures.add(inline)
    win._wifi_analyzer.crack_capture_requested.emit(bssid)
    assert win._crack_lab_tab._active_capture_key == inline.key
    assert win._crack_lab_tab._capture_edit.text().endswith(".hc22000")


def test_slice_b_no_capture_for_bssid_is_a_safe_noop(win):
    # A missing capture must leave the current view unchanged.
    if win._wifi_analyzer is None:
        pytest.skip("WifiAnalyzerTab unavailable")
    before = win._tabs.currentWidget()
    win._wifi_analyzer.crack_capture_requested.emit("66:66:66:66:66:66")
    assert win._tabs.currentWidget() is before
