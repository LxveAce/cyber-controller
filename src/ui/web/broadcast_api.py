"""The routes for one intent sent to every capable board at once.

``GET /api/broadcast/intents`` lists every intent with what each connected board would be sent
and why a board would be left out. ``POST /api/broadcast/intent`` sends one, if what would be
sent is still what the person was shown.

The broadcast engine of the device layer translates an intent into each board's own lines and
writes them, each board's on the connection its plan was made on. It is the only way these
routes reach a board.

Each STOP ALL records the original boards and their outcomes, including skipped boards. The
STOP ALL that names no board also asks this app's own work to stop: its network scans, with the
scan service's own stop, then its field services and a macro being played. The receipt says
which were asked, not that they have stopped. No board's send waits for them: they are asked
without waiting, and what was asked is written to the activity log only after the boards' send.

The device layer (the hub) is built by the web runtime after the app, and a window that did not
build it has none. Every route asks for it when it is called and says so when there is none.
"""
from __future__ import annotations

import logging
import threading
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from typing import Any, Callable

from flask import jsonify, request, session

from src.core import safety
from src.core.broadcast import (
    AT_GATE,
    BROADCAST_ACTIONS,
    BroadcastPlan,
    BroadcastResult,
    BroadcastVerb,
    ConcreteCommand,
)
from src.core.device_manager import Origin, SendRefused, as_shown, gates_refusal
from src.core.stop_order import STOP_ALL, StopOrder, StopsUnderWay
from src.ui.web import field_wiring

log = logging.getLogger(__name__)

MAX_PORTS = 64
INTENTS = {verb.value: verb for verb in BROADCAST_ACTIONS}

NO_HUB = "The device layer is not running in this window."
VERB = "verb must be one of: " + ", ".join(INTENTS)
SIGNATURE = "signature is required: the one the list of intents gave"
CHANGED = ("What would be sent changed since you looked: a board came or went, or its firmware "
           "changed. Nothing was sent. Look again.")
#: A board whose connection is not the one a review saw: it is left out of the send.
CHANGED_KIND = "changed_since_review"
CHANGED_BOARD = "This board changed after the review. Nothing was sent to it."
NONE_READY = "No connected board can do this. Nothing was sent."
ASK = "This intent transmits. Confirm authorized use to send it."
ALREADY_STOPPING = "STOP ALL is already being sent to {port}."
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


def also_checked(data: dict, ports: list[str]) -> list[str] | None:
    """The boards a send's ``checked`` names besides *ports*: boards the person checked that a
    review left out of the send because they changed since. They get nothing, and one of them
    at its gate stops the whole send all the same. ``[]`` when there is no ``checked``, and
    ``None`` when it is not a list of at most ``MAX_PORTS`` port names."""
    checked = data.get("checked")
    if checked is None:
        return []
    if not isinstance(checked, list) or len(checked) > MAX_PORTS or not all(
            isinstance(port, str) and port for port in checked):
        return None
    return [port for port in dict.fromkeys(checked) if port not in ports]


CHECKED = f"checked must be a list of at most {MAX_PORTS} port names"


def send_wrong(data: dict, known_ports: Callable[[list[str]], set[str]]) -> str:
    """What is wrong with the fields of a request to send an intent, or ``""``. Every intent
    but STOP ALL is sent only with the signature of the plan the person was shown. STOP ALL is
    not refused for a board it names twice."""
    verb = data.get("verb")
    if not isinstance(verb, str) or verb not in INTENTS:
        return VERB
    stop = INTENTS[verb] is BroadcastVerb.STOP_ALL
    if "ports" in data:
        wrong = ports_wrong(data["ports"], known_ports, once=not stop)
        if wrong:
            return wrong
    if not stop and not isinstance(data.get("signature"), str):
        return SIGNATURE
    if also_checked(data, []) is None:
        return CHECKED
    return ""


class FirstWrite:
    """Check every attempt until a driver confirms a write. A refusal binds the batch."""

    def __init__(self, ports, gate_body, rest):
        self.ports = tuple(dict.fromkeys(ports))
        self.gate_body = gate_body
        self.rest = rest
        self.lock = threading.Lock()
        self.written = False
        self.refusal = None

    def confirm_write(self):
        with self.lock:
            self.written = True

    def __call__(self):
        with self.lock:
            if not self.written and not self.refusal:
                gated = [(p, gate) for p in self.ports if (gate := self.gate_body(p)) is not None]
                if gated:
                    self.refusal = {
                        "error": gates_refusal(gated, self.rest), "gated": True,
                        "ports": [p for p, _ in gated], "gates": [gate for _, gate in gated],
                    }
            if self.refusal:
                # A different recipient may still be writing or have an uncertain receipt.
                gates = list(zip(self.refusal["ports"], self.refusal["gates"]))
                raise SendRefused(gates_refusal(gates, "this board"))
            return self.confirm_write


def reached(board: ConcreteCommand, result: BroadcastResult) -> tuple[str, ...]:
    """The lines of *board* that went to it or may have: the ones the app saw written, or every
    one when it cannot tell."""
    lines = board.lines if result.lines is None else result.lines
    return lines if result.status == "unknown" else lines[:result.written]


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
    shown = tuple(map(as_shown, board.lines if result.lines is None else result.lines))
    held = {"command": shown[:result.written]}
    if result.status == "unknown":
        held["not_known"] = shown[result.written:]
    return held


def _dispatched(engine: Any, plan: BroadcastPlan,
                boards: list[ConcreteCommand]) -> list[BroadcastResult]:
    """Each board of *plan* as *engine* sent it, in the plan's order. Only *boards* are handed
    to it: any other board of the plan is said to be stopped by another request already. When
    the engine fails, some boards may have been written to already, so every board it was
    handed is not known."""
    try:
        results = (engine.dispatch(replace(plan, concrete=boards), confirmed=True,
                                   origin=Origin.BROADCAST) if boards else [])
    except Exception as failure:  # noqa: BLE001 - every board written to gives an account
        log.warning("intent %s failed in the app (%s), boards not known: %d",
                    plan.action.verb.value, type(failure).__name__, len(boards))
        results = []
    sent = {result.port: result for result in results}
    attempted = {board.port for board in boards}
    ordered = []
    for board in plan.concrete:
        if board.port not in attempted:
            status, detail = "already_stopping", ALREADY_STOPPING
        elif board.port not in sent:
            status, detail = "unknown", NOT_SEEN
        else:
            ordered.append(sent[board.port])
            continue
        ordered.append(BroadcastResult(board.port, board.firmware, board.command, status,
                                       detail.format(port=board.port), 0, len(board.lines)))
    return ordered


def left_out(plan: BroadcastPlan) -> list[dict]:
    """The boards *plan* leaves out, each with why in the core's words and the kind of that
    reason, which a page keeps apart."""
    return [{"port": port, "firmware": firmware, "reason": reason,
             "kind": plan.kinds.get(port, "")}
            for port, firmware, reason in plan.skipped]


def _sent(plan: BroadcastPlan, results: list[BroadcastResult],
          owed_stops: list[dict] | None = None) -> dict:
    """What became of *plan*, with each board's account in *results*. *sent* counts the boards
    every line went to; *held* those whose STOP ALL a gate in doubt held back, with nothing
    written; *failed* those a line was refused or not written for any other reason.

    A board's account names the *kind* of reason no line went, where the core gives one. Of
    the firmware whose STOP ALL lines were picked it says *firmware_chosen* when a person chose
    it and *firmware_unproven* when the board's connection had not proved it, whatever became
    of the lines."""
    counts = Counter(result.status for result in results)
    return {
        "verb": plan.action.verb.value, "label": plan.action.label,
        "sent": counts["sent"], "held": counts["held"], "failed": counts["failed"],
        **({"owed": counts["owed"]} if counts["owed"] else {}),
        **({"owed_stops": owed_stops} if owed_stops else {}),
        "unknown": counts["unknown"],
        "already_stopping": counts["already_stopping"],
        "skipped": len(plan.skipped) + counts["skipped"],
        "results": [{"port": result.port, "firmware": result.firmware,
                     "lines": list(map(as_shown, board.lines if result.lines is None
                                       else result.lines)),
                     "status": result.status, "written": result.written, "of": result.of,
                     "detail": result.detail,
                     **({"owed_id": result.owed_id} if result.owed_id is not None else {}),
                     **({"said": result.said} if result.said is not None else {}),
                     **({"kind": result.kind} if result.kind else {}),
                     **({"firmware_chosen": True} if result.chosen else {}),
                     **({"firmware_unproven": True} if result.unidentified else {})}
                    for board, result in zip(plan.concrete, results)],
        "skipped_boards": left_out(plan),
    }


def _intent(plan: BroadcastPlan) -> dict:
    """*plan* as the list of intents gives it. *ready* counts the boards it goes to as things
    stand, and *held* the boards of STOP ALL that a gate in doubt holds back, named in
    *held_ports*. *skipped_boards* are the boards it leaves out, each with the kind of its
    reason, as the answer to a send gives them: a page says before a send which board would
    get nothing, and why."""
    held = [board.port for board in plan.concrete if board.doubt]
    return {"verb": plan.action.verb.value, "label": plan.action.label,
            "category": plan.action.category.value, "description": plan.action.description,
            "ready": len(plan.concrete) - len(held), "held": len(held), "held_ports": held,
            "plan": plan.to_dict(), "skipped_boards": left_out(plan),
            "signature": plan.signature}


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             body: Callable[[], dict], audit_command: Callable[..., None],
             limited: Callable[[], bool], known_ports: Callable[[list[str]], set[str]],
             load_settings: Callable[[], dict], confirmed: Callable[[dict], bool],
             confirm_body: Callable[[str, str, str], dict],
             gate_body: Callable[[str], dict | None],
             stop_order: StopOrder, admit: Callable[[], field_wiring.Stopped],
             stop_scans: Callable[[], list[str]] = list,
             stop_work: Callable[[], dict] = dict,
             record_stops: Callable[[dict], None] = lambda said: None) -> None:
    """*hub* gives the device layer, or ``None``. *audit_command* records what went to a board,
    without a password in it. *limited* says whether a request is over the limit that typed
    commands share, and *known_ports* which of the ports named the app knows. *confirmed*
    reads the consent of a request and *confirm_body* says what is asked, as every web send
    does. *gate_body* is what a board at its Dead Man's Switch prompt has said, as every
    refusal at a gate gives it. *stop_order* is where a stop of the checked boards takes its
    place, and *admit* gives a request its own as it arrives. *stop_scans* asks this app's
    network scans to stop and gives the IDs of those it asked: STOP ALL calls it before anything
    else, boards or none.
    *stop_work* then asks the rest of this app's own work to stop without waiting for any of it
    and gives what the receipt says of it. Neither writes the activity log: *record_stops* is
    given what the receipt says of the app's work once the boards were sent their stop, or
    refused, and records it. The log's file lock and its flush to disk never hold up a board."""
    stopping = StopsUnderWay(stop_order, STOP_ALL)
    hooked: set[int] = set()

    def scans_stopped() -> dict:
        """What STOP ALL says of the network scans: nothing when none was running, and
        ``None`` when the app could not ask them."""
        try:
            stopped = list(stop_scans())
        except Exception:  # noqa: BLE001 - the boards are still stopped whatever this did
            log.exception("STOP ALL could not ask the network scans to stop")
            return {"scans_stopped": None}
        return {"scans_stopped": stopped} if stopped else {}

    def app_stopped() -> dict:
        """What STOP ALL says of this app's own work: the network scans, then the rest."""
        said = scans_stopped()
        try:
            said.update(stop_work())
        except Exception:  # noqa: BLE001 - the boards are still stopped whatever this did
            log.exception("STOP ALL could not ask this app's work to stop")
            said.update(field_stopped=None, macro_stopped=None)
        return said

    def note_app_stops(said: dict) -> None:
        try:
            record_stops(said)
        except Exception:  # noqa: BLE001 - the receipt already says what was asked
            log.exception("STOP ALL could not record what it asked this app's work to do")

    def owed_rows(found) -> list[dict]:
        return [{key: value for key, value in row.items() if key != "lines"}
                for row in found.dm.owed_stops()]

    def hook_owed(found) -> None:
        if id(found.dm) in hooked:
            return
        hooked.add(id(found.dm))

        def changed(stop: dict) -> None:
            audit = stop.get("audit", {})
            headers = {"X-Forwarded-For": audit.get("forwarded", "")}
            with app.test_request_context(
                    "/api/broadcast/intent", headers=headers,
                    environ_base={"REMOTE_ADDR": audit.get("remote", "127.0.0.1")}):
                details = {"user": audit.get("user"), "port": stop["port"],
                           "firmware": stop["firmware"], "status": stop["state"],
                           "firmware_chosen": stop["firmware_chosen"],
                           "firmware_unproven": stop["firmware_unproven"],
                           "owed_id": stop["owed_id"], "stop_confirmed": False,
                           "detail": stop["detail"], "written": stop.get("written", 0),
                           "of": stop.get("of", len(stop["lines"]))}
                if stop["state"] == "owed":
                    audit_command("stop_all_owed", (), **details)
                elif stop["state"] == "sent":
                    audit_command("stop_all_owed_sent", (), **details)
                elif stop["state"] == "withdrawn":
                    audit_command("stop_all_owed_withdrawn", (), **details)
                elif stop["state"] in ("not_sent", "unknown"):
                    audit_command("stop_all_owed_not_sent", (), **details)
                if stop["state"] in ("sent", "unknown") or stop.get("written", 0):
                    audit_command("broadcast_intent", stop["lines"][:stop.get("written", 0)],
                                  user=audit.get("user"), port=stop["port"],
                                  verb=BroadcastVerb.STOP_ALL.value, label="STOP ALL",
                                  status=stop["state"], written=stop.get("written", 0),
                                  of=len(stop["lines"]), boards=1)

        found.dm.set_owed_stop_changed(changed)

    def stop_outcomes(bus, plan: BroadcastPlan, results: list[BroadcastResult]) -> list[dict]:
        """Include boards without command records and publish the skips from planning."""
        outcomes = []
        for result in results:
            confidence = plan.confidence[result.port]
            if result.picked:
                confidence = {"firmware_chosen": result.chosen,
                              "firmware_unproven": result.unidentified}
            outcomes.append({"port": result.port, "firmware": result.firmware,
                             "status": result.status, "kind": result.kind,
                             "written": result.written, "of": result.of,
                             "stop_confirmed": False, **confidence,
                             **({"owed_id": result.owed_id}
                                if result.owed_id is not None else {})})
        for port, firmware, reason in plan.skipped:
            bus.publish("action.executed", {
                "port": port, "firmware": firmware, "command": "", "status": "skipped",
                "detail": reason, "source": "broadcast"})
            outcomes.append({"port": port, "firmware": firmware, "status": "skipped",
                             "kind": plan.kinds[port], "written": 0, "of": 0,
                             "stop_confirmed": False, **plan.confidence[port]})
        return outcomes

    def record_intent(bus, plan: BroadcastPlan, results: list[BroadcastResult]) -> None:
        written_to = [(board, result) for board, result in zip(plan.concrete, results)
                      if reached(board, result)]
        stop = plan.action.verb is BroadcastVerb.STOP_ALL
        if stop and not written_to:
            outcomes = stop_outcomes(bus, plan, results)
            already = sum(result.status == "already_stopping" for result in results)
            audit_command("stop_all_not_sent", (), user=session.get("user"), boards=len(outcomes),
                          ports=", ".join(row["port"] for row in outcomes),
                          **({"outcomes": outcomes} if outcomes else {}),
                          **({"already_stopping": already} if already else {}))
            return

        # A mixed stop keeps its full account on the first write without counting extra writes.
        mixed = stop and len(written_to) < len(results) + len(plan.skipped)
        for index, (board, result) in enumerate(written_to):
            details = recorded(board, result)
            if mixed and index == 0:
                details["outcomes"] = stop_outcomes(bus, plan, results)
            audit_command("broadcast_intent", **details,
                          user=session.get("user"), port=board.port,
                          verb=plan.action.verb.value, label=plan.action.label,
                          offensive=transmits(board, result), status=result.status,
                          written=result.written, of=result.of, boards=len(written_to),
                          **({"firmware_unproven": True} if result.unproven else {}))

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

    field_wiring.admitted_on_arrival(app, "api_broadcast_intent", "stopped", admit)

    @app.route("/api/broadcast/intent", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_broadcast_intent(*, stopped=field_wiring.not_admitted):
        data = body()
        # STOP ALL must remain available even when the rate limit is exhausted.
        stop = data.get("verb") == BroadcastVerb.STOP_ALL.value
        if not stop and limited():
            return jsonify({"error": "rate limited"}), 429
        # Only the global STOP ALL, which names no board, stops this app's own work. A stop of
        # the checked boards leaves it, and its receipt says nothing of it.
        if not (stop and data.get("ports") is None):
            return sent_intent(data, stop, {}, stopped)
        app_work = app_stopped()
        try:
            return sent_intent(data, stop, app_work, stopped)
        finally:
            note_app_stops(app_work)

    def sent_intent(data: dict, stop: bool, app_work: dict, stopped: field_wiring.Stopped):
        """Send the intent of *data* and answer with its receipt, *app_work* in it. A board that
        was *stopped* since an action was asked for gets none of its lines."""
        wrong = send_wrong(data, known_ports)
        if wrong:
            return jsonify({"error": wrong, **app_work}), 400
        if stop and data.get("ports") is not None:
            # Before the plan and before a stop already under way answers for this one. STOP ALL
            # took its place when the app's own work was stopped.
            stop_order.ask(data["ports"])
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB, **app_work}), 503
        hook_owed(found)
        # Rebuild the plan for this request. It binds each send to a specific connection.
        plan = found.broadcast.plan(INTENTS[data["verb"]], data.get("ports"))
        if stop:
            plan.audit = {"user": session.get("user", ""),
                          "remote": request.remote_addr or "127.0.0.1",
                          "forwarded": request.headers.get("X-Forwarded-For", "")}
        gated = [port for port, _firmware, why in plan.skipped if why == AT_GATE]
        if not stop:
            # A checked board left out of the send since its review stops it at its gate too.
            gated += [port for port in also_checked(data, gated) if gate_body(port) is not None]
        if gated and not stop:
            gates = list(map(gate_body, gated))
            return jsonify({
                "error": gates_refusal(list(zip(gated, gates)), "any board"),
                "gated": True, "ports": gated, "gates": gates}), 409
        if not stop and plan.signature != data["signature"]:
            return jsonify({"error": CHANGED}), 409
        if not plan.concrete:
            if stop:
                record_intent(found.bus, plan, [])
            response = {"error": NONE_READY, "skipped": left_out(plan), **app_work}
            if stop and (owed := owed_rows(found)):
                response["owed_stops"] = owed
            return jsonify(response), 409
        danger = plan.worst_danger
        if safety.confirmation_required(danger, load_settings()) and not confirmed(data):
            return jsonify({**confirm_body(danger, plan.to_send, ASK), **app_work}), 403
        if not stop:
            ports = [board.port for board in plan.concrete]
            ports.extend(port for port, _, _ in plan.skipped)
            first = FirstWrite(ports + also_checked(data, ports), gate_body, "any board")
            plan.before_write = first
        plan.admission = stopped
        # Concurrent stops on the same port get an immediate reply.
        boards = {board.port: board.binding for board in plan.concrete}
        with stopping.claim(boards) if stop else nullcontext(boards) as mine:
            results = _dispatched(found.broadcast, plan,
                                  [board for board in plan.concrete if board.port in mine])
        if not stop and first.refusal and not any(
                result.written or result.status == "unknown" for result in results):
            return jsonify(first.refusal), 409
        record_intent(found.bus, plan, results)
        return jsonify({**_sent(plan, results, owed_rows(found) if stop else []), **app_work})

    @app.route("/api/broadcast/owed/withdraw", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_broadcast_owed_withdraw():
        data = body()
        wrong = ports_wrong([data.get("port")], known_ports)
        if wrong:
            return jsonify({"error": wrong}), 400
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        hook_owed(found)
        ended = found.dm.withdraw_owed_stop(data["port"], data.get("owed_id"))
        if ended is None:
            return jsonify({"error": "This STOP ALL is no longer waiting.",
                            "owed_stops": owed_rows(found)}), 409
        return jsonify({"stop": {key: value for key, value in ended.items() if key != "lines"},
                        "owed_stops": owed_rows(found)})
