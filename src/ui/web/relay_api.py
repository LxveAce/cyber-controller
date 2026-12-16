"""The route by which a person says what the board an LxveNode relays runs.

``POST /api/device/relayed-firmware`` takes a port and a firmware's name, or an empty name to read
the far board's lines as plain text again. The node's own lines never choose it: a name the far
board prints can write any of them.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify

from src.protocols import list_protocols, resolve_protocol_name
from src.ui.web.target_actions_api import NO_HUB

NOT_A_NAME = "firmware is the name of a firmware, or empty."


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             body: Callable[[], dict], known_port: Callable[[str], bool]) -> None:
    """*hub* returns the device layer or None. *known_port* checks port names."""

    @app.get("/api/device/relayed-firmware")
    @requires_auth
    def api_relay_choices():
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        dm = found.dm
        relays = []
        for device in dm.list_devices():
            port = device.port
            with dm.firmware_choice(port):
                if (dm.get_device(port) is not device
                        or resolve_protocol_name(device.firmware) != "lxvenode"):
                    continue
                link = dm.get_connection(port)
                simulated = bool(getattr(link, "simulated", False))
                reported = device.telemetry.get("target_said")
                relays.append({
                    "port": port, "generation": dm.stop_selection(port).generation,
                    "connected": bool(link and link.is_connected), "simulated": simulated,
                    "reported": reported if isinstance(reported, str) else None,
                    "relayed_firmware": "" if simulated else device.relayed_firmware,
                })
        parsers = sorted(name for name in list_protocols()
                         if resolve_protocol_name(name) not in (None, "lxvenode"))
        return jsonify({"relays": relays, "parsers": parsers})

    @app.route("/api/device/relayed-firmware", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_relayed_firmware():
        data = body()
        port, name = data.get("port"), data.get("firmware")
        reviewed = "generation" in data or "previous" in data
        if not isinstance(port, str) or not port or (not reviewed and not known_port(port)):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        if not isinstance(name, str):
            return jsonify({"error": NOT_A_NAME}), 400
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        dm = found.dm
        if reviewed and dm.get_device(port) is None:
            return jsonify({"error": "Relay removed. Refresh the list."}), 409
        with dm.firmware_choice(port):
            device = dm.get_device(port)
            link = dm.get_connection(port)
            if reviewed and (device is None or not known_port(port)
                             or type(data.get("generation")) is not int
                             or not dm.selection_is_current(port, data["generation"])
                             or device.relayed_firmware != data.get("previous")
                             or link is None or not link.is_connected):
                return jsonify({"error": "Relay changed. Refresh the list."}), 409
            if getattr(link, "simulated", False):
                return jsonify({"error": "Simulated links support preview only."}), 409
            try:
                kept = found.set_relayed_firmware(port, name)
            except ValueError as refusal:
                return jsonify({"error": str(refusal)}), 400
        return jsonify({"port": port, "relayed_firmware": kept})
