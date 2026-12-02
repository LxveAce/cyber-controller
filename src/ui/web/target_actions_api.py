"""The routes for what a board can do to a target that it or another board found.

``GET /api/targets/actions`` lists, for one target of the pool, each connected board's actions
with every line it would write and the danger of the whole. ``POST /api/targets/action`` runs
one of them, if its lines are still the ones the person was shown.

A run is held to what ``/api/command`` is held to: a signed-in session, the request token, the
limit on requests, a port the app knows, the board's Dead Man's Switch prompt and the consent
the Safety settings ask for, given as a literal true. An action on the number of a row that a
network's name may have printed is asked about whatever they say, with the reason given first
(``doubt`` in the list). A yes counts only for the words this app asked with last for that
action on that target, which it keeps itself: with none, or other words, it asks again. An
action by number on a board whose firmware has a question for it (``check`` in the list) asks
the person first when confirmation is required. On yes, it asks the board which network the
number is, and none of its lines goes (409) unless the board names the target's. The run's
answer says the board's reply is not sure. The core's run makes every check before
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

from src.core.action_resolver import (
    ActionRun,
    AskedWords,
    OfferedAction,
    PortActions,
    as_one,
    ask_words,
    run_target_action,
)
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

#: The answer to a run that the core did not start, by its outcome. ``not_sure``: the board's
#: answer to the run's question did not name the network, and none of the lines went.
NOT_STARTED = {"missing": 404, "changed": 409, "busy": 409, "not_sure": 409}
#: A run that stopped part way, or at a line the app cannot tell reached the board.
CUT_SHORT = ("partly", "unknown")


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


def reached(run: ActionRun) -> tuple[str, ...]:
    """The lines of *run* that went to the board or may have: the ones the app saw written,
    and, when the run cannot tell, the one it stopped at."""
    return run.lines[:run.written + 1 if run.outcome == "unknown" else run.written]


def transmits(run: ActionRun, danger_of: Callable[[str], str]) -> bool:
    """Whether what *run* put on the board, or may have, transmits. Once the last line went, or
    may have, that is the action's own danger. Before it, each line uses the web's consent
    reading for this port."""
    lines = reached(run)
    if len(lines) == len(run.lines):
        return bool(run.danger)
    return any(danger_of(line) for line in lines)


def not_known(run: ActionRun) -> dict:
    """The line of *run* that may have reached the board, for its record, or nothing when the
    app saw every line it wrote go."""
    if run.outcome != "unknown":
        return {}
    return {"not_known": run.lines[run.written:run.written + 1]}


def _action(action: OfferedAction) -> dict:
    return {
        "name": action.name,
        "category": action.category.value,
        "description": action.description,
        "lines": list(action.lines),
        "danger": action.danger,
        # The words a person is asked with before a dangerous or doubtful action is run.
        "label": ask_words(action),
        "needs_argument": action.needs_argument,
        "uses_index": action.uses_index,
        "doubt": action.doubt,
        "names": [{"row": number, "name": name} for number, name in action.names],
        # The line written to the board before the action's, to ask which network its number is.
        "check": action.check,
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
             gated: Callable[[str], tuple[int, dict]], max_line: int,
             danger_of: Callable[[str, str], str]) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in. *hub* gives the
    device layer, or ``None``. *audit_command* records what went to a board, without a password
    in it. *busy* says whether a flash holds a port. *confirmed* reads the consent of a request,
    *confirm_body* says what is asked, and *gated* answers for a board at its Dead Man's Switch
    prompt, as every web send does. *danger_of* gives the consent reading for a line and port."""

    asked = AskedWords()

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
            # A row doubt has its own question after the danger label's yes.
            return jsonify({**confirm_body(run.danger, as_one(run.lines), ASK),
                            "label": run.reason,
                            **({"number_doubt": True} if run.doubt_question else {})}), 403
        if run.outcome == "refused":
            if at_gate:
                status, said = gated(run.port)
                return jsonify(said), status
            return jsonify({"error": run.reason}), 400
        if run.outcome in CUT_SHORT:
            return jsonify({"status": run.outcome, "written": run.written,
                            "of": len(run.lines), "error": run.reason}), 502
        sent = {"status": "sent", "port": run.port, "action": run.name, "lines": list(run.lines)}
        # A sent run has words only when the board's command line was not open for it.
        return jsonify({**sent, "note": run.reason} if run.reason else sent), 200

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
            confirmed=confirmed(data),
            acknowledged_doubt=data.get("acknowledge_number_doubt") is True,
            settings=load_settings(), asked=asked, busy=busy,
            bus=found.bus, hear=found.ingestor)
        # A line whose write the app cannot be sure of may be on the board, so it is recorded,
        # apart from the lines that went. The question the run asked the board first is a
        # record of its own: it went whatever became of the action.
        if run.check:
            audit_command("target_action", [run.check] if run.check_seen else [],
                          user=session.get("user"), port=port, target=target.key,
                          name=run.name, offensive=False, written=int(run.check_seen), of=1,
                          **({} if run.check_seen else {"not_known": [run.check]}))
        if reached(run):
            audit_command("target_action", run.lines[:run.written],
                          user=session.get("user"), port=port, target=target.key,
                          name=run.name,
                          offensive=transmits(run, lambda line: danger_of(line, port)),
                          written=run.written, of=len(run.lines), **not_known(run),
                          **({"note": run.reason} if run.doubt_sent else {}))
        return answer(run, found.dm.gate(port) is not None)
