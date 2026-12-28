"""Let a person choose the parser and command table for one connected board."""
from __future__ import annotations

from typing import Callable

from flask import jsonify, session

from src.core.broadcast import BroadcastVerb, broadcast_capability, waiting_stop_sends
from src.core.device_manager import DeviceManager, PortState, can_choose_firmware
from src.protocols import PROTOCOLS, resolve_protocol_name


def register(app, *, dm: DeviceManager, requires_auth, requires_csrf,
             body: Callable[[], dict], audit: Callable[..., None]) -> None:
    @app.route("/api/device/firmware/options")
    @requires_auth
    def api_device_firmware_options():
        return jsonify({"firmwares": sorted(
            name for name in PROTOCOLS if can_choose_firmware(name))})

    @app.route("/api/device/firmware", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_device_firmware():
        data = body()
        port, requested = data.get("port"), data.get("firmware")
        if not isinstance(port, str) or not port or dm.get_device(port) is None:
            return jsonify({"error": "port must name a registered board"}), 400
        if not isinstance(requested, str):
            return jsonify({"error": "firmware must be a name or empty"}), 400
        name = resolve_protocol_name(requested) if requested.strip() else ""
        if name is None:
            return jsonify({"error": "firmware must name a registered firmware, "
                                     "not generic or raw"}), 400
        if name and not can_choose_firmware(name):
            _, stop_row = broadcast_capability(name, BroadcastVerb.STOP_ALL)
            if stop_row is None:
                return jsonify({"error": "This firmware has no STOP ALL line, so STOP ALL could "
                                         "not reach a board chosen as it. Press Identify to name "
                                         "the board."}), 400
            return jsonify({"error": "This firmware needs its own answer. Press Identify to "
                                     "name the board."}), 400
        if name and getattr(dm.get_connection(port), "gateway_port", None):
            return jsonify({"error": "This is a node link. Press Identify to name "
                                     "its firmware."}), 400
        state = dm.port_state(port)
        if state is None:
            return jsonify({"error": f"No active connection on {port}"}), 400
        if state is PortState.GATED:
            return jsonify({"error": f"Unlock the board on {port} or disconnect it before "
                                     "changing its firmware choice."}), 409
        transition: dict[str, str] = {}
        if name:
            accepted = dm.set_firmware(port, name, forced=True, require_live=True,
                                       require_direct=True,
                                       transition=transition)
        else:
            restored = dm.clear_firmware_choice(port, transition=transition)
            accepted = restored is not None
            if accepted:
                name = restored
        if not accepted:
            if transition.get("refused") == "stop":
                kept = ("The name was not changed. Choose it again" if name else
                        "Your choice was not removed. Remove it again")
                return jsonify({"error": f"STOP ALL is being sent to {port}. {kept} when the "
                                         "stop has ended."}), 409
            if dm.port_state(port) is PortState.GATED:
                return jsonify({"error": f"Unlock the board on {port} or disconnect it before "
                                         "changing its firmware choice."}), 409
            if name and getattr(dm.get_connection(port), "gateway_port", None):
                return jsonify({"error": "This is a node link. Press Identify to name its "
                                         "firmware."}), 400
            if dm.port_state(port) is None:
                return jsonify({"error": f"No active connection on {port}"}), 400
            return jsonify({"error": f"There is no firmware choice to clear on {port}."}), 400
        state = dm.port_state(port)
        if requested.strip():
            proof_words = ("The app has identified this firmware on this connection. "
                           if state is PortState.IDENTIFIED else
                           "The app has not proved that the board runs it. ")
            message = (f"You chose {name} for {port}. The app will read its next lines and choose "
                       f"its commands as {name}. {proof_words}"
                       "The app cannot tell whether the board stopped transmitting. A wrong choice "
                       "can send a command the board reads differently, including a wrong password "
                       "at a Dead Man's Switch gate the app has not seen.")
        else:
            if name:
                _, stop_row = broadcast_capability(name, BroadcastVerb.STOP_ALL)
                stop_words = (f"STOP ALL will send {name}'s stop lines to this board."
                              if stop_row is not None else
                              f"STOP ALL will send this board nothing because {name} has no "
                              "STOP ALL line. The board may still be transmitting.")
                proved = state is PortState.IDENTIFIED
                proof_words = ("It is still identified on this connection." if proved else
                               "Press Identify to check what it runs. "
                               "The app has not proved what this board runs.")
                message = (f"Firmware choice cleared for {port}. The earlier name {name} is back"
                           f"{'.' if proved else ', unproven.'} {stop_words} {proof_words}")
            else:
                message = (f"Firmware choice cleared for {port}. STOP ALL will skip this board "
                           "and send it nothing until Identify names it. "
                           "The board may still be transmitting. "
                           "The app has not proved what this board runs.")
        if (waits := waiting_stop_sends(dm, port)) is not None:
            whose, lines = waits
            message += (f" A STOP ALL pressed earlier still waits for {port} and is not skipped. "
                        "Unless the board is named again first, "
                        + (f"its line will be the stop line of {whose}." if lines else
                           "nothing will be sent."))
        details = {"user": session.get("user"), "port": port,
                   "from_firmware": transition["from"], "to_firmware": transition["to"]}
        if requested.strip():
            audit("device_firmware_chosen", **details)
        else:
            audit("device_firmware_cleared", **details)
        return jsonify({"port": port, "firmware": name,
                        "firmware_forced": bool(requested.strip()),
                        "port_state": state.value if state else None, "message": message})
