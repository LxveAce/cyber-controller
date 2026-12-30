"""Flag devices that keep reappearing over time and, with GPS, across locations. This is CC's
own take on the method from ArgeliusLabs' **Chasing-Your-Tail-NG** (MIT) — time-window
persistence scoring over probe-request / BLE / client detections, with an ignore list for
your own devices. The algorithm here is a clean reimplementation of that documented approach
(rolling fixed-size time windows; a device present across many windows scores high),
attributed to ArgeliusLabs/Chasing-Your-Tail-NG.

Awareness-first + read-only: this only OBSERVES and SCORES. It flags "a device keeps
reappearing"; it never acts on that device — no attack, no transmit. safety.py is untouched.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from src.core import oui
from src.core.metrics import Medium, MetricsModel, Reading, ReadingKind
from src.core.observe.feed import AtClose, EventFeed, Heard, Listening
from src.protocols.events import BleSeen, ClientSeen, Mac


@dataclass
class TailHit:
    """One device scored as a possible tail: its key, a human label, its persistence [0..1], and the
    count of distinct recent windows it appeared in."""

    device: str
    label: str
    persistence: float
    windows: int


def tail_label(hit: TailHit) -> str:
    """Resolve unnamed sightings only when a viewer asks for them."""
    if hit.label:
        return hit.label
    medium, _, address = hit.device.partition(":")
    if medium not in ("ble", "client"):
        return ""
    mac = Mac.of(address)
    if mac is None:
        return ""
    return oui.lookup_vendor(mac) or mac.lower()


class PersistenceTracker:
    """Score the fraction of the last num_windows fixed window_seconds slots with at least one
    sighting. A score of 1.0 means every window, 0.0 none. Callers supply timestamps
    explicitly, using time.time() in the app.
    """

    def __init__(self, window_seconds: int = 300, num_windows: int = 4,
                 ignore: "set[str] | None" = None) -> None:
        self.window_seconds = max(1, int(window_seconds))
        self.num_windows = max(1, int(num_windows))
        self._lock = threading.RLock()
        self._latest_window: int | None = None
        self.ignore: set[str] = set(ignore or ())
        self._seen: dict[str, set[int]] = {}   # device -> set of bucket indices seen
        self._label: dict[str, str] = {}       # device -> best human label

    def _bucket(self, ts: float) -> int:
        return int(ts // self.window_seconds)

    def take(self, event: BleSeen | ClientSeen, heard: Heard) -> None:
        """Count the window when the board was heard, even if delivery waited."""
        label = ""
        if isinstance(event, BleSeen):
            device = "ble:" + event.address.lower()
            if event.name and not event.name_incomplete:
                label = event.name
        elif isinstance(event, ClientSeen):
            device = "client:" + event.address.lower()
        else:
            raise TypeError(f"the tail tracker does not take a {type(event).__name__}")

        window = self._bucket(heard.wall)
        with self._lock:
            if self._latest_window is None or window > self._latest_window:
                self.prune(heard.wall)
                self._latest_window = window
            self.observe(device, heard.wall, label)

    def observe(self, device: str, ts: float, label: str = "") -> None:
        """Record that *device* was seen at *ts*. Ignored devices are dropped. A non-empty *label*
        updates the device's display label."""
        with self._lock:
            if not device or device in self.ignore:
                return
            self._seen.setdefault(device, set()).add(self._bucket(ts))
            if label:
                self._label[device] = label

    def prune(self, now: float) -> None:
        """Drop observations older than the last ``num_windows`` windows (bounded memory)."""
        oldest = self._bucket(now) - self.num_windows + 1
        with self._lock:
            for device in list(self._seen):
                kept = {b for b in self._seen[device] if b >= oldest}
                if kept:
                    self._seen[device] = kept
                else:
                    self._seen.pop(device, None)
                    self._label.pop(device, None)

    def score(self, device: str, now: float) -> float:
        """Fraction of the last ``num_windows`` windows *device* was in, at time *now* ([0..1])."""
        cur = self._bucket(now)
        oldest = cur - self.num_windows + 1
        with self._lock:
            recent = sum(1 for b in self._seen.get(device, ()) if oldest <= b <= cur)
            return recent / self.num_windows

    def tails(self, now: float, min_persistence: float = 0.5) -> list[TailHit]:
        """Every non-ignored device whose persistence at *now* is >= *min_persistence*, strongest
        first. Prunes stale data first, so a device that stopped following drops off."""
        hits: list[TailHit] = []
        with self._lock:
            self.prune(now)
            for device in self._seen:
                if device in self.ignore:
                    continue
                score = self.score(device, now)
                if score >= min_persistence:
                    windows = round(score * self.num_windows)
                    hits.append(TailHit(device, self._label.get(device, ""), score, windows))
        return sorted(hits, key=lambda h: (-h.persistence, h.device))

    def add_ignore(self, device: str) -> None:
        """Drop your own device and exclude it from future scoring."""
        with self._lock:
            self.ignore.add(device)
            self._seen.pop(device, None)
            self._label.pop(device, None)


def listen_for_tails(feed: EventFeed, tracker: PersistenceTracker) -> Listening:
    return feed.on(tracker.take, BleSeen, ClientSeen, name="tail tracker", queue=4096,
                   at_close=AtClose.DROP, raw=False)


# Detections that represent a personal / mobile device that could be following you. APs are excluded
# (a stationary access point isn't a tail); probe requests + BLE + client stations are the signal.
_TAIL_EVENTS = ("probe_request", "ble_found", "client_found")


def _device_key(event_type: str, data: dict) -> str:
    """A stable per-device key for a tail-relevant detection (its MAC/addr), or "" to skip."""
    if event_type == "probe_request":
        return str(data.get("mac") or data.get("client_mac") or "").strip()
    if event_type == "ble_found":
        return str(data.get("mac") or data.get("addr") or "").strip()
    if event_type == "client_found":
        return str(data.get("client_mac") or data.get("mac") or "").strip()
    return ""


def _device_label(event_type: str, data: dict) -> str:
    kinds = {"probe_request": "probe", "ble_found": "BLE", "client_found": "client"}
    kind = kinds.get(event_type, "")
    name = str(data.get("name") or data.get("ssid") or "").strip()
    return f"{kind} {name}".strip() if name else kind


def attach_tail_detector(ingestor: Any, tracker: PersistenceTracker,
                         now_fn: "Callable[[], float] | None" = None) -> Callable[[Any, str], None]:
    """Observe only probe_request, ble_found and client_found via add_event_observer. No routing
    changes or sends. now_fn defaults to time.time. Return the callback for
    ingestor.remove_event_observer.
    """
    clock = now_fn or time.time

    def _feed(ev: Any, port: str) -> None:
        et = getattr(ev, "event_type", "") or ""
        if et not in _TAIL_EVENTS:
            return
        d = getattr(ev, "data", {}) or {}
        key = _device_key(et, d)
        if key:
            tracker.observe(key, clock(), label=_device_label(et, d))

    ingestor.add_event_observer(_feed)
    return _feed


def tails_to_alerts(tracker: PersistenceTracker, model: MetricsModel, now: float,
                    min_persistence: float = 0.5) -> list[Reading]:
    """Store and return per-device Dashboard ALERT readings for repeated sightings at
    caller-supplied *now*. TailDetect polls this without taking any action against devices.
    """
    out: list[Reading] = []
    for hit in tracker.tails(now, min_persistence):
        pct = int(round(hit.persistence * 100))
        label = f"possible tail: {hit.label or hit.device} ({pct}%, {hit.windows} windows)"
        reading = Reading(ReadingKind.ALERT, Medium.UNKNOWN, hit.persistence, "", label,
                          device_source=hit.device,
                          extra={"tail": True, "persistence": hit.persistence,
                                 "windows": hit.windows})
        out.append(model.update(reading))
    return out
