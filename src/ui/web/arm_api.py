"""The routes for the arm gate of a board whose firmware gates its attacks (LxveOS).

``GET /api/arm`` says what the board on a port last said of its gate, in words. ``POST /api/arm``
sends one step of the gate: ask for a code, send the code the person typed, ask the state, or
disarm. Then it waits a moment for the board to say its state.

``POST /api/arm/remove-warning`` lets a person remove the warning the app keeps of what ran on a
board whose connection ended, while no board on the port is connected.

The board is the gate. No step asks for consent: none transmits, and a disarm must never wait.
A disarm is never refused by the limit on requests, and one disarm at a time goes to a port. A
disarm is a stop: it goes to a board whose Dead Man's Switch prompt is in doubt only when the
person says ``anyway``, after the app told them what it may cost, and it then says so.

An attack sent to an armed board starts its 2 minutes again, so each line the app sends to a
board is noted for its arm gate.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Callable

from flask import jsonify, request, session

from src.core import arm_gate
from src.core.action_resolver import AskedWords
from src.core.device_manager import Origin, PortGated, SendRefused, Stop, stop_held
from src.protocols import resolve_protocol_name
from src.protocols.lxveos import ANSWER_WAIT_S

log = logging.getLogger(__name__)

#: How often a step looks whether the board said its state, within ``ANSWER_WAIT_S``.
LOOK_EVERY_S = 0.05

STEP = "step must be one of: " + ", ".join(arm_gate.STEPS)
NO_BOARD = "No board on that port."
BUSY = "{port} is busy with a flash. Nothing was sent."
NO_LINK = "{port} has no live connection. Nothing was sent."
NO_GATE = "This board's firmware has no arm gate. Its attacks are confirmed one by one."
UNKNOWN_FIRMWARE = ("The app does not know this board's firmware, so it does not know whether it "
                    "has an arm gate. Nothing was sent. You can type disarm in its terminal.")
TYPE_CODE = "Type the number the board printed after arm."
NOT_KNOWN = ("The app failed while sending to {port}. It cannot tell whether the line reached "
             "the board.")
NO_ANSWER = ("The board did not answer about its arm state. If it says it is locked, type agree "
             "in its terminal: the app does not accept its terms for you.")
ALREADY_DISARMING = "Disarm is already being sent to {port}."
NO_PORT = "port is required"
CONNECTED = ("{port} is connected, and the app removes nothing of a connected board. Disconnect "
             "it, then remove its warning.")
NOTHING_KEPT = "No warning is kept for {port}."


def answered_within(said: Callable[[], bool], seconds: float) -> bool:
    """Whether *said* comes true within *seconds*. It is asked at once, then every
    ``LOOK_EVERY_S``."""
    end = time.monotonic() + seconds
    while not said():
        if time.monotonic() >= end:
            return False
        time.sleep(LOOK_EVERY_S)
    return True


def register(app, *, dm, requires_auth, requires_csrf, body: Callable[[], dict],
             audit: Callable[..., None], limited: Callable[[], bool],
             known_port: Callable[[str], bool], busy: Callable[[str], bool],
             gated: Callable[[str], tuple[int, dict]]) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in. *dm* is the device
    manager. *audit* records a step sent, never its code. *limited* says whether a request is
    over the limit that typed commands share, *known_port* whether the app knows a port, and
    *busy* whether a flash holds one. *gated* answers for a board at its Dead Man's Switch
    prompt, as every web send does."""
    def noted(port: str, command: str) -> None:
        # Every way a line reaches a board, so an attack a rule or another route sent counts.
        device = dm.get_device(port)
        if device is not None:
            arm_gate.note_sent(device, command, time.monotonic())
    dm.on_command_sent(noted)

    #: The ports a disarm is being sent to now, by any request.
    disarming: set[str] = set()
    disarming_lock = threading.Lock()
    #: What each board whose disarm was held back at a gate in doubt was told last.
    asked = AskedWords()

    def yes_to_disarm(port: str, data: dict) -> tuple[str, ...]:
        """The doubt of *port*'s gate that the person's request says to send the disarm past,
        else ``()``. A yes counts once, and only for the words the app last gave for that
        board."""
        watch = dm.gate(port)
        doubt = () if watch is None else watch.doubt
        if (data.get("step") == "disarm" and data.get("anyway") is True and doubt
                and asked.take(("gate", port, "disarm"), stop_held(port, doubt, 1))):
            return doubt
        return ()

    @contextmanager
    def first_disarm(port: str) -> Iterator[bool]:
        """Whether no other disarm is being sent to *port* now. If none is, the port is held as
        being disarmed until the block ends, however it ends."""
        with disarming_lock:
            mine = port not in disarming
            disarming.add(port)
        try:
            yield mine
        finally:
            if mine:
                with disarming_lock:
                    disarming.discard(port)

    @app.route("/api/arm")
    @requires_auth
    def api_arm_state():
        port = request.args.get("port", "")
        if not port or not known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        device = dm.get_device(port)
        if device is None:
            return jsonify({"error": NO_BOARD}), 404
        return jsonify(arm_gate.view(device, time.monotonic()))

    @app.route("/api/arm", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_arm_step():
        data = body()
        step = data.get("step")
        # A disarm always goes, however many requests came before it.
        if step != "disarm" and limited():
            return jsonify({"error": "rate limited"}), 429
        if step not in arm_gate.STEPS:
            return jsonify({"error": STEP}), 400
        # Only a confirm takes a code. Another step never looks at one, so a page that sends its
        # code field with every button can always disarm.
        code = data.get("code") if step == "confirm" else None
        if step == "confirm" and code in (None, ""):
            return jsonify({"error": TYPE_CODE}), 400
        try:
            line = arm_gate.command_for(step, code)
        except ValueError as refusal:
            return jsonify({"error": str(refusal)}), 400
        port = data.get("port")
        if not isinstance(port, str) or not port or not known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        if busy(port):
            return jsonify({"error": BUSY.format(port=port)}), 409
        device, conn = dm.get_device(port), dm.get_connection(port)
        if device is None or conn is None or not conn.is_connected:
            return jsonify({"error": NO_LINK.format(port=port)}), 400
        if not arm_gate.supports_arm(device.firmware):
            known = resolve_protocol_name(device.firmware) is not None
            return jsonify({"error": NO_GATE if known else UNKNOWN_FIRMWARE}), 400
        with first_disarm(port) if step == "disarm" else nullcontext(True) as mine:
            if not mine:
                return jsonify({"status": "already_disarming", "step": step,
                                "words": ALREADY_DISARMING.format(port=port)})
            before = device.arm_said
            stopping = Stop(anyway=yes_to_disarm(port, data))
            try:
                dm.send_text(port, line, origin=Origin.PERSON,
                             stop=stopping if step == "disarm" else None)
            except PortGated:
                status, said = gated(port)
                if stopping.held:
                    said["error"] = stop_held(port, stopping.held, 1)
                    asked.ask(("gate", port, "disarm"), said["error"])
                return jsonify(said), status
            except SendRefused as refusal:
                return jsonify({"error": str(refusal)}), 400
            except Exception as failure:  # noqa: BLE001 - the line may be on the wire
                # Named by its kind alone: the text of a failure could carry the line, and a
                # code in it.
                log.error("arm step %s on %s failed in the app (%s)", step, port,
                          type(failure).__name__)
                return jsonify({"error": NOT_KNOWN.format(port=port)}), 500
            answered = answered_within(lambda: device.arm_said != before, ANSWER_WAIT_S)
        # What the board said, which is not always what the step asked for: another word can
        # land in the wait. None for an answer the app did not take.
        said = (device.arm_state or None) if answered and not device.not_taken else None
        audit("arm_step", user=session.get("user"), port=port, step=step, answered=answered,
              said=said)
        answer = {"status": "sent", "step": step, "answered": answered,
                  "arm": arm_gate.view(device, time.monotonic())}
        words = " ".join(filter(None, (stopping.words(port, 1), "" if answered else NO_ANSWER)))
        if words:
            answer["words"] = words
        return jsonify(answer)

    @app.route("/api/arm/remove-warning", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_remove_warning():
        port = body().get("port")
        if not isinstance(port, str) or not port:
            return jsonify({"error": NO_PORT}), 400
        removed = dm.remove_warning(port)
        if removed is None:
            device = dm.get_device(port)
            if device is not None and device.connected:
                return jsonify({"error": CONNECTED.format(port=port)}), 409
            return jsonify({"error": NOTHING_KEPT.format(port=port)}), 404
        ran, armed = removed
        audit("arm_warning_removed", user=session.get("user"), port=port, what=list(ran),
              armed=armed)
        return jsonify({"status": "removed", "port": port})
