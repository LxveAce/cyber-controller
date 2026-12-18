"""Read aggregate evidence from retained Drive sessions."""

from collections import Counter, defaultdict
from threading import Event, Lock
from time import monotonic_ns

from flask import abort, current_app, request, session

from src.core.drive import report
from src.core.field.files import BoundedTable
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


def _saved(store):
    return {s.id: s for s in store.list() if s.state in ("stopped", "incomplete")}


def _describe(saved):
    parts = [dict(index=p.index, rows=p.rows, state=p.state)
             for p in saved.parts if p.kind == FileKind.WIGLE and p.state != "active"]
    return dict(id=saved.id, origin=saved.origin, policy=saved.row_policy,
                recorded=saved.counts.get("rows", 0), dropped=saved.counts.get("dropped", 0),
                incomplete=saved.state == "incomplete" or any(
                    p.state != "complete" for p in saved.parts), parts=parts)


class _Contributions:
    """Follow the same part boundaries and first-sighting rules as the report."""

    def __init__(self, store):
        self.store = store
        self.sources = Counter()
        self.kinds = Counter()
        self.peaks = {}
        self.first_rows = defaultdict(list)
        self.break_rows = []
        self.route = report._Journey()
        self.lap = report._Lap()
        self.rows = self.breaks = self.unknown = self.withheld = self.unplaced = 0
        self.truncated = False

    def read(self, record, stream, cursor, limit):
        page = self.store.read(record, stream, cursor, limit)
        # The observation decoder ignores extra fields, including withholding markers.
        for row in page.rows:
            if row.get("withheld") or row.get("session_id") not in (None, record):
                self.withheld += 1
        return page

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
            if obs.kind == "wifi":
                auth = obs.auth.strip().upper()
                if report._mode(auth) == "Open" and auth not in {"OPEN", "[OPEN]", "ESS", "[ESS]", "NONE"}:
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


def _stamp(store, record, part):
    try:
        return report._fingerprint(store, record, part)
    except FileNotFoundError:
        return None


def _evidence(store, saved, part, stamp, cache, cancelled):
    source = _describe(saved)
    source["files"] = [dict(format=f.kind.value, origin=f.origin, accepted=f.rows_ok, rejected=f.rows_bad)
                       for f in saved.files if f.kind in (FileKind.WIGLE, FileKind.CC_JSON)]
    cached = cache.get(stamp)
    if cached:
        return dict(source, **cached["counts"], cached=True)
    contributions = _Contributions(store)
    scan = report._scan(contributions, saved, contributions, part, cancelled)
    if scan["state"] == "cancelled":
        return None
    if contributions.withheld:
        return dict(source, withheld=contributions.withheld)
    counts = dict(rows=scan["rows"], damaged=scan["damaged_rows"], withheld=0,
                  **contributions.summary())
    if stamp and stamp == _stamp(store, saved.id, part) and not cancelled():
        cache.put(stamp, dict(at=monotonic_ns(), counts=counts))
    return dict(source, **counts, cached=False)


def _read(store, data, cache, cancelled):
    saved = _saved(store)
    pair = "a" in data
    ids = [data["a"], data["b"]] if pair else [data["session"]]
    if any(key not in saved for key in ids):
        abort(403, "Choose a retained drive. Refresh the list if it changed.")
    if pair and ids[0] == ids[1]:
        abort(400, "Choose two different drives.")
    part = None if pair or data["part"] == -1 else data["part"]
    if part is not None and not any(p["index"] == part for p in _describe(saved[ids[0]])["parts"]):
        abort(400, "Choose a saved WiGLE part.")
    if store.open_incomplete():
        return dict(state="busy", message="Wait for recording to stop before reading saved drives.")

    stamps = [_stamp(store, key, part) for key in ids]
    sources = {}
    for side, key, stamp in zip(("A", "B") if pair else ("A",), ids, stamps, strict=True):
        if cancelled():
            return None
        source = _evidence(store, saved[key], part, stamp, cache, cancelled)
        if source is None or cancelled():
            return None
        if source["withheld"]:
            return dict(state="withheld", record=key, withheld=source["withheld"],
                        message="Withheld or unrelated rows prevent a reliable report.")
        sources[side] = source

    if pair:
        result = report.compare(store, *ids, cancelled=cancelled)
    else:
        result = report.build_report(store, ids[0], part, cancelled=cancelled)
    if stamps != [_stamp(store, key, part) for key in ids]:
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
        store = services.field.service("drive_store")
        if store is None:
            abort(503, "Drive storage is unavailable.")
        return store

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
