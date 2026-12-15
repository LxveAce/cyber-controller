"""Bounded, receive-only alert processing for a drive."""

import fnmatch
import queue
import re
import threading
import time
from pathlib import Path
from uuid import uuid4

from src.core.field.alert import Alert
from src.core.field.codec import Page
from src.core.field.files import BoundedTable, LiveRing

from .categories import load_categories
from .classify import GRADES, Verdict, classify_ble, classify_frame, classify_operator, classify_wifi


FIRST_HIT = {"flock", "alpr", "axon", "ring", "camera", "glasses", "drone", "hacker", "lorawan", "mine"}
FIXED = {"flock", "alpr", "ring", "camera", "raven", "lorawan"}
FLOOD_EXEMPT = {"flock", "axon", "glasses", "mine"}
INCIDENTS = {"eviltwin", "deauth", "burst"}
MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", re.I)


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
    return entry == address or entry == name


class DriveWatch:
    def __init__(self, hub, load_settings, alerts_dir):
        self.hub = hub
        self.load_settings = load_settings
        self.alerts_dir = Path(alerts_dir)
        self._urgent = queue.Queue(maxsize=256)
        self._other = queue.Queue(maxsize=256)
        self._stop = threading.Event()
        self._worker = None
        self._subscriptions = []
        self._lock = threading.RLock()
        self._session = None
        self._settings = {}
        self._history = LiveRing(100)
        self._devices = BoundedTable(4096, lambda row: (row["last"],))
        self._incidents = {}
        self._dismissed = set()
        self._flood = {}
        self._muted = {}
        self._aps = BoundedTable(2048, lambda row: (row["last"],))
        self._quiet_until = 0.0
        self._silenced = set()
        self.dropped = 0
        self.errors = 0

    def start(self, session_id):
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):
            raise ValueError("invalid session")
        with self._lock:
            if self._session is not None:
                return self._session == session_id
            self._session = session_id
            loaded = self.load_settings()
            self._settings = loaded.get("alerts", {}) if isinstance(loaded, dict) else {}
            self._history = LiveRing(100)
            self._devices = BoundedTable(4096, lambda row: (row["last"],))
            self._aps = BoundedTable(2048, lambda row: (row["last"],))
            self._incidents = {}
            self._dismissed = set()
            self._flood = {}
            self._muted = {}
            self._silenced = set()
            self._stop.clear()
            self._subscriptions = [
                self.hub.subscribe(channel, lambda item, channel=channel: self._offer(channel, item))
                for channel in ("observation", "frame", "mesh_packet", "detector")
            ]
            self._worker = threading.Thread(target=self._run, name="drive-alerts", daemon=True)
            self._worker.start()
            return True

    def stop(self):
        with self._lock:
            if self._session is None:
                return
            self._session = None
            subscriptions = self._subscriptions
            self._subscriptions = []
            self._stop.set()
            worker = self._worker
        for unsubscribe in subscriptions:
            unsubscribe()
        if worker and worker is not threading.current_thread():
            worker.join(timeout=2)

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()

    def _offer(self, channel, item):
        if self._session is None:
            return
        urgent = channel in ("frame", "detector", "mesh_packet")
        if channel == "observation":
            urgent = bool(item.name or item.mfgr_id is not None or item.address.startswith(("82:6B:F2", "02:C0:CA", "02:13:37")))
        target = self._urgent if urgent else self._other
        try:
            target.put_nowait((channel, item))
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while not self._stop.is_set() or not (self._urgent.empty() and self._other.empty()):
            try:
                try:
                    channel, item = self._urgent.get_nowait()
                except queue.Empty:
                    channel, item = self._other.get(timeout=0.1)
                self._process(channel, item)
            except queue.Empty:
                continue
            except Exception:
                self.errors += 1

    def _watch_match(self, address, name):
        return next((entry for entry in self.lists()["watch"] if _matches(entry, address, name, prefix=True)), None)

    def lists(self):
        settings = self._settings
        return {
            "watch": _entries(settings.get("watch", []), 8, 32),
            "skip": _entries(settings.get("skip", []), 32, 64),
            "ignore": _entries(settings.get("ignore", []), 64, 64),
        }

    def set_lists(self, watch, skip):
        with self._lock:
            self._settings = {**self._settings, "watch": _entries(watch, 8, 32), "skip": _entries(skip, 32, 64)}
            return self.lists()

    def _process(self, channel, item):
        if channel == "observation":
            verdicts = classify_wifi(item) if item.kind == "wifi" else classify_ble(item)
            if item.kind == "wifi":
                self._twin(item)
            self._consider(item.kind, item.address, item.name, item.rssi, item.heard_at, item.source, verdicts,
                           {"lat": item.lat, "lon": item.lon} if item.lat is not None else None,
                           item.address_type)
        elif channel == "frame":
            self._consider("wifi", item.address, "", item.rssi, item.heard_at, item.source,
                           classify_frame(item), None, "")
        elif channel == "mesh_packet":
            self._consider("lora", str(item.decoded.get("net_id", "")), "", item.rssi, item.time_utc,
                           None, classify_operator(item), None, "")
        elif channel == "detector":
            self._consider(item.transport, item.key, item.name, item.rssi_peak, item.time_utc,
                           item.sources[0] if item.sources else None,
                           [Verdict(item.category, item.label, item.confidence, "; ".join(item.evidence), item.vendor)],
                           item.receiver, "")

    def _twin(self, item):
        if not item.name or item.auth == "":
            return
        now = item.heard_at
        ap = {"address": item.address, "auth": item.auth, "first": now, "last": now, "count": 1,
              "name": item.name, "source": item.source}
        prior = self._aps.get(item.address)
        if prior and now - prior["last"] <= 30 and prior["name"] == item.name:
            ap["first"] = prior["first"]
            ap["count"] = prior["count"] + 1
        self._aps.put(item.address, ap)
        if ap["count"] < 3 or now - ap["first"] < 0.4:
            return
        for other in self._aps.rows():
            if other["address"] == item.address or other["name"] != item.name or other["count"] < 3 or now - other["last"] > 15:
                continue
            if (other["auth"].lower() in ("open", "none")) == (item.auth.lower() in ("open", "none")):
                continue
            if other["address"][:8] == item.address[:8]:
                continue
            self._consider("wifi", item.address, item.name, item.rssi, now, item.source,
                           [Verdict("eviltwin", "Evil twin AP", "high", "Same network name with open and protected access points; intent unverified")],
                           None, "", incident="eviltwin")
            break

    def _consider(self, transport, address, name, rssi, now, source, verdicts, receiver, address_type, incident=""):
        if not address or not verdicts and not self._watch_match(address, name):
            return
        watch = self._watch_match(address, name)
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
        old = self._devices.get(key)
        count = old["count"] + 1 if old and now - old["last"] <= 30 else 1
        first = old["first"] if old and now - old["last"] <= 30 else now
        self._devices.put(key, {"last": now, "first": first, "count": count,
                                "notified": old["notified"] if old else False})
        lists = self.lists()
        skipped = key in self._silenced or any(_matches(v, address, name) for v in lists["skip"])
        ignored = any(_matches(v, address, name) for v in lists["ignore"])
        floor = settings.get("floor", -100)
        minimum = settings.get("min", "medium")
        qualifies = (not skipped and not ignored and GRADES[verdict.confidence] >= GRADES.get(minimum, 2)
                     and (rssi is None or rssi >= floor)
                     and (verdict.category in FIRST_HIT | INCIDENTS or count >= 2 and now - first >= 0.4))
        if incident or verdict.category in INCIDENTS:
            tag = (verdict.category, address)
            again = settings.get("again", 0)
            if tag in self._incidents and (not again or now - self._incidents[tag] < max(again, {"eviltwin": 1800, "deauth": 600, "burst": 600}.get(verdict.category, 600))):
                qualifies = False
            elif qualifies:
                if len(self._incidents) >= 64 and tag not in self._incidents:
                    oldest = min(self._incidents, key=self._incidents.get)
                    self._incidents = {key: value for key, value in self._incidents.items() if key != oldest}
                self._incidents[tag] = now
        elif old and old["notified"]:
            qualifies = False
        if qualifies and verdict.category not in FLOOD_EXEMPT:
            hits = [when for when in self._flood.get(verdict.category, []) if now - when <= 60]
            hits.append(now)
            self._flood[verdict.category] = hits[:16]
            if len(hits) > 15:
                self._muted[verdict.category] = now + 300
            if self._muted.get(verdict.category, 0) > now:
                qualifies = False
        if not qualifies and not (skipped or ignored or count == 1):
            return
        alert = Alert(id=uuid4().hex, time_utc=now, category=verdict.category, label=verdict.label[:64],
                      confidence=verdict.confidence, evidence=(verdict.evidence[:160],), transport=transport,
                      key=address[:64], name=name[:64], vendor=verdict.vendor[:64], rssi_peak=rssi,
                      count=count, first_seen=first, last_seen=now, sources=(source,) if source else (),
                      receiver=receiver, priority=next((v["priority"] for v in load_categories() if v["key"] == verdict.category), 10),
                      state="silenced" if skipped or time.time() < self._quiet_until else "new",
                      incident=(incident or verdict.category) if verdict.category in INCIDENTS else "",
                      session_id=self._session)
        if qualifies:
            self._devices.put(key, {"last": now, "first": first, "count": count, "notified": True})
            self._history.add(alert)
            self.hub.publish("alert", alert)

    def feed(self, cursor=0, limit=100):
        page = self._history.since(cursor)
        rows = []
        for alert in page.rows[:max(0, min(int(limit), 100))]:
            row = alert.to_json()
            if alert.id in self._dismissed:
                row["state"] = "dismissed"
            rows.append(row)
        return Page(rows=rows, next_cursor=page.next_cursor, dropped=page.dropped)

    def dismiss(self, alert_id):
        ids = {alert.id for alert in self._history.items()}
        if alert_id in ids:
            self._dismissed = {key for key in self._dismissed if key in ids}
            self._dismissed.add(alert_id)
            return True
        return False

    def quiet(self, minutes):
        self._quiet_until = time.time() + max(0, min(float(minutes), 60)) * 60

    def silence(self, key):
        self._silenced.add(key)

    def status(self):
        return {"alerts": self._history.stats()["count"], "dropped": self.dropped,
                "errors": self.errors, "quiet": time.time() < self._quiet_until}


def build(ctx):
    from src.core import install

    return DriveWatch(ctx.hub, ctx.load_settings, install.alerts_dir())
