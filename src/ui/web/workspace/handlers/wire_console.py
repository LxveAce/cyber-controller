"""Operate / Console: the board's command catalog, and typed lines through ``/api/command``.

The catalog is the firmware's own command list, each command labelled by the reading the
route gives that exact text on that board. Lines are read and sent as the dock's terminal
sends them (see ``wire_terminal``).
"""

from dataclasses import replace

from flask import abort

from src.core import safety
from src.protocols import get_protocol, resolve_protocol_name

from .wire_broadcast_send import qualifiers
from .wire_terminal import label, lines

CONSOLE = {"read": "console.reading", (): "console.send", ("lab-only",): "console.sendLab",
           ("illegal-tx",): "console.sendIllegal", "change": "console.sendChange"}


def bind(services):
    def commands(call):
        port = call.request["port"]
        if not isinstance(port, str) or not port:
            abort(400, description="Choose a board in the device picker.")
        device = services.field.device_manager.get_device(port)
        if device is None:
            abort(400, description=f"{port} is not registered. Scan Ports in Inventory, then "
                                   "Connect.")
        if not services.subjects(replace(call, request={"port": port})):
            abort(400, description=f"This page is not open on {port}. Choose one of its boards "
                                   "in the device picker.")
        firmware = device.firmware or resolve_protocol_name(device.name) or ""
        rows = []
        for info in get_protocol(firmware).get_commands():
            name = info.name
            if not name.strip():
                continue
            level = (qualifiers(safety.device_danger(name, device))
                     or ("change" if safety.board_change(name, device) else ()))
            rows.append({"command": name, "category": info.category or "",
                         "description": info.description or "", "args": info.args or "",
                         "takesValue": any(mark in name for mark in "<>[]"),
                         "label": " · ".join(label(level))})
        return {"kind": "consoleCatalog", "port": port, "firmware": firmware,
                "commands": rows}

    return {**lines(services, CONSOLE), "console.commands": commands}
