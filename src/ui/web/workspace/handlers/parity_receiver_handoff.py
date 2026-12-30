"""Coordinate reviewed radio drives with the recorder and its releasing readers."""

import hashlib
import json
from dataclasses import dataclass
from threading import RLock
from types import SimpleNamespace
from weakref import ref

from flask import abort, session

from src.core.drive.service import DriveService, StartKept, StartStopped, StartUncertain
from src.core.lora.session import _turns
from src.core.uploads.queue import automatic

from .wire_input_state import _state


@dataclass(frozen=True)
class _Inputs:
    mesh: bool
    aircraft: bool

    @property
    def names(self):
        return (["lora"] if self.mesh else []) + (["aircraft"] if self.aircraft else [])

    def draft(self, prefs):
        data = {"sources": self.names}
        if self.mesh:
            data["lora"] = dict(prefs["lora"], lorawan=False)
        if self.aircraft:
            data["aircraft"] = {"source": "rtl_adsb"}
        return data

    def start(self, drive, field, draft, stopped):
        # Drive normally subscribes to every channel, including unrelated viewers.
        # Limit subscriptions at acquisition, leaving the shared hub untouched.
        channels = {"alert"}
        if self.aircraft:
            channels.add("aircraft")
        if self.mesh:
            channels.update(("mesh_node", "mesh_packet"))

        def subscribe(channel, callback):
            if channel in channels:
                return field.hub.subscribe(channel, callback)
            return lambda: None

        scoped = DriveService(SimpleNamespace(
            service=field.service, health=field.health, load_settings=field.load_settings,
            hub=SimpleNamespace(subscribe=subscribe),
        ))
        scoped.start(draft, stopped=stopped)
        # The application owns stop, checkpoint, recovery and shutdown from here.
        drive._active, drive._uploads = scoped._active, scoped._uploads


def _releasing(field, active, radios):
    if active and active.stopping:
        return True
    aircraft = field.service("aircraft")
    if aircraft and aircraft.running() and aircraft._stop.is_set():
        return True
    owner = field.service("receiver_owner")
    if not owner:
        abort(503, "Receiver ownership unavailable.")
    # An unconfirmed decoder exit retains its claim even after the worker ends.
    with owner._lock:
        if owner._closed:
            abort(503, "Receiver access is closing.")
        spare = any(key not in owner._claims for key in radios)
        for key, readers in owner._claims.items():
            for claim in readers:
                if not spare and key.startswith("rtlsdr:") and claim.cancel.is_set():
                    return True
                if claim.job_id == "aircraft" and (
                    claim.cancel.is_set() or not aircraft or not aircraft.running()
                ):
                    return True
    return False


def _progress(field, active):
    result = {}
    names = active.choices["sources"]
    counts = active.recorder.counters()
    if "aircraft" in names:
        state = field.service("aircraft").status()
        if state["listening"] and state["drive"]:
            result["aircraft"] = "Listening"
            if state["waiting_for_fix"]:
                result["aircraft"] += ". Waiting for location."
        else:
            result["aircraft"] = "Pending. " + state["detail"]
        result["planes"] = counts["aircraft"]
    if "lora" in names:
        state = field.service("lora").status()
        result["mesh"] = ("Listening" if state["health"]["phase"] == "listening"
                          else "Pending. Check the mesh radio and location.")
    return result


def bind(services):
    lock = RLock()
    generation = 0
    recording = None
    operator = None

    def recorder():
        return services.field.service("drive") or abort(503, "Drive recorder unavailable.")

    def inventory():
        cached = _state("sdr_state", "/api/sdr/state")["owners"]
        return sorted(key for key in cached if key.startswith("rtlsdr:"))

    def snapshot(call, drive, inputs):
        field = services.field
        active = drive._active
        own = active and recording and recording() is active and operator == call.user
        radios = inventory()
        waiting = _releasing(field, active, radios)
        prefs = drive.preferences()
        draft = inputs.draft(prefs)
        country = prefs["lora"].get("country", "")
        reason = ""
        if not inputs.names:
            reason = "Choose mesh, aircraft or both."
        elif "file" in session["workspace"][call.document_id][2]:
            reason = "Open Receivers without a saved file."
        elif active and not active.stopping:
            reason = "End the current drive before requesting another."
        elif inputs.mesh and not _turns(draft["lora"]):
            reason = "Set a supported mesh country in LoRa first."
        elif inputs.aircraft and prefs["aircraft"].get("source") == "off":
            reason = "Aircraft reception is off in settings."
        elif any(field.service(name) is None for name in inputs.names):
            reason = "A requested source is unavailable. Check the radio services."
        elif not waiting:
            if inputs.aircraft and field.service("aircraft").running():
                reason = "End the existing aircraft listener first."
            elif not drive.preflight(draft)["ok"]:
                reason = "Check drive storage, power and source availability."

        identity = [draft, prefs["drive"], prefs["gps"], radios if inputs.aircraft else [],
                    prefs["aircraft"] if inputs.aircraft else {},
                    automatic(field.load_settings())]
        scope = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        state = "releasing" if waiting else "running" if active else "ready"
        return dict(kind="receiverDrive", state=state, generation=generation, scope=scope,
                    mesh=inputs.mesh, aircraft=inputs.aircraft, region=country if inputs.mesh else "",
                    receivers=len(radios), reason=reason, record=active.recorder.session.id if own else "",
                    progress=_progress(field, active) if own else {}), draft

    def check(call):
        with lock:
            return snapshot(call, recorder(), _Inputs(**call.request))[0]

    def validate(call, drive):
        data = call.request
        inputs = _Inputs(data["mesh"], data["aircraft"])
        status, draft = snapshot(call, drive, inputs)
        if data["generation"] != generation or data["scope"] != status["scope"]:
            abort(409, "Drive request or sources changed. Check and confirm again.")
        if status["reason"]:
            abort(409, status["reason"])
        target = (f"drive:{generation}:{status['state']}:{status['scope']}",)
        if call.subjects and call.subjects != target:
            abort(409, "Release state changed. Check and confirm again.")
        return inputs, status, draft, target

    def subjects(call):
        with lock:
            return validate(call, recorder())[3]

    def review(call):
        with lock:
            inputs, status, draft, _ = validate(call, recorder())
            notes = ["Record locally with location and drive alerts."]
            if inputs.mesh:
                turns = _turns(draft["lora"])
                names = ", ".join(turn["label"] for turn in turns)
                notes.append(f"Mesh in {status['region']} ({names}). Use the first mesh radio.")
            if inputs.aircraft:
                notes.append("Include aircraft automatically with rtl_adsb on the first free "
                             "RTL-SDR, even if it arrives during this drive.")
            if status["state"] == "releasing":
                notes.append("Replace the waiting choice on this screen. Retry after release.")
            if automatic(services.field.load_settings()):
                notes.append("Upload on its own is on. Stopping here keeps the files on this "
                             "computer.")
            return " ".join(notes)

    def start(call):
        nonlocal generation, operator, recording
        field = services.field
        drive = recorder()
        with field.starting() as ready, lock:
            if not ready:
                abort(503, "The app is closing.")
            inputs, status, draft, _ = validate(call, drive)
            if status["state"] == "releasing":
                # Only the open screen keeps this draft. No background work can restart it.
                generation += 1
                return dict(status, generation=generation, queued=True)
            if not drive._lock.acquire(blocking=False):
                abort(409, "Drive is busy. Check sources again.")
            try:
                if drive.running() or _releasing(field, None, inventory()):
                    abort(409, "Drive ownership changed. Check sources again.")
                try:
                    inputs.start(drive, field, draft, call.stopped)
                except (StartKept, StartStopped) as error:
                    abort(409, error.said)
                except StartUncertain as error:
                    abort(503, error.said)
                except ValueError:
                    abort(409, "Could not start the drive. Check the selected sources.")
                generation += 1
                recording = ref(drive._active)
                operator = call.user
                active = drive._active
                return dict(status, state="running", generation=generation,
                            record=active.recorder.session.id, progress=_progress(field, active),
                            reason="End the current drive before requesting another.")
            finally:
                drive._lock.release()

    def cancel(call):
        nonlocal generation
        drive = recorder()
        with lock:
            if call.request["generation"] != generation:
                abort(409, "This request was replaced. Check the current drive.")
            generation += 1
            ticket = generation
            active = drive._active
            stop = (active and not active.stopping and recording and recording() is active
                    and operator == call.user)
        # Joining the reader can take time. Leave the choice lock free during release.
        if stop:
            with drive._lock:
                if drive._active is active:
                    drive.cancel_all()
        return dict(kind="receiverCancelled", generation=ticket,
                    releasing=_releasing(services.field, drive._active, inventory()),
                    saved=bool(stop and active.recorder.session.state == "stopped"))

    start.classify = lambda call: ({"WRITES"}, set())
    start.subjects = subjects
    start.review = review
    return {"receivers.drive.check": check, "receivers.drive.start": start,
            "receivers.drive.cancel": cancel}
