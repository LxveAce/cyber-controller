"""Preview regional tuning without opening a receiver."""

import re

from flask import abort

from src.core.sdr import bands
from src.ui.web.sdr_listen_api import _HIGH, _LOW, _step

from .parity_listening_preferences import COUNTRIES, _plan, validate_step
from .wire_listen_live import _service, receiver_start


def _preview(call):
    data = call.request
    edit = data["edit"]
    if type(edit) is not int or edit < 0:
        abort(400, "Use a nonnegative integer for the tuning edit.")
    country = data["country"]
    if country not in COUNTRIES:
        abort(400, "Choose a supported country.")
    match = re.fullmatch(r"([0-9]{1,4})(?:[.,]([0-9]{0,6}))?", data["mhz"].strip())
    if not match:
        abort(400, "Enter MHz with up to six decimal places.")
    hz = int(match[1]) * 1_000_000 + int((match[2] or "").ljust(6, "0"))
    if not _LOW <= hz <= _HIGH:
        abort(400, "Enter a frequency between 24 and 1766 MHz.")
    if data["automatic"]:
        presets = bands.presets(country)
        preset = next((p for p in presets if p["low_hz"] <= hz <= p["high_hz"]
                       and (not p.get("channels_hz") or hz in p["channels_hz"])), None)
        step = round(preset["step_hz"]) if preset else 12500
        mode = preset["mode"].lower() if preset else "nfm"
    else:
        plan = _plan(country, data["preset"], hz)
        presets = plan["presets"]
        preset = next((p for p in presets if p["key"] == data["preset"]), None)
        step = data["step_hz"]
        validate_step(plan, step)
        mode = data["mode"]
        if mode not in ("am", "nfm", "wfm"):
            abort(400, "Choose an audio mode to preview tuning.")
    channels = preset.get("channels_hz", []) if preset else []
    number = data["channel"]
    if number:
        if not re.fullmatch(r"[1-9][0-9]?", number) or int(number) > len(channels):
            abort(400, "Choose a listed channel in a numbered preset.")
        hz = channels[int(number) - 1]
    offset = data["offset"]
    if abs(offset) > 100:
        abort(400, "Step up to 100 positions at a time.")
    for _ in range(abs(offset)):
        direction = 1 if offset > 0 else -1
        target = _step(presets, preset and preset["key"], hz, step, direction)
        if not preset and target == hz:
            target = _LOW if direction > 0 else _HIGH
        hz = target
    return dict(kind="tuningPreview", country=country, freq_hz=hz,
                title=preset["title"] if preset else "Free tuning",
                preset=preset["key"] if preset else "", edit=edit, mode=mode, step_hz=step,
                channel=channels.index(hz) + 1 if channels else None, channels=len(channels))


def bind(services):
    def target(call):
        run = call.request["runId"]
        if not 0 <= call.request["squelch"] <= 9:
            abort(400, "Choose squelch 0 to 9.")
        try:
            state = _service(services, False).status(run)
        except ValueError:
            abort(404, "Unknown listening session.")
        if state["mode"] not in ("am", "nfm"):
            abort(409, "Squelch applies to AM and narrow FM only.")
        return (f'listen:{run}:{state["freq_hz"]}:{state["mode"]}',)

    def gate(call):
        if call.subjects != target(call):
            abort(409, "The listening session changed.")
        data = call.request
        try:
            _service(services, False).set_squelch(data["runId"], data["squelch"])
        except ValueError as error:
            abort(409, str(error))
        return dict(runId=data["runId"], squelch=data["squelch"])

    gate.subjects = target
    gate.classify = lambda call: ({"WRITES"}, set())
    _preview.classify = lambda call: ({"READ"}, set())
    return {"listen.previewTuning": _preview, "listen.receive": receiver_start(services),
            "listen.gate": gate}
