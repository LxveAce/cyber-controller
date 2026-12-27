"""Coordinate the recorder and the sources acquired for one live drive."""

import json
import logging
import os
import shutil
import time
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace
from hashlib import sha256
from threading import RLock

from src.core.aircraft.files import write_drive_files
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
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.lora.files import write_mesh_files
from src.core.uploads.ledger import DONE, DUPLICATE, WAITING
from src.core.wardrive import (
    WIGLE_HEADER,
    WIGLE_NUMERIC,
    csv_line,
    to_wigle_row_full,
    wigle_preamble,
)

from .board_feed import BoardsUnavailable, selected_ports, session_ports
from .recorder import DriveRecorder, IgnoreList, _journal, recover

SOURCE_NAMES = ("hostradio", "boards", "scanners", "aircraft", "lora")
_FAMILIES = {"boards": "board", "scanners": "qm_node", "aircraft": "aircraft", "lora": "lora"}
_HOST_INPUTS = {"wifi": "host_wifi", "ble": "host_ble", "deep_scan": "deepscan"}
_PREFS = {
    "drive": ("row_policy", "ignore", "part_rows", "rssi_step", "relog_meters", "relog_seconds"),
    "gps": ("source", "gpsd_host", "gpsd_port"),
    "hostradio": ("wifi", "ble", "deep_scan", "deep_scan_plan", "deep_scan_adapter",
                  "wifi_adapters", "wifi_bands", "wifi_pause", "min_rssi", "ble_source",
                  "ble_random", "ble_interval"),
    "scanners": ("country", "bands", "ble"),
    "aircraft": ("source", "max_range_km"),
    "lora": ("country", "networks", "lorawan"),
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


def saved_boards(store, session):
    ports = session_ports(session)
    if not ports:
        return []
    path = _journal(store, session.id)
    if not path.exists():
        return []
    try:
        checkpoint = json.loads(path.read_bytes())
        rows = _board_rows(checkpoint["boards"])
        if (checkpoint["session"]["id"] == session.id
                and tuple(row["port"] for row in rows) == ports):
            return list(rows)
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    return []


class _BoardRecorder(DriveRecorder):
    """Count accepted sightings before representative rows lose their source."""

    def __init__(self, store, session, position, prefs, health, *, held: bool = False):
        self._board_lock = RLock()
        self._boards = {port: dict(port=port, wifi=0, ble=0, bt=0, firsts=0, first_at=None)
                        for port in session_ports(session)}
        self.started_ports = None
        self._started_at = time.time()
        self._seen = set()
        self._counted = 0
        damaged = 0 if held else self._restore_boards(store, session)
        super().__init__(store, session, position, prefs, health, damaged=damaged, held=held)

    def _restore_boards(self, store, session):
        for row in saved_boards(store, session):
            self._boards[row["port"]].update(row)
        cursor = 0
        damaged = 0
        while True:
            page = store.read(session.id, "observations", cursor, 4096)
            for row in page.rows:
                try:
                    obs = Observation.from_json(row)
                except ValueError:
                    damaged += 1
                    continue
                if obs.source.family == "board":
                    self._seen.add((obs.kind, obs.key))
            if len(page.rows) < 4096:
                break
            cursor = page.next_cursor
        return damaged

    def on_observation(self, obs):
        if obs.source.family == "board":
            # The feed can publish a session-bound sighting before start returns.
            allowed = self.started_ports
            if allowed is None:
                allowed = self._boards if obs.session_id == self.session.id else ()
            if obs.source.id not in allowed:
                return
        super().on_observation(obs)

    def _count_boards(self, observations):
        for obs in observations:
            if obs.source.family != "board":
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
                pending = self._pending["observations"][self._counted:]
            self._count_boards(pending)
            self._counted += len(pending)
            return list(self._results())

    def _prepare(self, state):
        # The recorder swaps the pending lists under its lock. Keep the raw list
        # until its totals join the same atomic journal as the compacted rows.
        with self._board_lock:
            pending = self._pending["observations"]
            prepared = super()._prepare(state)
            self._count_boards(pending[self._counted:])
            self._counted = 0
            prepared[0]["boards"] = list(self._results())
            return prepared


@dataclass
class _Drive:
    recorder: DriveRecorder
    inputs: ExitStack
    choices: dict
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


def _finished_files(store, session, first_part):
    # Recorder parts are JSONL. Only placed, addressed rows can go in a WiGLE file.
    cursor = sum(part.rows for part in session.parts[:first_part])
    for part in session.parts[first_part:]:
        if not part.rows or part.state != "complete":
            cursor += part.rows
            continue
        page = store.read(session.id, "observations", cursor, part.rows)
        if page.dropped or len(page.rows) != part.rows:
            raise ValueError("Incomplete drive part.")
        cursor = page.next_cursor
        lines = [wigle_preamble(session.app_version), WIGLE_HEADER]
        for row in page.rows:
            obs = Observation.from_json(row)
            if obs.address and obs.lat is not None and obs.rssi is not None:
                lines.append(csv_line(to_wigle_row_full(obs), WIGLE_NUMERIC))
        if len(lines) > 2:
            yield f"{session.id}-{part.index}.wigle.csv", ("\n".join(lines) + "\n").encode()

    if session.counts.get("aircraft"):
        planes = store.read(session.id, "aircraft", 0, 20_000).rows
        yield from write_drive_files(planes, _snapshot_stem(session.id, planes)).items()
    if session.counts.get("mesh"):
        nodes = store.read(session.id, "mesh_nodes", 0, 20_000).rows
        networks = sorted({node["network"] for node in nodes})
        yield from write_mesh_files(nodes, networks, _snapshot_stem(session.id, nodes)).items()


def _upload_warning(session, message):
    warning = DriveWarning("source", message, time.time(), False, False)
    return replace(session, warnings=(*session.warnings, warning))


class _DriveUploads:
    def __init__(self, queue, store, session):
        self.queue = queue
        self.session_id = session.id
        self.first_part = len(session.parts)
        self.folder = store.session_dir(session.id) / "exports"
        self.files = {}
        self.result = {}
        if queue is not None and session.state != "waiting" and self.folder.is_dir():
            if self.folder.is_symlink() or self.folder.is_junction():
                raise ValueError("Unexpected link in drive exports.")
            for path in self.folder.iterdir():
                if not path.is_symlink() and path.is_file():
                    self._remember(path)

    def _remember(self, path):
        item = {"path": path, "key": f"{self.session_id}/{path.name}"}
        self.files[path.name] = item
        return item

    def admit(self, admission):
        """Only the queue present at request entry can accept this offer."""
        queue, asked_at = admission
        return asked_at if queue is self.queue else -1

    def offer(self, store, session, asked_at):
        if self.queue is None or session.origin == "import":
            return session

        def exports():
            for name, data in _finished_files(store, session, self.first_part):
                if name in self.files:
                    continue
                store.write_export(session.id, name, data)
                yield self._remember(self.folder / name)

        try:
            # Manual mode leaves the iterator untouched and makes no extra copies.
            self.result = self.queue.offer(exports(), imported=False, asked_at=asked_at)
        except (OSError, ValueError, RuntimeError):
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
        if states.intersection((DONE, DUPLICATE)):
            session = _upload_warning(session, "Discarding local files leaves accepted uploads online.")
        if states.intersection(WAITING) or any(row["sending"] for row in rows):
            session = _upload_warning(session, "An upload is pending or in progress. Remote copies may remain.")
        return session


def _selection(request):
    if not isinstance(request, dict):
        raise ValueError("Expected a drive request.")
    names = request.get("sources", [name for name in SOURCE_NAMES if name in request])
    if not isinstance(names, (list, tuple)) or any(name not in SOURCE_NAMES for name in names):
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


def _stop_input(name, source, recorder):
    result = source.stop()
    if result and ("lost" in result or "settling" in result):
        recorder.count_lost(result.get("lost", 0), unsettled=result.get("settling", False))
    if result and result.get("ok") is False:
        raise RuntimeError(f"{name} did not stop.")


def _choices(names, drive, inputs, *, active):
    logging = dict(row_policy=drive.get("row_policy", "representative"),
                   part_rows=drive.get("part_rows", 50_000))
    entries = drive.get("ignore", [])
    if active:
        logging["ignore_count"] = len(entries)
    else:
        logging["ignore"] = list(entries)
    choices = {"sources": list(names), "drive": logging}
    for name, key, default in (("scanners", "country", "US"), ("lora", "country", ""),
                               ("hostradio", "log_hidden", True)):
        if not active or name in names:
            choices[name] = {key: inputs.get(name, {}).get(key, default)}
    return choices


class DriveService:
    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = RLock()
        self._active: _Drive | None = None
        self._uploads: _DriveUploads | None = None

    def preferences(self) -> dict:
        settings = self._ctx.load_settings()
        return {name: {k: v for k, v in settings.get(name, {}).items() if k in keys}
                for name, keys in _PREFS.items()}

    def _recording(self, request, selected):
        settings = self.preferences()
        if "boards" in selected:
            ports = selected_ports(request.get("boards", {}))
            if ports:
                settings["boards"] = {"ports": ports}
        for name in selected:
            if name in _PREFS:
                settings[name].update({key: value for key, value in request.get(name, {}).items()
                                       if key in _PREFS[name]})
        if "hostradio" in selected:
            host = settings["hostradio"]
            for key in _HOST_INPUTS:
                host[key] = boolean(host.get(key, key == "wifi"))
            if not any(host[key] for key in _HOST_INPUTS):
                raise ValueError("Choose a host radio input.")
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
        if service("alert_watch") is None:
            reasons.append("alert_watch is not available.")

        issues = reasons.copy()
        sources = {}
        for name in SOURCE_NAMES:
            reason = _unavailable(service(name))
            sources[name] = dict(ok=not reason, reason=reason)
            if name in selected and reason:
                reasons.append(f"{name}: {reason}")
        return dict(ok=not reasons, reason=" ".join(reasons), reasons=reasons, issues=issues,
                    sources=sources, selected=selected, disk_free_bytes=free, preferences=prefs)

    def review(self, draft) -> dict:
        with self._lock:
            check = self.preflight({**draft, **draft.get("drive", {})})
            names = check["selected"]
            prefs = check["preferences"]
            if not prefs:
                raise ValueError("Invalid recording preferences.")
            requested = _choices(names, prefs["drive"], prefs, active=False)
            for name in ("scanners", "lora", "hostradio"):
                requested[name].update(draft.get(name, {}))
            return {
                "ok": check["ok"],
                "issues": check["issues"],
                "current": deepcopy(self._active.choices) if self._active else None,
                "requested": requested,
                "sources": check["sources"],
                "usable": [name for name in names if check["sources"][name]["ok"]],
            }

    def start(self, request) -> DriveSession:
        with self._lock:
            if self._active:
                return self._active.recorder.session
            return self._begin(request)

    def resume(self, id: str) -> DriveSession:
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
            ports = session_ports(session)
            names = ["boards" if source.family == "board" else source.id for source in session.sources]
            request = dict(sources=names, row_policy=session.row_policy)
            if ports:
                request["boards"] = {"ports": ports}
            if "hostradio" in names:
                families = {source.family for source in session.sources}
                request["hostradio"] = {key: family in families for key, family in _HOST_INPUTS.items()}
            return self._begin(request, session)

    @staticmethod
    def _sources(names, preferences):
        for name in names:
            if name == "boards" and name in preferences:
                for port in preferences[name]["ports"]:
                    yield SourceRef("board", port, "boards", None, False)
                continue
            if name != "hostradio":
                yield SourceRef(_FAMILIES[name], name, "", None, False)
                continue
            for key, family in _HOST_INPUTS.items():
                if preferences[name][key]:
                    yield SourceRef(family, name, "", None, False)

    def _begin(self, request, session=None):
        check = self.preflight(request)
        if not check["ok"]:
            raise ValueError(check["reason"])
        service = self._ctx.service
        store = service("drive_store")
        names = check["selected"]
        ports = check["preferences"].get("boards", {}).get("ports")
        if ports and set(ports).isdisjoint(service("boards").connected()):
            raise BoardsUnavailable("Start failed. None of the selected boards is available.")
        fresh = session is None
        if fresh:
            store.recover_interrupted(lambda db, key: recover(db, key, restore_parts=True))
            refs = tuple(self._sources(names, check["preferences"]))
            session = replace(store.hold("live", request.get("name", "")), sources=refs)
        ownership = ExitStack()
        try:
            ownership.enter_context(store.claim(session.id))
            if not fresh:
                session = recover(store, session.id, restore_parts=True)
                uploads = _DriveUploads(service("uploads"), store, session)
            recorder_type = _BoardRecorder if session_ports(session) else DriveRecorder
            recorder = recorder_type(store, session, service("position"), check["preferences"]["drive"],
                                     self._ctx.health, held=fresh)
        except BaseException:
            ownership.close()
            if fresh:
                store.release(session.id)
            raise
        # Source services receive the start request, not the merged settings.
        choices = _choices(names, recorder.prefs, request, active=True)
        drive = _Drive(recorder, ExitStack(), choices, ownership=ownership)
        try:
            for channel in ("observation", "aircraft", "mesh_node", "mesh_packet", "alert"):
                handler = getattr(recorder, "on_" + channel)
                drive.inputs.callback(self._ctx.hub.subscribe(channel, handler))
            for name in [*names, "alert_watch"]:
                source = service(name)
                if name == "alert_watch":
                    result = source.start(session.id)
                else:
                    result = source.start(session.id, request.get(name, {}))
                if result is not None:
                    if result.get("ok") is False:
                        raise ValueError(f"{name}: {result.get('reason') or 'start failed'}")
                    if result.get("session_id", session.id) != session.id:
                        raise ValueError(f"{name} is already in use.")
                drive.inputs.callback(_stop_input, name, source, recorder)
                if name == "boards" and isinstance(recorder, _BoardRecorder):
                    recorder.started_ports = result["ports"]
            if fresh:
                recorder.publish()
                uploads = _DriveUploads(service("uploads"), store, session)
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
        self._uploads = uploads
        self._active = drive
        return recorder.session

    def stop(self, id: str, *, keep: bool, confirm_discard=False, upload_admission=None) -> DriveSession:
        if upload_admission is None:
            uploads = self._uploads
            queue = uploads.queue if uploads is not None else None
            upload_admission = (queue, queue.admit() if queue is not None else 0)
        with self._lock:
            drive = self._active
            if not drive or drive.recorder.session.id != id:
                raise ValueError("No matching drive is running.")
            if not boolean(keep) and confirm_discard is not True:
                raise ValueError("Confirm discard before stopping without saving.")
            asked_at = self._uploads.admit(upload_admission)
            try:
                session = drive.finish(keep)
            finally:
                self._active = None
            if not keep and session.state == "discarded":
                session = self._uploads.discard_notice(session)
                try:
                    drive.recorder.store.delete(id, confirm=True)
                except OSError as error:
                    raise RuntimeError("Drive stopped. Some local files may remain.") from error
            elif keep and session.state == "stopped":
                session = self._uploads.offer(drive.recorder.store, session, asked_at)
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
            row["key"] = Observation.from_json(row).key
        return page

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._active is not None

    def cancel_all(self) -> None:
        with self._lock:
            if self._active:
                try:
                    self._active.finish(True)
                finally:
                    self._active = None

    def close(self) -> None:
        self.cancel_all()


def build(ctx) -> DriveService:
    return DriveService(ctx)
