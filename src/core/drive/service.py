"""Coordinate the recorder and the sources acquired for one live drive."""

import os
import shutil
from contextlib import ExitStack
from dataclasses import dataclass, replace
from threading import RLock

from src.core.field.codec import Page, boolean, integer, text
from src.core.field.drive import DriveSession
from src.core.field.source import SourceRef

from .recorder import DriveRecorder, IgnoreList, recover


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


@dataclass
class _Drive:
    recorder: DriveRecorder
    inputs: ExitStack
    stopping: bool = False

    def finish(self, keep):
        self.stopping = True
        try:
            self.inputs.close()
        except Exception:
            self.recorder.finish(True)
            raise
        return self.recorder.finish(keep)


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


def _stop_input(name, source):
    result = source.stop()
    if result and result.get("ok") is False:
        raise RuntimeError(f"{name} did not stop.")


class DriveService:
    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = RLock()
        self._active: _Drive | None = None

    def preferences(self) -> dict:
        settings = self._ctx.load_settings()
        return {name: {k: v for k, v in settings.get(name, {}).items() if k in keys}
                for name, keys in _PREFS.items()}

    def _recording(self, request, selected):
        settings = self.preferences()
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

        sources = {}
        for name in SOURCE_NAMES:
            reason = _unavailable(service(name))
            sources[name] = dict(ok=not reason, reason=reason)
            if name in selected and reason:
                reasons.append(f"{name}: {reason}")
        return dict(ok=not reasons, reason=" ".join(reasons), reasons=reasons,
                    sources=sources, selected=selected, disk_free_bytes=free, preferences=prefs)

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
            names = [source.id for source in session.sources]
            request = dict(sources=names, row_policy=session.row_policy)
            if "hostradio" in names:
                families = {source.family for source in session.sources}
                request["hostradio"] = {key: family in families for key, family in _HOST_INPUTS.items()}
            return self._begin(request, session)

    @staticmethod
    def _sources(names, preferences):
        for name in names:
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
        if session is None:
            for unfinished in store.open_incomplete():
                recover(store, unfinished)
            session = store.create("live", request.get("name", ""))
            refs = tuple(self._sources(names, check["preferences"]))
            session = replace(session, sources=refs)
        else:
            session = recover(store, session.id)
        recorder = DriveRecorder(store, session, service("position"), check["preferences"]["drive"],
                                 self._ctx.health)
        drive = _Drive(recorder, ExitStack())
        with ExitStack() as rollback:
            rollback.callback(drive.finish, True)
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
                drive.inputs.callback(_stop_input, name, source)
            self._active = drive
            rollback.pop_all()
        return recorder.session

    def stop(self, id: str, *, keep: bool, confirm_discard=False) -> DriveSession:
        with self._lock:
            drive = self._active
            if not drive or drive.recorder.session.id != id:
                raise ValueError("No matching drive is running.")
            if not boolean(keep) and confirm_discard is not True:
                raise ValueError("Confirm discard before stopping without saving.")
            try:
                session = drive.finish(keep)
            finally:
                self._active = None
            if not keep and session.state == "discarded":
                try:
                    drive.recorder.store.delete(id, confirm=True)
                except OSError as error:
                    raise RuntimeError("Drive stopped. Some local files may remain.") from error
            return session

    def state(self) -> dict:
        drive = self._active
        position = self._ctx.service("position")
        gps = position.status() if position is not None else {"usable": False, "state": "missing"}
        if drive is None:
            return dict(active=False, state="stopped", session=None, position=gps)
        recorder = drive.recorder
        counts = recorder.counters()
        state = "running" if gps.get("usable") or counts["placed"] else "waiting"
        return dict(active=True, state="stopping" if drive.stopping else state,
                    session=recorder.session.to_json(), position=gps, counts=counts,
                    warnings=[warning.to_json() for warning in recorder.warnings()])

    def live(self, cursor, limit) -> dict:
        drive = self._active
        if drive is None:
            return Page([], 0, 0).to_json()
        return drive.recorder.recent(cursor, limit).to_json()

    def cancel_all(self) -> None:
        with self._lock:
            if self._active:
                self.stop(self._active.recorder.session.id, keep=True)

    def close(self) -> None:
        self.cancel_all()


def build(ctx) -> DriveService:
    return DriveService(ctx)
