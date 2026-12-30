"""Bounded, receive-only alert processing for a drive."""

import fnmatch
import math
import os
import queue
import re
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from src.core.drive.recorder import DriveRecorder, drive_evidence
from src.core.field.alert import Alert
from src.core.field.codec import Page
from src.core.field.files import BoundedTable, LiveRing
from src.core.field.security import keep_label, parse_security

from . import quiet_hours
from .categories import load_categories
from .classify import (
    GRADES,
    Verdict,
    classify_ble,
    classify_frame,
    classify_operator,
    classify_wifi,
    everyday_apple,
    tracker_name,
)
from .evidence_log import EvidenceLog
from .notices import KINDS, Notice, Tally, Total, WatchNotices

_FAMILIES = {
    "host_wifi": "Host Wi-Fi", "host_ble": "Host Bluetooth", "deepscan": "Deep scan",
    "board": "Board", "qm_node": "Scanner node", "qm_file": "Scanner file",
    "import": "Import", "sdr": "SDR", "aircraft": "Aircraft receiver", "lora": "LoRa",
}


@cache
def _categories():
    return {item["key"]: item for item in load_categories()}


def _category(alert):
    return alert.category if alert.category in _categories() else "other"


def _sources(sources):
    counts = Counter(_FAMILIES.get(source.family, "Other") for source in sources)
    return tuple(label if n == 1 else f"{label} ({n})" for label, n in counts.items())


FIRST_HIT = {"flock", "alpr", "axon", "ring", "camera", "glasses", "drone", "hacker", "lorawan", "mine"}
FIXED = {"flock", "alpr", "ring", "camera", "raven", "lorawan"}
FLOOD_EXEMPT = {"flock", "axon", "glasses", "mine"}
INCIDENTS = {"eviltwin", "deauth", "burst"}
_CROWD = "Apple devices and headphones"
MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", re.I)
_DETECTOR_RESERVE = 16
_FALLBACK_BATCH = 16


def _lower_thread_priority() -> bool:
    """Only lower the calling thread. The recorder shares this process."""
    try:
        if sys.platform == "win32":
            import ctypes

            kernel = ctypes.WinDLL("kernel32")
            kernel.GetCurrentThread.restype = ctypes.c_void_p
            kernel.SetThreadPriority.argtypes = (ctypes.c_void_p, ctypes.c_int)
            below_normal = -1
            return bool(kernel.SetThreadPriority(kernel.GetCurrentThread(), below_normal))
        if sys.platform == "linux":
            # Linux accepts a native thread ID here. Other systems may renice the process.
            tid = threading.get_native_id()
            current = os.getpriority(os.PRIO_PROCESS, tid)
            if current < 19:
                os.setpriority(os.PRIO_PROCESS, tid, min(19, current + 5))
                return True
        if sys.platform == "darwin":
            import ctypes

            qos_class_background = 0x09
            return ctypes.CDLL(None).pthread_set_qos_class_self_np(qos_class_background, 0) == 0
    except (AttributeError, ImportError, NotImplementedError, OSError):
        pass
    return False


def _entries(values, limit, width):
    if not isinstance(values, (list, tuple)):
        return []
    result = []
    seen = set()
    for value in values:
        if not isinstance(value, str):
            continue
        entry = value.strip()[:width]
        if entry and entry.casefold() not in seen:
            result.append(entry)
            seen.add(entry.casefold())
        if len(result) == limit:
            break
    return result


def _matches(entry, address, name, *, prefix=False):
    needle = entry.replace("-", ":").casefold()
    if MAC.fullmatch(needle):
        return needle == address.casefold()
    if prefix:
        pattern = fnmatch.translate(entry.replace("[", "[[]")) if any(c in entry for c in "*?") else None
        return bool(re.fullmatch(pattern, name, re.I)) if pattern else name.casefold().startswith(entry.casefold())
    return entry.casefold() in (address.casefold(), name.casefold())


@dataclass(frozen=True)
class Quiet:
    deadline: int
    seconds: int
    scheduled_until: str | None
    unreadable: bool


class DriveWatch:
    def __init__(self, hub, load_settings, alerts_dir, patch_settings=None, *, front=None):
        self.hub = hub
        self.load_settings = load_settings
        self.patch_settings = patch_settings
        self.alerts_dir = Path(alerts_dir)
        self._front = front
        self._recorder = None
        self._evidence = None
        self._inbox = queue.Queue(maxsize=512)
        self._stop = threading.Event()
        self._worker = None
        self._subscriptions = []
        self._lock = threading.RLock()
        self._session = None
        self._settings = {}
        self._drive_settings = {}
        self._started = None
        self._settled = None
        self._previous = None
        self._totals: dict[str, Total] = {}
        self._history = LiveRing(100)
        self._devices = BoundedTable(4096, lambda row: (row["last"],))
        self._incidents = BoundedTable(64, lambda row: (row["when"],))
        self._dismissed = set()
        self._updates = BoundedTable(4096, lambda row: (row["at"],))
        self._flood = BoundedTable(1408, lambda row: (row["when"],))
        self._muted = {}
        self._adverts = BoundedTable(256, lambda row: (row["when"],))
        self._aps = BoundedTable(2048, lambda row: (row["last"],))
        self._quiet_until = 0.0
        self._silenced = BoundedTable(4096, lambda row: (row["at"],))
        self.dropped = self.delayed = self.suppressed = 0
        self.errors = 0

    def start(self, session_id):
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):
            raise ValueError("invalid session")
        with self._lock:
            if self._session is not None:
                return {"ok": not self._stop.is_set() and self._session == session_id,
                        "session_id": self._session}
            if self._worker is not None and self._worker.is_alive():
                return {"ok": False, "reason": "Alert watch is still stopping."}
            loaded = self.load_settings()
            self._settings = loaded.get("alerts", {}) if isinstance(loaded, dict) else {}
            self._drive_settings = loaded.get("drive", {}) if isinstance(loaded, dict) else {}
            prior = self._tally()
            recorder = (DriveRecorder.active(self._front.folders, session_id)
                        if self._front is not None else None)
            self._recorder = recorder
            if recorder is not None:
                recorder.count_alerts()
                self._drive_settings = recorder.prefs
                self._evidence = recorder.evidence
                if recorder.survey is None:
                    # The watch may still be saving after the recording ended and the drive moved.
                    self._evidence.front = self._front
            elif self._front is not None:
                self._evidence = drive_evidence(self._front, session_id)
            else:
                self._evidence = EvidenceLog(self.alerts_dir / f"drive_{session_id}.jsonl")
            if prior and prior.phase in ("ended", "incomplete"):
                self._previous = prior
            self._started = time.time()
            self._settled = None
            self._totals.clear()
            self._session = session_id
            self.dropped = self.delayed = self.suppressed = 0
            self.errors = 0
            self._history = LiveRing(100)
            self._devices = BoundedTable(4096, lambda row: (row["last"],))
            self._aps = BoundedTable(2048, lambda row: (row["last"],))
            self._incidents = BoundedTable(64, lambda row: (row["when"],))
            self._dismissed = set()
            self._updates = BoundedTable(4096, lambda row: (row["at"],))
            self._flood = BoundedTable(1408, lambda row: (row["when"],))
            self._muted = {}
            self._adverts = BoundedTable(256, lambda row: (row["when"],))
            self._silenced = BoundedTable(4096, lambda row: (row["at"],))
            self._stop.clear()
            self._subscriptions = [
                self.hub.subscribe(channel, lambda item, channel=channel: self._offer(channel, item))
                for channel in ("observation", "frame", "mesh_packet", "detector")
            ]
            self._worker = threading.Thread(target=self._run, name="drive-alerts", daemon=True)
            self._worker.start()
            return {"ok": True, "session_id": session_id}

    def stop(self):
        with self._lock:
            if self._session is None:
                return
            subscriptions = self._subscriptions
            self._subscriptions = []
            self._stop.set()
            worker = self._worker
        for unsubscribe in subscriptions:
            unsubscribe()
        if worker and worker is not threading.current_thread():
            worker.join(timeout=2)
            if worker.is_alive():
                return {"ok": False, "reason": "Alert watch is still saving evidence."}

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._session is not None and not self._stop.is_set()

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()

    def _offer(self, channel, item):
        urgent = channel in ("frame", "detector", "mesh_packet")
        if channel == "observation":
            urgent = bool(item.name or item.mfgr_id is not None
                          or (item.address or "").startswith(("82:6B:F2", "02:C0:CA", "02:13:37")))
        with self._lock:
            if self._session is None or self._stop.is_set():
                return
            if getattr(item, "session_id", None) not in (None, "", self._session):
                return
            # Named sightings can flood the urgent half too. Keep room for detector alerts.
            limit = self._inbox.maxsize
            if not urgent:
                limit //= 2
            elif channel != "detector":
                limit -= _DETECTOR_RESERVE
            if self._inbox.qsize() >= limit:
                self.dropped += 1
                if self._recorder is not None:
                    self._recorder.count_alerts(dropped=1)
                return
            self._inbox.put_nowait((channel, item, monotonic()))

    def _run(self):
        lowered = _lower_thread_priority()
        processed = 0
        while not self._stop.is_set() or not self._inbox.empty():
            try:
                channel, item, queued = self._inbox.get(timeout=0.1)
            except queue.Empty:
                processed = 0
                continue
            try:
                if monotonic() - queued > 1:
                    with self._lock:
                        self.delayed += 1
                    if self._recorder is not None:
                        self._recorder.count_alerts(delayed=1)
                self._process(channel, item)
            except Exception:
                with self._lock:
                    self.errors += 1
            if not lowered:
                processed += 1
                if processed == _FALLBACK_BATCH:
                    sleep(0.001)
                    processed = 0
        with self._lock:
            self._session = None
            self._recorder = None

    def _suppressed(self):
        self.suppressed += 1
        if self._recorder is not None:
            self._recorder.count_alerts(suppressed=1)

    def lists(self):
        settings = self._settings
        return {
            "watch": _entries(settings.get("watch", []), 8, 32),
            "skip": _entries(settings.get("skip", []), 32, 64),
            "ignore": _entries(self._drive_settings.get("ignore", settings.get("ignore", [])), 64, 64),
        }

    def set_lists(self, watch=None, skip=None):
        with self._lock:
            values = {}
            if watch is not None:
                values["watch"] = _entries(watch, 8, 32)
            if skip is not None:
                values["skip"] = _entries(skip, 32, 64)
            if self.patch_settings is not None:
                self.patch_settings({"alerts": values})
            self._settings = {**self._settings, **values}
            return self.lists()

    def edit_preferences(self):
        """Keep a reviewed settings write and its live update in the same lock order as start."""
        return self._lock

    def set_quiet_hours(self, value):
        with self._lock:
            self._settings = {**self._settings, "quiet_hours": value}

    def _quiet_parts(self, now, settings):
        schedule, damaged = quiet_hours.saved(settings.get("quiet_hours", quiet_hours.DEFAULT_HOURS))
        local = datetime.fromtimestamp(now)
        seconds = max(0, math.ceil(self._quiet_until - now))
        return seconds, schedule if quiet_hours.active_at(schedule, local) else None, local, damaged

    def quiet_state(self, saved: dict) -> Quiet:
        with self._lock:
            settings = self._settings if self._session else saved
            seconds, active, local, damaged = self._quiet_parts(time.time(), settings)
            until = None
            if active:
                _, change = quiet_hours.timing(active, local)
                until = quiet_hours.local_label(change, local)
            return Quiet(int(self._quiet_until * 1000), seconds, until, damaged)

    def _quiet_reason(self, now, settings):
        # Finding the end of a schedule walks minutes. Only the display needs it.
        seconds, active, _, _ = self._quiet_parts(now, settings)
        if active:
            return "schedule"
        return "temporary" if seconds else None

    def _process(self, channel, item):
        if channel == "observation":
            if any(_matches(v, item.address or "", item.name) for v in self.lists()["ignore"]):
                return
            verdicts = classify_wifi(item) if item.kind == "wifi" else classify_ble(item)
            if item.kind == "wifi":
                self._twin(item)
            elif item.kind == "ble":
                self._burst(item, verdicts)
            self._consider(item.kind, item.address, item.name, item.rssi, item.heard_at, item.source, verdicts,
                           {"lat": item.lat, "lon": item.lon} if item.lat is not None else None,
                           item.address_type)
        elif channel == "frame":
            self._consider("wifi", item.address, "", item.rssi, item.heard_at, item.source,
                           classify_frame(item), None, "", incident="deauth" if item.rule == "deauth" else "")
        elif channel == "mesh_packet":
            self._consider("lora", str(item.decoded.get("net_id", "")), "", item.rssi, item.time_utc,
                           None, classify_operator(item), None, "")
        elif channel == "detector":
            self._consider(item.transport, item.key, item.name, item.rssi_peak, item.time_utc,
                           item.sources[0] if item.sources else None,
                           [Verdict(item.category, item.label, item.confidence, "; ".join(item.evidence), item.vendor)],
                           item.receiver, "", detector=item)

    def _twin(self, item):
        if not item.name or item.auth == "":
            return
        if int(item.address[:2], 16) & 3:
            return
        now = item.heard_at
        ap = {"address": item.address, "auth": item.auth, "first": now, "last": now, "count": 1,
              "name": item.name, "source": item.source}
        prior = self._aps.get(item.address)
        if prior and now - prior["last"] <= 30 and prior["name"] == item.name:
            ap["first"] = prior["first"]
            ap["count"] = prior["count"] + 1
            ap["auth"] = keep_label(prior["auth"], item.auth)
        self._aps.put(item.address, ap)
        if ap["count"] < 3 or now - ap["first"] < 0.4:
            return
        for other in self._aps.rows():
            if (other["address"] == item.address or other["name"] != item.name or other["count"] < 3
                    or now - other["last"] > 15 or now - other["first"] < 0.4):
                continue
            pair = (parse_security(other["auth"]), parse_security(ap["auth"]))
            if not any(s.is_open for s in pair) or not any(s.is_protected for s in pair):
                continue
            if int(other["address"][:2], 16) & 3 or other["address"][:8] == item.address[:8]:
                continue
            open_ap = other if pair[0].is_open else ap
            self._consider("wifi", open_ap["address"], item.name, item.rssi, now, item.source,
                           [Verdict("eviltwin", "Evil twin AP", "high", "Same network name with open and protected access points; intent unverified")],
                           None, "", incident="eviltwin")
            break

    def _burst(self, item, verdicts):
        settings = self._settings
        categories = settings.get("categories")
        if settings.get("enabled", True) is False or (isinstance(categories, list) and categories and "hacker" not in categories):
            return
        tag = any(v.category in {"airtag", "samsung_tag", "google_tag", "tile"} and GRADES[v.confidence] >= 2
                  for v in verdicts)
        advert = item.advertisement_hex
        pairing = bool(item.mfgr_id == 0x004C and advert and len(advert) >= 54)
        if not tag and not pairing:
            return
        now = item.heard_at
        self._adverts.put(item.address, {"when": now, "address": item.address, "tag": tag, "pairing": pairing})
        tags = {row["address"] for row in self._adverts.rows() if now - row["when"] <= 5 and row["tag"]}
        pairings = {row["address"] for row in self._adverts.rows() if now - row["when"] <= 5 and row["pairing"]}
        if len(tags) < 12 and len(pairings) < 24:
            return
        count = len(tags) if len(tags) >= 12 else len(pairings)
        self._consider("ble", "burst", "", item.rssi, now, item.source,
                       [Verdict("hacker", "BLE advert burst", "medium",
                                f"BLE advert burst: {count} addresses in 5 s; fake adverts possible")],
                       None, "", incident="burst")

    def _flood_notice(self, category, now, source, transport, count, crowd=""):
        kind = crowd or f"{category} devices"
        label = f"Flood: {count} new {kind}" if count == 16 else f"{count} {kind} in 1 min"
        evidence = ("Over 15 new devices in 60 s; this kind is muted for 5 min" if count == 16
                    else "Each one is still listed and logged")
        alert = Alert(id=uuid4().hex, time_utc=now, category=category, label=label[:64],
                      confidence="low", evidence=(evidence,), transport=transport, key=f"flood:{category}",
                      name=crowd, vendor="", rssi_peak=None, count=count, first_seen=now, last_seen=now,
                      sources=(source,) if source else (), receiver=None, priority=0, state="silenced",
                      incident="", session_id=self._session)
        self._admit(alert)
        self.hub.publish("alert", alert)

    @staticmethod
    def _flood_row(alert):
        return alert.priority == 0 and alert.key == f"flood:{alert.category}"

    def _admit(self, alert):
        with self._lock:
            self._history.add(alert)
            if not self._flood_row(alert):
                key = _category(alert)
                total = self._totals.get(key, Total(key, 0, 0, 0))
                self._totals[key] = Total(key, total.notices + 1, total.held + (alert.state == "silenced"),
                                          total.reports + alert.count)

    def _revise(self, alert, now, best, sources=None):
        revision = replace(alert, count=alert.count + 1, last_seen=max(now, alert.last_seen),
                           rssi_peak=max((value for value in (best, alert.rssi_peak) if value is not None), default=None),
                           sources=sources if sources is not None else alert.sources)
        with self._lock:
            self._updates.put(alert.id, {"at": now, "alert": revision})
            key = _category(alert)
            total = self._totals.get(key)
            if total and not self._flood_row(alert):
                self._totals[key] = replace(total, reports=total.reports + 1)
        self.hub.publish("alert", revision)
        return revision

    def _consider(self, transport, address, name, rssi, now, source, verdicts, receiver, address_type,
                  incident="", detector: Alert | None = None):
        if not address:
            return
        lists = self.lists()
        watch = next((v for v in lists["watch"] if _matches(v, address, name, prefix=True)), None)
        if not watch and not verdicts:
            return
        verdict = Verdict("mine", "My alert", "high", f"My alerts: {watch}") if watch else verdicts[0]
        if GRADES[verdict.confidence] < 1:
            return
        settings = self._settings
        categories = settings.get("categories")
        if not isinstance(categories, list) or not categories:
            categories = [row["key"] for row in load_categories() if row["default"]]
        if settings.get("enabled", True) is False or verdict.category not in categories:
            return
        key = (transport, address_type, address)
        if (any(_matches(v, address, name) for v in lists["ignore"])
                or GRADES[verdict.confidence] < GRADES.get(settings.get("min", "medium"), 2)
                or rssi is not None and rssi < settings.get("floor", -100)):
            return
        skipped = (self._silenced.get(key) is not None or self._silenced.get(address) is not None
                   or any(_matches(v, address, name) for v in lists["skip"]))
        priority = next((v["priority"] for v in load_categories() if v["key"] == verdict.category), 10)
        quiet = self._quiet_reason(time.time(), settings)
        hit = Alert(id=uuid4().hex, time_utc=now, category=verdict.category, label=verdict.label[:64],
                    confidence=verdict.confidence, evidence=(verdict.evidence[:160],), transport=transport,
                    key=address[:64], name=name[:64], vendor=verdict.vendor[:64], rssi_peak=rssi,
                    count=1, first_seen=now, last_seen=now, sources=(source,) if source else (),
                    receiver=receiver, priority=priority,
                    state="silenced" if skipped or quiet else "new",
                    incident=incident or (verdict.category if verdict.category in INCIDENTS else ""),
                    session_id=self._session)
        original = replace(detector, session_id=self._session) if detector else hit
        self._evidence.append(original)

        # A made-up frame can use a tracker's address. With a record each, neither kind hides the
        # other's notice or repeats its own.
        record = (*key, _CROWD) if everyday_apple(verdict) else key
        old = self._devices.get(record)
        count = old["count"] + 1 if old and now - old["last"] <= 30 else 1
        first = old["first"] if old and now - old["last"] <= 30 else now
        notified_at = old.get("notified_at") if old else None
        prior_alert = old.get("alert") if old else None
        best = max((value for value in (rssi, old.get("best") if old else None) if value is not None), default=None)
        self._devices.put(record, {"last": now, "first": first, "count": count,
                                   "notified_at": notified_at, "best": best,
                                   "alert": prior_alert})
        held = (prior_alert is not None and prior_alert.state == "silenced"
                and prior_alert.category == verdict.category)
        # A held row already met the sighting threshold, even if the count has since expired.
        meets_threshold = verdict.category in FIRST_HIT | INCIDENTS or count >= 2 and now - first >= 0.4
        qualifies = not skipped and (not quiet if held else meets_threshold)
        if incident or verdict.category in INCIDENTS:
            tag = (incident or verdict.category, address)
            again = settings.get("again", 0)
            prior_incident = self._incidents.get(tag)
            if prior_incident and (not again or now - prior_incident["when"] < max(again, {"eviltwin": 1800, "deauth": 600, "burst": 600}.get(incident or verdict.category, 600))):
                if qualifies:
                    self._suppressed()
                qualifies = False
            elif qualifies and not quiet:
                self._incidents.put(tag, {"when": now})
        elif notified_at is not None and not held:
            again = settings.get("again", 0)
            qualifies = (qualifies and verdict.category not in FIXED and isinstance(again, (int, float))
                         and again > 0 and now - old["last"] >= max(600, again))
            if not qualifies and not skipped:
                self._suppressed()
        if not qualifies and prior_alert is not None and (held or not hit.incident):
            update = self._updates.get(prior_alert.id)
            if update:
                prior_alert = update["alert"]
            sources = (*prior_alert.sources, source) if source is not None and source not in prior_alert.sources else None
            prior_alert = self._revise(prior_alert, now, best, sources)
            self._devices.put(record, {"last": now, "first": first, "count": count,
                                       "notified_at": notified_at, "best": best, "alert": prior_alert})
        if not qualifies:
            return
        # Everyday Apple devices are counted apart, so a crowd of them cannot mute a tracker.
        crowd = _CROWD if everyday_apple(verdict) else ""
        kind = crowd or verdict.category
        exempt = verdict.category in FLOOD_EXEMPT
        if not exempt and self._muted.get(kind, 0) > now:
            # Not counted: the count has to start again after the mute, or a flood that goes on passes 16
            # unseen and is never muted a second time.
            self._suppressed()
            return
        flood_key = (kind, key)
        prior_hit = self._flood.get(flood_key)
        if prior_hit is None or now - prior_hit["when"] > 60:
            self._flood.put(flood_key, {"kind": kind, "when": now})
        hits = sum(row["kind"] == kind and now - row["when"] <= 60 for row in self._flood.rows())
        if hits == (30 if exempt else 16):
            self._flood_notice(verdict.category, now, source, transport, hits, crowd)
            if not exempt:
                self._muted[kind] = now + 300
                self._suppressed()
                return
        if not quiet:
            notified_at = now
        if not incident and source is not None:
            for prior in reversed(self._history.items()):
                if prior.state != hit.state:
                    continue
                if prior.category != verdict.category or now - prior.last_seen > 30 or not prior.sources or source in prior.sources:
                    continue
                if everyday_apple(prior) != everyday_apple(verdict):
                    continue
                same_address = prior.key == address
                random_name = (transport == "ble" and address_type == "random" and name
                               and prior.name.casefold() == name.casefold())
                nearby_mac = False
                if MAC.fullmatch(prior.key) and MAC.fullmatch(address) and prior.transport != transport:
                    a = prior.key.split(":")
                    b = address.split(":")
                    nearby_mac = a[:5] == b[:5] and abs(int(a[5], 16) - int(b[5], 16)) <= 4
                if not (same_address or random_name or nearby_mac):
                    continue
                previous = self._updates.get(prior.id)
                current = previous["alert"] if previous else prior
                sources = current.sources if source in current.sources else (*current.sources, source)
                revision = self._revise(current, now, best, sources)
                self._devices.put(record, {"last": now, "first": first, "count": count,
                                           "notified_at": notified_at, "best": best, "alert": revision})
                return
        alert = replace(hit, count=count, first_seen=first, rssi_peak=best)
        self._devices.put(record, {"last": now, "first": first, "count": count,
                                   "notified_at": notified_at, "best": best, "alert": alert})
        self._admit(alert)
        self.hub.publish("alert", alert)

    def settle(self, state: str) -> None:
        with self._lock:
            phase = "incomplete"
            if not self._worker or not self._worker.is_alive():
                phase = {"stopped": "ended", "discarded": "discarded"}.get(state, "incomplete")
            self._settled = phase, time.time()

    def _tally(self):
        if self._started is None:
            return None
        phase, ended = self._settled or ("live" if self.running() else "finishing", None)
        if phase == "discarded":
            return Tally(phase, self._started, ended, (), 0, 0, 0, 0, 0)
        log = self._evidence
        missed = log.dropped + log.errors if log else 0
        keys = _categories()
        rows = tuple(self._totals[key] for key in (*keys, "other") if key in self._totals)
        return Tally(phase, self._started, ended, rows, self._history.dropped, self.dropped,
                     self.delayed, missed, self.errors)

    def _notice(self, original):
        update = self._updates.get(original.id)
        alert = update["alert"] if update else original
        category = _categories().get(alert.category)
        label = tracker_name(alert) or (category["label"] if category else "Drive detection")
        kind = "flood" if self._flood_row(alert) else "detection"
        state = "dismissed" if alert.id in self._dismissed else alert.state
        return Notice(alert.id, kind, KINDS[kind], state,
                      f"Many at once · {alert.name or label}" if kind == "flood" else label,
                      alert.category if category else "other", alert.confidence,
                      category["priority"] if category else 0, _sources(alert.sources),
                      alert.first_seen, alert.last_seen, alert.time_utc, alert.count, alert.rssi_peak)

    def notices(self, saved: dict) -> WatchNotices:
        with self._lock:
            tally = self._tally()
            rows = ()
            if not tally or tally.phase != "discarded":
                rows = tuple(self._notice(row) for row in self._history.items())
            quiet = self.quiet_state(saved)
            return WatchNotices(rows, tally, self._previous, bool(quiet.seconds), quiet.scheduled_until,
                                self._quiet_until if quiet.seconds else 0)

    def feed(self, cursor=0, limit=100):
        page = self._history.since(cursor)
        rows = []
        for alert in page.rows[:max(0, min(int(limit), 100))]:
            update = self._updates.get(alert.id)
            row = (update["alert"] if update else alert).to_json()
            if alert.id in self._dismissed:
                row["state"] = "dismissed"
            rows.append(row)
        return Page(rows=rows, next_cursor=page.next_cursor, dropped=page.dropped)

    def dismiss(self, alert_id):
        with self._lock:
            ids = {alert.id for alert in self._history.items()}
            if alert_id in ids:
                self._dismissed.intersection_update(ids)
                self._dismissed.add(alert_id)
                return True
            return False

    def quiet(self, minutes):
        with self._lock:
            self._quiet_until = time.time() + max(0, min(float(minutes), 60)) * 60

    def silence(self, key):
        if not isinstance(key, (str, tuple)):
            raise ValueError("invalid alert key")
        self._silenced.put(key, {"at": time.monotonic()})

    def status(self):
        log = self._evidence
        missed = log.dropped + log.errors if log else 0
        settings = self._settings if self._session else self.load_settings().get("alerts", {})
        quiet = self.quiet_state(settings)
        return {"alerts": self._history.stats()["count"], "dropped": self.dropped,
                "delayed": self.delayed, "suppressed": self.suppressed,
                "evidence_saved": log.saved if log else 0, "evidence_missed": missed,
                "errors": self.errors + missed, "quiet": bool(quiet.seconds),
                "quiet_hours_until": quiet.scheduled_until, "temporary_quiet": bool(quiet.seconds),
                "quiet_seconds": quiet.seconds}


def build(ctx):
    from src.core import install

    return DriveWatch(ctx.hub, ctx.load_settings, install.alerts_dir(), ctx.patch_settings,
                      front=ctx.service("survey"))
