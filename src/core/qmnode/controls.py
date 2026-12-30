"""What a person asks of one scanner node: blink it, set its light, stop its sweep, restart it.

Each is one command through the node's link, and its outcome is the board's own acknowledgment,
never the fact that the line was written.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.core import safety
from src.core.device_manager import Origin
from src.core.qmnode.link import ANSWER_S, NO_ROUTE, NOT_ANSWERED
from src.core.stop_order import Admission
from src.protocols.quartermaster_node import NAME

ACTIONS = ("identify", "light", "stop", "restart")

_COMMANDS = {"identify": "IDENT", "light": "LED", "stop": "STOP", "restart": "REBOOT"}
_BLINK_S = 5
_MOST_BLINK_S = 60
_LIGHT_KINDS = ("gpio", "ws2812")
_MOST_GPIO = 48

RESTART_ENDS_SWEEP = ("This board is sweeping. A restart ends its sweep, and it reports nothing "
                      "until it is started again.")

_DONE = {
    "identify": "The board blinks its light for {detail} seconds.",
    "light": "The board saved its light setting.",
    "stop": "The board stopped its sweep.",
    "restart": "The board is restarting.",
}
#: What a board's or a hub's word for a refusal means.
_REFUSED = {
    "seconds": "The board blinks for 1 to 60 seconds.",
    "args": "The board did not take that light setting.",
    "kind": "The board does not know that kind of light.",
    "gpio": "The board cannot use that pin for a light.",
    "active_low": "The board did not take that polarity.",
    "storage": "The board could not save the setting.",
    "checksum": "The board read a damaged line. Try again.",
    "unknown": "The board's firmware does not know this command.",
    "air": "The board does not take this command by radio.",
    "node": "The hub does not know that board.",
    "command": "The hub does not pass this command on.",
    "busy": "The hub is busy. Try again.",
    "role": "The board is not a hub.",
}


def _arguments(action: str, args: Any) -> tuple[str, ...]:
    """The command's arguments for *action*, from what the person chose.

    Raises:
        ValueError: With words for the person.
    """
    given = args if isinstance(args, Mapping) else {}
    if action == "identify":
        seconds = given.get("seconds", _BLINK_S)
        if type(seconds) is not int or not 1 <= seconds <= _MOST_BLINK_S:
            raise ValueError(f"A board blinks for 1 to {_MOST_BLINK_S} seconds.")
        return (str(seconds),)
    if action == "light":
        kind, pin, low = given.get("kind"), given.get("gpio"), given.get("active_low", False)
        if kind == "none":
            return ("none",)
        if (kind not in _LIGHT_KINDS or type(pin) is not int or not 0 <= pin <= _MOST_GPIO
                or type(low) is not bool):
            raise ValueError("A light is none, or a gpio or ws2812 light on a pin from 0 to "
                             f"{_MOST_GPIO}.")
        return (kind, str(pin), "1") if low else (kind, str(pin))
    return ()


def request_control(links, node_id: str, action: str, args: Any, *, user: str,
                    confirmed: bool, stopped: Admission | None = None) -> dict:
    """Do *action* (one of :data:`ACTIONS`) on the board *node_id* for *user*, and say how the
    board answered.

    *args* is ``{"seconds": n}`` for ``identify`` (5 when left out), and for ``light`` the
    light as a node's record holds it: ``{"kind": "none"}``, or ``kind`` (``gpio``,
    ``ws2812``), ``gpio`` and ``active_low``. The board itself decides whether a pin can hold a
    light, and its refusal is the outcome.

    Gives ``ok`` (the board acknowledged it), ``state`` (the ticket's: ``ok``, ``err``,
    ``unsent``, ``unanswered``, or ``waiting`` when no answer came in time), ``detail`` (the
    board's word) and ``outcome`` (a sentence for the person). When the safety layer labels the
    command, or a restart would end a sweep, and *confirmed* is false, nothing is sent and the
    answer is ``error: "confirm_required"`` with ``level``, ``reasons`` and ``notes``.

    *stopped* is the place of the request that asked. A stop that came since keeps ``identify``
    and ``light`` from the board, never ``stop`` or ``restart``, which end what runs.
    """
    answer = {"ok": False, "action": action, "node_id": node_id}
    if action not in ACTIONS:
        return answer | {"state": "unsent", "detail": "",
                         "outcome": "A board can be asked to identify, light, stop or restart."}
    try:
        given = _arguments(action, args)
    except ValueError as refusal:
        return answer | {"state": "unsent", "detail": "", "outcome": str(refusal)}
    reach = links.reach(node_id)
    if reach is None:
        return answer | {"state": "unsent", "detail": "", "outcome": NO_ROUTE}

    command = _COMMANDS[action]
    danger = safety.command_danger(f"#{command}", NAME)
    reasons = [safety.lab_only_warning_text(f"#{command}", danger)] if danger else []
    if action == "restart" and reach["running"]:
        reasons.append(RESTART_ENDS_SWEEP)
    if reasons and not confirmed:
        return answer | {"error": "confirm_required", "level": danger or "notice",
                         "reasons": reasons, "notes": []}

    ticket = links.send(node_id, command, *given, origin=Origin.PERSON,
                        stopped=stopped if action in ("identify", "light") else None)
    state = ticket.wait(ANSWER_S)
    if state == "ok":
        outcome = _DONE[action].format(detail=ticket.detail)
    elif state == "err":
        outcome = _REFUSED.get(ticket.detail, "The board refused the command.")
        if ticket.via and ticket.passed_on is False:
            outcome = f"The hub did not pass it on. {outcome}"
    elif state == "unsent":
        outcome = ticket.detail
    else:
        outcome = NOT_ANSWERED
    links.record("qm_node_control", node=node_id, control=action, user=user, result=state,
                 confirmed=bool(confirmed))
    return answer | {"ok": state == "ok", "state": state, "detail": ticket.detail,
                     "outcome": outcome, "via": ticket.via}
