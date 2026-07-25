"""Compare the offscreen graph with its idle rendering so a static image can't pass the widget
test."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from src.core.wifi_analyzer import WifiAnalyzerModel  # noqa: E402
from src.ui.qt.wifi_analyzer_tab import channel_bars  # noqa: E402


def test_channel_bars_baseline_and_counts():
    m = WifiAnalyzerModel()
    m.observe("ap_found", {"bssid": "00:00:00:00:00:01", "channel": 6, "rssi": -50}, now=100.0)
    m.observe("ap_found", {"bssid": "00:00:00:00:00:02", "channel": 6, "rssi": -70}, now=100.0)
    m.observe("ap_found", {"bssid": "00:00:00:00:00:03", "channel": 11, "rssi": -60}, now=100.0)
    bars = channel_bars(m, now=100.0)
    by_ch = {ch: (count, strongest) for ch, count, strongest in bars}
    assert [ch for ch, _c, _s in bars][:14] == list(range(1, 15))
    assert by_ch[6] == (2, -50)
    assert by_ch[11] == (1, -60)
    assert by_ch[1] == (0, None)


def test_channel_bars_appends_out_of_band_channel():
    m = WifiAnalyzerModel()
    m.observe("ap_found", {"bssid": "00:00:00:00:00:01", "channel": 36, "rssi": -55}, now=1.0)
    channels = [ch for ch, _c, _s in channel_bars(m, now=1.0)]
    assert channels[:14] == list(range(1, 15)) and 36 in channels


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PyQt5.QtWidgets")
    from PyQt5.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _make_tab(clock_val):
    from src.ui.qt.wifi_analyzer_tab import WifiAnalyzerTab
    tab = WifiAnalyzerTab()
    tab.set_clock(lambda: clock_val[0])
    return tab


def test_widget_ingests_events_and_fills_table(qapp):
    clock = [1000.0]
    tab = _make_tab(clock)
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": "aa:bb:cc:dd:ee:01", "ssid": "Home", "channel": 6, "rssi": -55,
                       "encryption": "WPA2"})
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": "aa:bb:cc:dd:ee:02", "ssid": "", "channel": 1, "rssi": -70,
                       "auth": "open"})   # LxveOS-shaped open network
    tab.on_wifi_event("COM4", "handshake_captured", {"bssid": "aa:bb:cc:dd:ee:01"})
    assert tab.model.ap_count == 2
    tab._refresh()
    assert tab._table.rowCount() == 2
    assert "2 present" in tab._header.text() and "1 open" in tab._header.text()
    assert "1 handshake" in tab._header.text()


def test_encryption_cell_shows_the_3tier_security_color(qapp):
    from src.ui.qt.wifi_analyzer_tab import _ENC_COLORS
    clock = [3000.0]
    tab = _make_tab(clock)
    # Stale rows are dimmed, which would override the security color.
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": "aa:bb:cc:dd:ee:01", "ssid": "OpenNet", "rssi": -50,
                       "auth": "open"})
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": "aa:bb:cc:dd:ee:02", "ssid": "WepNet", "rssi": -60,
                       "encryption": "WEP"})
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": "aa:bb:cc:dd:ee:03", "ssid": "SafeNet", "rssi": -70,
                       "encryption": "WPA2"})
    tab._refresh()
    # Look up colors by SSID because signal strength determines row order.
    seen = {tab._table.item(r, 1).text(): tab._table.item(r, 5).foreground().color().name()
            for r in range(tab._table.rowCount())}
    assert seen["OpenNet"] == _ENC_COLORS["open"].name()
    assert seen["WepNet"] == _ENC_COLORS["weak"].name()
    assert seen["SafeNet"] == _ENC_COLORS["strong"].name()


def test_vendor_column_shows_the_resolved_oui_vendor(qapp):
    """Resolve the manufacturer from the bundled IEEE table."""
    from src.core.oui import lookup_vendor
    clock = [4000.0]
    tab = _make_tab(clock)
    bssid = "00:00:01:aa:bb:cc"   # OUI 00:00:01 is a real registered prefix in the bundled table
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": bssid, "ssid": "Net", "rssi": -55, "encryption": "WPA2"})
    tab._refresh()
    vendor = lookup_vendor(bssid)
    assert vendor, "expected the bundled OUI table to resolve 00:00:01 to a real vendor"
    matched = False
    for r in range(tab._table.rowCount()):
        if tab._table.item(r, 2).text() == bssid:
            assert tab._table.item(r, 3).text() == vendor
            matched = True
    assert matched


def test_stat_grid_mirrors_the_summary(qapp):
    clock = [2000.0]
    tab = _make_tab(clock)
    tab.on_wifi_event("COM4", "ap_found",
                      {"bssid": "aa:bb:cc:dd:ee:01", "ssid": "Home", "rssi": -55, "auth": "open"})
    tab.on_wifi_event("COM4", "client_found",
                      {"mac": "11:22:33:44:55:66", "bssid": "aa:bb:cc:dd:ee:01"})
    tab.on_wifi_event("COM4", "handshake_captured", {"bssid": "aa:bb:cc:dd:ee:01"})
    tab._refresh()
    tiles = tab._stats._tiles
    assert tiles["Present"]._value.text() == "1"
    assert tiles["Seen"]._value.text() == "1"
    assert tiles["Open"]._value.text() == "1"
    assert tiles["Clients"]._value.text() == "1"
    assert tiles["Handshakes"]._value.text() == "1"
    assert tiles["Strongest"]._value.text() == "-55"


def test_idle_until_a_scan_feeds_it(qapp):
    # The graph and header should both stay idle until the first observation.
    clock = [500.0]
    tab = _make_tab(clock)
    tab._refresh()
    assert "not scanning" in tab._header.text().lower()
    assert tab._graph._receiving is False
    tab.on_wifi_event("COM4", "ap_found", {"bssid": "aa:bb:cc:dd:ee:01", "channel": 6, "rssi": -55})
    tab._refresh()
    assert tab._graph._receiving is True
    assert "1 present" in tab._header.text()


def test_receiving_lapses_when_events_stop(qapp):
    clock = [500.0]
    tab = _make_tab(clock)
    tab.on_wifi_event("COM4", "ap_found", {"bssid": "aa:bb:cc:dd:ee:01", "channel": 6, "rssi": -55})
    assert tab._is_receiving(clock[0]) is True
    assert tab._is_receiving(clock[0] + tab._ACTIVE_WINDOW_S + 1) is False


def test_render_native_ink_responds_to_data(qapp):
    from PyQt5.QtGui import QColor
    clock = [1000.0]
    tab = _make_tab(clock)

    def non_bg_pixels(img):
        bg = QColor("#0d1117").rgb()
        return sum(1 for x in range(0, img.width(), 5) for y in range(0, img.height(), 5)
                   if img.pixel(x, y) != bg)

    base = non_bg_pixels(tab.render_native(480, 200))
    for ch in (1, 6, 11):
        for k in range(3):
            tab.on_wifi_event("COM4", "ap_found",
                          {"bssid": f"aa:bb:cc:00:{ch:02d}:{k:02d}", "channel": ch, "rssi": -45})
    withbars = non_bg_pixels(tab.render_native(480, 200))
    assert withbars > base


def test_pause_freezes_repaint_but_keeps_recording(qapp):
    clock = [1000.0]
    tab = _make_tab(clock)
    tab._on_pause(True)
    tab.on_wifi_event("COM4", "ap_found", {"bssid": "aa:bb:cc:dd:ee:01", "rssi": -55})
    tab._refresh()
    assert tab._table.rowCount() == 0
    assert tab.model.ap_count == 1  # Pausing the view leaves the model running.
    tab._on_pause(False)
    tab._refresh()
    assert tab._table.rowCount() == 1


def test_clear_empties_the_model(qapp):
    clock = [1000.0]
    tab = _make_tab(clock)
    tab.on_wifi_event("COM4", "ap_found", {"bssid": "aa:bb:cc:dd:ee:01", "rssi": -55})
    tab._on_clear()
    assert tab.model.ap_count == 0 and tab._table.rowCount() == 0


def test_help_documents_every_stat_tile(qapp):
    from src.ui.qt.wifi_analyzer_tab import _WIFI_HELP
    help_stats = {name for _icon, name, _desc in _WIFI_HELP["statistics"]}
    grid_labels = {"Present", "Seen", "Open", "Clients", "Handshakes", "Strongest"}
    assert grid_labels <= help_stats
    assert _WIFI_HELP["title"] == "Wi-Fi Analyzer" and _WIFI_HELP["what_it_does"]
