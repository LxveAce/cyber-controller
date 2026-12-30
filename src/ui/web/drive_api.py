"""Drive recording, session library and downloads."""

import logging
import re
import time
from dataclasses import replace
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
from src.core.drive.service import StaleStop, StartKept, StartStopped, StartUncertain, saved_boards
from src.core.field import drive_sources
from src.core.field.codec import Page, boolean, choice, identifier, integer, text
from src.core.field.drive import DriveWarning
from src.core.lora.files import write_mesh_files
from src.core.uploads.queue import NOT_SENT

from . import gate_api
from .field_wiring import admit_upload, admitted_on_arrival, not_admitted

_OTHER_HARDWARE = ("position", "host_ble", "deepscan", "receiver_owner", "sdr", "listen")
_LIMITS = {"part_rows", "rssi_step", "relog_meters", "relog_seconds"}
_DRIVE = {"row_policy", "ignore", *_LIMITS}
_GPS = {"source", "gpsd_host", "gpsd_port"}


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
        except StartStopped as error:
            return {"error": error.said}, 409
        except StaleStop as error:
            return {"error": error.said}, 409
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


def _download(store, front, session_id, fmt, part):
    if fmt not in ("aircraft", "mesh"):
        return exports.export(front, session_id, fmt, part)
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
    for endpoint in ("drive_start", "drive_resume"):
        admitted_on_arrival(app, endpoint, "stopped", lambda: ctx.admit())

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
            watch = _status(drive_sources.WATCH, ctx.service(drive_sources.WATCH))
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
        reviewed = drive_sources.reviewed()
        data = _body({"sources", "drive", *(spec.name for spec in reviewed)})
        if not isinstance(data.get("sources"), list):
            raise ValueError
        drive = data.get("drive", {})
        if not isinstance(drive, dict) or drive.keys() - {"ignore", "row_policy", "part_rows"}:
            raise ValueError
        for spec in reviewed:
            key, default = spec.review
            values = data.get(spec.name, {})
            if not isinstance(values, dict) or values.keys() - {key}:
                raise ValueError
            value = values.get(key, default)
            if spec.country_pattern is not None:
                if not re.fullmatch(spec.country_pattern, text(value, 2)):
                    raise ValueError
            else:
                boolean(value)
        _validate_preferences(data)
        return service("drive").review(data)

    @app.route("/api/drive/sessions", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    @_respond
    def drive_start(*, stopped=not_admitted):
        data = _body({"sources", "name", *drive_sources.names(), *_DRIVE})
        for spec in drive_sources.DRIVE_SOURCES:
            options = data.get(spec.name, {})
            if not isinstance(options, dict):
                raise ValueError
            if options.keys() - spec.options:
                gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Drive devices are selected")
        with session_lifecycle_lock:
            return service("drive").start(data, stopped=stopped).to_json()

    @app.route("/api/drive/sessions/<id>/resume", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    @_respond
    def drive_resume(id, *, stopped=not_admitted):
        use_boards = request.args.get("boards") == "1"
        if use_boards:
            gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Drive devices are selected")
        with session_lifecycle_lock:
            if not use_boards and session_ports(service("drive_store").load(id)):
                return {"error": "Resume this drive with its selected boards at this computer."}, 403
            return service("drive").resume(id, stopped=stopped).to_json()

    def may_upload():
        """Whether an operator at this computer asks. Any signed-in caller may end a drive, so a
        no, or a gate that cannot be read, only keeps the files here."""
        try:
            return (ctx.local_only and gate_api.made_here(ctx.behind_proxy)
                    and gate_api.allows_operator(ctx.vault))
        except Exception:  # noqa: BLE001 - the drive has to end all the same
            logging.getLogger(__name__).exception("Could not read who ends the drive")
            return False

    def _end_and_keep(id):
        """A stop is never refused, but a discard deletes and a kept drive can be sent. So while
        the access gate is locked a stop does neither."""
        saved = service("drive").stop(id, keep=True, upload_admission=NOT_SENT)
        kept = DriveWarning("storage", "The access gate is locked: the files were kept. "
                                       "None was removed or sent.", time.time(), False, False)
        return replace(saved, warnings=(*saved.warnings, kept))

    @app.route("/api/drive/sessions/<id>/stop", methods=["POST"])
    @admit_upload(app, ctx)
    @ctx.requires_auth
    @ctx.requires_csrf
    @_respond
    def drive_stop(id, *, upload_admission):
        data = _body({"keep", "confirm_discard"})
        keep = boolean(data.get("keep"))
        confirm = boolean(data.get("confirm_discard", False))
        locked = gate_api.shut() is not None
        if not keep and not confirm and not locked:
            return {"error": "Confirm discard before stopping without saving."}, 400
        if not locked and not may_upload():
            upload_admission = NOT_SENT
        if locked:
            saved = _end_and_keep(id)
            keep = True
        else:
            saved = service("drive").stop(id, keep=keep, confirm_discard=confirm,
                                          upload_admission=upload_admission)
        with session_lifecycle_lock:
            data = saved.to_json()
            if keep and session_ports(saved):
                data["boards"] = saved_boards(service("survey"), saved)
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
            data["boards"] = saved_boards(service("survey"), session)
        return data

    @app.route("/api/drive/sessions/<id>/report")
    @ctx.requires_auth
    @_respond
    def drive_report(id):
        return report.build_report(service("survey"), id, _part())

    @app.route("/api/drive/compare")
    @ctx.requires_auth
    @_respond
    def drive_compare():
        a = identifier(request.args.get("a"))
        b = identifier(request.args.get("b"))
        return report.compare(service("survey"), a, b)

    @app.route("/api/drive/sessions/<id>/export")
    @ctx.requires_auth
    @_respond
    def drive_export(id):
        store = service("drive_store")
        if store.load(id).state not in ("stopped", "incomplete"):
            return {"error": "Finish recording before exporting."}, 409
        download = _download(store, service("survey"), id, request.args.get("format"), _part())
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
        cards = {spec.name: _status(spec.name, ctx.service(spec.service))
                 for spec in drive_sources.DRIVE_SOURCES if spec.hardware}
        cards.update((name, _status(name, ctx.service(name))) for name in _OTHER_HARDWARE)
        return cards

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
