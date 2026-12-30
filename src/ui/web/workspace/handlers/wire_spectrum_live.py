"""Receive one sweep at a time through Radio's existing lease, runner and snapshot store."""

import hashlib
import json
from io import BytesIO

from flask import abort, current_app, request, session

from src.core.redaction import Known, redact
from src.core.sdr import spectrum
from src.ui.web.workspace.kit.dispatch import fixed_view


def _reply(response):
    data = response.get_json(silent=True)
    if response.status_code != 200 or not isinstance(data, dict):
        reason = data.get("message") if isinstance(data, dict) else None
        message = redact(reason, Known()).text if reason else "Receiver controls are unavailable."
        abort(response.status_code if response.status_code >= 400 else 503, description=message)
    return data


def _receiver(identity):
    kind = {"rtlsdr": "RTL-SDR", "hackrf": "HackRF"}.get(identity.partition(":")[0], "Receiver")
    return kind + " " + hashlib.sha256(identity.encode()).hexdigest()[:16]


def _state():
    return _reply(fixed_view(current_app, "sdr_state", "/api/sdr/state"))


def _operations():
    return [{"id": op["id"], "receiver": _receiver(op["receiver_id"])}
            for op in _state()["operations"] if op["kind"] == "spectrum"]


def _receivers(call):
    page = _reply(fixed_view(current_app, "sdr_receivers", "/api/sdr/receivers"))
    return {"kind": "sweepInputs", "receivers": [
        {"key": _receiver(row["id"]), "index": row["index"], "busy": bool(row["owner"])}
        for row in page["rows"] if row["kind"] in ("rtlsdr", "hackrf")
    ]}


def _selected(call):
    data = call.request
    if not (0 < data["start_hz"] < data["stop_hz"] <= data["start_hz"] + 40_000_000
            and 1 <= data["bin_hz"] <= 5_000_000 and 1 <= data["seconds"] <= 8):
        abort(400, description="Choose a span up to 40 MHz, bins up to 5 MHz and 1 to 8 seconds.")
    # Recheck the authenticated inventory without probing USB inside the start guard.
    for identity, owner in _state()["owners"].items():
        if identity.startswith(("rtlsdr:", "hackrf:")) and _receiver(identity) == data["receiver"]:
            if owner:
                abort(409, description="The receiver is in use.")
            return identity
    abort(409, description="Find receivers again and select an available RTL-SDR or HackRF.")


def _snapshot(result):
    identity = result.pop("receiver_id")
    result["empty_reason"] = redact(result["empty_reason"], Known()).text
    return {"kind": "sweepSnapshot", "receiver": _receiver(identity), **result}


def _measure(call):
    identity = _selected(call)
    if call.subjects != (_receiver(identity),):
        abort(409, description="The selected receiver changed. Check it again.")
    data = dict(call.request)
    del data["receiver"]
    body = json.dumps(dict(data, receiver_id=identity)).encode()
    # Preserve the original Host and forwarding headers for Radio's made-here check.
    env = {**request.environ, "PATH_INFO": "/api/sdr/spectrum", "QUERY_STRING": "",
           "wsgi.input": BytesIO(body), "CONTENT_LENGTH": str(len(body))}
    signed_in = dict(session)
    with current_app.app_context(), current_app.request_context(env):
        session.update(signed_in)
        response = current_app.make_response(
            current_app.view_functions["sdr_sweep"](stopped=call.stopped))
        return {**_snapshot(_reply(response)), "measured": True}


def _stop(call):
    job = call.request["job"]
    if not any(op["id"] == job for op in _operations()):
        abort(409, description="That sweep is no longer running.")
    response = current_app.make_response(current_app.view_functions["sdr_stop"](job_id=job))
    return {"kind": "sweepStop", **_reply(response)}


def _library(call):
    start = call.request["cursor"]
    if start < 0:
        abort(400, description="Choose a valid page of snapshots.")
    try:
        rows, skipped = spectrum.library()
    except OSError:
        abort(503, description="Could not read saved sweeps.")
    page = rows[start:start + 50]
    for row in page:
        row["receiver"] = _receiver(row.pop("receiver_id"))
        row["empty_reason"] = redact(row["empty_reason"], Known()).text
    return {"kind": "sweepLibrary", "snapshots": page, "cursor": start,
            "more": start + len(page) < len(rows), "dropped": skipped}


def _open(call):
    view = current_app.view_functions["sdr_spectrum"]
    return _snapshot(_reply(current_app.make_response(view(result_id=call.request["id"]))))


def bind(services):
    _measure.classify = lambda call: ({"WRITES"}, set())
    _measure.subjects = lambda call: (_receiver(_selected(call)),)
    _open.classify = lambda call: ({"READ"}, set())
    _stop.classify = lambda call: ({"STOP"}, set())
    return {
        "spectrum.receivers": _receivers,
        "spectrum.measure": _measure,
        "spectrum.live": lambda call: {"kind": "sweepLive", "operations": _operations()},
        "spectrum.halt": _stop,
        "spectrum.library": _library,
        "spectrum.snapshot": _open,
    }
