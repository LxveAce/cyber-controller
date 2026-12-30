"""Read aggregate evidence from retained Drive sessions."""

from collections import Counter, defaultdict
from copy import deepcopy
from threading import Event, Lock
from time import monotonic_ns

from flask import abort, current_app, request, session

from src.core.drive import report
from src.core.field.files import BoundedTable
from src.core.field.security import SecurityLabel
from src.core.field.source import FileKind


def _current(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, "The document changed. Reopen Drive.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, "The command list changed. Reopen Drive.")
    return {"READ"}, set()


def _saved(front):
    return {s.id: s for s in front.sessions() if s.state in ("stopped", "incomplete")}


def _describe(saved):
    parts = [dict(index=p.index, rows=p.rows, state=p.state)
             for p in saved.parts if p.kind == FileKind.WIGLE and p.state != "active"]
    return dict(id=saved.id, origin=saved.origin, policy=saved.row_policy,
                recorded=saved.counts.get("rows", 0), dropped=saved.counts.get("dropped", 0),
                incomplete=saved.state == "incomplete" or any(
                    p.state != "complete" for p in saved.parts), parts=parts)


class _Contributions:
    """Follow the same part boundaries and first-sighting rules as the report."""

    def __init__(self):
        self.sources = Counter()
        self.kinds = Counter()
        self.peaks = {}
        self.first_rows = defaultdict(list)
        self.break_rows = []
        self.route = report._Journey()
        self.lap = report._Lap()
        self.rows = self.breaks = self.unknown = self.unplaced = 0
        self.truncated = False

    def add(self, obs):
        self.rows += 1
        self.sources[obs.source.family] += 1
        self.kinds[obs.kind] += 1
        previous, elapsed = self.route.anchor, self.route.seconds
        self.route.add(obs)
        if obs.lat is None or (obs.lat, obs.lon) == (0, 0):
            self.unplaced += 1
        if previous and self.route.anchor is obs and self.route.seconds == elapsed:
            self.breaks += 1
            if len(self.break_rows) < 12:
                self.break_rows.append(self.rows)
        self.lap.add(obs)
        key = obs.kind, obs.address
        if key not in self.peaks:
            if len(self.peaks) >= report._LIMIT:
                self.truncated = True
                return
            self.peaks[key] = None
            group = report._band(obs) if obs.kind == "wifi" else obs.kind
            if len(self.first_rows[group]) < 12:
                self.first_rows[group].append(self.rows)
            if obs.kind == "wifi" and SecurityLabel.of(obs.auth).report_mode == "Unknown":
                self.unknown += 1
        if obs.kind == "wifi" and obs.rssi and (self.peaks[key] is None or obs.rssi > self.peaks[key]):
            self.peaks[key] = obs.rssi

    def summary(self):
        peaks = [v for v in self.peaks.values() if v is not None]
        seconds = {band: max(60, max(times.values()) - self.lap.start) if times else None
                   for band, times in self.lap.times.items()}
        return dict(sources=dict(self.sources), kinds=dict(self.kinds), breaks=self.breaks,
                    first_rows=dict(self.first_rows), break_rows=self.break_rows,
                    unplaced=self.unplaced, unknown=self.unknown, signals=len(peaks),
                    weakest=min(peaks, default=None), strongest=max(peaks, default=None),
                    rate_seconds=seconds)


def _evidence(front, saved, part, stamp, cache, cancelled):
    source = _describe(saved)
    source["files"] = [dict(format=f.kind.value, origin=f.origin, accepted=f.rows_ok, rejected=f.rows_bad)
                       for f in saved.files if f.kind in (FileKind.WIGLE, FileKind.CC_JSON)]
    if stamp and (cached := cache.get(stamp)):
        return dict(source, **deepcopy(cached["counts"]), cached=True)
    contributions = _Contributions()
    scan = report._scan(front, saved, contributions, part, cancelled)
    if scan["state"] == "cancelled":
        return None
    if scan["state"] == "withheld":
        return scan
    counts = dict(rows=scan["rows"], damaged=scan["damaged_rows"], withheld=0,
                  **contributions.summary())
    if stamp and stamp == report._stamp(front, saved.id, part) and not cancelled():
        cache.put(stamp, dict(at=monotonic_ns(), counts=deepcopy(counts)))
    return dict(source, **counts, cached=False)


def _read(front, data, cache, cancelled):
    saved = _saved(front)
    pair = "a" in data
    ids = [data["a"], data["b"]] if pair else [data["session"]]
    if any(key not in saved for key in ids):
        abort(403, "Choose a retained drive. Refresh the list if it changed.")
    if pair and ids[0] == ids[1]:
        abort(400, "Choose two different drives.")
    part = None if pair or data["part"] == -1 else data["part"]
    if part is not None and not any(p["index"] == part for p in _describe(saved[ids[0]])["parts"]):
        abort(400, "Choose a saved WiGLE part.")
    if front.folders.open_incomplete():
        return dict(state="busy", message="Wait for recording to stop before reading saved drives.")

    stamps = [report._stamp(front, key, part) for key in ids]
    sources = {}
    for side, key, stamp in zip(("A", "B") if pair else ("A",), ids, stamps, strict=True):
        if cancelled():
            return None
        source = _evidence(front, saved[key], part, stamp, cache, cancelled)
        if source is None or cancelled():
            return None
        if source["withheld"]:
            return dict(source, record=key)
        sources[side] = source

    if pair:
        result = report.compare(front, *ids, cancelled=cancelled)
    else:
        result = report.build_report(front, ids[0], part, cancelled=cancelled)
    if stamps != [report._stamp(front, key, part) for key in ids]:
        abort(409, "A saved drive changed during the read. Read it again.")
    partial = any(s["incomplete"] or s["dropped"] or s["damaged"] or
                  any(f["rejected"] for f in s["files"]) for s in sources.values())
    return dict(state=result["state"], result=result, sources=sources,
                weights={} if pair else report._SCORES,
                partial=partial or result.get("truncated", False) or result["state"] != "ok")


def bind(services):
    active = {}
    lock = Lock()
    cache = BoundedTable(4, retire_first=lambda entry: (entry["at"],))

    def storage():
        front = services.field.service("survey")
        if front is None:
            abort(503, "Drive storage is unavailable.")
        return front

    def listing(call):
        _current(call)
        return dict(kind="savedDrives", drives={key: _describe(s) for key, s in _saved(storage()).items()})

    def read(call):
        key = call.user, call.document_id
        ticket = call.request["ticket"]
        stop, finished = Event(), Event()
        with lock:
            if key in active:
                abort(409, "A report is already being read.")
            active[key] = ticket, stop, finished
        try:
            result = _read(storage(), call.request, cache, stop.is_set)
        except (ValueError, OSError, RecursionError):
            abort(409, "Cannot read this drive. Refresh the saved list.")
        finally:
            with lock:
                active.pop(key)
                finished.set()
        if stop.is_set() or result is None:
            return dict(kind="savedReport", state="cancelled", message="Reading cancelled.")
        return dict(kind="savedReport", **result)

    def cancel(call):
        with lock:
            pending = active.get((call.user, call.document_id))
            if not pending or pending[0] != call.request["ticket"]:
                return dict(kind="readStop", state="idle", message="No matching read is active.")
            _, stop, finished = pending
            stop.set()
        if finished.wait(timeout=1):
            return dict(kind="readStop", state="cancelled", message="Reading cancelled.")
        return dict(kind="readStop", state="stopping", message="Cancellation requested. Completion unknown.")

    read.classify = _current
    return {"drive-report.savedList": listing, "drive-report.savedRead": read,
            "drive-report.savedCompare": read, "drive-report.cancelRead": cancel}
