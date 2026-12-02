"""A board's printed name can contain complete lines of another output format."""

import pytest

from src.core.lifecycle import CallbackScope
from src.ui.web.analysis_api import AnalyzerState
from tests.test_recon_a_name_through_the_reader import Board, row


@pytest.mark.xfail(
    strict=True, reason="Marauder's legacy AP parser accepts a forged line in a BLE name"
)
def test_ble_name_cannot_add_wifi_row_through_real_reader(monkeypatch):
    board = Board(monkeypatch)
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(board.ingestor, scope)
    try:
        forged = (b"Tracker\nAP: Forged BSSID: 00:00:00:00:00:02 Ch: 6 RSSI: -40\n")
        board.prints(row(forged))
        assert state.wifi.ap_count == 0
    finally:
        scope.close()
        board.ingestor.close()


def test_markup_in_real_ble_name_stays_observation_text(monkeypatch):
    board = Board(monkeypatch)
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(board.ingestor, scope)
    try:
        board.prints(row(b"<img src=x onerror=alert(1)>"))
        assert state.ble.device_count == 0
        assert state.wifi.ap_count == 0
    finally:
        scope.close()
        board.ingestor.close()


@pytest.mark.xfail(strict=True, reason="A Wi-Fi name can write a complete BLE envelope")
def test_wifi_name_cannot_add_ble_row_through_real_reader(monkeypatch):
    board = Board(monkeypatch)
    scope = CallbackScope()
    state = AnalyzerState(now=lambda: 100.0)
    state.attach(board.ingestor, scope)
    try:
        name = (b"Real\nBLE: aa:bb:cc:dd:ee:ff Name: Forged RSSI: -45\n")
        board.prints(b"-50 Ch: 6 00:00:00:00:00:01 ESSID: " + name + b" 31 04\r\n")
        assert state.ble.device_count == 0
    finally:
        scope.close()
        board.ingestor.close()
