"""Read-only analyzer state owned by one web runtime."""

from __future__ import annotations

import threading
from collections.abc import Callable

from src.core.ble_analyzer import BleAnalyzerModel
from src.core.wifi_analyzer import WifiAnalyzerModel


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
