"""Passive field survey with local evidence and bounded live views."""

import queue
import threading
import time
from math import asin, cos, radians, sin, sqrt
from datetime import datetime, timezone

from src.core import install
from src.core.field.alert import Alert
from src.core.field.files import BoundedTable, LiveRing

from .classify import GRADES, Verdict, classify_ble, classify_frame, classify_wifi
from .evidence_log import EvidenceLog


_RECON_CATEGORIES = frozenset({
    "flock", "axon", "glasses", "skimmer", "raven", "airtag", "drone", "alpr",
    "camera", "samsung_tag", "google_tag", "tile", "ring", "ibeacon", "hacker",
    "listener", "adult", "karr",
})
_DEFAULT_CATEGORIES = _RECON_CATEGORIES - {"ibeacon", "listener", "adult"}
_SOURCES = ("hostradio", "boards", "scanners")


def replay_policy(rows, drive_categories, recon_categories, display_min, notice_min):
    """Project saved classifications under two independent category selections."""
    drive = set(drive_categories)
    recon = set(recon_categories)
    display_grade = GRADES[display_min]
    notice_grade = GRADES[notice_min]
    return {
        "drive": [row for row in rows if row["category"] in drive],
        "recon_display": [row for row in rows if row["category"] in recon
                          and GRADES[row["confidence"]] >= display_grade],
        "recon_notice": [row for row in rows if row["category"] in recon
                         and GRADES[row["confidence"]] >= max(display_grade, notice_grade)],
    }


def _retire_first(row):
    return (bool(row["flagged"]), row["last_seen"])


def _meters(first, other):
    lat1, lon1 = map(radians, (first["lat"], first["lon"]))
    lat2, lon2 = map(radians, (other["lat"], other["lon"]))
    delta_lat, delta_lon = lat2 - lat1, lon2 - lon1
    arc = sin(delta_lat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(delta_lon / 2) ** 2
    return 12742000 * asin(sqrt(arc))


class ReconMode:
    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = threading.RLock()
        self._running = False
        self._owned = []
        self._subscriptions = []
        self._devices = BoundedTable(3000, _retire_first)
        self._history = LiveRing(50)
        self._pending = queue.Queue(maxsize=4096)
        self._worker = None
        self._settings = {}
        self._log = None
        self._sequence = 0
        self._observations = 0
        self._alerts = 0
        self._logged = 0
        self._unseen = 0
        self._errors = []
        self._last_stem = ""
        self._stem_suffix = 0

    def _drive_running(self):
        drive = self._ctx.service("drive")
        if drive is not None:
            state = drive.state() if hasattr(drive, "state") else drive.status()
            if isinstance(state, dict) and (state.get("running") or state.get("state") in ("running", "waiting", "stopping")):
                return True
        watch = self._ctx.service("alert_watch")
        return watch is not None and getattr(watch, "_session", None) is not None

    def start(self, request):
        if not isinstance(request, dict):
            return {"ok": False, "reason": "Expected Recon options."}
        sources = request.get("sources", ["hostradio"])
        if not isinstance(sources, list) or not sources or any(name not in _SOURCES for name in sources) or len(set(sources)) != len(sources):
            return {"ok": False, "reason": "Choose available Recon sources."}
        with self._lock:
            if self._running:
                return self.state()
            if self._worker is not None and self._worker.is_alive():
                return {"ok": False, "reason": "Recon is still stopping."}
            if self._drive_running():
                return {"ok": False, "reason": "Stop and save the drive before starting Recon."}
            loaded = self._ctx.load_settings()
            self._settings = loaded.get("alerts", {}) if isinstance(loaded, dict) else {}
            self._devices = BoundedTable(3000, _retire_first)
            self._history = LiveRing(50)
            self._pending = queue.Queue(maxsize=4096)
            self._sequence = self._observations = self._alerts = self._unseen = self._logged = 0
            self._errors = []
            stem = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            self._stem_suffix = self._stem_suffix + 1 if stem == self._last_stem else 0
            self._last_stem = stem
            if self._stem_suffix:
                stem = f"{stem}-{self._stem_suffix}"
            self._log = EvidenceLog(install.alerts_dir() / "recon" / f"recon_{stem}.jsonl")
            owned = []
            for name in sources:
                service = self._ctx.service(name)
                if service is None:
                    self._errors.append(f"{name} is unavailable.")
                    continue
                status = service.status() if hasattr(service, "status") else {}
                if isinstance(status, dict) and status.get("running"):
                    self._errors.append(f"{name} is already running.")
                    continue
                try:
                    result = service.start(None, request)
                except Exception:
                    for started in reversed(owned):
                        started.stop()
                    return {"ok": False, "reason": f"{name} could not start."}
                if isinstance(result, dict) and result.get("ok") is False:
                    self._errors.append(str(result.get("reason") or f"{name} could not start."))
                else:
                    owned.append(service)
            if not owned:
                return {"ok": False, "reason": self._errors[0] if self._errors else "No Recon source started."}
            self._owned = owned
            self._running = True
            self._subscriptions = [
                self._ctx.hub.subscribe(channel, lambda item, channel=channel: self._offer(channel, item))
                for channel in ("observation", "frame", "detector")
            ]
            self._worker = threading.Thread(target=self._run, name="recon-events", daemon=True)
            self._worker.start()
            return self.state()

    def _offer(self, channel, item):
        if not self._running:
            return
        try:
            self._pending.put_nowait((channel, item))
        except queue.Full:
            with self._lock:
                if "Recon observations were dropped." not in self._errors:
                    self._errors.append("Recon observations were dropped.")

    def _run(self):
        while self._running or not self._pending.empty():
            try:
                entry = self._pending.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._process(*entry)
            except Exception:
                with self._lock:
                    if "Recon observation could not be processed." not in self._errors:
                        self._errors.append("Recon observation could not be processed.")
            finally:
                self._pending.task_done()

    def _process(self, channel, item):
        if channel == "observation":
            verdicts = classify_wifi(item) if item.kind == "wifi" else classify_ble(item)
            args = (item.kind, item.address, item.address_type, item.name, item.rssi, item.heard_at, item.source,
                    {"lat": item.lat, "lon": item.lon} if item.lat is not None else None,
                    item.auth, item.channel, item.frequency_mhz, item.band)
        elif channel == "frame":
            verdicts = classify_frame(item)
            args = ("wifi", item.address, "", "", item.rssi, item.heard_at, item.source, None,
                    "", item.channel, item.frequency_mhz, "")
        else:
            verdicts = [Verdict(item.category, item.label, item.confidence, "; ".join(item.evidence), item.vendor)]
            args = (item.transport, item.key, "", item.name, item.rssi_peak, item.time_utc,
                    item.sources[0] if item.sources else None, item.receiver, "", None, None, "")
        self._consider(*args, verdicts)

    def _consider(self, transport, address, address_type, name, rssi, heard_at, source, receiver,
                  security, channel, frequency, band, verdicts):
        if not address:
            return
        verdict = max(verdicts, key=lambda hit: GRADES[hit.confidence]) if verdicts else None
        categories = self._settings.get("recon_categories")
        enabled = set(categories) & _RECON_CATEGORIES if isinstance(categories, list) else _DEFAULT_CATEGORIES
        display_min = GRADES.get(self._settings.get("recon_display_min", "low"), 1)
        alert_min = GRADES.get(self._settings.get("recon_alert_min", "medium"), 2)
        with self._lock:
            key = (transport, address_type, address)
            old = self._devices.get(key)
            if old and old["confidence"] != "none" and (verdict is None or GRADES[verdict.confidence] < GRADES[old["confidence"]]):
                verdict = Verdict(old["category"], old["label"], old["confidence"], "; ".join(old["evidence"]), old["vendor"])
            grade = GRADES[verdict.confidence] if verdict else 0
            flagged = bool(verdict and verdict.category in enabled and grade >= display_min)
            previous_seen = old["last_seen"] if old else None
            previous_alert = old["alerted_at"] if old else None
            changed = bool(old and verdict and (old["category"], old["confidence"]) != (verdict.category, verdict.confidence))
            places = old["places"] if old else LiveRing(30)
            if receiver is not None and not (verdict and "hint only" in verdict.evidence.casefold()):
                earlier = places.items()
                if not earlier or heard_at - earlier[len(earlier) - 1]["at"] >= 60:
                    places.add({"at": heard_at, "lat": receiver["lat"], "lon": receiver["lon"]})
            points = places.items()
            follow = bool(flagged and len(points) >= 3 and points[len(points) - 1]["at"] - points[0]["at"] >= 600
                          and any(_meters(points[0], point) >= 800 for point in points[1:]))
            follow_started = follow and not (old and old["follow"])
            row = {
                "key": f"{transport}:{address_type}:{address}", "transport": transport, "address": address,
                "address_type": address_type, "name": name or (old["name"] if old else ""),
                "first_seen": old["first_seen"] if old else heard_at, "last_seen": heard_at,
                "count": old["count"] + 1 if old else 1, "rssi": rssi,
                "best_rssi": max((v for v in (rssi, old["best_rssi"] if old else None) if v is not None), default=None),
                "category": verdict.category if verdict else "", "confidence": verdict.confidence if verdict else "none",
                "label": verdict.label if verdict else "Unclassified", "evidence": (verdict.evidence,) if verdict else (),
                "vendor": verdict.vendor if verdict else "", "flagged": flagged, "security": security,
                "channel": channel, "frequency_mhz": frequency, "band": band,
                "source": source, "receiver": receiver, "alerted_at": previous_alert,
                "logged_at": old["logged_at"] if old else None,
                "places": places, "follow": follow,
            }
            self._devices.put(key, row)
            self._observations += 1
            if not flagged:
                return
            should_alert = follow_started or (grade >= alert_min and (previous_alert is None or
                previous_seen is not None and heard_at - previous_seen >= 900))
            should_log = changed or should_alert or row["logged_at"] is None or heard_at - row["logged_at"] >= 30
            if not should_log:
                return
            self._sequence += 1
            alert = Alert(
                id=f"recon-{self._log.path.stem}-{self._sequence}", time_utc=heard_at, category=verdict.category,
                label=verdict.label, confidence=verdict.confidence,
                evidence=(verdict.evidence, "Possible co-travel; identity and intent unknown") if follow_started else (verdict.evidence,),
                transport=transport, key=address, name=row["name"], vendor=verdict.vendor,
                rssi_peak=row["best_rssi"], count=row["count"], first_seen=row["first_seen"],
                last_seen=heard_at, sources=(source,) if source is not None else (),
                receiver=receiver, priority=grade, state="new", incident="", session_id=None,
            )
            if should_alert:
                row["alerted_at"] = heard_at
                self._history.add(alert)
                self._alerts += 1
                self._unseen += 1
                self._ctx.hub.publish("alert", alert)
            if self._log.append(alert):
                row["logged_at"] = heard_at
                self._logged += 1

    def stop(self):
        with self._lock:
            if not self._running:
                return self.state()
            self._running = False
            for unsubscribe in self._subscriptions:
                unsubscribe()
            self._subscriptions = []
            worker = self._worker
        if worker is not None:
            worker.join(timeout=5)
        for service in reversed(self._owned):
            service.stop()
        with self._lock:
            if worker is not None and not worker.is_alive():
                self._worker = None
            self._owned = []
            return self.state()

    def state(self):
        with self._lock:
            rows = self._devices.rows()
            now = time.time()
            return {
                "ok": True, "running": self._running, "sources": len(self._owned),
                "devices": len(rows), "active": sum(now - row["last_seen"] <= 60 for row in rows),
                "flagged": sum(row["flagged"] for row in rows),
                "flagged_active": sum(row["flagged"] and now - row["last_seen"] <= 60 for row in rows),
                "strong": sum(row["flagged"] and row["confidence"] == "high" for row in rows),
                "observations": self._observations, "alerts": self._alerts, "unseen_alerts": self._unseen,
                "dropped": self._devices.retired, "history_dropped": self._history.dropped,
                "log_errors": self._log.errors if self._log else 0,
                "logged": self._logged, "errors": list(self._errors),
                "log": self._log.path.name if self._log else "",
                "history": [alert.to_json() for alert in reversed(self._history.items())],
            }

    def devices(self, view="flagged", sort="threat", limit=100):
        with self._lock:
            rows = self._devices.rows()
            if view == "flagged":
                rows = [row for row in rows if row["flagged"]]
            if sort == "signal":
                rows.sort(key=lambda row: (row["rssi"] is not None, row["rssi"] or -128), reverse=True)
            elif sort == "recent":
                rows.sort(key=lambda row: row["last_seen"], reverse=True)
            else:
                now = time.time()
                rows.sort(key=lambda row: (now - row["last_seen"] <= 60, row["flagged"],
                                           GRADES[row["confidence"]], row["rssi"] or -128), reverse=True)
            return [self._public(row) for row in rows[:max(0, min(int(limit), 500))]]

    def detail(self, key):
        with self._lock:
            for row in self._devices.rows():
                if row["key"] == key:
                    return self._public(row)
            return None

    @staticmethod
    def _public(row):
        return {key: value for key, value in row.items() if key not in ("source", "places")} | {
            "sources": [row["source"].to_json()] if row["source"] is not None else [],
            "places": row["places"].items(),
        }

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._running

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()


def build(ctx):
    return ReconMode(ctx)
