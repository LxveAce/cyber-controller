"""Send a typed line to one board from the dock's terminal through the app's ``/api/command``.

The line is read as that route reads it before it writes anything: the same danger class for
that board, the same Safety settings and the same confirmation words. A line the route reads
as safe goes as it would from any page of the app. A labelled line (lab-only or illegal-tx) and
one that changes the board (a restart, a reset, an update, a join) go only after the workspace
review, which supplies the route's ``confirm``; the route then writes the line on the connection
the review saw, or not at all.

Inventory's Terminal command checks that the board is registered and connected before the
page opens the terminal on it. Nothing here writes to a board but the route.
"""

import hashlib
import json
from dataclasses import replace

from flask import abort, current_app, make_response

from src.core.serial_handler import WriteDisposition

from ..kit.dispatch import fixed_view
from .wire_broadcast_send import CHANGED_READING, qualifiers

#: The longest line the route takes.
LONGEST = 256
TERMINAL = {"read": "terminal.reading", (): "terminal.line", ("lab-only",): "terminal.lineLab",
            ("illegal-tx",): "terminal.lineIllegal", "change": "terminal.lineChange"}
UNKNOWN = ("Interrupted. The line may have reached the board. Check the terminal and the log "
           "before sending it again.")


def label(level):
    """The class a send of a line of *level* carries, then its qualifiers."""
    if level == "change":
        return ["WRITES"]
    return ["TX", *level] if level else ["READ"]


def _interrupted():
    # Not a refusal: the line may have been written. The page says the outcome is unknown.
    abort(make_response({"error": UNKNOWN, "interrupted": True}, 503))


def lines(services, ids):
    """The reading and the sends of one door. *ids* names its commands as ``TERMINAL`` does."""

    def manager():
        return services.field.device_manager

    def scoped(call, port):
        """The board on *port*, while it is a registered device of this page's document."""
        if not isinstance(port, str) or not port:
            abort(400, description="Choose a board in the device picker.")
        device = manager().get_device(port)
        if device is None:
            abort(400, description=f"{port} is not registered. Scan Ports in Inventory, then "
                                   "Connect.")
        if not services.subjects(replace(call, request={"port": port})):
            abort(400, description=f"This page is not open on {port}. Choose one of its boards "
                                   "in the device picker.")
        return device

    def typed(call):
        command = call.request["command"]
        if not command.strip():
            abort(400, description="Type a command.")
        if len(command) > LONGEST:
            abort(400, description=f"A line is at most {LONGEST} characters.")
        return command

    def reading_of(call, *, asks=False):
        port, command = call.request["port"], typed(call)
        scoped(call, port)
        read = current_app.extensions["cc_command_reading"](port, command, asks=asks)
        return port, command, read, (qualifiers(read["danger"])
                                     or ("change" if read.get("change") else ()))

    def connection(port):
        hub = current_app.config.get("cc_hub")
        return hub.broadcast.connection(port) if hub is not None else 0

    def reading(call):
        """How the route reads the line on this board and which send carries it. Sends
        nothing."""
        port, command, read, level = reading_of(call, asks=True)
        send = {"id": ids[level], "dangerClass": label(level)[:1], "qualifiers": label(level)[1:]}
        return {"kind": "lineReading", "port": port, "command": command,
                "danger": read["danger"], "asks": read["asks"], "words": read.get("label", ""),
                "send": send}

    def send(call):
        port, command, read, level = reading_of(call)
        if ids[level] != call.command["id"]:
            abort(409, description=CHANGED_READING)
        body = {"port": port, "command": command}
        if level:
            # The review was confirmed: it is the consent the route asks for, and the line goes
            # on the connection the review saw.
            board = next(json.loads(item[6:]) for item in call.subjects
                         if item.startswith("board:"))
            body.update(confirm=True, connection=board["connection"])
        response = fixed_view(current_app, "api_command", "/api/command",
                              body=json.dumps(body).encode(), stopped=call.stopped)
        data = response.get_json(silent=True)
        if not isinstance(data, dict):
            _interrupted()
        if response.status_code == 200 and data.get("status") == "sent":
            sent = {"kind": "lineSent", "port": port, "command": command,
                    "danger": read["danger"], "disposition": data.get("disposition")}
            if data.get("note"):
                sent["note"] = data["note"]
            return sent
        if (data.get("status") == "unknown"
                or data.get("disposition") == WriteDisposition.DELIVERY_UNCERTAIN):
            _interrupted()
        if data.get("needs_confirm"):
            abort(409, description=CHANGED_READING)
        reason = data.get("error")
        if response.status_code >= 400 and isinstance(reason, str) and reason:
            # Every other answer of the route is given before anything is written.
            abort(response.status_code, description=reason)
        _interrupted()

    def classify(call):
        _, _, _, level = reading_of(call)
        return set(label(level)[:1]), set(label(level)[1:])

    def subjects(call):
        port, command, _, level = reading_of(call)
        number = connection(port)
        if not level or not number:
            return ()
        device = manager().get_device(port)
        digest = hashlib.sha256(command.encode()).hexdigest()
        return ("line:" + digest, "board:" + json.dumps(
            {"port": port, "firmware": device.firmware or "", "connection": number},
            sort_keys=True))

    reading.classify = lambda call: ({"READ"}, set())
    send.classify, send.subjects = classify, subjects
    send.classification_error = CHANGED_READING
    send.follows_safety = True
    return {ids["read"]: reading, **{ids[level]: send for level in TERMINAL if level != "read"}}


def bind(services):
    def opened(call):
        """The board on the port, registered and connected, for the terminal to show."""
        port = call.request["port"]
        if not isinstance(port, str) or not port:
            abort(400, description="Select one port.")
        # A document opened on one device holds only that device, so a sibling is refused here.
        device = services.field.device_manager.get_device(port)
        if device is None or not services.subjects(replace(call, request={"port": port})):
            abort(400, description="Register the board first. Scan Ports, then Connect.")
        link = services.field.device_manager.get_connection(port)
        if not (device.connected and link is not None and link.is_connected):
            abort(409, description=f"Connect {port} first. The terminal shows a connected board.")
        return {"kind": "terminal", "port": port, "firmware": device.firmware or "",
                "connected": True}

    return {**lines(services, TERMINAL), "inventory.terminal": opened,
            "inventory.terminalPort": opened}
