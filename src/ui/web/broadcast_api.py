"""The routes for one intent sent to every capable board at once.

``GET /api/broadcast/intents`` lists every intent with what each connected board would be sent
and why a board would be left out. ``POST /api/broadcast/intent`` sends one, if what would be
sent is still what the person was shown.

The broadcast engine of the device layer translates an intent into each board's own lines and
writes them, each board's on the connection its plan was made on. It is the only way these
routes reach a board.

The device layer (the hub) is built by the web runtime after the app, and a window that did not
build it has none. Every route asks for it when it is called and says so when there is none.
"""
from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from typing import Any, Callable

from flask import jsonify, request, session

from src.core import safety
from src.core.action_resolver import AskedWords
from src.core.broadcast import (
    AT_GATE,
    BROADCAST_ACTIONS,
    BroadcastPlan,
    BroadcastResult,
    BroadcastVerb,
    ConcreteCommand,
)
from src.core.device_manager import Origin, as_shown, stop_held

log = logging.getLogger(__name__)

#: The most boards a request names.
MAX_PORTS = 64
#: The intents a request may name, by their verb.
INTENTS = {verb.value: verb for verb in BROADCAST_ACTIONS}

NO_HUB = "The device layer is not running in this window."
VERB = "verb must be one of: " + ", ".join(INTENTS)
SIGNATURE = "signature is required: the one the list of intents gave"
CHANGED = ("What would be sent changed since you looked: a board came or went, or its firmware "
           "changed. Nothing was sent. Look again.")
NONE_READY = "No connected board can do this. Nothing was sent."
ASK = "This intent transmits. Confirm authorized use to send it."
#: A board's account when another request's STOP ALL is being sent to it now.
ALREADY_STOPPING = "STOP ALL is already being sent to {port}."
#: What is wrong with ``anyway``: the ports a person says to send STOP ALL to anyway, at a
#: gate the app is not sure of.
ANYWAY = ("anyway must be a list of the ports to send STOP ALL to anyway, and only STOP ALL "
          "takes it")
#: A board's account when the broadcast failed in the app before it gave one.
NOT_SEEN = ("The app failed while sending this intent. It cannot tell which commands reached "
            "{port}.")


def ports_wrong(ports: Any, known_ports: Callable[[list[str]], set[str]], *,
                once: bool = True) -> str:
    """What is wrong with *ports* as the boards an intent is for, or ``""``. A name given twice
    is wrong when *once*, and is otherwise taken once. The names are asked about together."""
    if not isinstance(ports, list) or not ports or not all(
            isinstance(port, str) and port for port in ports):
        return "ports must be a list of port names"
    if len(ports) > MAX_PORTS:
        return f"ports names more than {MAX_PORTS} boards"
    twice = next((port for port, times in Counter(ports).items() if times > 1), None)
    if once and twice is not None:
        return f"ports names {twice} more than once"
    names = list(dict.fromkeys(ports))
    known = known_ports(names)
    unknown = next((port for port in names if port not in known), None)
    if unknown is not None:
        return f"ports names a port the app does not know: {unknown}"
    return ""


def send_wrong(data: dict, known_ports: Callable[[list[str]], set[str]]) -> str:
    """What is wrong with the fields of a request to send an intent, or ``""``. Every intent
    but STOP ALL is sent only with the signature of the plan the person was shown. STOP ALL is
    not refused for a board it names twice, and only STOP ALL takes ``anyway``."""
    verb = data.get("verb")
    if not isinstance(verb, str) or verb not in INTENTS:
        return VERB
    stop = INTENTS[verb] is BroadcastVerb.STOP_ALL
    if "ports" in data:
        wrong = ports_wrong(data["ports"], known_ports, once=not stop)
        if wrong:
            return wrong
    if "anyway" in data and (not stop or ports_wrong(data["anyway"], known_ports, once=False)):
        return ANYWAY
    if not stop and not isinstance(data.get("signature"), str):
        return SIGNATURE
    return ""


def reached(board: ConcreteCommand, result: BroadcastResult) -> tuple[str, ...]:
    """The lines of *board* that went to it or may have: the ones the app saw written, or every
    one when it cannot tell."""
    return board.lines if result.status == "unknown" else board.lines[:result.written]


def transmits(board: ConcreteCommand, result: BroadcastResult) -> bool:
    """Whether what went to *board*, or may have, transmits. Once its last line did, that is the
    danger of its plan. Before it, each line is read as a command typed to the board is."""
    lines = reached(board, result)
    if len(lines) == len(board.lines):
        return bool(board.danger)
    return any(safety.command_danger(line, board.firmware) for line in lines)


def recorded(board: ConcreteCommand, result: BroadcastResult) -> dict:
    """What the record of *board* holds of its lines: those the app saw go as its command and,
    when the app cannot tell, the rest apart as not known. A line of presses is the key."""
    shown = tuple(map(as_shown, board.lines))
    held = {"command": shown[:result.written]}
    if result.status == "unknown":
        held["not_known"] = shown[result.written:]
    return held


def _dispatched(engine: Any, plan: BroadcastPlan, boards: list[ConcreteCommand],
                anyway: list[str]) -> list[BroadcastResult]:
    """Each board of *plan* as *engine* sent it, in the plan's order, STOP ALL sent *anyway*
    to those ports. Only *boards* are handed to it: any other board of the plan is said to be
    stopped by another request already. When the engine fails, some boards may have been
    written to already, so every board it was handed is not known."""
    try:
        results = (engine.dispatch(replace(plan, concrete=boards), confirmed=True,
                                   origin=Origin.PERSON, anyway=anyway) if boards else [])
    except Exception as failure:  # noqa: BLE001 - every board written to gives an account
        log.warning("intent %s failed in the app (%s), boards not known: %d",
                    plan.action.verb.value, type(failure).__name__, len(boards))
        results = [BroadcastResult(board.port, board.firmware, board.command, "unknown",
                                   NOT_SEEN.format(port=board.port), 0, len(board.lines))
                   for board in boards]
    sent = dict(zip((board.port for board in boards), results))
    return [sent.get(board.port) or BroadcastResult(
                board.port, board.firmware, board.command, "already_stopping",
                ALREADY_STOPPING.format(port=board.port), 0, len(board.lines))
            for board in plan.concrete]


def _sent(plan: BroadcastPlan, results: list[BroadcastResult]) -> dict:
    """What became of *plan*, with each board's account in *results*. *sent* counts the boards
    every line went to; *held* those whose STOP ALL a gate in doubt held back, with nothing
    written; *failed* those a line was refused or not written for any other reason."""
    counts = Counter(result.status for result in results)
    return {
        "verb": plan.action.verb.value, "label": plan.action.label,
        "sent": counts["sent"], "held": counts["held"], "failed": counts["failed"],
        "unknown": counts["unknown"],
        "already_stopping": counts["already_stopping"],
        "skipped": len(plan.skipped) + counts["skipped"],
        "results": [{"port": result.port, "firmware": result.firmware,
                     "lines": list(map(as_shown, board.lines)),
                     "status": result.status, "written": result.written, "of": result.of,
                     "detail": result.detail}
                    for board, result in zip(plan.concrete, results)],
        "skipped_boards": plan.to_dict()["skipped"],
    }


def _asked(port: str) -> tuple[str, str, str]:
    """The question a yes to send STOP ALL anyway to *port* answers."""
    return ("gate", port, BroadcastVerb.STOP_ALL.value)


def _intent(plan: BroadcastPlan) -> dict:
    """*plan* as the list of intents gives it. *ready* counts the boards it goes to as things
    stand, and *held* the boards of STOP ALL that a gate in doubt holds back until a person
    says to send it anyway."""
    held = sum(1 for board in plan.concrete if board.doubt)
    return {"verb": plan.action.verb.value, "label": plan.action.label,
            "category": plan.action.category.value, "description": plan.action.description,
            "ready": len(plan.concrete) - held, "held": held, "plan": plan.to_dict(),
            "signature": plan.signature}


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             body: Callable[[], dict], audit_command: Callable[..., None],
             limited: Callable[[], bool], known_ports: Callable[[list[str]], set[str]],
             load_settings: Callable[[], dict], confirmed: Callable[[dict], bool],
             confirm_body: Callable[[str, str, str], dict],
             gate_body: Callable[[str], dict | None]) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in. *hub* gives the
    device layer, or ``None``. *audit_command* records what went to a board, without a password
    in it. *limited* says whether a request is over the limit that typed commands share, and
    *known_ports* which of the ports named the app knows. *confirmed* reads the consent of a
    request and *confirm_body* says what is asked, as every web send does. *gate_body* is what
    a board at its Dead Man's Switch prompt has said, as every refusal at a gate gives it."""
    #: The ports a STOP ALL is being sent to now, by any request.
    stopping: set[str] = set()
    stopping_lock = threading.Lock()
    #: What each board held back at a gate in doubt was told last, for a person's yes to it.
    asked = AskedWords()

    @contextmanager
    def first_stops(plan: BroadcastPlan) -> Iterator[list[ConcreteCommand]]:
        """The boards of the STOP ALL *plan* that no other STOP ALL is being sent to now. They
        are held as being stopped until the block ends, however it ends."""
        with stopping_lock:
            mine = [board for board in plan.concrete if board.port not in stopping]
            stopping.update(board.port for board in mine)
        try:
            yield mine
        finally:
            with stopping_lock:
                stopping.difference_update(board.port for board in mine)

    @app.route("/api/broadcast/intents")
    @requires_auth
    def api_broadcast_intents():
        named = request.args.get("ports")
        ports = None if named is None else [port.strip() for port in named.split(",")]
        if ports is not None:
            wrong = ports_wrong(ports, known_ports)
            if wrong:
                return jsonify({"error": wrong}), 400
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        return jsonify([_intent(found.broadcast.plan(verb, ports)) for verb in BROADCAST_ACTIONS])

    @app.route("/api/broadcast/intent", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_broadcast_intent():
        data = body()
        # A stop always goes, however many requests came before it.
        stop = data.get("verb") == BroadcastVerb.STOP_ALL.value
        if not stop and limited():
            return jsonify({"error": "rate limited"}), 429
        wrong = send_wrong(data, known_ports)
        if wrong:
            return jsonify({"error": wrong}), 400
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        # Made again for this request: the lines go only to the connections it was made on.
        plan = found.broadcast.plan(INTENTS[data["verb"]], data.get("ports"))
        gated = [port for port, _firmware, why in plan.skipped if why == AT_GATE]
        if gated and not stop:
            return jsonify({
                "error": f"{', '.join(gated)} is waiting at its Dead Man's Switch prompt. "
                         "Nothing was sent to any board. Unlock it or leave it out.",
                "gated": True, "ports": gated, "gates": list(map(gate_body, gated))}), 409
        if not stop and plan.signature != data["signature"]:
            return jsonify({"error": CHANGED}), 409
        if not plan.concrete:
            return jsonify({"error": NONE_READY, "skipped": plan.to_dict()["skipped"]}), 409
        danger = plan.worst_danger
        if safety.confirmation_required(danger, load_settings()) and not confirmed(data):
            return jsonify(confirm_body(danger, plan.to_send, ASK)), 403
        # A yes counts only for the words this route last gave for that board, and only once.
        anyway = [board.port for board in plan.concrete if board.doubt
                  and board.port in data.get("anyway", ())
                  and asked.take(_asked(board.port),
                                 stop_held(board.port, board.doubt, len(board.lines)))]
        # One STOP ALL at a time goes to a port. Another request's is answered at once.
        with first_stops(plan) if stop else nullcontext(plan.concrete) as boards:
            results = _dispatched(found.broadcast, plan, boards, anyway)
        for result in results:
            if result.status == "held":
                asked.ask(_asked(result.port), result.detail)
        written_to = [(board, result) for board, result in zip(plan.concrete, results)
                      if reached(board, result)]
        for board, result in written_to:
            audit_command("broadcast_intent", **recorded(board, result),
                          user=session.get("user"), port=board.port,
                          verb=plan.action.verb.value, label=plan.action.label,
                          offensive=transmits(board, result), status=result.status,
                          written=result.written, of=result.of, boards=len(written_to))
        return jsonify(_sent(plan, results))
