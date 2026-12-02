"""Read-only analyzer state owned by one web runtime."""

from __future__ import annotations

import threading
from collections.abc import Callable

from src.core.ble_analyzer import BleAnalyzerModel, graph_devices
from src.core.wifi_analyzer import WifiAnalyzerModel, channel_bars, security_grade


class AnalyzerState:
    def __init__(self, now: Callable[[], float]) -> None:
        self.ble = BleAnalyzerModel()
        self.wifi = WifiAnalyzerModel()
        self.lock = threading.Lock()
        self.now = now

    def attach(self, ingestor, scope) -> None:
        scope.register(ingestor.add_event_observer, ingestor.remove_event_observer,
                       self._observe)

    def _observe(self, event, _port: str) -> None:
        kind = event.event_type
        if kind not in ("ble_found", "ap_found", "rogue_ap", "client_found",
                        "handshake_captured", "pmkid_captured"):
            return
        with self.lock:
            now = self.now()
            if kind == "ble_found":
                self.ble.observe(event.data, now)
            else:
                self.wifi.observe(kind, event.data, now)

    def snapshot(self) -> dict:
        with self.lock:
            now = self.now()
            selected = graph_devices(self.ble, now)
            return {
                "ble": {
                    "summary": self.ble.summary(now=now),
                    "rows": [device.to_dict() for device in self.ble.devices()],
                    "series": {
                        device.addr: [[time, rssi] for time, rssi in device.samples
                                      if time >= now - 60.0]
                        for device in selected
                    },
                },
                "wifi": {
                    "summary": self.wifi.summary(now=now),
                    "rows": [dict(ap.to_dict(), security_grade=security_grade(ap.encryption))
                             for ap in self.wifi.access_points()],
                    "channels": [
                        {"channel": channel, "count": count, "strongest": strongest}
                        for channel, count, strongest in channel_bars(self.wifi, now)
                    ],
                },
            }
