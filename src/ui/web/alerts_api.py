"""Authenticated alert history, notification preferences and local sounds."""

import hashlib
import io
import json
import math
import re
import struct
import threading
import time
import wave
from pathlib import PureWindowsPath

from flask import Response, abort, jsonify, request

from src.config import settings as app_settings
from src.config.settings_schema import rejected_in
from src.core import install
from src.core.alerts.categories import load_categories
from src.core.alerts.evidence_log import export_redacted
from src.core.field import files
from src.core.field.alert import Alert
from src.core.field.codec import csv_field
from src.ui.web import gate_api, incident_workspace_api

MAX_WAV = 2 * 1024 * 1024
PERSONAL_LISTS = {"watch": ("My alerts", 8, 32), "skip": ("Silenced", 32, 64)}
UNREADABLE_LIST = "A saved list could not be read. Review it on Notifications in the workspace."
UNREADABLE_SOUNDS = "Saved sound assignments could not be read. Check settings and review again."
TONES = ("siren yelp chirp caw shutter ping blip scream hilo sonar laser owl horn "
         "whistle oolala powerup arcade sprinter boost beacon wrist").split()
CHOICES = {
    "placement": ("bottom", "top"),
    "volume": ("high", "kinda", "medium", "low", "off"),
    "recon_display_min": ("low", "medium", "high"),
    "recon_alert_min": ("low", "medium", "high"),
}
DEFAULTS = {"enabled": True, "tones": True, "categories": [], "mute": [], "sounds": {},
            "placement": "bottom", "volume": "medium", "recon_display_min": "low",
            "recon_alert_min": "medium"}


def _fail(message, status=400):
    response = jsonify(error=message)
    response.status_code = status
    abort(response)


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        _fail("Expected a JSON object.")
    return data


def _window():
    cursor = request.args.get("cursor", "0")
    limit = request.args.get("limit", "100")
    if not re.fullmatch("[0-9]{1,18}", cursor) or not re.fullmatch("[0-9]{1,6}", limit) or not int(limit):
        _fail("Invalid cursor or limit.")
    return int(cursor), min(500, int(limit))


def _page(rows):
    cursor, limit = _window()
    items = rows[cursor:cursor + limit]
    return {"rows": items, "next_cursor": cursor + len(items), "total": len(rows)}


def _valid_stem(name):
    return (isinstance(name, str) and 1 <= len(name) <= 48 and name == name.strip()
            and not name.startswith(".") and not name.endswith(".")
            and not re.search(r'[/\\:*?"<>|\x00-\x1f\x7f-\x9f\ud800-\udfff]', name)
            and not PureWindowsPath(name + ".wav").is_reserved())


def _folder():
    folder = install.alerts_dir() / "sounds"
    if folder.is_symlink() or folder.is_junction():
        _fail("Sound storage unavailable.", 503)
    return folder


def _clips():
    return sorted((p.stem for p in _folder().glob("*.wav")
                   if _valid_stem(p.stem) and not p.is_symlink() and p.is_file()), key=str.casefold)


def _clip(name):
    if not _valid_stem(name):
        _fail("Use a sound name of 1 to 48 characters without a path or leading dot.")
    path = _folder() / (name + ".wav")
    if path.is_symlink():
        _fail("Sound unavailable.", 404)
    return path


def _validate_wav(data):
    try:
        if len(data) < 44 or int.from_bytes(data[4:8], "little") + 8 != len(data):
            raise ValueError
        with wave.open(io.BytesIO(data), "rb") as wav:
            channels, width, rate, count, codec, _ = wav.getparams()
            if (channels not in (1, 2) or width not in (1, 2, 3, 4) or codec != "NONE"
                    or not 4000 <= rate <= 192000 or not 0 < count * channels * width <= len(data)):
                raise ValueError
            frames = wav.readframes(count + 1)
            if len(frames) != count * channels * width:
                raise ValueError
            sample = frames[:6 * rate * channels * width]
            if sample == (b"\x80" if width == 1 else b"\x00") * len(sample):
                raise ValueError
    except (ValueError, EOFError, wave.Error, struct.error, OSError, RuntimeError, OverflowError):
        _fail("Choose a non-silent, uncompressed mono or stereo WAV at 4 to 192 kHz.")


def _upload():
    if request.mimetype not in ("audio/wav", "audio/x-wav", "audio/wave", "application/octet-stream"):
        _fail("Upload a WAV file.", 415)
    size = incident_workspace_api.validated_content_length(request.environ.get("CONTENT_LENGTH"))
    if size is None:
        _fail("Content length required.", 411)
    if size > MAX_WAV:
        _fail("Choose a WAV of at most 2 MiB.", 413)
    data = bytearray()
    while len(data) < size:
        chunk_size = min(65536, size - len(data))
        chunk = request.environ["wsgi.input"].read(chunk_size)
        if not isinstance(chunk, bytes) or not 0 < len(chunk) <= chunk_size:
            _fail("Incomplete upload.")
        data.extend(chunk)
    _validate_wav(data)
    return bytes(data)


def checked_entries(values, size, width):
    if not isinstance(values, list) or len(values) > size:
        raise ValueError(f"Use at most {size} entries.")
    result = []
    for value in values:
        if (not isinstance(value, str) or not 0 < len(value.strip()) <= width
                or not value.strip().isprintable()):
            raise ValueError(f"Use 1 to {width} printable characters per entry.")
        result.append(value.strip())
    if len(set(v.casefold() for v in result)) != len(result):
        raise ValueError("Duplicate entries are not allowed.")
    return result


def _entries(values, size, width):
    try:
        return checked_entries(values, size, width)
    except ValueError as error:
        _fail(str(error))


def review_digest(reading, keys, values):
    """Different damage can have the same fallback. Bind only the choices under review."""
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode())
    names = {"alerts", *("alerts." + key for key in keys)}
    for name in sorted(names & reading.rejected):
        digest.update(name.encode())
        digest.update(reading.digests[name])
    return digest.hexdigest()


def saved_lists(reading):
    raw = reading.values.get("alerts", {})
    values = {}
    unreadable = []
    for key, (_, size, width) in PERSONAL_LISTS.items():
        try:
            rows = checked_entries(raw.get(key, []), size, width)
        except ValueError:
            rows = None
        if ("alerts" in reading.rejected or "alerts." + key in reading.rejected
                or rows is None or rows != raw.get(key, [])):
            unreadable.append(key)
            rows = []
        values[key] = rows
    return values, unreadable


def remove_clip(field, name, sounds):
    """Keep the clip until every saved reference has been cleared, under the settings lock."""
    path = _clip(name)
    remaining = {key: tone for key, tone in sounds.items() if tone != "my:" + name}
    if remaining != sounds:
        field.patch_settings({"alerts": {"sounds": remaining}})
    try:
        if not app_settings.last_change_written():
            raise OSError("Sound assignments are still in memory.")
        files.remove_file(path, reason="User removed an alert sound")
    except OSError:
        if remaining != sounds:
            field.patch_settings({"alerts": {"sounds": sounds}})
        raise


def _check_prefs(data):
    kinds = {row["key"] for row in load_categories()}
    if data.keys() - DEFAULTS.keys():
        _fail("Unknown alert preference.")
    for key, value in data.items():
        if key in CHOICES and value not in CHOICES[key]:
            _fail("Unknown alert setting.")
        if key in ("enabled", "tones") and not isinstance(value, bool):
            _fail("Expected an on or off setting.")
        if key in ("categories", "mute"):
            data[key] = _entries(value, len(kinds), 64)
            if not set(data[key]) <= kinds:
                _fail("Unknown alert category.")
        if key == "sounds":
            names = TONES + ["silent"] + ["my:" + stem for stem in _clips()]
            if (not isinstance(value, dict) or value.keys() - kinds
                    or any(tone not in names for tone in value.values())):
                _fail("Unknown sound or category.")


def _export(rows):
    form = request.args.get("format", "jsonl")
    keep = request.args.get("addresses") == "1"
    data = export_redacted([Alert.from_json(row) for row in rows], keep_addresses=keep)
    media = "application/x-ndjson"
    if form == "csv":
        columns = ("time_utc", "category", "label", "confidence", "transport", "key", "name",
                   "vendor", "rssi_peak", "count", "first_seen", "last_seen", "evidence", "state")
        lines = [",".join(columns)]
        for line in data.splitlines():
            row = json.loads(line)
            row["evidence"] = " | ".join(row["evidence"])
            lines.append(",".join(csv_field(row[key]) for key in columns))
        data = "\r\n".join(lines) + "\r\n"
        media = "text/csv"
    elif form != "jsonl":
        _fail("Choose JSON lines or CSV.")
    return Response(data, mimetype=media, headers={
        "Content-Disposition": f'attachment; filename="alerts.{form}"', "Cache-Control": "no-store"})


def register(app, ctx):
    changes = threading.Lock()
    quiet_until = 0.0

    def service(name):
        obj = ctx.service(name)
        if obj is None:
            _fail("Service not available.", 503)
        return obj

    def prefs():
        settings = ctx.load_settings().get("alerts", {})
        return {key: settings.get(key, default) for key, default in DEFAULTS.items()}

    def status(watch):
        state = watch.status()
        left = math.ceil(quiet_until - time.monotonic()) if state["quiet"] else 0
        return {**state, "quiet_seconds": max(0, left)}

    @app.route("/api/alerts/state")
    @ctx.requires_auth
    def alerts_state():
        watch = ctx.service("alert_watch")
        return {"available": True, **status(watch)} if watch else {"available": False}

    @app.route("/api/alerts/feed")
    @ctx.requires_auth
    def alerts_feed():
        cursor, limit = _window()
        watch = service("alert_watch")
        # The watch cursor points past the entire ring, even on a short page.
        page = watch.feed()
        session = page.rows[-1]["session_id"] if page.rows else None
        if cursor > page.next_cursor or request.args.get("session_id", session) != session:
            cursor = 0
        first = page.next_cursor - len(page.rows)
        start = max(cursor, first)
        rows = page.rows[start - first:start - first + limit]
        state = status(watch)
        return {**state, "input_dropped": state["dropped"], "rows": rows,
                "next_cursor": start + len(rows), "dropped": max(0, first - cursor),
                "session_id": session, "prefs": prefs()}

    @app.route("/api/alerts/<id>/dismiss", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def alerts_dismiss(id):
        if not service("alert_watch").dismiss(id):
            _fail("Alert no longer in the feed.", 404)
        return {"ok": True}

    @app.route("/api/alerts/quiet", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def alerts_quiet():
        nonlocal quiet_until
        quiet = _body().get("quiet")
        if not isinstance(quiet, bool):
            _fail("Choose quiet on or off.")
        with changes:
            watch = service("alert_watch")
            watch.quiet(10 if quiet else 0)
            quiet_until = time.monotonic() + (600 if quiet else 0)
            return status(watch)

    @app.route("/api/alerts/prefs")
    @ctx.requires_auth
    def alerts_prefs():
        return {"prefs": prefs(), "kinds": load_categories()}

    @app.route("/api/alerts/prefs", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def alerts_save_prefs():
        data = _body()
        with changes:
            _check_prefs(data)
            ctx.patch_settings({"alerts": data})
            return {"ok": True}

    def personal_lists(*, editing=False):
        reading = app_settings.read_settings()
        if editing and isinstance(reading.values, app_settings.UnconfirmedSettings):
            _fail(reading.values.message, 409)
        return reading

    @app.route("/api/alerts/lists")
    @ctx.requires_auth
    def alerts_lists():
        values, unreadable = saved_lists(personal_lists())
        if unreadable:
            values["unreadable"] = unreadable
        return values

    @app.route("/api/alerts/lists", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def alerts_save_lists():
        data = _body()
        with changes:
            watch = service("alert_watch")
            if set(data) == {"silence"}:
                row = next((r for r in watch.feed().rows if r["id"] == data["silence"]), None)
                if not row or row["incident"] or row["key"].startswith("flood:"):
                    _fail("This alert cannot be silenced individually.")
                watch.silence(row["key"])
                return {"ok": True}
            if not data or data.keys() - {"watch", "skip"}:
                _fail("Choose a personal list.")
            with watch.edit_preferences(), app_settings._WRITE_LOCK:
                values, unreadable = saved_lists(personal_lists(editing=True))
                if unreadable:
                    _fail(UNREADABLE_LIST, 409)
                edits = {key: _entries(rows, *PERSONAL_LISTS[key][1:]) for key, rows in data.items()}
                watch.set_lists(**edits)
            return {**values, **edits}

    @app.route("/api/alerts/sounds")
    @ctx.requires_auth
    def alerts_sounds():
        with changes:
            assignments = prefs()["sounds"]
            rows = []
            for name in _clips():
                used = [key for key, tone in assignments.items() if tone == "my:" + name]
                rows.append({"name": name, "used_by": used})
            return _page(rows)

    @app.route("/api/alerts/sounds", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf_header
    def alerts_add_sound():
        name = request.args.get("name", "")
        path = _clip(name)
        data = _upload()
        with changes:
            names = _clips()
            if path.exists() or name.casefold() in {s.casefold() for s in names}:
                _fail("Choose another name. This sound already exists.", 409)
            if len(names) >= 20:
                _fail("The sound library holds 20 clips.", 409)
            try:
                files.atomic_write(path, data)
            except OSError:
                _fail("Could not save sound.", 503)
        return {"name": name}, 201

    @app.route("/api/alerts/sounds/<name>")
    @ctx.requires_auth
    def alerts_play_sound(name):
        path = _clip(name)
        try:
            if not path.is_file() or path.stat().st_size > MAX_WAV:
                _fail("Sound unavailable.", 404)
            data = path.read_bytes()
        except OSError:
            _fail("Sound unavailable.", 404)
        _validate_wav(data)
        return Response(data, mimetype="audio/wav", headers={
            "Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff"})

    @app.route("/api/alerts/sounds/<name>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def alerts_remove_sound(name):
        with changes, app_settings._WRITE_LOCK:
            if name not in _clips():
                _fail("Sound unavailable.", 404)
            view = ctx.load_settings()
            if isinstance(view, app_settings.UnconfirmedSettings):
                _fail(view.message, 409)
            if rejected_in(view, "alerts.sounds"):
                _fail(UNREADABLE_SOUNDS, 409)
            try:
                remove_clip(ctx, name, view.get("alerts", {}).get("sounds", {}))
            except OSError:
                _fail("Could not save assignments or remove the sound. Reload to check your choices.", 503)
        return {"ok": True}

    @app.route("/api/alerts/recon/state")
    @ctx.requires_auth
    def alerts_recon_state():
        return service("recon").state()

    @app.route("/api/alerts/recon", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def alerts_recon():
        data = _body()
        if data.get("action") == "stop":
            return service("recon").stop()
        sources = data.get("sources")
        if (data.get("action") != "start" or not isinstance(sources, list) or not sources
                or any(s not in ("hostradio", "boards", "scanners") for s in sources)
                or len(set(sources)) != len(sources)):
            _fail("Choose at least one available source.")
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Device monitoring starts")
        with ctx.starting() as ready:
            if not ready:
                _fail("Workspace is closing.", 503)
            result = service("recon").start({"sources": sources})
        return result, 200 if result.get("ok") else 409

    @app.route("/api/alerts/recon/devices")
    @ctx.requires_auth
    def alerts_devices():
        view = request.args.get("view", "flagged")
        sort = request.args.get("sort", "threat")
        if view not in ("flagged", "all") or sort not in ("threat", "signal", "recent"):
            _fail("Invalid device view or order.")
        return _page(service("recon").devices(view=view, sort=sort, limit=500))

    @app.route("/api/alerts/recon/devices/<key>")
    @ctx.requires_auth
    def alerts_device(key):
        row = service("recon").detail(key)
        if row is None:
            _fail("Device no longer in the list.", 404)
        return row

    @app.route("/api/alerts/finder")
    @ctx.requires_auth
    def alerts_finder():
        cursor, limit = _window()
        data = service("finder").read(cursor)
        history = data["history"]
        if len(history) > limit:
            data["next_cursor"] -= len(history) - limit
            data["history"] = history[:limit]
        return data

    @app.route("/api/alerts/finder", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def alerts_finder_command():
        data = _body()
        action = data.get("action")
        finder = service("finder")
        if action == "start":
            key = data.get("key")
            if not isinstance(key, str) or not 0 < len(key.strip()) <= 160:
                _fail("Choose a device key.")
            with ctx.starting() as ready:
                if not ready:
                    _fail("Workspace is closing.", 503)
                return finder.start(key)
        if action == "stop":
            finder.stop()
        elif action == "reset":
            finder.reset_peak()
        elif action == "trim" and type(data.get("amount")) is int and abs(data["amount"]) <= 20:
            finder.trim_scale(data["amount"])
        else:
            _fail("Invalid Finder action.")
        return finder.read()

    @app.route("/api/alerts/evidence/export")
    @ctx.requires_auth
    def alerts_export():
        source = request.args.get("source", "drive")
        if source == "drive":
            return _export(service("alert_watch").feed().rows)
        if source == "recon":
            return _export(service("recon").state()["history"])
        _fail("Choose drive or Recon alerts.")
