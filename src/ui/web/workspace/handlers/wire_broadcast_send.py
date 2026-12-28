"""Send a broadcast intent or a typed line from Operate / Broadcast through the existing routes.

Both sends go through the app's own ``POST /api/broadcast/intent`` and ``POST /api/broadcast``
with the request a page of the app sends, so the intents, their plans and signatures, the
gates, the consent check and the per-board receipts stay exactly as those routes make them.

The decision is bound to each checked board as the review saw it: its firmware, its connection
number, its lines and their danger, or why it was left out. A board that changed after the
confirmation and before the send is taken out of the send and gets its own receipt saying so.
A board at its Dead Man's Switch prompt still stops the whole send, as the routes decide. A
typed line stops here, before any route, and gives the route only the connection numbers the
review saw.
"""

import hashlib
import json
import logging

from flask import abort, current_app, make_response

from src.core import safety
from src.core.broadcast import BROADCAST_ACTIONS, KIND_AT_GATE, ActionCategory, BroadcastVerb
from src.core.device_manager import gate_is_sure, gates_refusal
from src.ui.web import broadcast_api

from ..kit.dispatch import fixed_view
from ..kit.failure_text import where

INTENT = {(): "broadcast.transmit", ("lab-only",): "broadcast.transmitLab",
          ("illegal-tx",): "broadcast.transmitIllegal"}
LINE = {(): "broadcast.line", ("lab-only",): "broadcast.lineLab",
        ("illegal-tx",): "broadcast.lineIllegal"}
CHANGED_KIND = broadcast_api.CHANGED_KIND
CHANGED_BOARD = broadcast_api.CHANGED_BOARD
CHANGED_READING = ("The app now reads this line differently. Nothing was sent. Send it again to "
                   "see how it is read.")
STOP = "STOP ALL has its own button. Use it, or Stop checked devices."


def _refuse(reason, status=400):
    abort(status, description=reason)


def qualifiers(danger, attack=False):
    """The labels a send keeps. A level the app does not know ranks worst, as in safety.py."""
    if danger not in (safety.SAFE, safety.LAB_ONLY):
        return ("illegal-tx",)
    return ("lab-only",) if danger == safety.LAB_ONLY or attack else ()


def _identity(**fields):
    return "board:" + json.dumps(fields, sort_keys=True)


def _digest(lines):
    return hashlib.sha256(json.dumps(list(lines)).encode()).hexdigest()


def _reviewed(subjects):
    return {json.loads(item[6:])["port"]: item for item in subjects if item.startswith("board:")}


def _interrupted():
    abort(make_response({"error": "Interrupted. State unknown.", "interrupted": True}, 503))


def _post(endpoint, path, body, stopped):
    response = fixed_view(current_app, endpoint, path, body=json.dumps(body).encode(),
                          stopped=stopped)
    data = response.get_json(silent=True)
    if response.status_code >= 400:
        reason = data.get("error") if isinstance(data, dict) else None
        _refuse(reason if isinstance(reason, str) else "Refused.", response.status_code)
    if response.status_code != 200 or not isinstance(data, dict):
        # Not a refusal: the boards may have been written. The page says the outcome is unknown.
        _interrupted()
    return data


def _stop_ports(call):
    try:
        ports = json.loads(call.request["ports"])
    except (ValueError, RecursionError):
        ports = None
    # Validate the names here. A missing board gets a receipt instead of vetoing the stop.
    wrong = broadcast_api.ports_wrong(ports, set, once=False)
    if wrong:
        _refuse(wrong)
    return list(dict.fromkeys(ports))


def bind(services):
    def devices():
        return services.field.device_manager

    def hub():
        found = current_app.config.get("cc_hub")
        if found is None:
            _refuse(broadcast_api.NO_HUB, 503)
        return found

    def checked(text, *, empty=False):
        if empty and text == "":
            return None
        try:
            ports = json.loads(text)
        except ValueError:
            _refuse("Check boards from the list.")
        registered = {device.port for device in devices().list_devices()}
        wrong = broadcast_api.ports_wrong(ports, lambda names: set(names) & registered)
        if wrong:
            _refuse(wrong)
        return ports

    def stop_class(call):
        _stop_ports(call)
        return {"STOP"}, set()

    def stop(call):
        ports = _stop_ports(call)
        known = {device.port for device in devices().list_devices()}
        result = {"verb": "stop_all", "sent": 0, "results": [], "skipped_boards": []}
        for _ in range(5):
            targets = [port for port in ports if port in known]
            if not targets:
                break
            body = {"verb": "stop_all", "ports": targets}
            try:
                response = fixed_view(current_app, "api_broadcast_intent", "/api/broadcast/intent",
                                      body=json.dumps(body).encode())
                data = response.get_json(silent=True)
            except Exception as error:
                logging.getLogger(__name__).error("Checked stop interrupted\n%s", where(error))
                _interrupted()
            status = response.status_code
            if status == 200 and isinstance(data, dict) and isinstance(data.get("results"), list):
                result.update(data)
                break
            if not 400 <= status < 500:
                _interrupted()
            reason = data.get("error") if isinstance(data, dict) else None
            if (status == 409 and isinstance(data, dict)
                    and isinstance(data.get("skipped"), list)):
                result.update(data)
                result["skipped_boards"] = data["skipped"]
                result["skipped"] = len(data["skipped"])
                break
            if status == 400:
                # The route rejects unknown names before writing a single line.
                if any(reason == broadcast_api.ports_wrong([port], lambda _: set())
                       for port in targets):
                    known = {device.port for device in devices().list_devices()}
                    continue
            _refuse(reason if isinstance(reason, str) else "Refused.", status)
        else:
            result["skipped_boards"] = [
                {"port": port, "reason": "The board list kept changing. Nothing was sent."}
                for port in ports if port in known]
            result["skipped"] = len(result["skipped_boards"])

        gone = [{"port": port, "reason": "No longer in the list. Nothing was sent."}
                for port in ports if port not in known]
        result["skipped_boards"].extend(gone)
        result["skipped"] = result.get("skipped", 0) + len(gone)
        if "owed_stops" in result:
            result["owed_stops"] = [row for row in result["owed_stops"] if row["port"] in ports]
        return {**result, "checkedStop": True, "ports": ports}

    def verb_of(name):
        verb = broadcast_api.INTENTS.get(name) if isinstance(name, str) else None
        if verb is None:
            _refuse(broadcast_api.VERB)
        if verb is BroadcastVerb.STOP_ALL:
            _refuse(STOP)
        return verb

    def intent_level(plan):
        return qualifiers(plan.worst_danger, plan.action.category is ActionCategory.ATTACK)

    def intent_boards(plan):
        boards = {board.port: _identity(port=board.port, firmware=board.firmware,
                                        connection=board.connection, lines=_digest(board.lines),
                                        danger=board.danger)
                  for board in plan.concrete}
        for port, firmware, reason in plan.skipped:
            boards[port] = _identity(port=port, firmware=firmware,
                                     excluded=plan.kinds.get(port) or reason)
        return boards

    def line_danger(command, ports):
        return safety.worst_of(*(safety.device_danger(command, devices().get_device(port))
                                 for port in ports))

    def line_boards(command, ports):
        boards = {}
        for port in ports:
            danger = safety.device_danger(command, devices().get_device(port))
            raw = hub().broadcast.plan_raw(port, command)
            if raw.concrete:
                board = raw.concrete[0]
                boards[port] = _identity(port=port, firmware=board.firmware,
                                         connection=board.connection, danger=danger)
            else:
                _, firmware, reason = raw.skipped[0]
                boards[port] = _identity(port=port, firmware=firmware, danger=danger,
                                         connection=hub().broadcast.connection(port),
                                         excluded=raw.kinds.get(port) or reason)
        return boards

    def refuse_at_gate(ports):
        """Stop the whole line when a checked board is at its gate, in the route's words."""
        gates = [(port, devices().gate(port)) for port in ports]
        gates = [(port, {"sure": gate_is_sure(gate), "relay": gate.relay,
                         "erase_asked": gate.erase_asked}) for port, gate in gates if gate is not None]
        if gates:
            _refuse(gates_refusal(gates, "any device"), 409)

    def typed(call):
        command = call.request["command"]
        if not command.strip():
            _refuse("Type the line to broadcast.")
        return command

    def with_changed(result, ports, changed, row):
        rows = result.setdefault("results", [])
        rows.extend(row(port) for port in changed)
        rows.sort(key=lambda item: ports.index(item["port"]) if item.get("port") in ports
                  else len(ports))
        return result

    def look(call):
        """Every intent planned for the checked boards, as the list of intents gives it, and
        the class a typed line has on them. Sends nothing."""
        ports = checked(call.request["ports"], empty=True)
        found = hub()
        intents = []
        for verb in BROADCAST_ACTIONS:
            if verb is BroadcastVerb.STOP_ALL:
                continue
            plan = found.broadcast.plan(verb, ports)
            level = intent_level(plan)
            intents.append({**broadcast_api._intent(plan), "send": {
                "id": INTENT[level], "dangerClass": ["TX"], "qualifiers": list(level)}})
        line = None
        command = call.request["command"]
        if command.strip() and ports:
            level = qualifiers(line_danger(command, ports))
            line = {"send": {"id": LINE[level], "dangerClass": ["TX"], "qualifiers": list(level)},
                    "boards": [{"port": port, "danger": safety.device_danger(
                        command, devices().get_device(port))} for port in ports]}
        boards = [{"port": device.port, "firmware": device.firmware or "",
                   "connected": bool(device.connected)} for device in devices().list_devices()]
        return {"boards": boards, "ports": ports, "intents": intents, "line": line}

    def transmit(call):
        verb, ports = verb_of(call.request["verb"]), checked(call.request["ports"])
        consent = call.request["consent"]
        reviewed = _reviewed(call.subjects)
        plan = hub().broadcast.plan(verb, ports)
        now = intent_boards(plan)
        changed = [port for port in ports if now.get(port) != reviewed.get(port)]
        if not changed or any(plan.kinds.get(port) == KIND_AT_GATE for port in ports):
            return _post("api_broadcast_intent", "/api/broadcast/intent", {
                "verb": verb.value, "signature": call.request["signature"], "ports": ports,
                "consent": consent}, call.stopped)
        rest = [port for port in ports if port not in changed]
        result = {"verb": verb.value, "label": plan.action.label, "sent": 0, "held": 0,
                  "failed": 0, "unknown": 0, "already_stopping": 0, "skipped": 0,
                  "results": [], "skipped_boards": []}
        if rest:
            again = hub().broadcast.plan(verb, rest)
            if any(intent_boards(again).get(port) != reviewed.get(port) for port in rest):
                _refuse(broadcast_api.CHANGED, 409)
            # Every checked board still decides the gate, the changed ones too.
            result = _post("api_broadcast_intent", "/api/broadcast/intent", {
                "verb": verb.value, "signature": again.signature, "ports": rest,
                "checked": ports, "consent": consent}, call.stopped)
        result["skipped"] = result.get("skipped", 0) + len(changed)
        firmware = {port: json.loads(now[port][6:])["firmware"] for port in changed}
        return with_changed(result, ports, changed, lambda port: {
            "port": port, "firmware": firmware[port], "lines": [], "status": "skipped",
            "written": 0, "of": 0, "detail": CHANGED_BOARD, "kind": CHANGED_KIND})

    def line(call):
        command, ports = typed(call), checked(call.request["ports"])
        refuse_at_gate(ports)
        reviewed = _reviewed(call.subjects)
        now = line_boards(command, ports)
        changed = [port for port in ports if now[port] != reviewed.get(port)]
        rest = [port for port in ports if port not in changed]
        # The route writes each line on the connection the review saw, or on none. Every
        # checked board still decides the gate, the changed ones too.
        body = {"command": command, "ports": rest, "checked": ports,
                "consent": call.request["consent"],
                "connections": {port: json.loads(reviewed[port][6:])["connection"]
                                for port in rest}}
        if rest:
            result = _post("api_broadcast", "/api/broadcast", body, call.stopped)
        else:
            result = {"command": command, "offensive": bool(line_danger(command, ports)),
                      "sent": 0, "unknown": 0, "failed": 0, "results": []}
        result["failed"] = result.get("failed", 0) + len(changed)
        return with_changed(result, ports, changed, lambda port: {
            "port": port, "status": "skipped", "kind": CHANGED_KIND, "error": CHANGED_BOARD})

    def transmit_class(call):
        plan = hub().broadcast.plan(verb_of(call.request["verb"]), checked(call.request["ports"]))
        return {"TX"}, set(intent_level(plan))

    def transmit_subjects(call):
        verb, ports = verb_of(call.request["verb"]), checked(call.request["ports"])
        plan = hub().broadcast.plan(verb, ports)
        if plan.signature != call.request["signature"]:
            _refuse(broadcast_api.CHANGED, 409)
        boards = intent_boards(plan)
        return ("intent:" + verb.value, *(boards[port] for port in ports))

    def line_class(call):
        return {"TX"}, set(qualifiers(line_danger(typed(call), checked(call.request["ports"]))))

    def line_subjects(call):
        ports = checked(call.request["ports"])
        boards = line_boards(typed(call), ports)
        return ("line", *(boards[port] for port in ports))

    look.classify = lambda call: ({"READ"}, set())
    stop.classify = stop_class
    transmit.classify, transmit.subjects = transmit_class, transmit_subjects
    line.classify, line.subjects = line_class, line_subjects
    line.classification_error = CHANGED_READING
    transmit.classification_error = ("The app now classifies this action differently. Nothing was "
                                     "sent. Check the plan again.")
    return {"broadcast.sendPlan": look, "broadcast.stop": stop,
            **dict.fromkeys(INTENT.values(), transmit), **dict.fromkeys(LINE.values(), line)}
