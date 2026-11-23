"""The routes for what a board can do to a target that it or another board found.

``GET /api/targets/actions`` lists, for one target of the pool, each connected board's actions
with every line it would write and the danger of the whole. ``POST /api/targets/action`` runs
one of them, if its lines are still the ones the person was shown.

A run is held to what ``/api/command`` is held to: a signed-in session, the request token, the
limit on requests, a port the app knows, the board's Dead Man's Switch prompt and the consent
the Safety settings ask for, given as a literal true. The core's run makes every check before
anything is written, and writes each line bound to the connection the run began on, so it is
the only way these routes reach a board. A run is never tried again here: a line that may have
reached the board is said to be not known.

A target action is not put into a macro being recorded. Its lines carry the number a board gave
the target in its last scan, which is right only until the next one.

The device layer (the hub) is built by the web runtime after the app, and a window that did not
build it has none. Every route asks for it when it is called and says so when there is none.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify, request, session

from src.core import safety
from src.core.action_resolver import ActionRun, OfferedAction, PortActions, run_target_action
from src.core.device_manager import Origin

#: The longest target key taken. A key is a kind and an address, and far shorter.
MAX_KEY = 300
#: The most lines a run is asked with. No action has more than two.
MAX_LINES = 8

NO_HUB = "The device layer is not running in this window."
NO_RESOLVER = "Target actions could not be loaded in this run. The log says why."
GONE = "That target is no longer in the list. Scan again."
NO_BOARD = "No board is connected."
NO_ACTION = "No connected board has an action for this kind of target."
ASK = "This action transmits. Confirm authorized use to run it."

#: The answer to a run that the core did not start, by its outcome.
NOT_STARTED = {"missing": 404, "changed": 409, "busy": 409}
#: A run that stopped part way, or at a line the app cannot tell reached the board.
CUT_SHORT = ("partly", "unknown")


def as_one(lines) -> str:
    """The lines of an action as one command, the way the consent words show them."""
    return " ; ".join(lines)


def key_wrong(key: Any) -> str:
    """What is wrong with *key* as the key of a target, or ``""``."""
    if not isinstance(key, str) or not key:
        return "target is required"
    if len(key) > MAX_KEY:
        return f"target is longer than {MAX_KEY} characters"
    return ""


def run_wrong(data: dict, max_line: int) -> str:
    """What is wrong with the fields of a request to run an action, or ``""``. *max_line* is
    the longest command the app sends."""
    wrong = key_wrong(data.get("target"))
    if wrong:
        return wrong
    for field in ("port", "action"):
        if not isinstance(data.get(field), str) or not data[field]:
            return f"{field} is required"
    lines = data.get("lines")
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        return "lines must be a list of the commands that were shown"
    if len(lines) > MAX_LINES:
        return f"lines has more than {MAX_LINES} commands"
    if any(len(line) > max_line for line in lines):
        return f"lines has a command longer than {max_line} characters"
    return ""


def _action(action: OfferedAction) -> dict:
    return {
        "name": action.name,
        "category": action.category.value,
        "description": action.description,
        "lines": list(action.lines),
        "danger": action.danger,
        # The words a person is asked with before a dangerous action is run.
        "label": safety.lab_only_warning_text(as_one(action.lines), action.danger)
        if action.danger else "",
        "needs_argument": action.needs_argument,
        "uses_index": action.uses_index,
    }


def _board(offer: PortActions) -> dict:
    return {"port": offer.port, "firmware": offer.firmware,
            "actions": [_action(action) for action in offer.actions]}


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             body: Callable[[], dict], audit_command: Callable[..., None],
             limited: Callable[[], bool],
             known_port: Callable[[str], bool], busy: Callable[[str], bool],
             load_settings: Callable[[], dict], confirmed: Callable[[dict], bool],
             confirm_body: Callable[[str, str, str], dict],
             gated: Callable[[str], tuple[int, dict]], max_line: int) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in. *hub* gives the
    device layer, or ``None``. *audit_command* records what went to a board, without a password
    in it. *busy* says whether a flash holds a port. *confirmed* reads the consent of a request,
    *confirm_body* says what is asked, and *gated* answers for a board at its Dead Man's Switch
    prompt, as every web send does."""

    def layer():
        """The device layer, or the answer that says why there is none to act with."""
        found = hub()
        if found is None:
            return None, (jsonify({"error": NO_HUB}), 503)
        if found.action_resolver is None:
            return None, (jsonify({"error": NO_RESOLVER}), 503)
        return found, None

    @app.route("/api/targets/actions")
    @requires_auth
    def api_target_actions():
        key = request.args.get("target", "")
        wrong = key_wrong(key)
        if wrong:
            return jsonify({"error": wrong}), 400
        found, refusal = layer()
        if refusal:
            return refusal
        target = found.pool.get(key)
        if target is None:
            return jsonify({"error": GONE}), 404
        offers = found.action_resolver.offers(target)
        none = "" if offers else NO_ACTION if found.dm.list_connected() else NO_BOARD
        return jsonify({"target": target.key, "boards": [_board(offer) for offer in offers],
                        "none": none})

    def answer(run: ActionRun, at_gate: bool):
        """The HTTP answer to *run*. *at_gate*: the board is at its Dead Man's Switch prompt
        now."""
        if run.outcome in NOT_STARTED:
            return jsonify({"error": run.reason, "sent": 0}), NOT_STARTED[run.outcome]
        if run.outcome == "needs_confirm":
            return jsonify(confirm_body(run.danger, as_one(run.lines), ASK)), 403
        if run.outcome == "refused":
            if at_gate:
                status, said = gated(run.port)
                return jsonify(said), status
            return jsonify({"error": run.reason}), 400
        if run.outcome in CUT_SHORT:
            return jsonify({"status": run.outcome, "written": run.written,
                            "of": len(run.lines), "error": run.reason}), 502
        return jsonify({"status": "sent", "port": run.port, "action": run.name,
                        "lines": list(run.lines)}), 200

    @app.route("/api/targets/action", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_target_action():
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        wrong = run_wrong(data, max_line)
        if wrong:
            return jsonify({"error": wrong}), 400
        port = data["port"]
        if not known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        found, refusal = layer()
        if refusal:
            return refusal
        target = found.pool.get(data["target"])
        if target is None:
            return jsonify({"error": GONE}), 404
        run = run_target_action(
            found.dm, target, port, data["action"], lines=data["lines"], origin=Origin.PERSON,
            confirmed=confirmed(data), settings=load_settings(), busy=busy, bus=found.bus)
        # A line whose write the app cannot be sure of may be on the board, so it is recorded.
        if run.written or run.outcome == "unknown":
            unknown = {"unknown": True} if run.outcome == "unknown" else {}
            audit_command("target_action", as_one(run.lines), user=session.get("user"),
                          port=port, target=target.key, name=run.name,
                          offensive=bool(run.danger), written=run.written, of=len(run.lines),
                          **unknown)
        return answer(run, found.dm.gate(port) is not None)
