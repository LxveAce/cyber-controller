"""Inventory uses the same discovery, guarded connection and owner release as the web UI."""

import json
from dataclasses import replace

from flask import abort, current_app, session

from src.core.port_arbitration import canonical_port

from ..kit.dispatch import fixed_view
from ..kit.providers import port_status
from .wire_reports import _report

_DISPLAY = ("port", "name", "description", "vid", "pid", "board_type", "detected_chip",
            "port_state", "firmware", "protocol", "readiness")


def _scope(call):
    # A device-specific document must never discover or operate on a sibling.
    refs = session["workspace"][call.document_id][2]
    return refs.get("device")


def bind(services):
    devices = _report("api_devices", "/api/devices")
    health = _report("inventory_health", "/api/health/inventory")

    def scan(call):
        target = _scope(call)
        if target:
            table = services.document(call.user, "inventory", {}).table
            allowed = {row["port"] for row in table.rows if row["id"] == target}
        owners = {}
        for row in health(call)["ports"]:
            owners.setdefault(canonical_port(row["port"]), []).extend(row["owners"])
        manager = services.field.device_manager
        rows = []
        for device in devices(call):
            port = device["port"]
            if target and port not in allowed:
                continue
            tags = owners.get(canonical_port(port), [])
            status = port_status(manager, device)
            busy = status["reserved"] or any(tag != "Web" for tag in tags)
            # A registered board's workspace ID opens its Firmware jobs from the row.
            known = services.subjects(replace(call, request={"port": port}))
            rows.append(dict({key: device[key] for key in _DISPLAY}, **status,
                             owner=", ".join(tags) or None, busy=busy,
                             device=known[0] if known else None))
        return {"kind": "ports", "devices": rows}

    def change(call, endpoint, path):
        port = call.request["port"]
        try:
            canonical_port(port)
        except ValueError:
            abort(400, description="Choose a valid port.")
        if _scope(call) and not services.subjects(call):
            abort(403)
        # The fixed routes validate the exact name against the manager or a fresh scan.
        # Keep their CSRF, flash exclusion, saved baud, optional probe and audit behavior.
        response = fixed_view(current_app, endpoint, path,
                              body=json.dumps({"port": port}).encode())
        data = response.get_json()
        if response.status_code != 200 and "ownership" not in data:
            abort(response.status_code, description=data["error"])
        if data.get("gate"):
            data["gate"] = True  # The unlock prompt belongs only in the gate view.
        return dict(data, kind="portChange", action=call.command["handler"].split(".")[1])

    def connect(call):
        return change(call, "api_connect", "/api/connect")

    def disconnect(call):
        return change(call, "api_disconnect", "/api/disconnect")

    # Inventory is a grid at its root and a document when a pane is open.
    return {
        "inventory.scan": scan, "inventory.scanPorts": scan,
        "inventory.connect": connect, "inventory.connectPort": connect,
        "inventory.disconnect": disconnect, "inventory.disconnectPort": disconnect,
    }
