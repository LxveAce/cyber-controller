from src.core.ble_analyzer import BleAnalyzerModel, graph_devices
from src.core.wifi_analyzer import WifiAnalyzerModel, channel_bars


def test_graph_selects_six_strongest_with_recent_samples():
    model = BleAnalyzerModel()
    for i in range(8):
        model.observe({"mac": f"00:00:00:00:00:{i:02x}", "rssi": -80 + i}, now=100.0)
    model.observe({"mac": "00:00:00:00:00:07", "rssi": -20}, now=39.0)
    selected = graph_devices(model, now=100.0)
    assert len(selected) == 6
    assert selected[0].addr == "00:00:00:00:00:07"
    assert selected[-1].addr == "00:00:00:00:00:02"
    assert graph_devices(model, now=200.0) == []


def test_channel_bars_keep_baseline_and_order_extra_channels():
    model = WifiAnalyzerModel()
    model.observe("ap_found", {"bssid": "00:00:00:00:00:01", "channel": 44, "rssi": -70}, 100)
    model.observe("ap_found", {"bssid": "00:00:00:00:00:02", "channel": 44, "rssi": -50}, 100)
    model.observe("ap_found", {"bssid": "00:00:00:00:00:03", "channel": 36, "rssi": -60}, 100)
    bars = channel_bars(model, now=100)
    assert [bar[0] for bar in bars] == [*range(1, 15), 36, 44]
    assert bars[-1] == (44, 2, -50)
    assert channel_bars(model, now=200) == [(channel, 0, None) for channel in range(1, 15)]


def test_graph_includes_window_edge_but_excludes_older_and_missing_samples():
    model = BleAnalyzerModel()
    model.observe({"mac": "00:00:00:00:00:01", "rssi": -50}, now=40.0)
    model.observe({"mac": "00:00:00:00:00:02", "rssi": -10}, now=39.0)
    model.observe({"mac": "00:00:00:00:00:03"}, now=100.0)
    assert [device.addr for device in graph_devices(model, now=100.0)] == [
        "00:00:00:00:00:01"]
