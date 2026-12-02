"""Let a person choose the parser and command table for one connected board."""
from __future__ import annotations

from typing import Callable

from flask import jsonify

from src.core.device_manager import DeviceManager, PortState, can_choose_firmware
from src.protocols import resolve_protocol_name


def register(app, *, dm: DeviceManager, requires_auth, requires_csrf,
             body: Callable[[], dict]) -> None:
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
            return jsonify({"error": "firmware must name a registered firmware, not generic or raw"}), 400
        if name and not can_choose_firmware(name):
            return jsonify({"error": "This firmware needs its own answer. Press Identify to name "
                                     "a stream or node board."}), 400
        state = dm.port_state(port)
        if state is None:
            return jsonify({"error": f"No active connection on {port}"}), 400
        if state is PortState.GATED:
            return jsonify({"error": f"Unlock the board on {port} or disconnect it before "
                                     "changing its firmware choice."}), 409
        if not dm.set_firmware(port, name, forced=bool(name), require_live=True):
            if dm.port_state(port) is PortState.GATED:
                return jsonify({"error": f"Unlock the board on {port} or disconnect it before "
                                         "changing its firmware choice."}), 409
            return jsonify({"error": f"No active connection on {port}"}), 400
        state = dm.port_state(port)
        if name:
            message = (f"You chose {name} for {port}. The app will read its next lines and choose "
                       f"its commands as {name}, but has not proved that the board runs it. "
                       "The app cannot tell whether the board stopped transmitting. A wrong choice "
                       "can send a command the board reads differently, including a wrong password "
                       "at a Dead Man's Switch gate the app has not seen.")
        else:
            message = (f"Firmware choice cleared for {port}. Press Identify to learn its firmware. "
                       "The app has not proved what this board runs.")
        return jsonify({"port": port, "firmware": name, "firmware_forced": bool(name),
                        "port_state": state.value if state else None, "message": message})
