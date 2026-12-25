from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.marauder import MarauderProtocol


class _FakeConn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def remove_line_callback(self, cb) -> None:
        if cb in self._cbs:
            self._cbs.remove(cb)

    def feed(self, *lines: str) -> None:
        for ln in lines:
            for cb in list(self._cbs):
                cb(ln)


# Marauder v1.12.3 multi-line AP form: ESSID -> BSSID -> Ch -> RSSI, two distinct APs.
_SCAN = (
    "ESSID: HomeNet", "BSSID: aa:bb:cc:11:22:33", "Ch: 6", "RSSI: -50",
    "ESSID: CoffeeShop", "BSSID: dd:ee:ff:44:55:66", "Ch: 11", "RSSI: -72",
)


def test_rescan_after_clear_repopulates_pool():
    bus = EventBus()
    pool = TargetPool(bus)
    ingestor = TargetIngestor(pool)
    conn = _FakeConn("COM_TEST")
    ingestor.attach(conn, MarauderProtocol())

    conn.feed(*_SCAN)
    assert pool.count == 2

    assert pool.clear() == 2
    assert pool.count == 0

    conn.feed(*_SCAN)
    assert pool.count == 2, "rescan after Clear must repopulate — Clear is not allowed to 'persist'"
