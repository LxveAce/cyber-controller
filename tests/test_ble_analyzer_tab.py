"""Compare the offscreen graph with an empty grid. Pixel coordinates alone cannot show
whether the widget drew the samples.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from src.core.ble_analyzer import BleAnalyzerModel  # noqa: E402
from src.ui.qt.ble_analyzer_tab import (  # noqa: E402
    device_color,
    graph_devices,
    rssi_to_y,
    time_to_x,
)


def test_rssi_to_y_maps_and_clamps():
    assert rssi_to_y(-30, 10.0, 100.0) == 10.0
    assert rssi_to_y(-100, 10.0, 100.0) == 110.0
    assert rssi_to_y(-65, 0.0, 70.0) == pytest.approx(35.0, abs=0.5)
    assert rssi_to_y(0, 10.0, 100.0) == 10.0
    assert rssi_to_y(-140, 10.0, 100.0) == 110.0


def test_time_to_x_newest_at_right():
    assert time_to_x(1000.0, 1000.0, 60.0, 40.0, 600.0) == 640.0
    assert time_to_x(940.0, 1000.0, 60.0, 40.0, 600.0) == 40.0
    assert time_to_x(500.0, 1000.0, 60.0, 40.0, 600.0) == 40.0
    assert time_to_x(970.0, 1000.0, 60.0, 40.0, 600.0) == pytest.approx(340.0, abs=0.5)


def test_device_color_cycles():
    assert device_color(0) == device_color(8)
    assert device_color(0) != device_color(1)


def test_graph_devices_picks_strong_fresh_in_window():
    m = BleAnalyzerModel()
    m.observe({"mac": "00:00:00:00:00:01", "rssi": -40}, now=100.0)  # strong, in window
    m.observe({"mac": "00:00:00:00:00:02", "rssi": -90}, now=100.0)  # weak, in window
    m.observe({"mac": "00:00:00:00:00:03", "rssi": -50}, now=1.0)  # Outside the time window.
    m.observe({"mac": "00:00:00:00:00:04"}, now=100.0)              # no rssi -> no line
    lines = graph_devices(m, now=100.0, window_s=60.0, limit=6)
    addrs = [d.addr[-1] for d in lines]
    assert "1" in addrs and "2" in addrs
    assert "3" not in addrs
    assert "4" not in addrs
    assert addrs[0] == "1"


def test_graph_devices_respects_limit():
    m = BleAnalyzerModel()
    for i in range(10):
        m.observe({"mac": f"00:00:00:00:00:{i:02d}", "rssi": -40 - i}, now=100.0)
    assert len(graph_devices(m, now=100.0, limit=6)) == 6


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PyQt5.QtWidgets")
    from PyQt5.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _make_tab(clock_val):
    from src.ui.qt.ble_analyzer_tab import BleAnalyzerTab
    tab = BleAnalyzerTab()
    tab.set_clock(lambda: clock_val[0])
    return tab


def test_widget_ingests_events_and_fills_table(qapp):
    clock = [1000.0]
    tab = _make_tab(clock)
    tab.on_ble_event("COM4", {"mac": "aa:bb:cc:dd:ee:01", "name": "Watch", "rssi": -55})
    tab.on_ble_event("COM23", {"addr": "aa:bb:cc:dd:ee:02", "rssi": -70, "tracker": 1})  # LxveOS
    assert tab.model.device_count == 2
    tab._refresh()
    assert tab._table.rowCount() == 2
    assert "2 present" in tab._header.text() and "1 tracker" in tab._header.text()


def test_biscuit_stat_grid_mirrors_the_summary(qapp):
    clock = [2000.0]
    tab = _make_tab(clock)
    tab.on_ble_event("COM4", {"mac": "aa:bb:cc:dd:ee:01", "name": "Watch", "rssi": -55})
    tab.on_ble_event("COM23", {"addr": "aa:bb:cc:dd:ee:02", "rssi": -70, "tracker": 1})
    tab._refresh()
    tiles = tab._stats._tiles
    assert tiles["Present"]._value.text() == "2"
    assert tiles["Seen"]._value.text() == "2"
    assert tiles["Trackers"]._value.text() == "1"
    assert tiles["Strongest"]._value.text() == "-55"
    from src.ui.qt.ble_analyzer_tab import _BLE_HELP
    assert _BLE_HELP["title"] == "BLE Analyzer" and _BLE_HELP["what_it_does"]


def test_idle_until_a_scan_feeds_it(qapp):
    # Opening the view does not imply a scan is running. Both header and graph need recent
    # observations before indicating activity.
    clock = [500.0]
    tab = _make_tab(clock)
    tab._refresh()
    assert "not scanning" in tab._header.text().lower()
    assert tab._graph._receiving is False
    tab.on_ble_event("COM4", {"mac": "aa:bb:cc:dd:ee:01", "rssi": -55})
    tab._refresh()
    assert tab._graph._receiving is True
    assert "1 present" in tab._header.text()


def test_receiving_lapses_when_events_stop(qapp):
    clock = [500.0]
    tab = _make_tab(clock)
    tab.on_ble_event("COM4", {"mac": "aa:bb:cc:dd:ee:01", "rssi": -55})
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

    base = non_bg_pixels(tab.render_native(480, 240))
    # Feed a device a spread of samples across the window so its line has real extent.
    for k in range(8):
        clock[0] = 1000.0 + k * 5
        tab.on_ble_event("COM4", {"mac": "aa:bb:cc:dd:ee:aa", "name": "Beacon", "rssi": -45 + k})
    withline = non_bg_pixels(tab.render_native(480, 240))
    assert withline > base


def test_pause_freezes_repaint_but_keeps_recording(qapp):
    clock = [1000.0]
    tab = _make_tab(clock)
    tab._on_pause(True)
    tab.on_ble_event("COM4", {"mac": "aa:bb:cc:dd:ee:01", "rssi": -55})
    tab._refresh()
    assert tab._table.rowCount() == 0
    assert tab.model.device_count == 1
    tab._on_pause(False)
    tab._refresh()
    assert tab._table.rowCount() == 1


class _Cmd:
    def __init__(self, port, fw, cmd):
        self.port, self.firmware, self.command, self.pre_commands = port, fw, cmd, ()


class _Plan:
    def __init__(self, concrete):
        self.concrete, self.worst_danger, self.skipped = concrete, "", []


class _FakeEngine:
    """Minimal broadcast engine: BLE_SCAN -> the native scan verb; STOP_ALL -> its stop."""

    def __init__(self, concrete=1):
        self._concrete = concrete
        self.dispatched = []

    def plan(self, verb):
        from src.core.broadcast import BroadcastVerb
        cmd = "sniffbt" if verb == BroadcastVerb.BLE_SCAN else "stopscan"
        return _Plan([_Cmd("COM3", "marauder", cmd) for _ in range(self._concrete)])

    def dispatch(self, plan, confirmed=False, *, origin):
        from src.core.device_manager import Origin
        assert origin is Origin.PERSON
        self.dispatched.append([c.command for c in plan.concrete])
        return []


def test_scan_controller_dispatches_scan_and_stop(qapp):
    import time
    from src.ui.qt.ble_analyzer_tab import BleScanController
    eng = _FakeEngine(concrete=2)
    ctrl = BleScanController(eng)
    assert ctrl.target_count() == 2
    assert ctrl.start() == 2
    time.sleep(0.1)
    assert eng.dispatched == [["sniffbt", "sniffbt"]]
    ctrl.stop()
    time.sleep(0.1)
    assert eng.dispatched[-1] == ["stopscan", "stopscan"]


def test_scan_controller_no_targets_sends_nothing(qapp):
    from src.ui.qt.ble_analyzer_tab import BleScanController
    ctrl = BleScanController(_FakeEngine(concrete=0))
    assert ctrl.target_count() == 0
    assert ctrl.start() == 0


def test_analyzer_start_stop_pill_wiring(qapp):
    from src.ui.qt.ble_analyzer_tab import BleScanController
    tab = _make_tab([1000.0])
    tab._scan = BleScanController(_FakeEngine(concrete=1))
    tab._refresh()
    assert tab._scan_btn.isEnabled() and tab._scan_btn.text() == "Start"
    tab._on_start_scan()
    assert tab._scanning and tab._scan_btn.text() == "Stop"
    tab._on_stop_scan()
    assert not tab._scanning and tab._scan_btn.text() == "Start"


def test_analyzer_without_controller_disables_start(qapp):
    tab = _make_tab([1000.0])
    assert tab._scan is None
    assert not tab._scan_btn.isEnabled()


def test_ble_help_documents_every_stat_tile(qapp):
    from src.ui.qt.ble_analyzer_tab import _BLE_HELP
    help_stats = {name for _icon, name, _desc in _BLE_HELP["statistics"]}
    grid_labels = {"Present", "Seen", "Trackers", "Named", "Strongest"}
    assert grid_labels <= help_stats
