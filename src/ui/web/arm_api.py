"""The routes for the arm gate of a board whose firmware gates its attacks (LxveOS).

``GET /api/arm`` says what the board on a port last said of its gate, in words. ``POST /api/arm``
sends one step of the gate: ask for a code, send the code the person typed, ask the state, or
disarm. Then it waits a moment for the board to say its state.

``POST /api/arm/remove-warning`` lets a person put aside the app's standing send record for a
connected board, or remove a warning kept after a board's connection ended.

The board is the gate. No step asks for consent: none transmits, and a disarm must never wait.
A disarm is never refused by the limit on requests, and one disarm at a time goes to a port. A
disarm is a stop. Like every write it goes to no board at its Dead Man's Switch prompt. Held
back at a gate the app is not sure of, it says why. A stop goes ahead of what waits: any other
step is not sent once STOP ALL, or a stop for that board, came while it waited.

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

from src.core import arm_gate, safety
from src.core.action_resolver import FailedWrite, failed_write
from src.core.device_manager import Origin, PortGated, SendRefused, Stop, stop_held
from src.protocols import resolve_protocol_name
from src.protocols.lxveos import ANSWER_WAIT_S
from src.ui.web import field_wiring

log = logging.getLogger(__name__)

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
NOT_SENT = ("The app failed while sending to {port}, before any of the line reached the port. "
            "The step was not sent to the board, which is as it was before this request.")
REFUSED = ("The app refused the line before it reached {port}. The step was not sent to the "
           "board, which is as it was before this request.")
NOT_DISARMED = (NOT_SENT + " This request did not disarm the board. Send disarm again, or type "
                + arm_gate.command_for("disarm") + " in its terminal.")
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
             gated: Callable[[str], tuple[int, dict]],
             admit: Callable[[], field_wiring.Stopped]) -> None:
    """*dm* is the device manager. *audit* records a step sent, never its code. *limited* says
    whether a request is over the limit that typed commands share, *known_port* whether the
    app knows a port, and *busy* whether a flash holds one. *gated* answers for a board at
    its Dead Man's Switch prompt, as every web send does. *admit* gives, for a request as it
    arrives, whether STOP ALL came since."""
    def noted(port: str, command: str) -> None:
        # Include sends from rules and other routes when tracking the board's activity.
        device = dm.get_device(port)
        if device is not None:
            arm_gate.note_sent(device, command, time.monotonic())
    dm.on_command_sent(noted)

    disarming: set[str] = set()
    disarming_lock = threading.Lock()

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

    field_wiring.admitted_on_arrival(app, "api_arm_step", "stopped", admit)

    @app.route("/api/arm", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_arm_step(*, stopped=field_wiring.not_admitted):
        data = body()
        step = data.get("step")
        # Rate limits must never block a disarm.
        if step != "disarm" and limited():
            return jsonify({"error": "rate limited"}), 429
        if step not in arm_gate.STEPS:
            return jsonify({"error": STEP}), 400
        # A bad code mustn't block disarming, even if the page sends it with every step.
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
        if step == "disarm":
            dm.stop_asked(port)
        stops = dm.stops_asked(port)
        overtaken = ""

        def refuse_write() -> bool:
            nonlocal overtaken
            if stopped():
                overtaken = safety.STOPPED_FIRST.format("command")
            elif dm.stops_asked(port) != stops:
                overtaken = safety.STOPPED_BOARD.format(port, "command")
            return bool(overtaken)

        with first_disarm(port) if step == "disarm" else nullcontext(True) as mine:
            if not mine:
                return jsonify({"status": "already_disarming", "step": step,
                                "words": ALREADY_DISARMING.format(port=port)})
            before = device.arm_said
            stopping = Stop()
            try:
                dm.send_text(port, line, origin=Origin.PERSON,
                             stop=stopping if step == "disarm" else None,
                             unless=None if step == "disarm" else refuse_write)
            except PortGated:
                status, said = gated(port)
                if stopping.held:
                    said["error"] = stop_held(port, stopping.held)
                return jsonify(said), status
            except Exception as failure:  # noqa: BLE001 - the line may be on the wire
                end = failed_write(failure)
                if end is FailedWrite.REFUSED:
                    if overtaken:
                        return jsonify({"error": overtaken}), 409
                    # Only SendRefused is safe to quote. Other errors may include the code.
                    words = (str(failure) if isinstance(failure, SendRefused)
                             else REFUSED.format(port=port))
                    return jsonify({"error": words}), 400
                # Log only the exception type so the code stays out of the log.
                log.error("arm step %s on %s failed in the app (%s)", step, port,
                          type(failure).__name__)
                if end is FailedWrite.NOT_WRITTEN:
                    words = NOT_DISARMED if step == "disarm" else NOT_SENT
                    return jsonify({"error": words.format(port=port)}), 500
                audit("arm_step", user=session.get("user"), port=port, step=step,
                      answered=False, not_known=True)
                return jsonify({"error": NOT_KNOWN.format(port=port)}), 500
            answered = answered_within(lambda: device.arm_said != before, ANSWER_WAIT_S)
        # Another state report can arrive during the wait. Record only the state we accepted.
        said = (device.arm_state or None) if answered and not device.not_taken else None
        audit("arm_step", user=session.get("user"), port=port, step=step, answered=answered,
              said=said)
        answer = {"status": "sent", "step": step, "answered": answered,
                  "arm": arm_gate.view(device, time.monotonic())}
        if not answered:
            answer["words"] = NO_ANSWER
        return jsonify(answer)

    @app.route("/api/arm/remove-warning", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_remove_warning():
        port = body().get("port")
        if not isinstance(port, str) or not port:
            return jsonify({"error": NO_PORT}), 400
        device = dm.get_device(port)
        if device is not None and device.connected and device.app_work is not None:
            words = arm_gate.view(device, time.monotonic())["app_work"]["words"]
            if dm.clear_app_work(port) is not None:
                audit("app_work_put_aside", user=session.get("user"), port=port, words=words)
                return jsonify({"status": "put_aside", "port": port})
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
