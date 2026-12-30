from fractions import Fraction
from functools import wraps
from math import ceil, floor

from flask import Response, request, send_file

from src.core import install
from src.core.field import codec, files
from src.core.sdr import bands, discovery, recordings

from . import gate_api
from .field_wiring import admitted_on_arrival, not_admitted

_LOW, _HIGH = 24_000_000, 1_766_000_000
_STEPS = (0, 5000, 8333, 12500, 25000, 100000, 200000, 1000000)
_GAINS = (0, 7.7, 14.4, 19.7, 25.4, 29.7, 33.8, 37.2, 40.2, 44.5, 49.6)
_RTL_ID = codec.pattern(r"rtlsdr:[A-Za-z0-9_.-]{1,57}")
_MODE_NAMES = {"am": "AM", "nfm": "narrow FM", "wfm": "wide FM", "rtl_433": "sensor decoder"}


def unacknowledged(freq_hz, mode):
    """The one refusal every listening door gives for a missing acknowledgement."""
    return ("Acknowledge the listening and recording notice for "
            f"{freq_hz} Hz {_MODE_NAMES.get(mode, mode)} first.")


def _errors(view):
    @gate_api.refusals
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except ValueError as exc:
            return {"message": str(exc)}, 400
        except RuntimeError as exc:
            return {"message": str(exc)}, 409
        except OSError:
            return {"message": "Could not access the receiver or recording."}, 503

    return wrapped


def _body(*fields):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.keys() - {*fields, "_csrf"}:
        raise ValueError("Invalid listening request.")
    return data


def _query_int(key, default=None):
    try:
        return int(request.args.get(key, default))
    except (TypeError, ValueError):
        raise ValueError(f"Expected an integer for {key}.") from None


def _page(rows):
    cursor = codec.integer(_query_int("cursor", 0))
    limit = codec.integer(_query_int("limit", 100), 1, 500)
    page = codec.Page(rows[cursor:cursor + limit], min(len(rows), cursor + limit), 0)
    return dict(page.to_json(), total=len(rows))


def _step(presets, band, hz, step, direction):
    preset = next((p for p in presets if p["key"] == band), None)
    if band and not preset:
        raise ValueError("Unknown preset.")
    if preset and not preset["step_hz"]:
        return bands.step(hz, preset, direction)

    low, high = (preset["low_hz"], preset["high_hz"]) if preset else (_LOW, _HIGH)
    spacing = step or (round(preset["step_hz"]) if preset else 0)
    if not spacing:
        raise ValueError("Choose a tuning step.")
    origin = low - 2 * spacing if preset else 0
    if spacing == 8333:
        origin, spacing = 0, Fraction(25000, 3)
    extended_grid = dict(low_hz=origin, high_hz=high + spacing, step_hz=spacing)
    target = bands.step(hz, extended_grid, direction)
    if preset and target > high:
        return origin + round(ceil((low - origin) / spacing) * spacing)
    if preset and target < low:
        return origin + round(floor((high - origin) / spacing) * spacing)
    return min(high, max(low, target))


def _recording(name):
    if not any(row["name"] == name for row in recordings.list()):
        return None
    folder = install.sdr_dir() / "recordings"
    path = folder / name
    if folder.is_symlink() or folder.is_junction() or not recordings.validate(path)["valid"]:
        return None
    return path


def register(app, ctx):
    def listener():
        service = ctx.service("listen")
        if service is None:
            raise RuntimeError("Listening is not available.")
        return service

    @app.route("/api/sdr/listen/state")
    @ctx.requires_auth
    @_errors
    def sdr_listen_state():
        if "receivers" in request.args:
            gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Receiver discovery runs")
            return _page([dict(id=r.id, label=r.label, index=r.index)
                          for r in discovery.list_receivers() if r.kind == "rtlsdr"])
        if "id" in request.args:
            return listener().status(request.args["id"])
        settings = ctx.load_settings()
        country = request.args.get("country", settings.get("scanners", {}).get("country", "US"))
        country = country.strip() if isinstance(country, str) else ""
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            if "country" in request.args:
                raise ValueError("Enter a two-letter country code.")
            country = "US"
        country = country.upper()
        presets = bands.presets(country)
        if "direction" in request.args:
            hz = codec.integer(_query_int("freq_hz"), _LOW, _HIGH)
            step = _query_int("step_hz", 0)
            direction = _query_int("direction")
            if step not in _STEPS or direction not in (-1, 1):
                raise ValueError("Invalid tuning step or direction.")
            return {"freq_hz": _step(presets, request.args.get("band"), hz, step, direction)}
        prefs = settings.get("listen", {})
        mode = prefs.get("mode")
        defaults = dict(freq_hz=prefs.get("freq_hz", 0), squelch=prefs.get("squelch", 0),
                        volume=prefs.get("volume", 0.6), mode=mode if mode in ("am", "nfm") else "wfm")
        return dict(available=ctx.service("listen") is not None, country=country,
                    presets=presets, label_ranges=bands.label_ranges(country), defaults=defaults)

    admitted_on_arrival(app, "sdr_listen_start", "stopped", lambda: ctx.admit())

    @app.route("/api/sdr/listen", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_errors
    def sdr_listen_start(*, stopped=not_admitted):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A receiver opens")
        data = _body("receiver_id", "freq_hz", "mode", "squelch", "gain", "acknowledged")
        receiver = _RTL_ID(data.get("receiver_id"))
        hz = codec.integer(data.get("freq_hz"), _LOW, _HIGH)
        mode = codec.choice("am", "nfm", "wfm")(data.get("mode"))
        if data.get("acknowledged") is not True:
            return {"message": unacknowledged(hz, mode)}, 403
        squelch = codec.integer(data.get("squelch", 0), 0, 9)
        gain = data.get("gain", "auto")
        if gain != "auto" and codec.number(gain) not in _GAINS:
            raise ValueError("Invalid gain.")
        receivers = ctx.load_settings().get("sdr", {}).get("receivers", {})
        ppm = receivers.get(receiver, {}).get("ppm_applied", 0)
        with ctx.starting() as open_for_work:
            if not open_for_work:
                return {"message": "The app is closing."}, 503
            job = listener().start(receiver, hz, mode, 0 if mode == "wfm" else squelch, gain,
                                   stopped=stopped)
        return dict(id=job, ppm=ppm if type(ppm) is int and -200 <= ppm <= 200 else 0)

    @app.route("/api/sdr/listen/<id>/tune", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_errors
    def sdr_listen_tune(id):
        """Without record, tune the current take. Explicit null requires an idle receiver."""
        data = _body("freq_hz", "squelch", "acknowledged", "record")
        if "freq_hz" not in data and "squelch" not in data:
            raise ValueError("Supply a frequency or squelch level.")
        if "squelch" in data:
            codec.integer(data["squelch"], 0, 9)
        service = listener()
        file = None
        if "freq_hz" in data:
            hz = codec.integer(data["freq_hz"], _LOW, _HIGH)
            if data.get("acknowledged") is not True:
                return {"message": unacknowledged(hz, service.status(id)["mode"])}, 403
            try:
                if "record" in data:
                    target = service.target(id)
                    if data["record"] != target.record:
                        raise ValueError("The recording changed. Check the current take before tuning.")
                    result = service.tune(id, hz, expected=target)
                else:
                    result = service.tune(id, hz)
            except ValueError as error:
                return dict(message=str(error), freq_hz=service.status(id)["freq_hz"]), 409
            if result.file:
                file = result.file.says()
            if result.state not in ("same", "tuned"):
                return dict(message=result.reason, freq_hz=result.freq_hz, file=file), 409
        if "squelch" in data:
            service.set_squelch(id, data["squelch"])
        return {"ok": True, "file": file} if "freq_hz" in data else {"ok": True}

    admitted_on_arrival(app, "sdr_listen_record", "stopped", lambda: ctx.admit())

    @app.route("/api/sdr/listen/<id>/record", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_errors
    def sdr_listen_record(id, *, stopped=not_admitted):
        """Omitting record preserves the older command to finish whichever take is current."""
        data = _body("on", "acknowledged", "record")
        on = codec.boolean(data.get("on"))
        if on and (refused := gate_api.refusal()):
            return refused
        service = listener()
        # Finishing a recording is a stop and never waits on the notice.
        if on and data.get("acknowledged") is not True:
            state = service.status(id)
            return {"message": unacknowledged(state["freq_hz"], state["mode"])}, 403
        if on:
            return {"ok": True, "record": service.record(id, True, stopped=stopped)}
        if "record" in data:
            if not data["record"]:
                return {"message": "Choose the current recording before stopping it."}, 409
            try:
                service.record(id, False, record=data["record"])
            except ValueError as error:
                return {"message": str(error)}, 409
        else:
            service.record(id, False)
        return {"ok": True}

    @app.route("/api/sdr/listen/<id>/stop", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_errors
    def sdr_listen_stop(id):
        service = listener()
        service.stop(id)
        state = service.status(id)
        if not state["released"]:
            return dict(ok=False, **state), 202
        return dict(ok=True, file=state.get("file"))

    @app.route("/api/sdr/listen/<id>/pcm")
    @ctx.requires_auth
    @_errors
    def sdr_listen_pcm(id):
        cursor = codec.integer(_query_int("cursor", 0))
        if cursor % 2:
            raise ValueError("Expected a whole sample offset.")
        pcm, next_cursor, level, gate = listener().pcm(id, cursor, recordings.RATE * 2)
        return Response(pcm, mimetype="application/octet-stream", headers={
            "X-Next-Cursor": str(next_cursor), "X-Level": str(level), "X-Gate": "1" if gate else "0",
        })

    @app.route("/api/sdr/recordings")
    @ctx.requires_auth
    @_errors
    def sdr_recordings():
        return _page(recordings.list())

    @app.route("/api/sdr/recordings/<name>")
    @ctx.requires_auth
    @_errors
    def sdr_recording_get(name):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A recording opens")
        path = _recording(name)
        if path is None:
            return {"message": "No finished recording by that name."}, 404
        return send_file(path, mimetype="audio/wav", as_attachment=True)

    @app.route("/api/sdr/recordings/<name>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_errors
    def sdr_recording_delete(name):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A recording is removed")
        if _body("confirm").get("confirm") is not True:
            return {"message": "Confirm removal of this recording."}, 409
        path = _recording(name)
        if path is None:
            return {"message": "No finished recording by that name."}, 404
        files.remove_file(path, reason="The user confirmed removal of this recording.")
        return {"ok": True}
