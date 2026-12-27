"""Drive recording, session library and downloads."""

import re
from functools import wraps
from io import BytesIO
from ipaddress import ip_address
from threading import Lock
from zipfile import ZipFile

from flask import Response, request

from src.core.aircraft.files import write_drive_files
from src.core.drive import exports, report
from src.core.drive.board_feed import BoardsUnavailable, session_ports
from src.core.drive.recorder import DriveRecorder, IgnoreList
from src.core.drive.service import SOURCE_NAMES, StartKept, StartUncertain, saved_boards
from src.core.field.codec import Page, boolean, choice, identifier, integer, text
from src.core.lora.files import write_mesh_files

from . import gate_api
from .field_wiring import admit_upload

_HARDWARE = (*SOURCE_NAMES, "position", "host_ble", "deepscan", "receiver_owner", "sdr", "listen")
_LIMITS = {"part_rows", "rssi_step", "relog_meters", "relog_seconds"}
_DRIVE = {"row_policy", "ignore", *_LIMITS}
_GPS = {"source", "gpsd_host", "gpsd_port"}
_SOURCE_OPTIONS = {
    "boards": set(),
    "scanners": {"country", "bands", "ble"},
    "aircraft": {"source", "max_range_km"},
    "lora": {"country", "networks", "lorawan"},
    "hostradio": {"wifi", "ble", "deep_scan", "deep_scan_plan", "wifi_pause", "min_rssi",
                  "wifi_bands", "ble_random", "ble_interval", "log_hidden", "power_guard",
                  "direct_scan"},
}


def _respond(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except FileNotFoundError:
            return {"error": "Session or recording not found."}, 404
        except BoardsUnavailable as error:
            return {"error": str(error)}, 400
        except StartKept as error:
            return {"error": error.said}, 400
        except StartUncertain as error:
            return {"error": error.said}, 503
        except ValueError:
            return {"error": "Invalid drive request or session data."}, 400
        except (OSError, RuntimeError):
            return {"error": "Drive service or storage not available."}, 503
    return wrapped


def _body(allowed):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.keys() - allowed - {"_csrf"}:
        raise ValueError
    return {k: v for k, v in data.items() if k != "_csrf"}


def _page():
    cursor = integer(int(request.args.get("cursor", 0)))
    limit = integer(int(request.args.get("limit", 100)), 1)
    return cursor, min(500, limit)


def _part():
    if "part" in request.args:
        return integer(int(request.args["part"]))
    return None


def _loopback(host):
    text(host, 253)
    if "%" in host:
        raise ValueError
    try:
        return ip_address(host).is_loopback
    except ValueError:
        labels = host.removesuffix(".").split(".")
        if all(label.isdigit() for label in labels) or not all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in labels
        ):
            raise ValueError("Invalid GPS service host.") from None
        return host.lower() == "localhost"


def _validate_preferences(data):
    drive = data.get("drive", {})
    gps = data.get("gps", {})
    if not isinstance(drive, dict) or drive.keys() - _DRIVE:
        raise ValueError
    if not isinstance(gps, dict) or gps.keys() - _GPS:
        raise ValueError
    for key in _LIMITS.intersection(drive):
        integer(drive[key], 1)
    choice("representative", "full")(drive.get("row_policy", "representative"))
    IgnoreList(drive.get("ignore", []))
    integer(gps.get("gpsd_port", 2947), 1, 65535)
    source = text(gps.get("source", "auto"))
    if source not in ("auto", "off", "gpsd"):
        if not source.startswith("nmea:") or not source[5:].strip() or re.search(r"[\r\n]", source):
            raise ValueError


def _details(session, uploads):
    data = session.to_json()
    lookup = getattr(uploads, "outcomes", None)
    if lookup is None:
        data["outcomes"] = "uploads not available"
    else:
        digests = {p.filename: p.sha256 for p in session.parts if p.sha256}
        digests.update({f.name: f.sha256 for f in session.files})
        data["outcomes"] = {name: lookup(digest) for name, digest in digests.items()}
    shareable = {"wigle", "aircraft_gz", "mesh_gz"}
    for part in data["parts"]:
        part["privacy"] = "local_only"
        part["transfer"] = "not_eligible"
    for source in data["files"]:
        eligible = source["kind"] in shareable
        source["privacy"] = "shareable" if eligible else "local_only"
        source["transfer"] = "eligible" if eligible else "not_eligible"
    return data


def _status(name, service):
    try:
        if hasattr(service, "status"):
            return service.status()
        if name == "sdr" and hasattr(service, "jobs"):
            return {"jobs": [dict(receiver_id=job.receiver_id, decoder=job.decoder, state=job.state)
                             for job in service.jobs()]}
    except (OSError, RuntimeError, TypeError):
        pass
    return "not available"


def warning_recorder(ctx):
    drive = ctx.service("drive")
    if drive is None:
        raise RuntimeError
    state = drive.state()
    if not state["active"]:
        return None, False
    current = DriveRecorder.active(ctx.service("drive_store"), state["session"]["id"])
    if current is None:
        raise RuntimeError
    return current, state["state"] == "stopping"


def _download(store, session_id, fmt, part):
    if fmt not in ("aircraft", "mesh"):
        return exports.export(store, session_id, fmt, part)
    if part is not None:
        raise ValueError
    stem = "quartermaster_" + session_id
    stream = "aircraft" if fmt == "aircraft" else "mesh_nodes"
    snapshot = store.read_snapshot(session_id, stream)
    rows = [row for _, row in snapshot.rows]
    damaged = snapshot.damaged

    def write(records):
        if fmt == "aircraft":
            return write_drive_files(records, stem)
        return write_mesh_files(records, (), stem)

    try:
        files = write(rows)
    except (ValueError, OSError, OverflowError):
        # Some valid timestamps are outside the system date formatter's range.
        readable = []
        for row in rows:
            try:
                write([row])
            except (ValueError, OSError, OverflowError):
                damaged += 1
            else:
                readable.append(row)
        files = write(readable)
    if not files:
        if damaged:
            return None
        raise FileNotFoundError
    payload = BytesIO()
    with ZipFile(payload, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return f"{session_id}.{fmt}.zip", payload.getvalue(), "application/zip", damaged


def register(app, ctx):
    session_lifecycle_lock = Lock()

    def service(name):
        instance = ctx.service(name)
        if instance is None:
            raise RuntimeError
        return instance

    @app.route("/api/drive/state")
    @ctx.requires_auth
    @gate_api.refusals
    @_respond
    def drive_state():
        include_boards = request.args.get("boards") == "1"
        if include_boards:
            gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Connected boards are listed")
        state = service("drive").state()
        if not state["active"] and include_boards:
            boards = ctx.service("boards")
            state["board_ports"] = boards.connected() if boards else []
        elif not state["active"]:
            state["can_select_boards"] = ctx.local_only and gate_api.made_here(ctx.behind_proxy)
        return state

    @app.route("/api/drive/warnings")
    @ctx.requires_auth
    @_respond
    def drive_warnings():
        with session_lifecycle_lock:
            current, stopping = warning_recorder(ctx)
            if current is None:
                return dict(session_id=None, stopping=False, warnings=[], recovery=None, quiet=None)
            watch = _status("alert_watch", ctx.service("alert_watch"))
            return dict(session_id=current.session.id, stopping=stopping,
                        quiet=watch.get("quiet") if isinstance(watch, dict) else None,
                        quiet_hours_until=watch.get("quiet_hours_until") if isinstance(watch, dict) else None,
                        **current.warning_snapshot())

    @app.route("/api/drive/preflight")
    @ctx.requires_auth
    @_respond
    def drive_preflight():
        sources = [name for group in request.args.getlist("sources") for name in group.split(",")]
        return service("drive").preflight({"sources": sources, "name": request.args.get("name", "")})

    @app.route("/api/drive/preflight", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_respond
    def drive_review():
        fields = {
            "drive": {"ignore", "row_policy", "part_rows"},
            "scanners": {"country"}, "lora": {"country"}, "hostradio": {"log_hidden"},
        }
        data = _body({"sources", *fields})
        if not isinstance(data.get("sources"), list):
            raise ValueError
        for name, allowed in fields.items():
            values = data.get(name, {})
            if not isinstance(values, dict) or values.keys() - allowed:
                raise ValueError
            if "country" in values:
                code = text(values["country"], 2)
                if not re.fullmatch("[A-Z]{2}|01" if name == "scanners" else "(?:[A-Z]{2})?", code):
                    raise ValueError
        boolean(data.get("hostradio", {}).get("log_hidden", True))
        _validate_preferences(data)
        return service("drive").review(data)

    @app.route("/api/drive/sessions", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    @_respond
    def drive_start():
        data = _body({"sources", "name", *SOURCE_NAMES, *_DRIVE})
        for name, allowed in _SOURCE_OPTIONS.items():
            options = data.get(name, {})
            if not isinstance(options, dict):
                raise ValueError
            if options.keys() - allowed:
                gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Drive devices are selected")
        with session_lifecycle_lock:
            return service("drive").start(data).to_json()

    @app.route("/api/drive/sessions/<id>/resume", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    @_respond
    def drive_resume(id):
        use_boards = request.args.get("boards") == "1"
        if use_boards:
            gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Drive devices are selected")
        with session_lifecycle_lock:
            if not use_boards and session_ports(service("drive_store").load(id)):
                return {"error": "Resume this drive with its selected boards at this computer."}, 403
            return service("drive").resume(id).to_json()

    @app.route("/api/drive/sessions/<id>/stop", methods=["POST"])
    @admit_upload(app, ctx)
    @ctx.requires_auth
    @ctx.requires_csrf
    @_respond
    def drive_stop(id, *, upload_admission):
        data = _body({"keep", "confirm_discard"})
        keep = boolean(data.get("keep"))
        confirm = boolean(data.get("confirm_discard", False))
        if not keep and not confirm:
            return {"error": "Confirm discard before stopping without saving."}, 400
        with session_lifecycle_lock:
            saved = service("drive").stop(id, keep=keep, confirm_discard=confirm,
                                          upload_admission=upload_admission)
            data = saved.to_json()
            if keep and session_ports(saved):
                data["boards"] = saved_boards(service("drive_store"), saved)
            return data

    @app.route("/api/drive/live")
    @ctx.requires_auth
    @_respond
    def drive_live():
        return service("drive").live(*_page())

    @app.route("/api/drive/sessions")
    @ctx.requires_auth
    @_respond
    def drive_sessions():
        cursor, limit = _page()
        sessions = service("drive_store").list()
        if request.args.get("view") == "diagnostics":
            saved = [s for s in sessions if s.state == "stopped"]
            rows = [dict(id=s.id, rows=s.counts.get("rows", 0))
                    for s in saved[cursor:cursor + limit]]
            return Page(rows, cursor + len(rows), 0).to_json()
        uploads = ctx.service("uploads")
        rows = [_details(session, uploads) for session in sessions[cursor:cursor + limit]]
        return Page(rows, cursor + len(rows), 0).to_json()

    @app.route("/api/drive/sessions/<id>")
    @ctx.requires_auth
    @_respond
    def drive_session(id):
        store = service("drive_store")
        session = store.load(id)
        data = _details(session, ctx.service("uploads"))
        if session_ports(session):
            data["boards"] = saved_boards(store, session)
        return data

    @app.route("/api/drive/sessions/<id>/report")
    @ctx.requires_auth
    @_respond
    def drive_report(id):
        return report.build_report(service("drive_store"), id, _part())

    @app.route("/api/drive/compare")
    @ctx.requires_auth
    @_respond
    def drive_compare():
        a = identifier(request.args.get("a"))
        b = identifier(request.args.get("b"))
        return report.compare(service("drive_store"), a, b)

    @app.route("/api/drive/sessions/<id>/export")
    @ctx.requires_auth
    @_respond
    def drive_export(id):
        store = service("drive_store")
        if store.load(id).state not in ("stopped", "incomplete"):
            return {"error": "Finish recording before exporting."}, 409
        download = _download(store, id, request.args.get("format"), _part())
        if download is None:
            return {"error": "None of the saved rows could be read."}, 409
        name, payload, mime, damaged = download
        response = Response(payload, mimetype=mime)
        if damaged is not None:
            response.headers["X-Drive-Damaged-Rows"] = str(damaged)
        response.headers.set("Content-Disposition", "attachment", filename=name)
        response.cache_control.no_store = True
        return response

    @app.route("/api/drive/sessions/<id>/files/<group>/<name>")
    @ctx.requires_auth
    @gate_api.refusals
    @_respond
    def drive_file(id, group, name):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A saved drive file is selected")
        store = service("drive_store")
        if store.load(id).state not in ("stopped", "incomplete"):
            return {"error": "Finish recording before downloading a file."}, 409
        payload = store.read_file(id, group, name)
        response = Response(payload, mimetype="application/octet-stream")
        response.headers.set("Content-Disposition", "attachment", filename=name)
        response.cache_control.no_store = True
        return response

    @app.route("/api/drive/sessions/<id>/files/<group>/<name>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    @_respond
    def drive_file_delete(id, group, name):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A saved drive file is selected")
        if _body({"confirm"}).get("confirm") is not True:
            return {"error": "Confirm deletion of this local file."}, 400
        with session_lifecycle_lock:
            store = service("drive_store")
            if store.load(id).state not in ("stopped", "incomplete"):
                return {"error": "Finish recording before deleting a file."}, 409
            store.delete_file(id, group, name, confirm=True)
        return {"ok": True}

    @app.route("/api/drive/sessions/<id>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_respond
    def drive_delete(id):
        if _body({"confirm"}).get("confirm") is not True:
            return {"error": "Confirm deletion of this local session."}, 400
        with session_lifecycle_lock:
            store = service("drive_store")
            if store.load(id).state not in ("stopped", "incomplete"):
                return {"error": "Finish recording before deleting."}, 409
            store.delete(id, confirm=True)
        return {"ok": True}

    @app.route("/api/drive/hardware")
    @ctx.requires_auth
    @_respond
    def drive_hardware():
        return {name: _status(name, ctx.service(name)) for name in _HARDWARE}

    @app.route("/api/drive/prefs")
    @ctx.requires_auth
    @_respond
    def drive_prefs():
        return service("drive").preferences()

    @app.route("/api/drive/prefs", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_respond
    def drive_save_prefs():
        changes = _body({"drive", "gps"})
        _validate_preferences(changes)
        gps = changes.get("gps")
        drive = service("drive")
        if gps:
            host = gps.get("gpsd_host", drive.preferences()["gps"].get("gpsd_host", "127.0.0.1"))
            if not _loopback(host) and not gate_api.made_here(ctx.behind_proxy):
                return {"error": "Set a network GPS service at this computer."}, 403
        ctx.patch_settings(changes)
        prefs = drive.preferences()
        if gps:
            position = ctx.service("position")
            if position is not None:
                position.set_source(prefs["gps"].get("source", "auto"))
        return prefs
