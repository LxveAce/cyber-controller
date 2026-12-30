"""Record live survey data and recover interrupted checkpoints."""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import time
import weakref
from collections import Counter
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
from hashlib import sha256
from itertools import islice
from pathlib import Path
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from src.core.alerts.evidence_log import DatabaseEvidence, DriveEvidence, EvidenceLog
from src.core.alerts.notices import tell
from src.core.field import files, streams
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.codec import Page, Record, integer
from src.core.field.drive import DrivePart, DriveSession, DriveWarning
from src.core.field.geo import TrackPoint, freshness, placement_accuracy
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import Observation
from src.core.field.security import keep_label
from src.core.field.source import FileKind
from src.core.field.survey_rows import MAX_BODY, Batch, Choice, Flushed, PartWrite

from .front import Front, Home
from .store import SessionStore

if TYPE_CHECKING:
    from src.core.field.surveydb import Survey


class IgnoreList:
    def __init__(self, entries):
        self.names = set()
        self.addresses = set()
        if not isinstance(entries, (tuple, list)) or len(entries) > 64:
            raise ValueError("expected up to 64 ignore entries")
        for entry in entries:
            if not isinstance(entry, str) or len(entry.strip()) > 64:
                raise ValueError("invalid ignore entry")
            value = entry.strip()
            if re.fullmatch(r"[0-9a-fA-F]{2}([:-][0-9a-fA-F]{2}){5}", value):
                self.addresses.add(value.upper().replace("-", ":"))
            elif value:
                self.names.add(value)

    def matches(self, obs: Observation) -> bool:
        return obs.address in self.addresses or obs.name in self.names


def _accuracy(obs):
    return math.inf if obs.accuracy_m is None else obs.accuracy_m


def _distance(a, b):
    lat, other = math.radians(a.lat), math.radians(b.lat)
    delta = math.radians(a.lon - b.lon)
    h = math.sin((lat - other) / 2) ** 2 + math.cos(lat) * math.cos(other) * math.sin(delta / 2) ** 2
    return 12_742_000 * math.asin(min(1.0, math.sqrt(h)))


@dataclass
class _Representative:
    last: Observation
    strong: Observation
    weak: Observation | None = None
    unknown: Observation | None = None

    def consider(self, obs):
        def strongest(row):
            return (-(row.rssi if row.rssi is not None else -128), _accuracy(row), row.heard_at)

        def weakest(row):
            return (row.rssi, _accuracy(row), row.heard_at)

        self.strong = min(self.strong, obs, key=strongest)
        if obs.rssi is not None and obs.rssi >= -92:
            if obs.accuracy_m is None:
                self.unknown = obs if self.unknown is None else min(self.unknown, obs, key=weakest)
            elif obs.accuracy_m <= 25:
                self.weak = obs if self.weak is None else min(self.weak, obs, key=weakest)
        if obs.name or obs.auth:
            self.last = replace(obs, name=obs.name or self.last.name,
                                auth=keep_label(self.last.auth, obs.auth))

    def selected(self):
        yield self.strong
        weak = self.weak
        if self.strong.accuracy_m is None and self.unknown is not None:
            if weak is None or self.unknown.rssi < weak.rssi:
                weak = self.unknown
        if weak is not None and weak.rssi != self.strong.rssi:
            yield weak


@dataclass
class _Track:
    last: Observation
    high: int | None
    low: int | None
    pending_high: Observation | None = None
    pending_low: Observation | None = None
    heard: float = 0.0

    def accept(self, obs, step, seconds, meters):
        self.heard = obs.heard_at
        high = obs.rssi is not None and (self.high is None or obs.rssi > self.high)
        low = obs.rssi is not None and (self.low is None or obs.rssi < self.low)
        moved = (obs.heard_at - self.last.heard_at >= seconds
                 and _distance(self.last, obs) >= meters)
        if not (moved or (high and (self.high is None or obs.rssi - self.high >= step))
                or (low and (self.low is None or self.low - obs.rssi >= step))):
            if high and (self.pending_high is None or obs.rssi > self.pending_high.rssi):
                self.pending_high = obs
            if low and (self.pending_low is None or obs.rssi < self.pending_low.rssi):
                self.pending_low = obs
            return False
        if high:
            self.high = obs.rssi
            self.pending_high = None
        if low:
            self.low = obs.rssi
            self.pending_low = None
        self.last = obs
        return True

    def selected(self):
        return (obs for obs in (self.pending_high, self.pending_low) if obs is not None)

    def settle(self, now):
        if now - self.heard < 120:
            return []
        pending = list(self.selected())
        if self.pending_high is not None:
            self.high = self.pending_high.rssi
            self.pending_high = None
        if self.pending_low is not None:
            self.low = self.pending_low.rssi
            self.pending_low = None
        return pending


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class _Part:
    def __init__(self, index, policy, prefs):
        self.index = index
        self.created = time.time()
        self.full = policy == "full"
        self.step = integer(prefs.get("rssi_step", 4), 1)
        self.meters = integer(prefs.get("relog_meters", 25), 1)
        self.seconds = integer(prefs.get("relog_seconds", 30), 1)
        self.limit = integer(prefs.get("part_rows", 50_000), 1)
        self.points = {}
        self.rows = []
        self.size = 0
        self.samples = 0
        self._rows_given = 0
        self.given = {}  # what each choice was when it was last given

    def add(self, obs) -> bool:
        """False for a sighting that cannot be a line, since every later save would fail on it."""
        try:
            size = len(_encode(obs.to_json()))
        except (TypeError, ValueError):
            return False
        # The name and the label of two other sightings may join the line later, and all three
        # must fit one line of the database.
        if size > MAX_BODY // 16:
            return False
        key = (obs.kind, obs.key)
        if obs.lat is None:
            self.rows.append(obs)
        elif not self.full:
            points = self.points.setdefault(key, _Representative(obs, obs))
            points.consider(obs)
        elif key not in self.points:
            self.points[key] = _Track(obs, obs.rssi, obs.rssi)
            self.rows.append(obs)
        else:
            if not self.points[key].accept(obs, self.step, self.seconds, self.meters):
                return True
            self.rows.append(obs)
        self.size += size + 1
        self.samples += 1
        return True

    def ready(self):
        return (self.samples >= self.limit or self.size >= 8 * 1024**2
                or len(self.points) >= (35_000 if self.full else 25_000))

    def render(self, offset):
        rows = list(self.rows)
        # The original name identifies a Bluetooth sighting without an address or label.
        selected = (replace(obs, name=p.last.name if obs.address or obs.label else obs.name,
                            auth=p.last.auth)
                    for p in self.points.values() for obs in p.selected())
        rows.extend(sorted(selected, key=lambda obs: (obs.heard_at, obs.seq)))
        return [dict(obs.to_json(), seq=i) for i, obs in enumerate(rows, offset + 1)]

    def changes(self, closes: Literal["complete"] | None) -> PartWrite:
        standing, kept = {}, []
        for (kind, key), point in self.points.items():
            # A slot is a role, which a choice keeps when the other one settles.
            chosen = (point.pending_high, point.pending_low) if self.full else point.selected()
            for slot, obs in enumerate(chosen):
                if obs is None:
                    continue
                # The original name identifies a Bluetooth sighting without an address or label.
                name = point.last.name if obs.address or obs.label else obs.name
                place, now = (f"{kind}:{key}", slot), (obs.seq, name, point.last.auth)
                standing[place] = now
                if self.given.get(place) != now:
                    record = replace(obs, name=name, auth=point.last.auth)
                    kept.append(Choice(*place, record, None if record == obs else obs))
        gone = [place for place in self.given if place not in standing]
        rows = self.rows[self._rows_given:]
        self._rows_given, self.given = len(self.rows), standing
        return PartWrite(self.index, rows, kept, gone, closes, created_at=self.created)


_WRITE_ERROR = "Cannot save the recording."
_UNREAD_SUFFIX = " could not be read. The rest are in use."
_EXTRA_SUFFIX = " only in the local backup."
_BACKUP = "Original snapshots are saved as .bak files in this drive folder."
_JOURNAL_COPY = " The original journal is saved as a .bak file in this drive folder."
_SNAPSHOT_LIMIT = 20_000
_BATTERY = "Low battery. Recording saved."
_BATTERY_ERROR = "Low battery. Save failed."
_EVIDENCE_ERROR = "Some alert evidence could not be saved."
_INCOMPLETE = "Recording may be incomplete."
_FULL = "Recording queue full. Some rows are missing."
_LOST = "Position lost. New observations will be unplaced."
_LOW = "Less than 128 MiB of storage remains."
_INTERRUPTED = "Recording interrupted. Some rows may be missing."
_KINDS = {_WRITE_ERROR: "save_failed", _BATTERY_ERROR: "battery_failed",
          _EVIDENCE_ERROR: "evidence_failed", _BATTERY: "battery_saved"}
_SAFE_MESSAGES = {*_KINDS, _BACKUP, _INCOMPLETE, _FULL, _LOST, _LOW, _INTERRUPTED}
_SAVED_COUNT = re.compile(r"[0-9]{1,12} (?:saved rows?" + re.escape(_UNREAD_SUFFIX)
                          + r"|extra snapshot (?:row is|rows are)" + re.escape(_EXTRA_SUFFIX) + ")")
_INTERRUPTED_AFTER = re.compile(
    r"Recording interrupted\. The last save was at \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC\."
    r" Anything heard after that is missing\.", re.ASCII)


def _journal_streams() -> tuple[streams.Stream, ...]:
    return tuple(entry for entry in streams.declared()
                 if isinstance(entry, streams.Stream) and entry.record is not None and not entry.private)


def _has_table(stream: streams.Stream) -> bool:
    return any(isinstance(entry, streams.Table) and entry.of is stream for entry in streams.declared())


def _pending_rows():
    return {entry.name: {} if _has_table(entry) else [] for entry in _journal_streams()}


def _journal(store, session_id):
    path = store.session_dir(session_id) / "journal.json"
    if path.is_symlink() or path.is_junction():
        raise ValueError("unexpected journal link")
    return path


class _CheckpointConflict(ValueError):
    pass


def _append_missing(store, session_id, stream, cursor, rows):
    if not rows:
        return cursor
    page = store.read(session_id, stream, cursor, len(rows))
    if page.rows != rows[:len(page.rows)]:
        raise _CheckpointConflict("checkpoint conflicts with stored rows")
    missing = rows[len(page.rows):]
    if missing:
        store.append(session_id, stream, missing)
    return page.next_cursor + len(missing)


class _DriveFile(EvidenceLog):
    """The evidence file of a drive. With a front to ask, a row follows the drive if it moves."""

    def __init__(self, folder: Path, front: Front | None = None):
        super().__init__(folder / f"{streams.EVIDENCE.name}.jsonl")
        self.front = front
        self._moved: DatabaseEvidence | None = None

    def _write(self, row: dict) -> bool:
        if self.front is None:
            return super()._write(row)
        # A move holds this lock from its last look at the folder until the database has the drive.
        with self.front.folders.writer_locked():
            return super()._write(row)

    def _ready(self) -> None:
        id = self.path.parent.name
        if self.front is not None and self._moved is None:
            try:
                if self.front.home(id) is Home.DATABASE:
                    self._moved = DatabaseEvidence(self.front.database, id)
            except FileNotFoundError:
                # A new recording has no session file until something is heard.
                pass
        if self._moved is not None:
            self._moved._ready()

    def _keep(self, row: dict, line: str) -> None:
        if self._moved is None:
            super()._keep(row, line)
        else:
            self._moved._keep(row, line)


def drive_evidence(front: Front, session_id: str) -> DriveEvidence:
    """Original sightings live with the drive, independent of display checkpoints."""
    if front.home(session_id) is Home.DATABASE:
        return DatabaseEvidence(front.database, session_id)
    return _DriveFile(front.folders.session_dir(session_id), front)


def latest_alerts(front: Front, session_id: str) -> list[Alert]:
    """Read the last revision of each alert in first notification order."""
    return list({one.id: one for one in front.records(session_id, streams.ALERTS)}.values())


def _part_rows(data, id):
    for line in data.splitlines():
        try:
            obs = Observation.from_json(json.loads(line))
        except (ValueError, RecursionError):
            continue
        if obs.session_id in (None, id):
            yield obs.to_json()


def _journal_observations(store, session, rows):
    # A newer representative selection can move or replace the last points.
    # Replaying the old selection first would give two rows the same number.
    if rows and session.parts and session.parts[-1].state == "active":
        active = session.parts[-1]
        for _, path in store.recording_parts(session.id):
            if path.name == active.filename:
                data = path.read_bytes()
                if (data.endswith(b"\n") and sha256(data).hexdigest() != active.sha256
                        and next(_part_rows(data, session.id), None)):
                    return rows[:-active.rows]
                break
    return rows


def _restore_parts(store, session):
    # The checkpoint writes each part before its journal. Keep even an
    # unreadable part available as a file and reserve its number on resume.
    parts = {p.filename: p for p in session.parts}
    offset = 0
    changed = False
    for index, path in sorted(store.recording_parts(session.id)):
        part = parts.get(path.name)
        if part and part.state != "active":
            offset += part.rows
            continue
        data = path.read_bytes()
        digest = sha256(data).hexdigest()
        if not data:
            continue
        rows = list(_part_rows(data, session.id))
        if rows:
            cursor = (rows[0]["seq"] or offset + 1) - 1
            try:
                _append_missing(store, session.id, streams.OBSERVATIONS.name, cursor, rows)
            except ValueError:
                logging.getLogger(__name__).warning(
                    "Drive %s has conflicting rows. Kept the original file separately.", session.id, exc_info=True)
        if not part or part.sha256 != digest:
            changed = True
            parts[path.name] = DrivePart(
                index, path.name, FileKind.CC_JSON, len(rows), len(data), digest,
                "incomplete", part.created_at if part else session.started_at,
            )
        offset += len(rows)
    if not changed and session.sources and session.counts.get("rows"):
        return session

    counts = Counter()
    sources = {}
    cursor = 0
    while True:
        page = store.read(session.id, streams.OBSERVATIONS.name, cursor, 10_000)
        for row in page.rows:
            try:
                obs = Observation.from_json(row)
            except ValueError:
                continue
            sources[obs.source] = None
            counts.update(("rows", obs.kind, "unplaced" if obs.lat is None else "placed"))
        if len(page.rows) < 10_000:
            break
        cursor = page.next_cursor
    # Raw sightings can outnumber the representative rows kept on disk.
    totals = dict(session.counts)
    for name, count in counts.items():
        totals[name] = max(count, totals.get(name, 0))
    return replace(session, parts=tuple(sorted(parts.values(), key=lambda p: p.index)),
                   counts=totals, sources=session.sources or tuple(sources))


def _replay_journal(store, id, data, restore_parts):
    record = json.loads(data)
    saved = DriveSession.from_json(record["session"])
    if saved.id != id or saved.origin == "import":
        raise ValueError("wrong session")
    entries = _journal_streams()
    if any(not isinstance(record[entry.name], list) for entry in entries):
        raise ValueError("invalid journal stream")
    damaged = 0
    for entry in entries:
        name = entry.name
        cursor = integer(record["cursors"][name])
        rows = record[name]
        if restore_parts and entry.selects:
            rows = _journal_observations(store, saved, rows)
        readable = []
        for row in rows:
            try:
                item = entry.record.from_json(row).to_json()
                _encode(item)
            except (ValueError, RecursionError):
                damaged += 1
                continue
            readable.append(item)
        _append_missing(store, id, name, cursor, readable)
    return saved, damaged


def recover(store: SessionStore, id: str, *, restore_parts=False) -> DriveSession:
    session = store.load(id)
    if restore_parts and session.state == "incomplete" and session.origin == "recovered":
        # An earlier recovery may have left an unlisted file at the next index.
        return _restore_parts(store, session)
    if session.origin == "import" or session.state not in ("waiting", "running", "stopping"):
        return session
    path = _journal(store, id)
    journal_time = None
    journal_notice = None
    if path.exists():
        journal_time = path.stat().st_mtime_ns
        data = path.read_bytes()
        try:
            saved, damaged = _replay_journal(store, id, data, restore_parts)
        except _CheckpointConflict:
            journal_notice = "The journal conflicts with saved rows."
        except (KeyError, ValueError, TypeError, RecursionError):
            logging.getLogger(__name__).warning(
                "Could not replay the journal for drive %s.", id, exc_info=True)
            journal_notice = "The journal could not be read."
        else:
            if damaged:
                noun = "row" if damaged == 1 else "rows"
                journal_notice = f"{damaged} journal {noun} could not be read."
            # A resume publishes its warnings before replacing either snapshot.
            manifest_time = (path.parent / "session.json").stat().st_mtime_ns
            if session.state == "running" and manifest_time >= journal_time:
                saved = replace(saved, warnings=session.warnings)
            next_part = max(saved.next_part or 0, session.next_part or 0)
            session = replace(saved, next_part=next_part or None)
        if journal_notice:
            store.keep_snapshot(id, "journal", data)
    if restore_parts:
        session = _restore_parts(store, session)
    parts = tuple(replace(p, state="incomplete") if p.state == "active" else p
                  for p in session.parts)
    stopped = max(session.started_at, time.time())
    warning = DriveWarning("storage", _INTERRUPTED, stopped, False, True)
    warnings = (*session.warnings, warning)
    if journal_notice:
        warnings = tuple(w for w in warnings if not w.text.endswith(_JOURNAL_COPY))
        notice = DriveWarning("storage", journal_notice + _JOURNAL_COPY, stopped, False, True)
        warnings = (*warnings, notice)
    backup = next((w for w in warnings if w.text == _BACKUP), None)
    if (backup is None or backup.acknowledged) and store.kept_snapshots(
        id, newer_than=journal_time if backup else None
    ):
        warnings = tuple(w for w in warnings if w.text != _BACKUP)
        warnings = (*warnings, DriveWarning("storage", _BACKUP, stopped, False, True))
    session = replace(session, origin="recovered", state="incomplete", parts=parts,
                      stopped_at=stopped, warnings=warnings)
    store.save(session)
    return session


def _upkeep(ref, stop):
    last = time.monotonic()
    while not stop.wait(1):
        recorder = ref()
        if recorder is None:
            return
        recorder._sample_position()
        with recorder._writer:
            if stop.is_set():
                return
            recorder._check_health()
            if recorder._held or recorder._battery_due or time.monotonic() - last >= 4:
                idle = recorder._part.full and time.time() >= recorder._settle_at
                if recorder._dirty or recorder._batch or recorder._battery_due or idle:
                    recorder._flush("running")
                last = time.monotonic()
        recorder = None


def _snapshot(limit):
    return files.BoundedTable(limit, lambda row: (row["last_seen"],))


class _Changes:
    """What a bounded table gained and gave up since the database was last sent its rows."""

    def __init__(self, table):
        self._table, self._retired = table, 0
        self._rows, self._gone = {}, []
        self.stored = set()

    def put(self, key, record):
        if self._table.get(key) is None:
            # One that retired and returned goes last, as it does in the table.
            self._rows.pop(key, None)
            if key in self.stored:
                self._gone.append(key)
        self._rows[key] = record

    def take(self) -> tuple[list, list]:
        rows, gone = self._rows, self._gone
        if self._table.retired != self._retired:
            self._retired = self._table.retired
            gone += [key for key in self.stored if self._table.get(key) is None]
            rows = {key: row for key, row in rows.items() if self._table.get(key) is not None}
        self.stored = self.stored.difference(gone).union(rows)
        self._rows, self._gone = {}, []
        return list(rows.values()), gone


@dataclass(frozen=True)
class _Occurrence:
    warning: DriveWarning
    id: str = field(default_factory=lambda: uuid4().hex)
    notified_at: float | None = None


class DriveRecorder:
    # The drive service starts the watch separately, passing only the session id.
    _active = weakref.WeakValueDictionary()
    _active_lock = Lock()

    @classmethod
    def active(cls, store: SessionStore, session_id: str) -> DriveRecorder | None:
        with cls._active_lock:
            return cls._active.get((store, session_id))

    def __init__(self, store: SessionStore, session: DriveSession, position, prefs, health,
                 *, damaged=0, held: bool = False, notices=None, survey: Survey | None = None):
        if survey is not None:
            if survey.opened.read_only:
                raise OSError(survey.opened.read_only)
            if prefs.get("row_policy", session.row_policy) != session.row_policy:
                raise ValueError("This drive keeps its row policy.")
            if type(self) is not DriveRecorder:
                raise ValueError("This recorder keeps totals that only a drive folder holds.")
            self.evidence = DatabaseEvidence(survey, session.id)
        else:
            self.evidence = _DriveFile(store.folder(session.id))
        self.survey = survey
        self._notices = notices
        if session.origin == "import" or session.state == "discarded":
            raise ValueError("session cannot be recorded")
        self.store = store
        self.position = position
        self.health = health
        self.prefs = dict(prefs)
        self.ignore = IgnoreList(prefs.get("ignore", []))
        policy = prefs.get("row_policy", session.row_policy)
        if policy not in ("representative", "full"):
            raise ValueError("invalid row policy")
        self._lock = Lock()
        self._writer = Lock()
        self._stop = Event()
        self._recent = files.LiveRing(2000)
        self._counts = dict.fromkeys(("wifi", "ble", "bt", streams.AIRCRAFT.name, "mesh", streams.ALERTS.name,
                                      "rows", "placed", "unplaced", "ignored", "dropped"), 0)
        self._counts.update(session.counts)
        backup = next((w for w in session.warnings if w.text == _BACKUP), None)
        warnings = tuple(
            w for w in session.warnings
            if w.text != _BACKUP and not w.text.endswith((_UNREAD_SUFFIX, _EXTRA_SUFFIX))
        )
        self._warnings = {w.text: _Occurrence(w) for w in warnings if w.lasting}
        for item in self._warnings.values():
            self._told(item, "acknowledged" if item.warning.acknowledged else "new")
        self._missed_evidence = 0
        self._lost = self._restored = None
        self._recovery = None
        self._had_fix = False
        self._last_fix = None
        self._dirty = False
        self._settle_at = math.inf
        self._snapshots = {name: _snapshot(_SNAPSHOT_LIMIT) for name in streams.snapshots()}
        self._pending = _pending_rows()
        self._alert_versions: dict[str, tuple[int, float]] = {}
        self._parts = list(session.parts)
        index = session.next_index()
        self._part = _Part(index, policy, prefs)
        self._cursors = dict.fromkeys(self._pending, 0)
        self._stored = self._counts["rows"]
        self._offset = self._stored
        self._battery_due = False
        self._batch = None
        self._closed_rows = self._stored
        self._fault = None
        extra = 0
        if survey is not None:
            damaged += self._restore(session.id)
        elif session.state != "waiting" or session.parts:
            for entry in _journal_streams():
                stream = entry.name
                cursor = 0
                while True:
                    page = store.read(session.id, stream, cursor, 10_000)
                    damaged += page.dropped
                    if entry.record is Alert:
                        for row in page.rows:
                            try:
                                alert = Alert.from_json(row)
                            except ValueError:
                                damaged += 1
                                continue
                            self._alert_versions[alert.id] = (alert.count, alert.last_seen)
                    cursor = page.next_cursor
                    if len(page.rows) < 10_000:
                        break
                self._cursors[stream] = cursor
            for stream, table in self._snapshots.items():
                snapshot = store.read_snapshot(session.id, stream)
                unique = dict(snapshot.rows)
                for key, row in islice(unique.items(), _SNAPSHOT_LIMIT):
                    table.put(key, row)
                damaged += snapshot.damaged
                extra += max(0, len(unique) - _SNAPSHOT_LIMIT)
                if table.stats()["count"] < len(snapshot.rows) + snapshot.damaged:
                    store.keep_snapshot(session.id, stream, snapshot.data)
                    backup = None
        if damaged:
            rows = "row" if damaged == 1 else "rows"
            text = f"{damaged} saved {rows}{_UNREAD_SUFFIX}"
            self._warn("storage", text, lasting=True)
            warnings = (*warnings, self._warnings[text].warning)
        if extra:
            rows = "row is" if extra == 1 else "rows are"
            text = f"{extra} extra snapshot {rows}{_EXTRA_SUFFIX}"
            self._warn("storage", text, lasting=True)
            warnings = (*warnings, self._warnings[text].warning)
        if not held and survey is None and store.kept_snapshots(session.id):
            if backup is None:
                self._warn("storage", _BACKUP, lasting=True)
            else:
                self._warnings[_BACKUP] = _Occurrence(backup)
                self._told(self._warnings[_BACKUP], "acknowledged" if backup.acknowledged else "new")
            warnings = (*warnings, self._warnings[_BACKUP].warning)
        counts = session.counts if held else self._totals()
        self.session = replace(session, state="running", stopped_at=None, row_policy=policy,
                               warnings=warnings, counts=counts)
        self._held = held
        if not held:
            self._begin(held=False)
        with self._active_lock:
            self._active[store, session.id] = self
        try:
            Thread(target=_upkeep, args=(weakref.ref(self), self._stop), daemon=True).start()
        except BaseException:
            self._unregister()
            raise

    def _restore(self, id) -> int:
        """Take up the drive's tables. Gives how many of their rows could not be read."""
        damaged = 0

        def readable(entry):
            nonlocal damaged
            for row in self.survey.rows(id, entry):
                try:
                    yield row, entry.record and entry.record.from_json(row)
                except (ValueError, RecursionError):
                    damaged += 1

        latest = next(one for one in streams.declared() if getattr(one, "of", None) is streams.ALERTS)
        self._alert_versions.update((one.id, (one.count, one.last_seen)) for _, one in readable(latest))
        self._changes = {name: _Changes(table) for name, table in self._snapshots.items()}
        for name, entry in streams.snapshots().items():
            for row, _ in islice(readable(entry), _SNAPSHOT_LIMIT):
                key = entry.key(row)
                self._snapshots[name].put(key, row)
                self._changes[name].stored.add(key)
        return damaged

    def _unregister(self):
        with self._active_lock:
            self._active.pop((self.store, self.session.id), None)

    def on_observation(self, obs: Observation):
        if self._stop.is_set() or obs.session_id not in (None, "", self.session.id):
            return
        if self.ignore.matches(obs):
            with self._lock:
                if not self._stop.is_set():
                    self._counts["ignored"] += 1
                    self._dirty = True
            return
        fix = None
        if obs.lat is None and self.position is not None:
            fix = self.position.nearest(obs.heard_at)
            if freshness(fix, obs.heard_at) == "fresh":
                obs = obs.placed(
                    lat=fix.lat, lon=fix.lon, alt_m=fix.alt_m,
                    accuracy_m=placement_accuracy(fix, obs.heard_at, air=obs.source.air),
                )
            else:
                fix = None
        with self._lock:
            if self._stop.is_set() or not self._room(streams.OBSERVATIONS.name):
                return
            self._counts[obs.kind] += 1
            self._counts["unplaced" if obs.lat is None else "placed"] += 1
            seq = self._counts["placed"] + self._counts["unplaced"]
            obs = replace(obs, auth_raw=copy(obs.auth_raw)).kept_as(session_id=self.session.id, seq=seq)
            self._pending[streams.OBSERVATIONS.name].append(obs)
            self._recent.add(obs.to_json())
            self._track(fix)
            # A delayed observation can be unplaced even while the current fix is good.
            if not hasattr(self.position, "current"):
                self._position_status(obs.lat is not None)

    def _room(self, stream):
        self._dirty = True
        if len(self._pending[stream]) < 50_000:
            return True
        self._lose(1)
        return False

    def _lose(self, rows):
        self._counts["dropped"] += rows
        self._warn("storage", _FULL, lasting=True)

    def _sample_position(self):
        current = getattr(self.position, "current", None)
        if current is not None:
            fix = current()
            with self._lock:
                if not self._stop.is_set():
                    self._position_status(fix is not None)
                    self._track(fix)

    def _track(self, fix):
        if fix is not None and self._last_fix != fix.time_utc and self._room(streams.TRACK.name):
            self._last_fix = fix.time_utc
            self._pending[streams.TRACK.name].append(TrackPoint(
                fix.time_utc, fix.lat, fix.lon, fix.alt_m, fix.speed_mps, fix.accuracy_m
            ))

    def on_aircraft(self, a: Aircraft):
        self._put(streams.AIRCRAFT, a)

    def on_mesh_node(self, n: MeshPeer):
        self._put(streams.MESH_NODES, n)

    def _put(self, entry: streams.Table, record):
        with self._lock:
            if not self._stop.is_set():
                row = record.to_json()
                self._dirty = True
                # One that cannot be a line would fail every later save, or be counted twice.
                try:
                    fits = len(_encode(row)) <= MAX_BODY
                except (TypeError, ValueError):
                    fits = False
                if not fits:
                    self._lose(1)
                    return
                key = entry.key(row)
                if self.survey is not None:
                    self._changes[entry.name].put(key, deepcopy(record))
                self._snapshots[entry.name].put(key, row)

    def on_mesh_packet(self, p: MeshPacket):
        with self._lock:
            if not self._stop.is_set() and self._room(streams.MESH_PACKETS.name):
                self._pending[streams.MESH_PACKETS.name].append(deepcopy(p))

    def on_alert(self, alert: Alert):
        self._queue_alert(alert, update_only=False)

    def update_alert(self, alert: Alert) -> bool:
        """Queue the complete alert with a higher count and a nondecreasing last_seen."""
        return self._queue_alert(alert, update_only=True)

    def _queue_alert(self, alert: Alert, *, update_only: bool) -> bool:
        with self._lock:
            if self._stop.is_set() or alert.session_id not in (None, "", self.session.id):
                return False
            previous = self._alert_versions.get(alert.id)
            if update_only and previous is None:
                return False
            if previous and (alert.count <= previous[0] or alert.last_seen < previous[1]):
                return False

            # Only the pending batch can change. Later revisions append under the same id.
            rows = self._pending[streams.ALERTS.name]
            if alert.id not in rows and not self._room(streams.ALERTS.name):
                return False
            rows[alert.id] = replace(deepcopy(alert), session_id=self.session.id)
            self._alert_versions[alert.id] = (alert.count, alert.last_seen)
            if previous is None:
                self._counts[streams.ALERTS.name] += 1
            return True

    def count_alerts(self, *, delayed=0, dropped=0, suppressed=0):
        """Add watch decisions independently of the recorder's own queue losses."""
        with self._lock:
            if self._stop.is_set():
                return
            for key, increment in (("alert_delayed", delayed), ("alert_dropped", dropped),
                                   ("alert_suppressed", suppressed)):
                self._counts[key] = self._counts.get(key, 0) + increment
            self._dirty = True

    def count_lost(self, rows: int, *, unsettled: bool = False) -> None:
        integer(rows)
        if type(unsettled) is not bool:
            raise ValueError("Expected a boolean for unsettled.")
        with self._lock:
            if self._stop.is_set():
                return
            if rows:
                self._dirty = True
                self._lose(rows)
            if unsettled:
                self._warn("storage", _INCOMPLETE, lasting=True)

    def _totals(self):
        return dict(self._counts, aircraft=self._snapshots[streams.AIRCRAFT.name].stats()["count"],
                    mesh=self._snapshots[streams.MESH_NODES.name].stats()["count"],
                    dropped=self._counts["dropped"] + sum(t.retired for t in self._snapshots.values()))

    def counters(self) -> dict:
        with self._lock:
            return dict(self._totals(), stored=self._stored,
                        pending=len(self._pending[streams.OBSERVATIONS.name]) + self._counts["rows"] - self._stored)

    def recent(self, cursor, limit) -> Page:
        page = self._recent.since(integer(cursor))
        rows = page.rows[:min(500, integer(limit, 1))]
        return Page(rows, page.next_cursor - len(page.rows) + len(rows), page.dropped)

    def _check_evidence(self):
        missed = self.evidence.dropped + self.evidence.errors
        if missed > self._missed_evidence:
            self._missed_evidence = missed
            self._warn("storage", _EVIDENCE_ERROR, lasting=True)

    def warning_snapshot(self) -> dict:
        with self._lock:
            self._check_evidence()
            rows = [dict(item.warning.to_json(), occurrence=item.id, notified_at=item.notified_at)
                    for item in self._warnings.values()]
            return dict(warnings=rows, recovery=self._recovery)

    def warnings(self) -> list[DriveWarning]:
        with self._lock:
            self._check_evidence()
            return [item.warning for item in self._warnings.values()]

    def acknowledge_warning(self, occurrence: str) -> bool:
        with self._lock:
            if self._stop.is_set():
                return False
            self._check_evidence()
            for text, item in self._warnings.items():
                if item.id != occurrence:
                    continue
                if not item.warning.acknowledged:
                    acknowledged = replace(item.warning, acknowledged=True)
                    self._warnings[text] = replace(item, warning=acknowledged)
                    self._told(item, "acknowledged")
                    self._dirty = True
                return True
            return False

    def _told(self, item, state, message=None):
        warning = item.warning
        kind = _KINDS.get(warning.text, "fix_lost" if warning.code == "position" else "storage")
        if message is None:
            message = warning.text
            # Restored text belongs to the file, even when its code is familiar.
            if not (message in _SAFE_MESSAGES or _SAVED_COUNT.fullmatch(message)
                    or _INTERRUPTED_AFTER.fullmatch(message)):
                message = "Recording storage warning."
        at = item.notified_at if item.notified_at is not None else warning.since
        tell(self._notices, "warning", item.id, kind, message, first=warning.since, at=at, state=state)

    def _warn(self, code, text, lasting=False, *, since=None):
        current = self._warnings.get(text)
        if current is None or (lasting and current.warning.acknowledged):
            now = time.time()
            if current:
                self._told(current, "ended")
            warning = DriveWarning(code, text, now if since is None else since, False, lasting)
            self._warnings[text] = _Occurrence(warning, notified_at=now)
            self._told(self._warnings[text], "new")
            self._dirty = True

    def _resolve(self, text):
        if item := self._warnings.pop(text, None):
            self._told(item, "cleared")
            self._dirty = True

    def _position_status(self, usable):
        lost = _LOST
        now = time.monotonic()
        if usable:
            self._had_fix = True
            self._lost = None
            if lost not in self._warnings:
                return
            self._restored = self._restored or (now, time.time())
            if now - self._restored[0] >= 3:
                self._recovery = dict(since=self._restored[1], notified_at=time.time())
                self._resolve(lost)
        else:
            self._restored = None
            if not self._had_fix or lost in self._warnings:
                return
            self._lost = self._lost or (now, time.time())
            if now - self._lost[0] >= 15:
                self._recovery = None
                self._warn("position", lost, since=self._lost[1])

    def _check_health(self):
        try:
            reading = self.health() if callable(self.health) else self.health
            if hasattr(reading, "get_system_health"):
                reading = reading.get_system_health()
        except OSError:
            reading = None
        reading = reading or {}
        free = reading.get("disk_free_bytes")
        if free is None:
            try:
                folder = (self.store.session_dir(self.session.id) if self.survey is None
                          else self.survey.folder)
                free = shutil.disk_usage(folder).free
            except OSError:
                pass
        battery = reading.get("battery_percent")
        with self._lock:
            low = _LOW
            if free is not None and free < 128 * 1024**2:
                self._warn("storage", low)
            elif free is not None and free >= 160 * 1024**2:
                self._resolve(low)
            if battery is not None and battery <= 5 and not reading.get("charging"):
                self._battery_due = _BATTERY not in self._warnings
            elif battery is not None and (battery >= 10 or reading.get("charging")):
                self._battery_due = False
                self._resolve(_BATTERY)
                self._resolve(_BATTERY_ERROR)

    def _take(self, tables):
        """Take what is pending, and ``tables`` of that moment. Put each sighting in its part."""
        with self._lock:
            taken_at = time.time()
            batch = self._pending
            self._pending = _pending_rows()
            self._dirty = False
            counts = self._totals()
            tables = tables()
        for name, rows in batch.items():
            if isinstance(rows, dict):
                batch[name] = list(rows.values())
        parts = []
        lost = 0
        for obs in batch[streams.OBSERVATIONS.name]:
            if not self._part.add(obs):
                lost += 1
                continue
            if self._part.ready():
                parts.append(self._part)
                self._part = _Part(self._part.index + 1, self.session.row_policy, self.prefs)
        if self._part.samples:
            parts.append(self._part)
        if self._part.full:
            now = time.time()
            self._settle_at = math.inf
            for track in self._part.points.values():
                self._part.rows.extend(track.settle(now))
                if track.pending_high or track.pending_low:
                    self._settle_at = min(self._settle_at, track.heard + 120)
        if lost:
            counts["dropped"] += lost
            with self._lock:
                self._lose(lost)
        return batch, parts, counts, tables, taken_at

    def _prepare(self, state):
        batch, parts, counts, snapshots, _ = self._take(
            lambda: {name: table.rows() for name, table in self._snapshots.items()})
        batch[streams.OBSERVATIONS.name] = []
        for name, rows in batch.items():
            batch[name] = [row.to_json() if isinstance(row, Record) else row for row in rows]
        return batch, parts, counts, snapshots, state

    def _save(self, retry=False):
        batch, parts, counts, snapshots, state = self._batch
        session_id = self.session.id
        journal = _journal(self.store, session_id)
        manifest = list(self._parts)
        offset = self._offset
        rows = []
        active = 0
        for part in parts:
            selected = part.render(offset)
            data = b"".join(_encode(row) + b"\n" for row in selected)
            filename = f"part-{part.index:05d}.jsonl"
            files.atomic_write(journal.parent / filename, data)
            is_live = part is self._part and state == "running"
            if is_live:
                active = len(selected) - len(part.rows)
            manifest.append(DrivePart(
                part.index, filename, FileKind.CC_JSON, len(selected), len(data),
                sha256(data).hexdigest(), "active" if is_live else "complete", part.created,
            ))
            rows.extend(selected)
            if not is_live:
                offset += len(selected)
        counts["rows"] = self._offset + len(rows)
        batch[streams.OBSERVATIONS.name] = rows[self._stored - self._offset:]
        for name, snapshot in snapshots.items():
            self.store.write_snapshot(session_id, name, snapshot)
        warnings = [w for w in self.warnings() if w.text not in (_WRITE_ERROR, _BATTERY_ERROR)]
        if self._battery_due:
            saved = DriveWarning("source", _BATTERY, time.time(), False, False)
            warnings.append(saved)
        session = replace(self.session, parts=tuple(manifest), counts=counts, state=state,
                          stopped_at=None if state == "running" else time.time(),
                          warnings=tuple(warnings))
        files.atomic_write(journal, _encode(dict(batch, session=session.to_json(), cursors=self._cursors)))
        cursors = dict(self._cursors)
        for entry in _journal_streams():
            stream = entry.name
            # Representative endpoints can still change until the part closes.
            end = len(batch[stream]) - (active if entry.selects else 0)
            pending = batch[stream][:end]
            if retry:
                cursors[stream] = _append_missing(self.store, session_id, stream, cursors[stream], pending)
            elif pending:
                cursors[stream] += self.store.append(session_id, stream, pending)
        self.store.save(session)
        self._parts = [p for p in manifest if p.state != "active"]
        self._offset = offset
        self._cursors = cursors
        self._saved(session, counts["rows"], active)

    def _saved(self, session, rows, active):
        with self._lock:
            self.session = session
            self._counts["rows"] = rows
            self._stored = rows - active
            saved = next((w for w in reversed(session.warnings) if w.text == _BATTERY), None)
            # A save made before the battery ran low and sent after it does not say so.
            if self._battery_due and saved:
                self._battery_due = False
                self._warnings[_BATTERY] = _Occurrence(saved)
                self._told(self._warnings[_BATTERY], "new")
            for text in (_BATTERY_ERROR, _WRITE_ERROR):
                if item := self._warnings.pop(text, None):
                    self._told(item, "cleared")

    def _make_batch(self, state) -> Batch:
        pending, parts, counts, changes, taken_at = self._take(lambda: {
            entry: self._changes[name].take() for name, entry in streams.snapshots().items()})
        writes = [part.changes(None if part is self._part else "complete") for part in parts]
        self._closed_rows += sum(
            len(part.rows) + len(part.given) for part in parts if part is not self._part)
        counts["rows"] = self._closed_rows + len(self._part.rows) + len(self._part.given)
        warnings = [w for w in self.warnings() if w.text not in (_WRITE_ERROR, _BATTERY_ERROR)]
        if self._battery_due:
            warnings.append(DriveWarning("source", _BATTERY, time.time(), False, False))
        return Batch(
            self.session.id, uuid4().hex, taken_at,
            parts=[one for one in writes if one.closes or one.rows or one.kept or one.gone],
            rows={entry: pending[entry.name] for entry in _journal_streams() if not entry.selects},
            tables={entry: rows for entry, (rows, _) in changes.items()},
            dropped={entry: gone for entry, (_, gone) in changes.items()},
            state=state, stopped_at=None if state == "running" else time.time(),
            counts=counts, warnings=warnings,
            if_lost=DriveWarning("storage", _FULL, taken_at, False, True),
        )

    def _write(self, batch: Batch) -> Flushed:
        try:
            return self.survey.flush(batch)
        except OSError:
            raise
        except Exception as exc:
            # The same batch goes again at every tick, and would say this each time.
            if self._fault != batch.token:
                self._fault = batch.token
                logging.getLogger(__name__).exception("Drive %s: the database refused a save.", batch.session)
            raise OSError("The database refused a save.") from exc

    def _send(self):
        batch = self._batch
        flushed = self._write(batch)
        active = len(self._part.given) if batch.state == "running" else 0
        self._saved(flushed.session, batch.counts["rows"], active)
        if flushed.lost:
            with self._lock:
                self._lose(flushed.lost)

    def _heard(self) -> bool:
        # Position sampling can run before any input has agreed to start.
        return (any(self._totals().values())
                or any(rows for name, rows in self._pending.items() if name != streams.TRACK.name)
                or any(item.warning.lasting for item in self._warnings.values())
                or any((self.evidence.saved, self.evidence.dropped, self.evidence.errors)))

    def _begin(self, held):
        """The drive's first save, before anything it heard."""
        if self.survey is None:
            (self.store.publish if held else self.store.save)(self.session)
            return
        if self._batch is None:
            self._batch = Batch(self.session.id, uuid4().hex, time.time(), state="running",
                                counts=self.session.counts, warnings=self.session.warnings)
        session = self._write(self._batch).session
        with self._lock:
            self.session = session
        self._batch = None

    def _publish(self):
        if self._held:
            self._begin(held=True)
            self._held = False

    def publish(self) -> None:
        with self._writer:
            if not self._stop.is_set():
                self._publish()

    def _flush(self, state):
        if self.survey is None:
            take, save, again = self._prepare, self._save, lambda: self._save(retry=True)
        else:
            take, save, again = self._make_batch, self._send, self._send
        try:
            if self._held and state == "running":
                with self._lock:
                    if not self._heard():
                        return
            self._publish()
            if self._batch:
                again()
                self._batch = None
            self._batch = take(state)
            save()
            self._batch = None
        except (OSError, ValueError):
            with self._lock:
                if self._battery_due:
                    self._warn("source", _BATTERY_ERROR)
                if _WRITE_ERROR not in self._warnings:
                    self._warn("storage", _WRITE_ERROR)
                    self._warn("storage", _INCOMPLETE, lasting=True)
            if state != "running":
                self.session = replace(self.session, state="incomplete", stopped_at=time.time(),
                                       warnings=tuple(self.warnings()))

    def checkpoint(self):
        with self._writer:
            if not self._stop.is_set():
                self._check_health()
                self._flush("running")

    def refuse(self) -> DriveSession | None:
        with self._writer:
            with self._lock:
                if self._stop.is_set():
                    return None if self._held else self.session
                empty = self._held and not self._heard()
                if empty:
                    self._stop.set()
            if empty:
                self._unregister()
                if self.survey is None:
                    self.store.release(self.session.id)
                else:
                    self._discard_empty()
                return None
        return self.finish(True)

    def _discard_empty(self):
        now = time.time()
        try:
            self._write(Batch(self.session.id, uuid4().hex, now, state="discarded", stopped_at=now))
        except OSError:
            logging.getLogger(__name__).warning("Could not discard the empty drive.", exc_info=True)

    def finish(self, keep: bool) -> DriveSession:
        with self._writer:
            if not self._stop.is_set():
                self._stop.set()
                self._unregister()
                self._check_health()
                self._flush("stopped" if keep else "discarded")
                with self._lock:
                    for item in self._warnings.values():
                        if item.warning.text in (_WRITE_ERROR, _BATTERY_ERROR):
                            self._told(item, "new", "The recording was not saved when it ended.")
                        else:
                            self._told(item, "ended")
            return self.session

    def handlers(self):
        from src.core.field import drive_sources

        channels = dict.fromkeys(feed.channel for spec in drive_sources.DRIVE_SOURCES
                                 for feed in spec.feeds if feed.keeps is not None)
        channels[drive_sources.ALERT.channel] = None
        for channel in channels:
            handler = getattr(self, "on_" + channel, None)
            if not callable(handler):
                raise ValueError(f"No drive handler for {channel}.")
            yield channel, handler
