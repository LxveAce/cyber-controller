"""Serial and target pool limits with simulated input. No real ports are opened."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest


serial_handler = pytest.importorskip("src.core.serial_handler")  # imports `serial` at module top
pytest.importorskip("serial")
SerialConnection = serial_handler.SerialConnection


class _Scripted:
    """Minimal fake serial: returns scripted chunks, then idles returning b"" (no hot-spin)."""

    def __init__(self, chunks) -> None:
        self.is_open = True
        self._chunks = list(chunks)

    @property
    def in_waiting(self) -> int:
        return len(self._chunks[0]) if self._chunks else 0

    def read(self, _n):
        if self._chunks:
            return self._chunks.pop(0)
        time.sleep(0.005)
        return b""

    def close(self) -> None:
        self.is_open = False


def _run(conn) -> threading.Thread:
    conn._set_state(serial_handler.ConnectionState.CONNECTED)
    th = threading.Thread(target=conn._reader_loop, daemon=True)
    th.start()
    return th


def test_reader_loop_caps_unbounded_buffer(monkeypatch) -> None:
    # Flush at the buffer limit because a device may never send a newline.
    monkeypatch.setattr(serial_handler, "_MAX_LINE_CHARS", 64)
    conn = SerialConnection("X")
    got: list[str] = []
    done = threading.Event()
    conn.on_line(lambda ln: (got.append(ln), done.set()))
    conn._serial = _Scripted([b"Z" * 200])  # 200 bytes, no CR/LF, over the patched 64-char cap
    th = _run(conn)
    assert done.wait(2.0), "oversized unterminated buffer was never flushed (would grow unbounded)"
    conn._stop_event.set()
    th.join(timeout=2.0)
    assert got and set(got[0]) == {"Z"} and len(got[0]) > 64


def test_reader_loop_below_cap_stays_buffered(monkeypatch) -> None:
    # A buffer limit must never flush an ordinary partial line early.
    monkeypatch.setattr(serial_handler, "_MAX_LINE_CHARS", 1024)
    conn = SerialConnection("X")
    got: list[str] = []
    conn.on_line(got.append)
    conn._serial = _Scripted([b"partial-no-terminator"])  # 21 bytes, below the cap
    th = _run(conn)
    time.sleep(0.15)  # let the loop consume the chunk and idle
    conn._stop_event.set()
    th.join(timeout=2.0)
    assert got == []


_SUBGHZ_BASE = "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92 MHz | RSSI: "


@pytest.mark.parametrize("rssi", ["9" * 400, "-" + "9" * 400])
def test_huge_magnitude_subghz_rssi_does_not_raise(rssi: str) -> None:
    # A few-hundred-digit RSSI is a valid float SHAPE, so it passes the RSSI regex — but float() of it
    # is +/-inf and int(inf) raises OverflowError, which pre-fix killed the reader thread. It must
    # degrade to "no rssi" while still reporting the signal.
    from src.protocols.base import ParsedEvent
    from src.protocols.flipper import FlipperProtocol

    ev = FlipperProtocol().parse_line(_SUBGHZ_BASE + rssi)
    assert isinstance(ev, ParsedEvent)
    assert ev.event_type == "subghz_found"
    assert "rssi" not in ev.data  # unconvertible RSSI dropped, not crashed


def test_pool_evicts_oldest_when_over_cap(monkeypatch) -> None:
    # Rotating addresses can fill the pool. Subscribers need a removal event when a target is
    # evicted.
    import src.core.cross_comm as cross_comm
    from src.models.target import Target, TargetType

    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", 3)
    bus = cross_comm.EventBus()
    removed: list[dict] = []
    bus.subscribe("target.removed", lambda _topic, payload: removed.append(payload))
    pool = cross_comm.TargetPool(bus)

    base = datetime(2020, 1, 1, tzinfo=timezone.utc)
    for i in range(3):
        t = Target(mac=f"AA:BB:CC:00:00:0{i}", target_type=TargetType.BLE)
        t.last_seen = base + timedelta(seconds=i)  # ...:00 oldest ... ...:02 newest
        pool.add(t)
    assert pool.count == 3

    newest = Target(mac="AA:BB:CC:00:00:99", target_type=TargetType.BLE)
    newest.last_seen = base + timedelta(seconds=99)
    assert pool.add(newest) is True

    assert pool.count == 3  # stayed at the cap
    assert pool.get("ble:AA:BB:CC:00:00:00") is None
    assert pool.get("ble:AA:BB:CC:00:00:99") is not None  # new target admitted
    assert any(p.get("mac") == "AA:BB:CC:00:00:00" for p in removed)  # removal was broadcast


def test_pool_update_of_existing_never_evicts(monkeypatch) -> None:
    # Updating a full pool in place must not trigger eviction.
    import src.core.cross_comm as cross_comm
    from src.models.target import Target, TargetType

    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", 2)
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    pool.add(Target(mac="AA:BB:CC:00:00:01", target_type=TargetType.BLE))
    pool.add(Target(mac="AA:BB:CC:00:00:02", target_type=TargetType.BLE))
    assert pool.count == 2
    assert pool.add(Target(mac="AA:BB:CC:00:00:01", target_type=TargetType.BLE, rssi=-30)) is False
    assert pool.count == 2
    assert pool.get("ble:AA:BB:CC:00:00:01") is not None
    assert pool.get("ble:AA:BB:CC:00:00:02") is not None


def test_pool_reobservation_refreshes_recency_and_shields_from_eviction(monkeypatch) -> None:
    # Re-observing a target refreshes its recency so it is NOT the next eviction victim. The O(1)
    # OrderedDict path (move_to_end on touch) enforces this even when targets share an identical
    # last_seen (coarse clocks) — where the old min()-scan would tie and wrongly evict by insertion
    # order instead of by genuine recency.
    import src.core.cross_comm as cross_comm
    from src.models.target import Target, TargetType

    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", 3)
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    for suffix in ("01", "02", "03"):
        t = Target(mac=f"AA:BB:CC:00:00:{suffix}", target_type=TargetType.BLE)
        t.last_seen = stamp  # identical timestamps: a min()-scan would tie on insertion order
        pool.add(t)

    # Re-observe the OLDEST (first-inserted) key: this moves it off the eviction front.
    assert pool.add(Target(mac="AA:BB:CC:00:00:01", target_type=TargetType.BLE, rssi=-40)) is False

    # A new key now evicts :02 (the new LRU), NOT the just-re-observed :01.
    assert pool.add(Target(mac="AA:BB:CC:00:00:99", target_type=TargetType.BLE)) is True
    assert pool.count == 3
    assert pool.get("ble:AA:BB:CC:00:00:01") is not None  # shielded by re-observation
    assert pool.get("ble:AA:BB:CC:00:00:02") is None      # the genuine least-recently-seen went
    assert pool.get("ble:AA:BB:CC:00:00:99") is not None


def _ingestor():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.target_ingest import TargetIngestor

    return TargetIngestor(TargetPool(EventBus()))


class _SubGhzEv:
    event_type = "subghz_found"

    def __init__(self, **data) -> None:
        self.data = data


def test_subghz_distinct_signals_on_same_band_do_not_collapse() -> None:
    # Different remotes can share the same frequency.
    ing = _ingestor()
    a = ing._event_to_target(_SubGhzEv(frequency="433.92", protocol="Princeton", key="0x001234"), "COM9")
    b = ing._event_to_target(_SubGhzEv(frequency="433.92", protocol="CAME", key="0x00ABCD"), "COM9")
    assert a is not None and b is not None
    assert a.mac != b.mac and a.key != b.key
    ing._pool.add(a)
    ing._pool.add(b)
    assert ing._pool.count == 2


def test_subghz_same_signal_still_dedupes() -> None:
    ing = _ingestor()
    first = ing._event_to_target(_SubGhzEv(frequency="433.92", protocol="Princeton", key="0x001234"), "COM9")
    again = ing._event_to_target(_SubGhzEv(frequency="433.92", protocol="Princeton", key="0x001234"), "COM9")
    assert first.key == again.key
    ing._pool.add(first)
    ing._pool.add(again)
    assert ing._pool.count == 1


def test_subghz_preserves_label_data_and_frequency() -> None:
    # Keep the original display fields and frequency available despite the composite key.
    ing = _ingestor()
    t = ing._event_to_target(_SubGhzEv(frequency="433.92", protocol="Princeton", key="0x001234", rssi=-40), "COM9")
    assert t.ssid == "Princeton"
    assert t.extra["data"] == "0x001234"
    assert t.extra["frequency"] == "433.92"
    assert t.rssi == -40


def test_subghz_freq_only_device_degrades_to_freq_key() -> None:
    # Frequency alone is the fallback when neither protocol nor data is available.
    ing = _ingestor()
    t = ing._event_to_target(_SubGhzEv(frequency="315.0"), "COM8")
    assert t.mac == "315.0"
    assert t.extra["frequency"] == "315.0"
