"""Coordinate the recorder and the sources acquired for one live drive."""

import gzip
import json
import logging
import os
import shutil
import time
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace
from hashlib import sha256
from threading import Event, RLock

from src.config.settings_schema import rejected_in
from src.core import kept_files, safety, stop_gate
from src.core.aircraft import files as aircraft_files
from src.core.alerts.notices import tell
from src.core.field import drive_sources, streams
from src.core.field.codec import (
    Page,
    boolean,
    epoch,
    identifier,
    integer,
    optional,
    sequence,
    structure,
    text,
)
from src.core.field.drive import DriveSession, DriveWarning
from src.core.field.source import FileKind, SourceRef
from src.core.field.survey_rows import Batch
from src.core.lora.files import write_mesh_files
from src.core.uploads.ledger import DONE, DUPLICATE, UNCONFIRMED, WAITING
from src.core.wardrive import (
    WIGLE_HEADER,
    WIGLE_NUMERIC,
    csv_line,
    to_wigle_row_full,
    wigle_preamble,
)

from . import session_files
from .board_feed import session_ports
from .front import Front, Home
from .recorder import DriveRecorder, IgnoreList, _journal, recover

SOURCE_NAMES = drive_sources.names()
_PREFS = {
    "drive": ("row_policy", "ignore", "part_rows", "rssi_step", "relog_meters", "relog_seconds"),
    "gps": ("source", "gpsd_host", "gpsd_port"),
}


_board_rows = sequence(structure(
    port=identifier, started=boolean, silent_s=optional(integer), stale=boolean,
    wifi=integer, ble=integer, bt=integer, firsts=integer, first_at=optional(epoch),
), 64)


class StartKept(ValueError):
    said = "Drive could not start. A recording was kept. Check saved drives."


class StartUncertain(RuntimeError):
    said = ("Drive could not start. Recording or input status is uncertain. "
            "Check saved drives and inputs before retrying.")


class StartStopped(ValueError):
    """STOP ALL came before this Drive could start, or while it was starting."""

    def __init__(self, said: str) -> None:
        super().__init__(said)
        self.said = said


class StaleStop(ValueError):
    said = ("This drive was resumed after your request. It is still recording. "
            "Nothing was stopped or deleted.")


OVERTAKEN = safety.STOPPED_FIRST.format("Drive")
CUT_SHORT = ("STOP ALL was pressed while this Drive was starting. The inputs it had started were "
             "stopped.")


def _cut(asked, stopped):
    """Whether STOP ALL came during this start. It counts the press before it tells the Drive."""
    return lambda: asked.is_set() or (stopped is not None and stopped())


def saved_boards(front: Front, session):
    ports = session_ports(session)
    if not ports or front.home(session.id) is Home.DATABASE:
        return []
    path = _journal(front.folders, session.id)
    if not path.exists():
        return []
    try:
        checkpoint = json.loads(path.read_bytes())
        rows = _board_rows(checkpoint[drive_sources.BOARDS.name])
        if (checkpoint["session"]["id"] == session.id
                and tuple(row["port"] for row in rows) == ports):
            return list(rows)
    except (KeyError, TypeError, ValueError, RecursionError):
        logging.getLogger(__name__).warning("Could not read saved board totals.", exc_info=True)
    return []


class _BoardRecorder(DriveRecorder):
    """Count accepted sightings before representative rows lose their source."""

    def __init__(self, store, session, position, prefs, health, *, held: bool = False,
                 notices=None, front=None):
        self._board_lock = RLock()
        self._boards = {port: dict(port=port, wifi=0, ble=0, bt=0, firsts=0, first_at=None)
                        for port in session_ports(session)}
        self.started_ports = None
        self._started_at = time.time()
        self._seen = set()
        self._counted = 0
        damaged = 0 if held else self._restore_boards(front or Front(store, None, ""), session)
        super().__init__(store, session, position, prefs, health, damaged=damaged, held=held, notices=notices)

    def _restore_boards(self, front, session):
        for row in saved_boards(front, session):
            self._boards[row["port"]].update(row)
        records = front.records(session.id, streams.OBSERVATIONS)
        for obs in records:
            if obs.source.family in drive_sources.BOARDS.families:
                self._seen.add((obs.kind, obs.key))
        return records.refused

    def on_observation(self, obs):
        if obs.source.family in drive_sources.BOARDS.families:
            # The feed can publish a session-bound sighting before start returns.
            allowed = self.started_ports
            if allowed is None:
                allowed = self._boards if obs.session_id == self.session.id else ()
            if obs.source.id not in allowed:
                return
        super().on_observation(obs)

    def _count_boards(self, observations):
        for obs in observations:
            if obs.source.family not in drive_sources.BOARDS.families:
                continue
            row = self._boards[obs.source.id]
            row[obs.kind] += 1
            row["last"] = obs.received_at
            if row["first_at"] is None:
                row["first_at"] = obs.heard_at
            key = (obs.kind, obs.key)
            if key not in self._seen:
                self._seen.add(key)
                row["firsts"] += 1

    def _results(self):
        now = time.time()
        for port, row in self._boards.items():
            started = port in (self.started_ports or ())
            silent = max(0, int(now - row.get("last", self._started_at))) if started else None
            yield dict(port=port, started=started, silent_s=silent, stale=started and silent >= 20,
                       wifi=row["wifi"], ble=row["ble"], bt=row["bt"],
                       firsts=row["firsts"], first_at=row["first_at"])

    def boards(self):
        with self._board_lock:
            with self._lock:
                pending = self._pending[streams.OBSERVATIONS.name][self._counted:]
            self._count_boards(pending)
            self._counted += len(pending)
            return list(self._results())

    def _prepare(self, state):
        # The recorder swaps the pending lists under its lock. Keep the raw list
        # until its totals join the same atomic journal as the compacted rows.
        with self._board_lock:
            pending = self._pending[streams.OBSERVATIONS.name]
            prepared = super()._prepare(state)
            self._count_boards(pending[self._counted:])
            self._counted = 0
            prepared[0][drive_sources.BOARDS.name] = list(self._results())
            return prepared


@dataclass
class _Drive:
    recorder: DriveRecorder
    inputs: ExitStack
    choices: dict
    watch: object = None
    stopping: bool = False
    ownership: ExitStack = field(default_factory=ExitStack)

    def _close_inputs(self):
        self.stopping = True
        try:
            self.inputs.close()
        except BaseException:
            self.recorder.finish(True)
            raise

    def refuse(self):
        with self.ownership:
            self._close_inputs()
            return self.recorder.refuse()

    def finish(self, keep):
        with self.ownership:
            self._close_inputs()
            return self.recorder.finish(keep)


def _snapshot_stem(session_id, rows):
    # A resumed drive must not replace a snapshot still queued under its old name.
    digest = sha256(session_id.encode())
    for row in rows:
        digest.update(json.dumps(row, sort_keys=True).encode())
    return f"{session_id[:15]}-{int.from_bytes(digest.digest()[:7])}"


def _finished_files(front: Front, session, first_index: int, *, on_damage=None):
    for part in session.parts:
        if (part.index < first_index or part.kind != FileKind.CC_JSON
                or part.state != "complete" or not part.rows):
            continue
        lines = [wigle_preamble(session.app_version), WIGLE_HEADER]
        records = front.records(session.id, streams.OBSERVATIONS, part=part.index)
        for obs in records:
            if obs.address and obs.lat is not None and obs.rssi is not None:
                lines.append(csv_line(to_wigle_row_full(obs), WIGLE_NUMERIC))
        if records.damaged and on_damage:
            on_damage()
        if len(lines) > 2:
            yield f"{session.id}-{part.index}.wigle.csv", ("\n".join(lines) + "\n").encode()

    for count, table in ((streams.AIRCRAFT.name, streams.AIRCRAFT), ("mesh", streams.MESH_NODES)):
        if not session.counts.get(count):
            continue
        read = front.kept(session.id, table, limit=20_000)
        kept = list(read)
        if read.damaged and on_damage:
            on_damage()
        if not kept:
            continue
        stem = _snapshot_stem(session.id, [one.row for one in kept])
        records = [one.record for one in kept]
        # The same snapshot can be offered again after a resume. Its name and bytes must agree.
        now = max(one.last_seen for one in records)
        if now >= 2**32:
            raise ValueError("Snapshot time is outside the gzip timestamp range.")
        if table is streams.AIRCRAFT:
            yield from aircraft_files._encode(records, stem, now).items()
        else:
            networks = sorted({node.network for node in records})
            files = write_mesh_files(records, networks, stem)
            name = f"{stem}.mesh.json.gz"
            doc = json.loads(gzip.decompress(files[name]))
            doc["now"] = now
            raw = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
            files[name] = gzip.compress(raw, mtime=int(now))
            yield from files.items()


def _upload_warning(session, message):
    warning = DriveWarning("source", message, time.time(), False, False)
    return replace(session, warnings=(*session.warnings, warning))


class _DriveUploads:
    def __init__(self, queue, front: Front, session):
        self.queue = queue
        self.front = front
        self.session_id = session.id
        self.first_index = session.next_index()
        self.folder = front.folders.folder(session.id) / "exports"
        self.files = {}
        self.result = {}
        if queue is not None and session.state != "waiting" and self.folder.is_dir():
            if self.folder.is_symlink() or self.folder.is_junction():
                raise ValueError("Unexpected link in drive exports.")
            for path in self.folder.iterdir():
                if (not kept_files.is_device_name(path.name) and not path.is_symlink()
                        and path.is_file() and path.lstat().st_nlink == 1):
                    self._remember(path)

    def _remember(self, path):
        item = {"path": path, "key": f"{self.session_id}/{path.name}"}
        self.files[path.name] = item
        return item

    def admit(self, admission):
        """Only the queue present at request entry can accept this offer."""
        queue, asked_at = admission
        return asked_at if queue is self.queue else -1

    def offer(self, session, asked_at):
        if self.queue is None or session.origin == "import":
            return session

        front = self.front

        def warn():
            nonlocal session
            message = "Some saved rows could not be read."
            if any(w.code == "storage" and w.text == message for w in session.warnings):
                return
            warning = DriveWarning("storage", message, time.time(), False, True)
            warnings = (*session.warnings, warning)
            # An offer can outlive the stop request. Never replace a newer manifest.
            with front.folders.writer_locked():
                if front.session(session.id) != session:
                    raise ValueError("The saved drive changed during upload preparation.")
                if front.home(session.id) is Home.DATABASE:
                    session = front.database.flush(Batch(session.id, None, warnings=warnings)).session
                else:
                    updated = replace(session, warnings=warnings)
                    front.folders.save(updated)
                    session = updated

        def exports():
            for name, data in _finished_files(front, session, self.first_index, on_damage=warn):
                if name in self.files:
                    continue
                if front.home(session.id) is Home.DATABASE:
                    with front.folders.writer_locked():
                        folder = front.folders.folder(session.id) / "exports"
                        if folder.is_symlink() or folder.is_junction():
                            raise ValueError("Unexpected link in drive exports.")
                        folder.mkdir(parents=True, exist_ok=True)
                        path = folder / name
                        if path.exists() and path.lstat().st_nlink != 1:
                            raise ValueError("Unexpected link in drive exports.")
                        path = session_files.derived(folder, name, lambda: data,
                                                     sha256=sha256(data).hexdigest())
                else:
                    front.folders.write_export(session.id, name, data)
                    path = self.folder / name
                yield self._remember(path)

        try:
            # Manual mode leaves the iterator untouched and makes no extra copies.
            self.result = self.queue.offer(exports(), imported=False, asked_at=asked_at)
        except (OSError, ValueError, RuntimeError, OverflowError):
            self.result = {"error": "Upload preparation failed."}
            return _upload_warning(session, "Drive saved. Upload preparation failed.")
        return session

    def status(self):
        result = dict(self.result, session_id=self.session_id, files=[])
        if self.queue is None or not self.files:
            return result
        try:
            preview = self.queue.preview(list(self.files.values()), None)
            current = self.queue.state().get("current") or {}
        except (OSError, ValueError, RuntimeError):
            return dict(result, error="Upload status unavailable.")
        for row in preview["files"]:
            result["files"].append(dict(
                name=row["name"], key=row["key"],
                sending=current.get("service") if current.get("file") == row["name"] else None,
                services={name: info["state"] for name, info in row["services"].items()},
            ))
        return result

    def discard_notice(self, session):
        status = self.status()
        if status.get("error"):
            return _upload_warning(session, "Upload status unavailable. Remote copies may remain.")
        rows = status["files"]
        states = {state for row in rows for state in row["services"].values()}
        if states.intersection((DONE, DUPLICATE, UNCONFIRMED)):
            session = _upload_warning(
                session, "Remote copies may remain after you discard local files."
            )
        if states.intersection(WAITING) or any(row["sending"] for row in rows):
            session = _upload_warning(session, "An upload is pending or in progress. Remote copies may remain.")
        return session


def _selection(request):
    if not isinstance(request, dict):
        raise ValueError("Expected a drive request.")
    known = drive_sources.names()
    names = request.get("sources", [name for name in known if name in request])
    if not isinstance(names, (list, tuple)) or any(name not in known for name in names):
        raise ValueError("Expected a list of known drive sources.")
    if not names:
        raise ValueError("Choose at least one drive source.")
    if any(not isinstance(request.get(name, {}), dict) for name in names):
        raise ValueError("Expected settings for each selected source.")
    return list(dict.fromkeys(names))


def free_bytes(store) -> int:
    return _storage(store.root / "sessions", None)[0]


def _storage(folder, health):
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    if (folder.is_symlink() or folder.is_junction()
            or not folder.is_dir() or not os.access(folder, os.W_OK)):
        raise OSError("Drive storage is unavailable.")
    free = shutil.disk_usage(folder).free
    reading = health() if callable(health) else health
    if hasattr(reading, "get_system_health"):
        reading = reading.get_system_health()
    reading = reading or {}
    if reading.get("disk_free_bytes") is not None:
        free = min(free, reading["disk_free_bytes"])
    return free, reading


def _unavailable(source):
    if source is None:
        return "not available"
    try:
        status = source.status()
    except OSError:
        return "cannot read source status"
    if status.get("running") or status.get("busy"):
        return status.get("reason") or "already running"
    if status.get("ok") is False or status.get("available") is False:
        return status.get("reason") or "not available"
    return ""


def _stop_input(name, source, recorder, stop):
    result = stop(source, recorder.session) if stop else source.stop()
    if result and ("lost" in result or "settling" in result):
        recorder.count_lost(result.get("lost", 0), unsettled=result.get("settling", False))
    if result and result.get("ok") is False:
        raise RuntimeError(f"{name} did not stop.")


def _settings_sources(names):
    # Explicit devices came first in both validation and saved resume requests.
    return sorted((spec for spec in drive_sources.DRIVE_SOURCES if spec.name in names),
                  key=lambda spec: spec.available is None)


def _choices(names, drive, inputs, *, active):
    logging = dict(row_policy=drive.get("row_policy", "representative"),
                   part_rows=drive.get("part_rows", 50_000))
    entries = drive.get("ignore", [])
    if active:
        logging["ignore_count"] = len(entries)
    else:
        logging["ignore"] = list(entries)
    choices = {"sources": list(names), "drive": logging}
    for spec in drive_sources.reviewed():
        if not active or spec.name in names:
            key, default = spec.review
            choices[spec.name] = {key: inputs.get(spec.name, {}).get(key, default)}
    return choices


class DriveService:
    def __init__(self, ctx):
        drive_sources.check()
        self._ctx = ctx
        self._lock = RLock()
        self._active: _Drive | None = None
        #: The stop flag of the start that is setting up, or None.
        self._starting: Event | None = None
        self._uploads: _DriveUploads | None = None

    @staticmethod
    def _preferences(settings) -> dict:
        sections = dict(_PREFS)
        sections.update((spec.name, spec.prefs) for spec in drive_sources.DRIVE_SOURCES if spec.prefs)
        return {name: {k: v for k, v in settings.get(name, {}).items() if k in keys}
                for name, keys in sections.items()}

    def preferences(self) -> dict:
        return self._preferences(self._ctx.load_settings())

    def _recording(self, request, selected):
        view = self._ctx.load_settings()
        settings = self._preferences(view)
        # Let an explicit choice repair a rejected preference before validation.
        for key in _PREFS["drive"]:
            if rejected_in(view, "drive." + key):
                settings["drive"][key] = None
        for spec in _settings_sources(selected):
            options = request.get(spec.name, {})
            if spec.chosen:
                saved = settings.get(spec.name, {})
                for key in spec.inputs:
                    if rejected_in(view, f"{spec.name}.{key}"):
                        saved[key] = None
                chosen = spec.chosen(options, saved)
                if chosen is not None:
                    settings[spec.name] = chosen
            elif spec.prefs:
                settings[spec.name].update((k, v) for k, v in options.items() if k in spec.prefs)
        prefs = settings["drive"]
        prefs.update({key: request[key] for key in _PREFS["drive"] if key in request})
        if prefs.get("row_policy", "representative") not in ("representative", "full"):
            raise ValueError("Invalid row policy.")
        IgnoreList(prefs.get("ignore", []))
        for key in ("part_rows", "rssi_step", "relog_meters", "relog_seconds"):
            if key in prefs:
                integer(prefs[key], 1)
        return settings

    def preflight(self, request) -> dict:
        reasons = []
        selected = []
        prefs = {}
        try:
            selected = _selection(request)
            text(request.get("name", ""))
            prefs = self._recording(request, selected)
        except ValueError as error:
            reasons.append(str(error))

        service = self._ctx.service
        store = service("drive_store")
        free = None
        if store is None:
            reasons.append("drive_store is not available.")
        else:
            try:
                free, health = _storage(store.root / "sessions", self._ctx.health)
                if free < 32 * 1024**2:
                    reasons.append("Recording needs at least 32 MiB of free storage.")
                battery = health.get("battery_percent")
                if battery is not None and battery <= 5 and not health.get("charging"):
                    reasons.append("Battery at 5% or less. Connect power to record.")
            except OSError:
                reasons.append("Drive storage is unavailable.")

        recon = service("recon")
        if recon is not None:
            status = recon.state() if hasattr(recon, "state") else recon.status()
            if status.get("running") or status.get("active") or status.get("state") == "running":
                reasons.append("Stop Recon before starting a drive.")
        if service(drive_sources.WATCH) is None:
            reasons.append(f"{drive_sources.WATCH} is not available.")

        issues = reasons.copy()
        sources = {}
        for spec in drive_sources.DRIVE_SOURCES:
            name = spec.name
            reason = _unavailable(service(spec.service))
            sources[name] = dict(ok=not reason, reason=reason)
            if name in selected and reason:
                reasons.append(f"{name}: {reason}")
        return dict(ok=not reasons, reason=" ".join(reasons), reasons=reasons, issues=issues,
                    sources=sources, selected=selected, disk_free_bytes=free, preferences=prefs)

    def review(self, draft) -> dict:
        check = self.preflight({**draft, **draft.get("drive", {})})
        names = check["selected"]
        prefs = check["preferences"]
        if not prefs:
            raise ValueError("Invalid recording preferences.")
        requested = _choices(names, prefs["drive"], prefs, active=False)
        for spec in drive_sources.reviewed():
            requested[spec.name].update(draft.get(spec.name, {}))
        active = self._active
        return {
            "ok": check["ok"],
            "issues": check["issues"],
            "current": deepcopy(active.choices) if active else None,
            "requested": requested,
            "sources": check["sources"],
            "usable": [name for name in names if check["sources"][name]["ok"]],
        }

    def start(self, request, *, stopped=None) -> DriveSession:
        with self._lock:
            with stop_gate.beginning(stopped) as late:
                if late:
                    raise StartStopped(OVERTAKEN)
                if self._active:
                    return self._active.recorder.session
                asked = self._starting = Event()
            try:
                return self._begin(request, None, _cut(asked, stopped))
            finally:
                self._starting = None

    def resume(self, id: str, *, stopped=None) -> DriveSession:
        with self._lock:
            if self._active:
                if self._active.recorder.session.id != id:
                    raise ValueError("Another drive is running.")
                return self._active.recorder.session
            store = self._ctx.service("drive_store")
            if store is None:
                raise ValueError("drive_store is not available.")
            session = store.load(id)
            if session.origin == "import" or session.state == "discarded":
                raise ValueError("This session cannot be resumed.")
            names = []
            for ref in session.sources:
                spec = drive_sources.source_of(ref.family)
                if spec is None:
                    raise ValueError("Expected a list of known drive sources.")
                names.append(spec.name)
            request = dict(sources=names, row_policy=session.row_policy)
            for spec in _settings_sources(names):
                if spec.resumed:
                    options = spec.resumed(session.sources)
                    if options:
                        request[spec.name] = options
            with stop_gate.beginning(stopped) as late:
                if late:
                    raise StartStopped(OVERTAKEN)
                asked = self._starting = Event()
            try:
                return self._begin(request, session, _cut(asked, stopped))
            finally:
                self._starting = None

    @staticmethod
    def _sources(names, preferences):
        for name in names:
            spec = drive_sources.source(name)
            if spec.refs:
                yield from spec.refs(name, preferences.get(name, {}))
            else:
                yield SourceRef(spec.families[0], name)

    def _begin(self, request, session, cut):
        check = self.preflight(request)
        if not check["ok"]:
            raise ValueError(check["reason"])
        service = self._ctx.service
        store = service("drive_store")
        names = check["selected"]
        selected = [drive_sources.source(name) for name in names]
        for spec in selected:
            if spec.available:
                spec.available(service(spec.service), check["preferences"].get(spec.name, {}))
        fresh = session is None
        front = service("survey") or Front(store, None, "")
        if fresh:
            store.recover_interrupted(lambda db, key: recover(db, key, restore_parts=True))
            refs = tuple(self._sources(names, check["preferences"]))
            session = replace(store.hold("live", request.get("name", "")), sources=refs)
        ownership = ExitStack()
        try:
            ownership.enter_context(store.claim(session.id))
            if not fresh:
                session = recover(store, session.id, restore_parts=True)
                uploads = _DriveUploads(service("uploads"), front, session)
            recorder_type = _BoardRecorder if session_ports(session) else DriveRecorder
            options = {"front": front} if recorder_type is _BoardRecorder else {}
            notices = getattr(self._ctx, "notices", None)
            try:
                recorder = recorder_type(store, session, service("position"), check["preferences"]["drive"],
                                         self._ctx.health, held=fresh, notices=notices, **options)
            except OSError:
                tell(notices, "event", "start_failed")
                raise
        except BaseException:
            ownership.close()
            if fresh:
                store.release(session.id)
            raise
        # Source services receive the start request, not the merged settings.
        choices = _choices(names, recorder.prefs, request, active=True)
        drive = _Drive(recorder, ExitStack(), choices, ownership=ownership)
        try:
            for channel, handler in recorder.handlers():
                drive.inputs.callback(self._ctx.hub.subscribe(channel, handler))
            for spec in [*selected, None]:
                if cut():
                    raise StartStopped(CUT_SHORT)
                if spec is None:
                    name = drive_sources.WATCH
                    source = service(name)
                    drive.watch = source
                    result = source.start(session.id)
                else:
                    name = spec.name
                    source = service(spec.service)
                    result = source.start(session.id, request.get(name, {}))
                if result is not None:
                    if result.get("ok") is False:
                        raise ValueError(f"{name}: {result.get('reason') or 'start failed'}")
                    if result.get("session_id", session.id) != session.id:
                        raise ValueError(f"{name} is already in use.")
                drive.inputs.callback(_stop_input, name, source, recorder, spec and spec.stop)
                if spec is not None and spec.started:
                    spec.started(recorder, result)
            if cut():
                raise StartStopped(CUT_SHORT)
            if fresh:
                recorder.publish()
                uploads = _DriveUploads(service("uploads"), front, session)
            # A press can come while the recording is saved. After this it finds the Drive running.
            with stop_gate.beginning(cut) as late:
                if late:
                    raise StartStopped(CUT_SHORT)
                self._uploads = uploads
                self._active = drive
        except BaseException as refusal:
            if not fresh:
                drive.finish(True)
                raise
            try:
                saved = drive.refuse()
            except Exception as close_error:
                if not isinstance(refusal, Exception):
                    raise refusal from close_error
                cause = close_error
            else:
                if saved is None or not isinstance(refusal, Exception):
                    raise
                if saved.state == "stopped":
                    raise StartKept(str(refusal)) from refusal
                cause = refusal
            logging.getLogger(__name__).error(StartUncertain.said, exc_info=cause)
            raise StartUncertain(str(refusal)) from cause
        return recorder.session

    def stop(self, id: str, *, keep: bool, confirm_discard=False, upload_admission=None) -> DriveSession:
        # STOP ALL and Resume can replace the drive without changing its session id.
        requested = self._active
        if upload_admission is None:
            uploads = self._uploads
            queue = uploads.queue if uploads is not None else None
            upload_admission = (queue, queue.admit() if queue is not None else 0)
        with self._lock:
            drive = self._active
            if drive is None or drive.recorder.session.id != id:
                raise ValueError("No matching drive is running.")
            if drive is not requested:
                raise StaleStop("No matching drive is running.")
            if not boolean(keep) and confirm_discard is not True:
                raise ValueError("Confirm discard before stopping without saving.")
            asked_at = self._uploads.admit(upload_admission)
            session = self._end(keep)
            if not keep and session.state == "discarded":
                session = self._uploads.discard_notice(session)
                try:
                    drive.recorder.store.delete(id, confirm=True)
                except OSError as error:
                    raise RuntimeError("Drive stopped. Some local files may remain.") from error
            elif keep and session.state == "stopped":
                session = self._uploads.offer(session, asked_at)
            return session

    def state(self) -> dict:
        drive = self._active
        uploads = self._uploads.status() if self._uploads else None
        position = self._ctx.service("position")
        gps = position.status() if position is not None else {"usable": False, "state": "missing"}
        failures = [vars(error) for error in self._ctx.hub.errors()]
        if drive is None:
            return dict(active=False, state="stopped", session=None, position=gps, uploads=uploads,
                        subscriber_errors=failures)
        recorder = drive.recorder
        counts = recorder.counters()
        state = "running" if gps.get("usable") or counts["placed"] else "waiting"
        return dict(active=True, state="stopping" if drive.stopping else state,
                    session=recorder.session.to_json(), position=gps, counts=counts, uploads=uploads,
                    boards=recorder.boards() if isinstance(recorder, _BoardRecorder) else [],
                    warnings=[warning.to_json() for warning in recorder.warnings()],
                    subscriber_errors=failures)

    def live(self, cursor, limit) -> dict:
        drive = self._active
        if drive is None:
            return Page([], 0, 0).to_json()
        page = drive.recorder.recent(cursor, limit).to_json()
        for row in page["rows"]:
            key = streams.OBSERVATIONS.key(row)
            row["key"] = key.removeprefix(f"{row['kind']}:") if key else None
        return page

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        # A start records before it is no longer starting. Asked the other way round, a Drive
        # that begins to record in between would not be running.
        return self._starting is not None or self._active is not None

    def cancel_all(self) -> None:
        starting = self._starting
        if starting is not None:
            # The start holds the lock until every input was asked. It looks at this between them.
            starting.set()
        with self._lock:
            if self._active:
                self._end(True)

    def _end(self, keep):
        drive = self._active
        try:
            return drive.finish(keep)
        finally:
            self._active = None
            if hasattr(drive.watch, "settle"):
                drive.watch.settle(drive.recorder.session.state)

    def close(self) -> None:
        self.cancel_all()


def build(ctx) -> DriveService:
    return DriveService(ctx)
