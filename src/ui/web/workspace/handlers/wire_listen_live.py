"""Receive audio or weather observations with the app's existing radio services."""

import hashlib
import re

from flask import abort, current_app

from src.core.redaction import Known, redact
from src.core.sdr import discovery
from src.ui.web.sdr_listen_api import _GAINS, unacknowledged

from ..kit.dispatch import fixed_view

READINGS = {"temperature_C", "temperature_F", "humidity", "rain_mm", "wind_avg_m_s",
            "wind_max_m_s", "pressure_hPa", "battery_ok"}
NOTICE = ("Check local restrictions before listening, recording or sharing radio audio. "
          "The decoder saves its output on this computer.")


def require_acknowledged(request, *, freq_hz: int, mode: str) -> None:
    """Refuse unless the request acknowledges the notice in force for this frequency and mode."""
    hz = request.get("acknowledgedHz")
    if (request.get("notice") != NOTICE or type(hz) is not int or hz != freq_hz
            or request.get("acknowledgedMode") != mode):
        abort(403, description=unacknowledged(freq_hz, mode))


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


def release_state(owner, receiver, run, *, stopping, terminal=False, stuck=False):
    if owner is None:
        return "unknown"
    current = owner.owner_of(receiver)
    lease = owner.leases().get(receiver)
    if current != owner.owner_of(receiver) or bool(current) != bool(lease):
        return "unknown"
    if current is None:
        return "released" if terminal and not stuck else "unknown"
    if current != run:
        return "occupied"
    if stuck or terminal and not stopping:
        return "held"
    return "stopping" if stopping or lease[1] else "active"


def decoder_release(owner, job):
    return release_state(owner, job.receiver_id, job.id, stopping=job.state == "stopping",
                         terminal=job.state in ("ended", "failed"))


def audio_state(owner, snapshot):
    release = release_state(owner, snapshot.receiver_id, snapshot.job_id,
                            stopping=snapshot.cancelled, terminal=snapshot.cancelled,
                            stuck=snapshot.stuck)
    state = dict(snapshot.status, release=release, released=release == "released",
                 stopping=release == "stopping", kind=snapshot.kind, squelch=snapshot.squelch)
    if not snapshot.failed:
        if release == "stopping":
            state["progress"] = "Stopping."
        elif release == "released" and state["finishing"]:
            state["progress"] = "Receiver released. Finishing WAV."
    return state


def _inventory(endpoint, path):
    response = fixed_view(current_app, endpoint, path)
    result = response.get_json(silent=True) or {}
    if response.status_code != 200:
        abort(response.status_code if response.status_code >= 400 else 503,
              description=result.get("message", "Receiver unavailable."))
    return result


def _receiver(row, count):
    serial = row["serial"]
    key = _key(row["id"])
    index = row["index"]
    ambiguous = (not serial or row["id"] != "rtlsdr:" + serial
                 or re.fullmatch(r"index[0-9]+", serial) is not None
                 or count > 1 and serial.isdecimal() and int(serial) < count)
    # A USB label can include a private serial or arbitrary driver text.
    port = re.match(r"([0-9]+-[0-9.]+) 0bda:", row["label"])
    model = row["product"]
    if serial and serial.casefold() in model.casefold():
        model = ""
    label = f"RTL-SDR #{index}"
    if model and model not in ("RTL", "RTL-SDR"):
        label += " · " + redact(model, Known()).text
    if port:
        label += " · USB " + port[1]
    hints = []
    if ambiguous:
        hints.append("Ambiguous serial. Connect one uniquely identified receiver and refresh.")
    if discovery._TV_DRIVERS.intersection(row["label"].split()):
        hints.append("A TV driver may be using this receiver.")
    if row["last_check"] and not row["last_check"]["ok"]:
        hints.append("Last check failed. Check the USB driver and close other receiver programs.")
    return dict(key=key, label=label, hint=" ".join(hints), ambiguous=ambiguous,
                serialId="" if ambiguous else key[-8:], busy=bool(row["owner"]))


def _settings(data):
    gain = data.get("gain", "auto")
    squelch = data.get("squelch", 0)
    if gain != "auto":
        gain = next((n for n in _GAINS if str(n) == gain), None)
        if gain is None:
            abort(400, description="Choose a supported gain.")
    if not 0 <= squelch <= 9 or (data["mode"] == "wfm" and squelch):
        abort(400, description="Choose squelch 0 to 9 for AM or narrow FM only.")
    return gain, squelch


def _service(services, decoder):
    instance = services.field.service("sdr" if decoder else "listen")
    if instance is None:
        abort(503, description="The receiver service is unavailable.")
    return instance


def receiver_start(services):
    def selected(call):
        key = call.request["receiver"]
        mode = call.request["mode"]
        decoder = mode == "rtl_433" and "gain" not in call.request
        if mode not in ("am", "nfm", "wfm") and not decoder:
            abort(400, description="Choose a listening mode.")
        hz = _frequency(call)
        _settings(call.request)
        require_acknowledged(call.request, freq_hz=hz, mode=mode)
        # The Radio inventory is cached. Discovery here would hold the start guard open.
        owners = _inventory("sdr_state", "/api/sdr/state")["owners"]
        for identity, owner in owners.items():
            if identity.startswith("rtlsdr:") and _key(identity) == key:
                if owner:
                    abort(409, description="The receiver is in use.")
                if re.fullmatch(r"rtlsdr:index[0-9]+", identity):
                    abort(409, description="Ambiguous receiver. Refresh and choose a unique serial.")
                return identity
        abort(409, description="The receiver changed. Refresh and choose a receiver.")

    def start(call):
        receiver = selected(call)
        if call.subjects != (_key(receiver),):
            abort(409, description="The receiver selection changed.")
        mode = call.request["mode"]
        hz = call.request["freq_hz"]
        decoder = mode == "rtl_433"
        reader = _service(services, decoder)
        gain, squelch = _settings(call.request)
        with services.field.starting() as ready:
            if not ready:
                abort(503, description="The app is closing.")
            try:
                if decoder:
                    run = reader.start(mode, receiver, {"frequency_hz": hz},
                                       stopped=call.stopped).id
                else:
                    run = reader.start(receiver, hz, mode, squelch, gain, stopped=call.stopped)
            except (ValueError, RuntimeError) as error:
                abort(409, description=redact(str(error), Known()).text)
        if decoder:
            services.field.audit("sdr_start")
        return dict(started=True, runId=run, decoder=decoder, freq_hz=hz, mode=mode,
                    receiver=_key(receiver), requestedGain=gain, squelch=squelch)

    start.subjects = lambda call: (_key(selected(call)),)
    start.classify = lambda call: ({"WRITES"}, set())
    return start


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
        devices = [row for row in result["rows"] if row["kind"] == "rtlsdr"]
        rows = [dict(_receiver(row, len(devices)), active=active(row["id"]) if row["owner"] else None)
                for row in devices]
        reason = "" if rows else "No RTL-SDR found. Check the USB driver and refresh to try again."
        return dict(receivers=rows, reason=reason, gains=["auto", *map(str, _GAINS)])

    def tuning(call):
        hz = _frequency(call)
        run = call.request["runId"]
        try:
            target = _service(services, False).target(run)
        except ValueError as error:
            abort(404 if str(error) == "Unknown listening session." else 409, description=str(error))
        require_acknowledged(call.request, freq_hz=hz, mode=target.mode)
        if target.phase == "finishing":
            abort(409, description="Still finishing. Review Tune again when the file is ready.")
        subjects = (f"listen:{run}:{target.old_hz}:{target.mode}", _key(target.receiver_id),
                    target.stream, str(target.revision), target.phase, target.record or "none",
                    target.kind or "none")
        if target.prior:
            subjects += (target.prior.record, target.prior.state)
        return target, subjects

    def review(call):
        session, key, _, _, phase, *tail = call.subjects
        _, run, old, mode = session.split(":")
        hz = call.request["freq_hz"]
        words = f"{key}. Run {run} at {old} Hz in {mode}. Requested {hz} Hz."
        if phase == "recording":
            record, kind, *prior = tail
            words += f" {kind} recording {record}."
            words += (" Already tuned. Recording continues." if int(old) == hz else
                      " Finish this file first. Recording will stay off at the new frequency.")
        else:
            prior = tail[1:]
        if prior:
            words += f" Previous recording {prior[0]} was {prior[1]}."
        return words

    def retune(call):
        run = call.request["runId"]
        target, subjects = tuning(call)
        # The dispatcher keeps only the first occurrence of the idle placeholders.
        if call.subjects != tuple(dict.fromkeys(subjects)):
            abort(409, description="The listening session changed.")
        try:
            result = _service(services, False).tune(run, _frequency(call), expected=target)
        except ValueError as error:
            abort(409, description=str(error))
        return dict(runId=run, tuned=result.state == "tuned", freq_hz=result.freq_hz,
                    state=result.state, file=result.file and result.file.wire(), reason=result.reason)

    def owner_if_available():
        try:
            return services.field.loaded_service("receiver_owner")
        except RuntimeError:
            return None  # The release stays unknown even after a successful stop.

    def follow(call):
        run, decoder = call.request["runId"], call.request["decoder"]
        reader = _service(services, decoder)
        try:
            owner = owner_if_available()
            if not decoder:
                return dict(runId=run, decoder=False, **audio_state(owner, reader.snapshot(run)))
            job = reader.job(run)
            if job.decoder != "rtl_433":
                abort(404, description="Choose a sensor decoder job.")
            page = reader.records(job.id, max(0, job.records - 100), 100)
            release = decoder_release(owner, job)
            return dict(runId=job.id, decoder=True, mode=job.decoder, progress=job.state,
                        release=release, released=release == "released",
                        freq_hz=job.options["frequency_hz"],
                        warning=redact(job.end_words, Known()).text,
                        records=job.records, dropped=page.dropped, next_cursor=page.next_cursor,
                        rows=[_observation(row) for row in page.rows])
        except (ValueError, KeyError):
            abort(404, description="The receiver run or its records are unavailable.")

    def halt(call):
        run, decoder = call.request["runId"], call.request["decoder"]
        reader = _service(services, decoder)
        try:
            if decoder and reader.job(run).decoder != "rtl_433":
                abort(404, description="Choose a sensor decoder job.")
            if not decoder:
                stopped = reader.request_stop(run)
                state = audio_state(owner_if_available(), reader.snapshot(run))
                return dict(runId=run, halted=stopped, **state)
            result = reader.stop(run)
            release = decoder_release(owner_if_available(), result)
        except (KeyError, ValueError):
            abort(404, description="Unknown receiver run.")
        except RuntimeError as error:
            abort(409, description=redact(str(error), Known()).text)
        return dict(runId=run, halted=True, progress=result.state, release=release,
                    released=release == "released")

    retune.subjects = lambda call: tuning(call)[1]
    retune.review = review
    retune.classify = lambda call: ({"WRITES"}, set())
    follow.classify = lambda call: ({"READ"}, set())
    halt.classify = lambda call: ({"STOP"}, set())
    return {"listen.discover": discover, "listen.start": receiver_start(services), "listen.retune": retune,
            "listen.follow": follow, "listen.halt": halt}
