"""RuView server settings, state and recording controls.

Concurrent /state polls share one round of requests across the app. An unreachable server costs
one failed connection for the whole page. List recordings separately because the server reads
every file to build the list.
"""
from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from typing import Any, Callable

from flask import jsonify, request

from src.config import settings as app_settings
from src.core import recording_ledger
from src.core.storage import paths
from src.integrations.ruview import client
from src.integrations.ruview.client import RuViewError, Server

log = logging.getLogger(__name__)

MAX_TOKEN = 512
MAX_PROFILES = 12
MAX_CATALOG_ROWS = 256
MAX_PERSONS = 16
MAX_KEYPOINTS = 17
MAX_DATE_SECONDS = 8_640_000_000_000
#: Leave room in the 64-character ID for an underscore and six random characters.
MAX_TYPED_RECORDING_ID = 57
#: Limit retries if the server already has a recording with the chosen ID.
ENDING_DRAWS = 8
_MASK = frozenset("•*·")
_NOT_CHECKED = ("The app could not read the server's list of recordings, so the name was not "
                "checked against it.")
_LEFT_OUT = ("The server's list of recordings held a row the app could not read, so the name "
             "could not be checked and nothing was started.")
_RECORDING_NOTICE = ("RuView cannot tell recordings apart if they share a name. "
                     "Pressing Start again may create another recording. "
                     "Stop ends whichever recording is active.")


class _Rounds:
    """Runs one thing at a time. A caller that arrives while it runs waits for that result."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict | None = None

    def result(self, make: Callable[[], Any]) -> Any:
        with self._lock:
            round_ = self._running
            mine = round_ is None
            if mine:
                round_ = self._running = {"done": threading.Event(), "value": None, "error": None}
        if mine:
            try:
                round_["value"] = make()
            except BaseException as error:  # noqa: BLE001 - handed to every waiting caller
                round_["error"] = error
            finally:
                with self._lock:
                    self._running = None
                round_["done"].set()
        else:
            round_["done"].wait()
        if round_["error"] is not None:
            raise round_["error"]
        return round_["value"]


def _problem(error: RuViewError) -> dict:
    return {"kind": error.kind, "message": str(error)}


def _reported_name(value: Any, target: Server) -> str | None:
    if (isinstance(value, str) and 0 < len(value) <= 256 and value.strip()
            and value.isprintable() and not (target.token and target.token in value)):
        return value
    return None


def _catalog_rows(items: Any, field: str, target: Server) -> tuple[list[dict] | None, bool]:
    if not isinstance(items, list):
        return None, False
    rows = []
    for item in items:
        if len(rows) == MAX_CATALOG_ROWS:
            break
        if not isinstance(item, dict):
            continue
        name = _reported_name(item.get(field), target)
        if name is None:
            continue
        row: dict = {field: name}
        if field == "id":
            modified = client._whole(item.get("modified_epoch"))
            if modified is not None and modified > MAX_DATE_SECONDS:
                modified = None
            row["modified_epoch"] = modified
            row["size_bytes"] = client._whole(item.get("size_bytes"))
        rows.append(row)
    return sorted(rows, key=lambda row: row[field]), len(rows) != len(items)


def _read_catalog(target: Server) -> dict:
    def read(path: str) -> dict:
        try:
            return client._object(target, "GET", path)
        except RuViewError:
            return {}

    listed = read("/api/v1/models")
    selection = read("/api/v1/models/active")
    lora = read("/api/v1/models/lora/profiles")
    models, models_partial = _catalog_rows(listed.get("models"), "id", target)
    profiles, profiles_partial = _catalog_rows(lora.get("profiles"), "name", target)
    total = client._whole(listed.get("total"))
    if models is not None and total is not None and total != len(models):
        models_partial = True
    active = selection.get("active")
    identifier = _reported_name(active.get("id"), target) if isinstance(active, dict) else None
    unselected = "active" in selection and active is None
    return {
        "models": models, "models_partial": models_partial,
        "profiles": profiles, "profiles_partial": profiles_partial,
        "active": identifier, "active_known": identifier is not None or unselected,
    }


def _measurement(value: Any, low=-client.MAX_SAFE_INTEGER, high=client.MAX_SAFE_INTEGER) -> float | None:
    if isinstance(value, (int, float)) and low <= value <= high:
        return client._number(value)
    return None


def _read_pose(target: Server) -> dict | None:
    reply = client._object(target, "GET", "/api/v1/pose/current")
    items = reply.get("persons")
    if not isinstance(items, list):
        return None
    people = []
    partial = False
    for person in client._rows(items[:MAX_PERSONS]):
        points = person.get("keypoints")
        keypoints = None
        if isinstance(points, list):
            keypoints = [{
                "name": _reported_name(point.get("name"), target),
                "x": _measurement(point.get("x")),
                "y": _measurement(point.get("y")),
                "confidence": _measurement(point.get("confidence"), 0, 1),
            } for point in client._rows(points[:MAX_KEYPOINTS])]
            if len(keypoints) != len(points):
                partial = True
        people.append({
            "id": client._whole(person.get("id")),
            "pose": _reported_name(person.get("pose"), target),
            "zone": _reported_name(person.get("zone"), target),
            "confidence": _measurement(person.get("confidence"), 0, 1),
            "keypoints": keypoints,
        })
    total = client._whole(reply.get("total_persons"))
    return {
        "source": _reported_name(reply.get("source"), target),
        "timestamp": _measurement(reply.get("timestamp"), 0, MAX_DATE_SECONDS),
        "total_persons": total,
        "persons": people,
        "partial": partial or len(people) != len(items) or total is not None and total != len(people),
    }


def _read_training(target: Server) -> dict | None:
    reply = client._object(target, "GET", "/api/v1/train/status")
    active = client._flag(reply.get("active"))
    phase = _reported_name(reply.get("phase"), target)
    if active is None and phase is None:
        return None
    return {
        "active": active,
        "phase": phase,
        "epoch": client._whole(reply.get("epoch")),
        "total_epochs": client._whole(reply.get("total_epochs")),
        "train_loss": _measurement(reply.get("train_loss"), 0),
        "best_epoch": client._whole(reply.get("best_epoch")),
        "data_source": _reported_name(reply.get("data_source"), target),
        "degraded": client._flag(reply.get("degraded")),
    }


def _read_adaptive(target: Server) -> dict | None:
    reply = client._object(target, "GET", "/api/v1/adaptive/status")
    loaded = client._flag(reply.get("loaded"))
    if loaded is None:
        return None
    if not loaded:
        return {"loaded": False}
    return {
        "loaded": True,
        "trained_frames": client._whole(reply.get("trained_frames")),
        "accuracy": _measurement(reply.get("accuracy"), 0, 1),
        "version": client._whole(reply.get("version")),
    }


def _unlisted_name(typed: str, listed: set[str]) -> str | None:
    """*typed* with ``_`` and six characters, drawn until no name in *listed* has them, or
    ``None`` when every draw is taken."""
    for _ in range(ENDING_DRAWS):
        name = f"{typed}_{secrets.token_hex(3)}"
        if name not in listed:
            return name
    return None


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None],
             load_settings: Callable[[], dict], patch_settings: Callable[[dict], dict]) -> None:
    rounds = _Rounds()
    # The server has no recorder status query. We only know what start and stop
    # reported for the current server address.
    recorder: dict = {"active": None}
    ledger = recording_ledger.Ledger(paths.file("ruview-starts"))

    def saved(view) -> tuple[str, str]:
        section = view.get("ruview")
        section = section if isinstance(section, dict) else {}
        url, token = section.get("url"), section.get("token")
        return (url if isinstance(url, str) else "", token if isinstance(token, str) else "")

    def profiles(view) -> tuple[dict, str]:
        section = view.get("ruview")
        section = section if isinstance(section, dict) else {}
        entries = section.get("profiles")
        entries = entries if isinstance(entries, dict) else {}
        valid = {name: value for name, value in entries.items()
                 if isinstance(name, str) and isinstance(value, dict)
                 and isinstance(value.get("url"), str) and isinstance(value.get("token"), str)}
        active = section.get("active")
        return valid, active if isinstance(active, str) and active in valid else ""

    def server() -> Server | None:
        url, token = saved(load_settings())
        return Server(url, token) if url else None

    def body() -> dict:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    @app.route("/api/ruview/config")
    @requires_auth
    def api_ruview_config():
        """The saved address, and whether a token is saved. The token never leaves the app."""
        view = load_settings()
        url, token = saved(view)
        entries, active = profiles(view)
        answer = {"url": url, "token_set": bool(token)}
        if entries:
            answer.update({"profiles": sorted(entries), "active": active})
        return jsonify(answer), {"X-RuView-Local-History": "1"}

    @app.route("/api/ruview/config", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ruview_config_save():
        """Save the address and the token. An empty address clears both. A token field left as
        the masked placeholder keeps the saved token, but only for the same address: a token
        is never carried over to another server."""
        data = body()
        raw_url, raw_token = data.get("url", ""), data.get("token", "")
        name = data.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip()
                                 or len(name.strip()) > 60 or any(ord(ch) < 0x20 for ch in name)):
            return jsonify({"error": "Give the profile a name of up to 60 characters."}), 400
        if not isinstance(raw_url, str) or not isinstance(raw_token, str):
            return jsonify({"error": "The address and the token must be text."}), 400
        if not raw_url.strip():
            url, token = "", ""
        else:
            try:
                url = client.check_url(raw_url)
            except ValueError as refused:
                return jsonify({"error": str(refused)}), 400
            token = raw_token.strip()
        # Address validation can resolve a host. Only serialize the choices that depend on disk.
        with app_settings._WRITE_LOCK:
            view = load_settings()
            if isinstance(view, app_settings.UnconfirmedSettings) and (name or token and set(token) <= _MASK):
                return jsonify({"error": view.message}), 409
            old_url, old_token = saved(view)
            if token and set(token) <= _MASK:
                token = old_token if url == old_url else ""
            if len(token) > MAX_TOKEN or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
                return jsonify({"error": "That does not look like a RuView token."}), 400
            entries, active = profiles(view)
            chosen = name.strip() if isinstance(name, str) else active
            changes = {"url": url, "token": token}
            if not url and not name:
                chosen = ""
                if active:
                    changes["active"] = ""
            if chosen:
                if chosen not in entries and len(entries) >= MAX_PROFILES:
                    return jsonify({"error": "The profile list is full."}), 400
                if not url:
                    return jsonify({"error": "A named profile needs a server address."}), 400
                changes.update(profiles=app_settings.MapEdits({chosen: changes.copy()}), active=chosen)
            entries, active = profiles(patch_settings({"ruview": changes}))
            if url != old_url:
                recorder["active"] = None
            answer = {"url": url, "token_set": bool(token)}
            if entries:
                answer.update({"profiles": sorted(entries), "active": active})
            if not app_settings.last_change_written():
                answer.update(problem=app_settings.problem(), run_only=True)
        audit("ruview_config", url=url, token_set=bool(token))
        return jsonify(answer)

    @app.route("/api/ruview/profile/select", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ruview_profile_select():
        name = body().get("name")
        entries, _ = profiles(load_settings())
        if not isinstance(name, str) or name not in entries:
            return jsonify({"error": "Choose a saved profile."}), 400
        chosen = entries[name]
        patch_settings({"ruview": {"url": chosen["url"], "token": chosen["token"],
                                   "active": name}})
        recorder["active"] = None
        answer = {"url": chosen["url"], "token_set": bool(chosen["token"]),
                  "profiles": sorted(entries), "active": name}
        if not app_settings.last_change_written():
            answer.update({"problem": app_settings.problem(), "run_only": True})
        return jsonify(answer)

    @app.route("/api/ruview/capabilities")
    @requires_auth
    def api_ruview_capabilities():
        target = server()
        if target is None:
            return jsonify({"error": "No RuView server is set up."}), 409
        return jsonify({"operations": client.read_capabilities(target)})

    @app.route("/api/ruview/catalog")
    @requires_auth
    def api_ruview_catalog():
        target = server()
        if target is None:
            return jsonify({"error": "No RuView server is set up."}), 409
        return jsonify(_read_catalog(target))

    @app.route("/api/ruview/calibration/status")
    @requires_auth
    def api_ruview_calibration_status():
        target = server()
        if target is None:
            return jsonify({"error": "No RuView server is set up."}), 409
        try:
            return jsonify(client.read_calibration(target))
        except RuViewError as error:
            return jsonify({"error": str(error)}), 502

    def calibration_request(*, start: bool):
        target = server()
        if target is None:
            return jsonify({"error": "No RuView server is set up.", "acknowledged": False}), 409
        action = "ruview_calibration_start" if start else "ruview_calibration_stop"
        try:
            if start:
                acknowledged = client.start_calibration(target, body().get("node_id"))
            else:
                acknowledged = client.stop_calibration(target, body().get("capture"))
        except ValueError as refused:
            return jsonify({"error": str(refused), "acknowledged": False}), 400 if start else 409
        except RuViewError as error:
            acknowledged = None if error.maybe_done else False
            audit(action, success=acknowledged)
            return jsonify({"error": str(error), "acknowledged": acknowledged}), 502
        audit(action, success=acknowledged)
        return jsonify({"acknowledged": acknowledged})

    @app.route("/api/ruview/calibration/start", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ruview_calibration_start():
        return calibration_request(start=True)

    @app.route("/api/ruview/calibration/stop", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ruview_calibration_stop():
        return calibration_request(start=False)

    def read_round() -> dict:
        target = server()
        state: dict = {"configured": target is not None, "reachable": False, "problem": None,
                       "status": None, "info": None, "latest": None, "nodes": None,
                       "vitals": None, "recording": recorder["active"], "read_at": None}
        if target is None:
            return state
        state["recording_notice"] = _RECORDING_NOTICE
        try:
            state["status"] = client.read_status(target)
        except RuViewError as error:
            state["problem"] = _problem(error)
            state["read_at"] = time.time()
            return state
        state["reachable"] = True
        optional = {"pose": _read_pose, "training": _read_training, "adaptive": _read_adaptive}
        state.update(dict.fromkeys(optional))
        for part, read in (("info", client.read_info), ("latest", client.read_latest),
                           ("nodes", client.read_nodes), ("vitals", client.read_vitals),
                           *optional.items()):
            try:
                state[part] = read(target)
            except RuViewError as error:
                if part not in optional or error.kind != "bad_reply":
                    state["problem"] = state["problem"] or _problem(error)
                if error.kind in ("unreachable", "timeout", "no_answer"):
                    break  # Avoid waiting out another timeout for each remaining call.
        state["read_at"] = time.time()
        return state

    @app.route("/api/ruview/state")
    @requires_auth
    def api_ruview_state():
        """One combined read for the page. Each part is what the server said or null, and
        ``problem`` names the first thing that went wrong. A part that answered is kept when
        another did not."""
        return jsonify(rounds.result(read_round))

    @app.route("/api/ruview/recordings")
    @requires_auth
    def api_ruview_recordings():
        """Read local requests separately. The server reads every file to list its recordings."""
        if request.args.get("local") == "1":
            try:
                history = ledger.snapshot()
            except recording_ledger.Unavailable:
                return jsonify({"error": "The app could not read its recording history."}), 503
            return jsonify({**history, "limit": recording_ledger.LIMIT,
                            "remaining": recording_ledger.LIMIT - len(history["requests"])})
        target = server()
        if target is None:
            return jsonify({"recordings": None, "problem": None})
        try:
            listing = client.list_recordings(target)
            return jsonify({"recordings": listing.rows, "left_out": listing.left_out,
                            "problem": None})
        except RuViewError as error:
            return jsonify({"recordings": None, "problem": _problem(error)})

    def history_refusal(error):
        if isinstance(error, recording_ledger.Full):
            return jsonify({"error": "Local recording history is full. The app has kept "
                                     f"{recording_ledger.LIMIT:,} Start requests. "
                                     "No new recording was requested."}), 409
        return jsonify({"error": "The app could not read or save its recording history. "
                                 "No new recording was requested."}), 503

    def save_outcome(request_id: str, outcome: recording_ledger.Outcome) -> str:
        try:
            ledger.resolve(request_id, outcome)
        except recording_ledger.Unavailable:
            return "The app could not save this result. Local history may show it as unanswered."
        return ""

    @app.route("/api/ruview/recording/start", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ruview_recording_start():
        """An exact or previewed name needs a complete list check. Only a request without
        either can draw a new ending here. The server can still overwrite a recording another
        program starts under the same name between the list check and the start."""
        target = server()
        if target is None:
            return jsonify({"error": "No RuView server is set up."}), 409
        data = body()
        try:
            typed = client.check_recording_id(data.get("id", ""))
        except ValueError as refused:
            return jsonify({"error": str(refused)}), 400
        exact = data.get("exact") is True
        name = typed if exact else None
        if "ending" in data:
            ending = data["ending"]
            if exact or not isinstance(ending, str) or not re.fullmatch(r"[0-9a-f]{6}", ending):
                return jsonify({"error": "Choose a new ending or use the exact name."}), 400
            name = f"{typed}_{ending}"
        if not exact and len(typed) > MAX_TYPED_RECORDING_ID:
            return jsonify({"error": "With the seven characters the app adds, a name can have up "
                                     f"to {MAX_TYPED_RECORDING_ID} characters. Shorten it, or "
                                     "tick Use this exact name."}), 400
        if target.token and target.token in (name or typed):
            return jsonify({"error": "Choose a different recording name."}), 400
        try:
            ledger.check_room(name or typed)
        except (recording_ledger.Full, recording_ledger.Unavailable) as error:
            return history_refusal(error)
        try:
            listing = client.list_recordings(target)
        except RuViewError as error:
            if name is not None:
                return jsonify({"error": str(error), "problem": _problem(error)}), 502
            listing = None
        checked = listing is not None and not listing.left_out
        if name is not None and not checked:
            return jsonify({"error": _LEFT_OUT}), 502
        listed = {row["id"] for row in listing.rows} if listing is not None else set()
        if name in listed:
            return jsonify({"error": f"RuView already has a recording named \"{name}\". "
                                     "It cannot tell recordings with the same name apart. "
                                     "Starting another with that name would overwrite it."}), 409
        if name is None:
            name = _unlisted_name(typed, listed)
            if name is None:
                return jsonify({"error": f"Every ending the app drew for \"{typed}\" made a name "
                                         "already on the server's list, so nothing was started. "
                                         "Start again to draw new endings."}), 409
            if target.token and target.token in name:
                return jsonify({"error": "Choose a different recording name."}), 400
        try:
            request_id = ledger.record(name)
        except (recording_ledger.Full, recording_ledger.Unavailable) as error:
            return history_refusal(error)
        note = {}
        if not checked:
            note = {"note": _NOT_CHECKED}
        elif "ending" in data:
            note = {"note": _RECORDING_NOTICE}
        try:
            reply = client.start_recording(target, name)
        except RuViewError as error:
            if not error.maybe_done and error.kind != "timeout":
                warning = save_outcome(request_id, "failed")
                return jsonify({"error": f"{error} {warning}".rstrip(),
                                "problem": _problem(error)}), 502
            recorder["active"] = None
            audit("ruview_recording_start", id=name, exact=exact, success=None, checked=checked)
            return jsonify({"error": f"{error} The app cannot tell whether the server began "
                                     f"recording \"{name}\". Refresh the list of recordings "
                                     "before you start again.",
                            "problem": _problem(error), "recording": None, **note}), 502
        warning = save_outcome(request_id, "started" if reply["success"] else "refused")
        if warning:
            note["note"] = (note.get("note", "") + " " + warning).strip()
        if reply["success"] is True:
            recorder["active"] = {"id": reply["recording_id"] or name, "started_here": True,
                                  "watermark": reply["watermark"]}
        elif reply["error"] == "recording already in progress" and reply["recording_id"]:
            # Someone else's recording. This is the one way the server tells which is active.
            recorder["active"] = {"id": reply["recording_id"], "started_here": False,
                                  "watermark": None}
        audit("ruview_recording_start", id=name, exact=exact, success=reply["success"] is True,
              checked=checked)
        return jsonify({**reply, "recording": recorder["active"], **note})

    @app.route("/api/ruview/recording/stop", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ruview_recording_stop():
        """Stop whichever recording is active on the server. It cannot be told which one, and
        it has no way to ask which one is active. So a stop whose answer was lost forgets the
        recording the view named and is not sent again: a second stop could end another."""
        target = server()
        if target is None:
            return jsonify({"error": "No RuView server is set up."}), 409
        try:
            reply = client.stop_recording(target)
        except RuViewError as error:
            if not error.maybe_done:
                return jsonify({"error": str(error), "problem": _problem(error)}), 502
            recorder["active"] = None
            audit("ruview_recording_stop", id=None, success=None)
            return jsonify({"error": f"{error} The app cannot tell whether the recording "
                                     "stopped. Press Stop again to stop whatever the server is "
                                     "recording then.",
                            "problem": _problem(error), "recording": None}), 502
        if reply["success"] is True or reply["error"] == "no recording in progress":
            recorder["active"] = None
        audit("ruview_recording_stop", id=reply["recording_id"], success=reply["success"] is True)
        return jsonify({**reply, "recording": recorder["active"], "note": _RECORDING_NOTICE})
