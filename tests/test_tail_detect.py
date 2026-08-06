"""The tracker scores repeated sightings using ArgeliusLabs' Chasing-Your-Tail-NG method. A
controlled clock lets us count mobile devices across windows while excluding stationary access
points.
"""
from __future__ import annotations

from src.core.metrics import MetricsModel, ReadingKind
from src.core.tail_detect import PersistenceTracker, attach_tail_detector, tails_to_alerts
from src.protocols.base import ParsedEvent

W = 100


class _FakeIngestor:
    """A fake ingestor lets tests deliver events directly to observers."""

    def __init__(self) -> None:
        self._obs: list = []

    def add_event_observer(self, cb):
        self._obs.append(cb)

    def remove_event_observer(self, cb):
        self._obs.remove(cb)

    def fire(self, ev, port="COM4"):
        for cb in list(self._obs):
            cb(ev, port)


def _ev(event_type: str, data: dict) -> ParsedEvent:
    return ParsedEvent(event_type=event_type, data=data, raw="")


def test_score_is_fraction_of_recent_windows_seen():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2):
        t.observe("aa:bb", b * W + 5)
    now = 3 * W + 5
    assert t.score("aa:bb", now) == 0.75


def test_tails_applies_threshold_and_sorts_strongest_first():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2, 3):
        t.observe("A", b * W + 5)
    for b in (2, 3):
        t.observe("B", b * W + 5)
    t.observe("C", 3 * W + 5)
    hits = t.tails(3 * W + 5, min_persistence=0.5)
    assert [h.device for h in hits] == ["A", "B"]
    assert hits[0].persistence == 1.0 and hits[0].windows == 4


def test_ignore_list_devices_are_never_scored():
    t = PersistenceTracker(window_seconds=W, num_windows=4, ignore={"me"})
    t.observe("me", 5)
    assert t.score("me", 5) == 0.0
    assert t.tails(3 * W + 5, min_persistence=0.0) == []


def test_add_ignore_drops_an_already_tracked_device():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2, 3):
        t.observe("A", b * W + 5)
    t.add_ignore("A")
    assert t.tails(3 * W + 5, min_persistence=0.5) == []


def test_prune_drops_stale_windows():
    t = PersistenceTracker(window_seconds=W, num_windows=2)
    t.observe("A", 0 * W + 5)          # bucket 0 (stale)
    t.observe("A", 5 * W + 5)          # bucket 5
    t.prune(5 * W + 5)
    assert t.score("A", 5 * W + 5) == 0.5


def test_attach_counts_personal_detections_not_aps():
    clock = {"t": 0.0}
    ing = _FakeIngestor()
    trk = PersistenceTracker(window_seconds=W, num_windows=4)
    cb = attach_tail_detector(ing, trk, now_fn=lambda: clock["t"])

    for b in (0, 1, 2, 3):
        clock["t"] = b * W + 5
        ing.fire(_ev("client_found", {"client_mac": "de:ad"}))
    ing.fire(_ev("ap_found", {"bssid": "aa:bb", "ssid": "x"}))

    hits = trk.tails(3 * W + 5, min_persistence=0.5)
    assert [h.device for h in hits] == ["de:ad"]

    ing.remove_event_observer(cb)
    clock["t"] = 4 * W + 5
    ing.fire(_ev("ble_found", {"mac": "ff:ee"}))
    assert not any(h.device == "ff:ee" for h in trk.tails(5 * W + 5, min_persistence=0.0))


def test_attach_reads_probe_and_ble_device_keys_with_labels():
    ing = _FakeIngestor()
    trk = PersistenceTracker(window_seconds=W, num_windows=2)
    attach_tail_detector(ing, trk, now_fn=lambda: 50.0)     # bucket 0
    ing.fire(_ev("probe_request", {"mac": "11:22", "ssid": "home"}))
    ing.fire(_ev("ble_found", {"addr": "33:44", "name": "Tile"}))
    hits = {h.device: h.label for h in trk.tails(150.0, min_persistence=0.0)}
    assert "11:22" in hits and "33:44" in hits
    assert "probe" in hits["11:22"] and "BLE" in hits["33:44"]


def test_tails_to_alerts_emits_alert_only_for_flagged_tails():
    t = PersistenceTracker(window_seconds=W, num_windows=4)
    for b in (0, 1, 2, 3):
        t.observe("A", b * W + 5)
    for b in (2, 3):
        t.observe("B", b * W + 5)
    t.observe("C", 3 * W + 5)
    m = MetricsModel()
    tails_to_alerts(t, m, 3 * W + 5, min_persistence=0.5)
    assert m.latest("A", ReadingKind.ALERT) is not None
    assert m.latest("B", ReadingKind.ALERT) is not None
    assert m.latest("C", ReadingKind.ALERT) is None
    a = m.latest("A", ReadingKind.ALERT)
    assert a.extra.get("tail") is True and a.extra.get("windows") == 4
    assert "possible tail" in a.label


def test_tails_to_alerts_skips_ignored_devices():
    t = PersistenceTracker(window_seconds=W, num_windows=4, ignore={"me"})
    for b in (0, 1, 2, 3):
        t.observe("me", b * W + 5)
    m = MetricsModel()
    tails_to_alerts(t, m, 3 * W + 5, min_persistence=0.5)
    assert m.latest("me", ReadingKind.ALERT) is None
