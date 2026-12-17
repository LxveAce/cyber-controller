"""Receive audio or weather observations with the app's existing radio services."""

import hashlib

from flask import abort, current_app

from src.core.redaction import Known, redact

from ..kit.dispatch import fixed_view

READINGS = {"temperature_C", "temperature_F", "humidity", "rain_mm", "wind_avg_m_s",
            "wind_max_m_s", "pressure_hPa", "battery_ok"}


def _frequency(call):
    hz = call.request["freq_hz"]
    if not 24_000_000 <= hz <= 1_766_000_000:
        abort(400, description="Enter a frequency between 24 and 1766 MHz.")
    return hz


def _observation(row):
    values = ", ".join(f"{key} {value}" for key, value in row["fields"].items()
                       if key in READINGS and type(value) in (int, float, bool))
    return dict(seq=row["seq"], time_utc=row["time_utc"], frequency_hz=row["frequency_hz"],
                rssi_db=row["rssi_db"], snr_db=row["snr_db"], readings=values,
                model=redact(row["model"], Known()).text)


def _key(identity):
    return "RTL-SDR " + hashlib.sha256(identity.encode()).hexdigest()[:16]


def _inventory(endpoint, path):
    response = fixed_view(current_app, endpoint, path)
    result = response.get_json(silent=True) or {}
    if response.status_code != 200:
        abort(response.status_code if response.status_code >= 400 else 503,
              description=result.get("message", "Receiver unavailable."))
    return result


def bind(services):
    def active(receiver):
        owner = services.field.service("receiver_owner")
        run = owner.owner_of(receiver) if owner else None
        if not run:
            return None
        decoder = services.field.service("sdr")
        if decoder and any(job.id == run and job.decoder == "rtl_433" for job in decoder.jobs()):
            return dict(runId=run, decoder=True)
        audio = services.field.service("listen")
        if audio:
            try:
                audio.status(run)
            except ValueError:
                return None
            return dict(runId=run, decoder=False)
        return None

    def discover(call):
        result = _inventory("sdr_receivers", "/api/sdr/receivers")
        # Both id and label may contain a hardware serial.
        rows = [dict(key=_key(row["id"]), label=f'RTL-SDR #{row["index"]}',
                     busy=bool(row["owner"]), active=active(row["id"]) if row["owner"] else None)
                for row in result["rows"] if row["kind"] == "rtlsdr"]
        reason = "" if rows else "No RTL-SDR found. Refresh to try again."
        return dict(receivers=rows, reason=reason)

    def selected(call):
        key = call.request["receiver"]
        if call.request["acknowledged"] is not True:
            abort(403, description="Acknowledge the listening and recording notice first.")
        if call.request["mode"] not in ("am", "nfm", "wfm", "rtl_433"):
            abort(400, description="Choose a listening mode.")
        _frequency(call)
        # The Radio inventory is cached. Discovery here would hold the start guard open.
        for identity, owner in _inventory("sdr_state", "/api/sdr/state")["owners"].items():
            if identity.startswith("rtlsdr:") and _key(identity) == key:
                if owner:
                    abort(409, description="The receiver is in use.")
                return identity
        abort(409, description="Refresh and choose a receiver.")

    def subjects(call):
        return (_key(selected(call)),)

    def start(call):
        receiver = selected(call)
        if call.subjects != (_key(receiver),):
            abort(409, description="The receiver selection changed.")
        mode = call.request["mode"]
        hz = call.request["freq_hz"]
        decoder = mode == "rtl_433"
        reader = service(decoder)
        with services.field.starting() as ready:
            if not ready:
                abort(503, description="The app is closing.")
            try:
                if decoder:
                    run = reader.start(mode, receiver, {"frequency_hz": hz}).id
                else:
                    run = reader.start(receiver, hz, mode, 0, "auto")
            except (ValueError, RuntimeError) as error:
                abort(409, description=redact(str(error), Known()).text)
        if decoder:
            services.field.audit("sdr_start")
        return dict(started=True, runId=run, decoder=decoder, freq_hz=hz, mode=mode)

    def service(decoder):
        instance = services.field.service("sdr" if decoder else "listen")
        if instance is None:
            abort(503, description="The receiver service is unavailable.")
        return instance

    def tuning(call):
        _frequency(call)
        run = call.request["runId"]
        try:
            state = service(False).status(run)
        except ValueError:
            abort(404, description="Unknown listening session.")
        if state["recording"]:
            abort(409, description="Stop recording before tuning.")
        return (f'listen:{run}:{state["freq_hz"]}:{state["mode"]}',)

    def retune(call):
        if call.subjects != tuning(call):
            abort(409, description="The listening session changed.")
        run = call.request["runId"]
        try:
            service(False).tune(run, _frequency(call))
        except ValueError as error:
            abort(409, description=str(error))
        return dict(runId=run, tuned=True, freq_hz=call.request["freq_hz"])

    def follow(call):
        run, decoder = call.request["runId"], call.request["decoder"]
        reader = service(decoder)
        try:
            if not decoder:
                return dict(runId=run, decoder=False, **reader.status(run))
            job = reader.job(run)
            if job.decoder != "rtl_433":
                abort(404, description="Choose a sensor decoder job.")
            page = reader.records(job.id, max(0, job.records - 100), 100)
            return dict(runId=job.id, decoder=True, mode=job.decoder, progress=job.state,
                        freq_hz=job.options["frequency_hz"],
                        warning=redact(job.end_words, Known()).text,
                        records=job.records, dropped=page.dropped, next_cursor=page.next_cursor,
                        rows=[_observation(row) for row in page.rows])
        except (ValueError, KeyError):
            abort(404, description="The receiver run or its records are unavailable.")

    def halt(call):
        run, decoder = call.request["runId"], call.request["decoder"]
        reader = service(decoder)
        try:
            if decoder and reader.job(run).decoder != "rtl_433":
                abort(404, description="Choose a sensor decoder job.")
            result = reader.stop(run)
        except (KeyError, ValueError):
            abort(404, description="Unknown receiver run.")
        except RuntimeError as error:
            abort(409, description=redact(str(error), Known()).text)
        return dict(runId=run, halted=True, progress=result.state if decoder else "Stopped.")

    start.subjects = subjects
    retune.subjects = tuning
    start.classify = retune.classify = lambda call: ({"WRITES"}, set())
    follow.classify = lambda call: ({"READ"}, set())
    halt.classify = lambda call: ({"STOP"}, set())
    return {"listen.discover": discover, "listen.start": start, "listen.retune": retune,
            "listen.follow": follow, "listen.halt": halt}
