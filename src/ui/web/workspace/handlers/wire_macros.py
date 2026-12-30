"""Play a saved macro on one board through the older page's ``/api/macros/run``.

Each step is read as it will be sent, with its inputs filled in, by the reading the command route
uses for that board. The worst step names the one command that may play the macro: a macro that
transmits, disrupts or changes the board goes only after the workspace review, which supplies the
route's ``confirm``.
"""

import json
from dataclasses import dataclass, replace

from flask import abort, current_app, make_response

from src.core.command_secrets import lines_without_secrets
from src.core.macro_recorder import (
    REMOVED_STEP_MESSAGE,
    Macro,
    has_removed_step,
    macro_danger,
    missing_variables,
    resolve_macro,
)

from ..kit.dispatch import fixed_view
from .macros import _macro, _mark
from .wire_broadcast_send import CHANGED_READING, qualifiers
from .wire_terminal import label

IDS = {(): "macros.play", ("lab-only",): "macros.playLab", ("illegal-tx",): "macros.playIllegal",
       "change": "macros.playChange"}
RANK = {(): 0, "change": 1, ("lab-only",): 2, ("illegal-tx",): 3}
STALE = ("This macro was changed after you checked it. Nothing was sent. Reload the list and "
         "check it again.")
UNKNOWN = ("The app cannot tell whether the macro started. Open History and look at Runs before "
           "you play it again.")


@dataclass(frozen=True)
class Plan:
    macro: Macro
    inputs: dict
    missing: list
    steps: list
    level: tuple | str


def _inputs(text):
    """The value of each name, from one ``NAME=value`` a line. A refusal names the line only,
    because a value can be a password."""
    values = {}
    for number, line in enumerate(text.split("\n") if text else [], 1):
        name, found, value = line.partition("=")
        if not found or not name or name in values:
            abort(400, description=f"Input {number} is not a new NAME=value line.")
        values[name] = value
    return values


def bind(services):
    def recorder():
        return current_app.extensions["cc_macros"]

    def board(call):
        port = call.request["port"]
        device = services.field.device_manager.get_device(port) if port else None
        if device is None or not services.subjects(replace(call, request={"port": port})):
            abort(400, description="Choose a board of this page.")
        link = services.field.device_manager.get_connection(port)
        if link is None or not link.is_connected:
            abort(409, description=f"Connect {port} first.")
        return device

    def plan(call):
        """What a play of this request would send, and the level it needs."""
        request = call.request
        device = board(call)
        found = _macro(request["id"])
        if found["entry"]["revision"] != request["revision"]:
            abort(409, description=STALE)
        macro = Macro.from_dict(found["macro"])
        inputs = _inputs(request["inputs"])
        filled = resolve_macro(macro, inputs)
        if has_removed_step(filled):
            abort(409, description=REMOVED_STEP_MESSAGE)
        shown, _ = lines_without_secrets([step.command for step in macro.steps])
        steps, worst = [], qualifiers(macro_danger(filled, device.firmware, device.relays))
        for number, (step, words) in enumerate(zip(filled.steps, shown), 1):
            read = current_app.extensions["cc_command_reading"](
                request["port"], step.command, asks=False)
            change = read.get("change", "")
            level = qualifiers(read["danger"]) or ("change" if change else ())
            worst = max(worst, level, key=RANK.__getitem__)
            steps.append({"n": number, "shown": words, "level": label(level), "change": change})
        return Plan(macro, inputs, missing_variables(macro, inputs), steps, worst)

    def reading(call):
        """Each step's class on this board and the command that may play them all. Sends
        nothing."""
        found = plan(call)
        # A step is read as it is sent, so nothing may play before every value is there.
        send = None if found.missing else {
            "id": IDS[found.level], "dangerClass": label(found.level)[:1],
            "qualifiers": label(found.level)[1:]}
        return {"kind": "macroReading", "port": call.request["port"], "name": found.macro.name,
                "steps": found.steps, "send": send, "missing": found.missing}

    def play(call):
        # First, so a stop that comes while the macro is read keeps it from starting.
        playback = recorder().admit()
        found = plan(call)
        if IDS[found.level] != call.command["id"]:
            abort(409, description=CHANGED_READING)
        body = {"id": call.request["id"], "port": call.request["port"],
                "variables": found.inputs, "speed": call.request["speed"]}
        if found.level:
            body["confirm"] = True
        response = fixed_view(current_app, "api_macros_run", "/api/macros/run",
                              body=json.dumps(body).encode(), playback=playback,
                              stopped=call.stopped)
        data = response.get_json(silent=True)
        if isinstance(data, dict):
            if response.status_code == 202:
                return {"kind": "macroStarted", "port": body["port"], "name": found.macro.name,
                        "steps": len(found.steps)}
            if data.get("needs_confirm"):
                abort(409, description=CHANGED_READING)
            if 400 <= response.status_code < 500 and isinstance(data.get("error"), str):
                abort(response.status_code, description=data["error"])
        abort(make_response({"error": UNKNOWN, "interrupted": True}, 503))

    def classify(call):
        level = label(plan(call).level)
        return set(level[:1]), set(level[1:])

    def subjects(call):
        request = call.request
        hub = current_app.config.get("cc_hub")
        number = hub.broadcast.connection(request["port"]) if hub is not None else 0
        if not number:
            return ()
        # The record keeps these, and a plain digest would let a reader test a guess at a value.
        return (f"macro:{request['id']}:{_mark(request['revision'])}",
                "inputs:" + _mark(request["inputs"]),
                "board:" + json.dumps({"port": request["port"],
                                       "firmware": board(call).firmware or "",
                                       "connection": number}, sort_keys=True))

    def review(call):
        found = plan(call)
        lines = [f"Plays “{found.macro.name}” on {call.request['port']} at "
                 f"{call.request['speed']:g} times the recorded speed."]
        lines += [f"{step['n']}. {step['shown']} · {' · '.join(step['level'])}"
                  for step in found.steps]
        return "\n".join(lines)

    reading.classify = lambda call: ({"READ"}, set())
    play.classify, play.subjects, play.review = classify, subjects, review
    play.classification_error = CHANGED_READING
    play.follows_safety = True
    return {"macros.reading": reading, **dict.fromkeys(IDS.values(), play)}
