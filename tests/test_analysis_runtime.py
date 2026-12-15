from types import SimpleNamespace

from src.core.lifecycle import CallbackScope
from src.ui.web.analysis_api import AnalyzerState


class Stream:
    def __init__(self):
        self.observers = []

    def add_event_observer(self, observer):
        self.observers.append(observer)

    def remove_event_observer(self, observer):
        self.observers.remove(observer)

    @property
    def analyzers(self):
        return [seen for seen in self.observers if "AnalyzerState" in seen.__qualname__]

    def emit(self, kind, data):
        for observer in tuple(self.observers):
            observer(SimpleNamespace(event_type=kind, data=data), "synthetic")


def test_analyzers_receive_full_events_once_and_detach():
    stream = Stream()
    first_scope = CallbackScope()
    first = AnalyzerState(now=lambda: 100.0)
    first.attach(stream, first_scope)
    assert len(stream.observers) == 1
    stream.emit("ble_found", {"addr": "aa:bb:cc:dd:ee:ff", "name": "Beacon", "tracker": 1,
                              "company": 76, "rssi": -45})
    stream.emit("ap_found", {"bssid": "00:00:00:00:00:01", "ssid": "Net", "channel": 6,
                             "auth": "WPA2", "rssi": -50})
    stream.emit("client_found", {"mac": "11:11:11:11:11:11", "ap": "00:00:00:00:00:01"})
    stream.emit("handshake_captured", {"bssid": "00:00:00:00:00:01"})
    stream.emit("pmkid_captured", {"bssid": "00:00:00:00:00:01"})
    stream.emit("rogue_ap", {"bssid": "00:00:00:00:00:02", "ssid": "Twin", "rssi": -40})
    assert first.ble.get("aa:bb:cc:dd:ee:ff") is not None
    assert first.ble.get("aa:bb:cc:dd:ee:ff").tracker is True
    assert first.ble.get("aa:bb:cc:dd:ee:ff").company == "76"
    assert first.wifi.get("00:00:00:00:00:01").client_count() == 1
    assert first.wifi.get("00:00:00:00:00:01").handshake is True
    assert first.wifi.get("00:00:00:00:00:01").pmkid is True
    assert first.wifi.get("00:00:00:00:00:02") is not None
    assert first.wifi.get("00:00:00:00:00:02").rogue is True
    first_scope.close()
    assert stream.observers == []

    second_scope = CallbackScope()
    second = AnalyzerState(now=lambda: 101.0)
    second.attach(stream, second_scope)
    stream.emit("ble_found", {"addr": "aa:bb:cc:dd:ee:ff", "rssi": -55})
    assert first.ble.get("aa:bb:cc:dd:ee:ff").hits == 1
    assert second.ble.get("aa:bb:cc:dd:ee:ff").hits == 1
    assert len(stream.observers) == 1
    second_scope.close()
