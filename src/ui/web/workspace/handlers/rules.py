"""Operate > Rules: list the auto-routing rules, add one, and turn them on and off.

The list is read from the engine. Every change goes through the older page's route, which keeps
the gate's refusal, the audit line and the safety lamp in one place. The routes take consent as a
field, and it is this module's own reading of the line that sets it, never the browser.
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from flask import current_app

from src.core import safety
from src.core.command_secrets import without_secrets
from src.core.cross_comm import _sanitize_value
from src.models.target import TargetType

from ..kit.commands import (
    ERASES,
    STOP,
    TX,
    WRITES,
    Board,
    Grade,
    Key,
    Limit,
    Line,
    Offer,
    Panel,
    Refused,
    Reply,
    Shown,
    Subject,
    Text,
    Uncertain,
    Words,
)
from ..kit.dispatch import fixed_view
from ..kit.failure_text import where
from ..kit.web_context import Service
from .macros import _mark
from .wire_broadcast_send import CHANGED_READING, qualifiers

ENGINE: Service[Any] = Service("cc_auto_router", "rule engine")
BY_ITSELF = ("A rule that is on sends its line by itself at every matching target a connected board "
             "reports. A device nearby can make a board report a target that is not there, with an "
             "address or a name it chose.")
NOT_KEPT = "Rules are kept until the app closes."
RECORDS = "Reports > History holds the record of what each one did."
GONE = "That rule is gone."
TAKEN = "A rule has this name. Remove it first, or choose another name."
HELD = "It sends nothing while it is held. Disable it, then Enable arms it."
READS = {Grade.PLAIN: "", Grade.LAB_ONLY: "Lab only", Grade.ILLEGAL_TX: "Illegal to transmit"}
KINDS = {"ap": "AP", "client": "Client", "ble": "BLE", "subghz": "SubGHz", "nfc": "NFC",
         "rfid": "RFID", "alpr": "ALPR"}
ANY_SIGNAL, WAIT = -100, 30.0
REFUSALS = {400: "invalid", 401: "denied", 403: "denied", 404: "missing", 409: "conflict",
            423: "conflict", 429: "rate"}
DOC = ("document",)
# A shut access gate leaves the page a viewer, and a rule must still be turned off then.
ANYONE = ("operator", "viewer")
VIEW, TOOLS, RUN = (("View", "Operate", "Rules"), ("Tools", "Operate", "Rules"),
                    ("Run", "Operate", "Rules"))

rules = Panel("rules", "rules", "Rules", note=BY_ITSELF)
RuleKey = Annotated[Key, re.compile(r"[0-9a-f]{64}")]
Kind = Literal[*(kind.value for kind in TargetType)]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Draft:
    name: Annotated[Text, Limit(low=1, high=64)]
    port: Annotated[Board, Shown(label="Send to")]
    sends: Annotated[Line, Limit(low=1, high=256), Shown(label="Line to send")]
    kind: Annotated[Kind | None, Words(KINDS), Shown(label="Target type")]
    contains: Annotated[Text | None, Limit(high=64), Shown(label="Name contains")]
    weakest: Annotated[int | None, Limit(low=ANY_SIGNAL, high=0),
                       Shown(label="Weakest signal", unit="dBm")]
    wait: Annotated[float | None, Limit(low=0, high=3600),
                    Shown(label="Wait before the same target again", unit="s")]


@dataclass(frozen=True)
class One:
    rule: Annotated[RuleKey, Shown(hidden=True)]


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    state: str
    sends: str
    to: str
    reads: str
    when: str
    wait: Annotated[float, Shown(unit="s")]
    last: Annotated[str, Shown(label="Last, by name")]
    enable: Offer | None
    disable: Offer | None
    remove: Offer | None


@dataclass(frozen=True)
class Listed:
    says: Annotated[str, Shown(label="")]
    rules: Annotated[list[Row], Shown(empty="No rule yet.")]


@dataclass(frozen=True)
class RuleResult:
    says: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class AllOff:
    says: Annotated[str, Shown(label="")]
    unsure: Annotated[list[str], Shown(label="Not confirmed off", tone="warning", empty="")]


def _engine_rules(call):
    return call.services.get(ENGINE).list_rules()


def _key(name):
    return hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()


def _find(call, key):
    return next((rule for rule in _engine_rules(call) if _key(rule.name) == key), None)


def _rule(call, key):
    if (rule := _find(call, key)) is None:
        raise Refused("missing", GONE)
    return rule


def _name(rule):
    return _sanitize_value(rule.name)


def _reading(port, line, *, asks=False):
    return current_app.extensions["cc_command_reading"](port, line, asks=asks)


def _grade(read):
    return Grade(next(iter(qualifiers(read["danger"])), ""))


def _reads(read):
    return READS[_grade(read)] or safety.CHANGE_WORDS.get(read.get("change"), "")


def _state(rule, read):
    if not rule.enabled:
        return "Off"
    if not read["danger"]:
        return "On"
    return "Armed" if rule.confirmed or not read["asks"] else "Held"


def _connected(call, port):
    return call.services.field.device_manager.bind(port) is not None


def _to(call, port):
    return port if _connected(call, port) else f"{port}. No board is connected there."


def _when(kind, contains, weakest):
    parts = [KINDS[kind] if kind else "Any target"]
    if contains:
        parts.append(f"name contains “{_sanitize_value(contains)}”")
    if weakest > ANY_SIGNAL:
        parts.append(f"{weakest} dBm or stronger")
    return ", ".join(parts)


def _matches(rule):
    kind = rule.target_type.value if rule.target_type else None
    return _when(kind, rule.ssid_pattern, rule.min_rssi)


def _said(record):
    at = datetime.fromtimestamp(record["at"], UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    words = {"route.fired": "Sent", "route.uncertain": "May have been sent"}.get(
        record["topic"], f"Not sent: {record.get('reason', '')}".rstrip("."))
    return f"{words}. {at}"


def _last():
    """What each rule did last, by the name its records carry."""
    response = fixed_view(current_app, "api_event_log", "/api/event-log")
    data = response.get_json(silent=True)
    if response.status_code != 200 or not isinstance(data, dict):
        raise Refused("unavailable", "The rule history is unavailable. Refresh to try again.")
    return {record["rule"]: _said(record) for record in data.get("records", ())
            if record["topic"].startswith("route.")}


def _count(number):
    return f"{number} rule" if number == 1 else f"{number} rules"


@rules.query("rules.list", label="Refresh", load="open", context=DOC, menu=VIEW)
def list_rules(call, request: Empty) -> Reply[Listed]:
    found = _engine_rules(call)
    last = _last()
    acts = call.access.role == "operator"
    rows = []
    # A toggle puts a rule at the end of the engine's list. By name, no row moves under a finger.
    for rule in sorted(found, key=lambda rule: (rule.name.casefold(), rule.name)):
        read = _reading(rule.device_port, rule.command_template, asks=True)
        state, key = _state(rule, read), _key(rule.name)
        rows.append(Row(
            key, _name(rule), state, without_secrets(rule.command_template)[0],
            _to(call, rule.device_port),
            f"{_reads(read)}. {HELD}" if state == "Held" else _reads(read),
            _matches(rule), rule.cooldown, last.get(_name(rule), ""),
            enable.offer(rule=key, grade=_grade(read)) if acts and not rule.enabled else None,
            disable.offer(rule=key) if acts and rule.enabled else None,
            remove.offer(rule=key) if acts else None))
    on = sum(rule.enabled for rule in found)
    return Reply(Listed(f"{_count(len(found))}, {on} on. {NOT_KEPT} {RECORDS}", rows),
                 again=5 if on else None)


def _change(endpoint, path, **body):
    response = fixed_view(current_app, endpoint, path, body=json.dumps(body).encode())
    data = response.get_json(silent=True)
    if isinstance(data, dict):
        if response.status_code in (200, 201):
            return data
        if data.get("needs_confirm"):
            raise Refused("conflict", CHANGED_READING)
        if 400 <= response.status_code < 500:
            raise Refused(REFUSALS.get(response.status_code, "invalid"),
                          data.get("error") or "Refused.")
    raise Uncertain()


def _toggle(name, enabled, **consent):
    return _change("api_rules_toggle", "/api/rules/toggle", name=name, enabled=enabled, **consent)


def _checked(call, request):
    """The name as the route will keep it, once it and the line can make a new rule."""
    name = request.name.strip()
    if not name or name != _sanitize_value(name):
        raise Refused("invalid", "Give the rule a name of visible characters.", field="name")
    if not request.sends.strip():
        raise Refused("invalid", "Type the line to send.", field="sends")
    if any(rule.name == name for rule in _engine_rules(call)):
        raise Refused("conflict", TAKEN, field="name")
    return name


def _add_class(call, request):
    _checked(call, request)
    return {WRITES, TX}, set()


def _board_subject(call, port):
    hub = current_app.config.get("cc_hub")
    device = call.services.field.device_manager.get_device(port)
    return Subject("board", port, (
        ("firmware", (device.firmware or "") if device else ""),
        ("connection", str(hub.broadcast.connection(port) if hub is not None else 0))))


def _add_subjects(call, request):
    return Subject("rule-draft", _mark(repr(request))), _board_subject(call, request.port.port)


def _on_board(port, firmware):
    return f"{port} ({firmware})" if firmware else port


def _add_review(call, request):
    read = _reading(request.port.port, request.sends)
    weakest = ANY_SIGNAL if request.weakest is None else request.weakest
    wait = WAIT if request.wait is None else request.wait
    lines = [f"Sends to {_on_board(request.port.port, request.port.firmware)}.",
             f"{_when(request.kind, request.contains, weakest)}. "
             f"It waits {wait:g} s before the same target again."]
    if read["danger"]:
        lines += [f"This line reads as: {_reads(read)}.", "It is added off. Enable arms it."]
    else:
        lines += [*filter(None, [_reads(read)]), "It is on as soon as it is added."]
    return "\n".join(lines)


@rules.action("rules.add", WRITES, TX, label="Add rule", context=DOC, menu=TOOLS,
              classify=_add_class, subjects=_add_subjects, review=_add_review)
def add(call, request: Draft) -> RuleResult:
    name, port = _checked(call, request), request.port.port
    body = dict(name=name, device_port=port, command_template=request.sends,
                target_type=request.kind or "", ssid_pattern=request.contains or "",
                min_rssi=ANY_SIGNAL if request.weakest is None else request.weakest,
                cooldown=WAIT if request.wait is None else request.wait)
    added = _change("api_rules_add", "/api/rules", **body,
                    consent=bool(_reading(port, request.sends)["danger"]))
    return RuleResult("Rule added. It is on." if added.get("enabled") else
                      "Rule added. It is off. Enable arms it.")


def _rule_subject(rule):
    return Subject("rule", _key(rule.name), (("mark", _mark(repr(rule))),))


def _enable_class(call, request):
    rule = _rule(call, request.rule)
    return _grade(_reading(rule.device_port, rule.command_template))


def _enable_subjects(call, request):
    rule = _rule(call, request.rule)
    return _rule_subject(rule), _board_subject(call, rule.device_port)


def _enable_review(call, request):
    rule = _rule(call, request.rule)
    port, read = rule.device_port, _reading(rule.device_port, rule.command_template)
    device = call.services.field.device_manager.get_device(port)
    lines = [f"“{_name(rule)}” sends: {without_secrets(rule.command_template)[0]}",
             f"To {_on_board(port, device.firmware)}." if _connected(call, port) else
             f"To {port}. No board is connected there now. It sends to the next one that is.",
             f"{_matches(rule)}. It waits {rule.cooldown:g} s before the same target again."]
    if words := _reads(read):
        lines.append(f"This line reads as: {words}." if read["danger"] else words)
    return "\n".join(lines)


@rules.action("rules.enable", WRITES, TX, label="Enable", graded=True, context=DOC, menu=TOOLS,
              classify=_enable_class, subjects=_enable_subjects, review=_enable_review)
def enable(call, request: One) -> RuleResult:
    rule = _rule(call, request.rule)
    danger = _reading(rule.device_port, rule.command_template)["danger"]
    _toggle(rule.name, True, consent=bool(danger))
    return RuleResult(f"“{_name(rule)}” is {'armed' if danger else 'on'}.")


def _off(name):
    """Whether the rule was there to turn off."""
    try:
        _toggle(name, False)
    except Refused as refusal:
        if refusal.why != "missing":
            raise
        return False
    return True


@rules.action("rules.off", STOP, label="Disable", context=DOC, menu=RUN, roles=ANYONE)
def disable(call, request: One) -> RuleResult:
    rule = _find(call, request.rule)
    if rule is None or not _off(rule.name):
        return RuleResult(GONE)
    return RuleResult(f"“{_name(rule)}” is off.")


@rules.action("rules.allOff", STOP, label="Turn all off", context=DOC, menu=RUN, roles=ANYONE)
def all_off(call, request: Empty) -> AllOff:
    on = [rule for rule in _engine_rules(call) if rule.enabled]
    if not on:
        return AllOff("No rule was on.", [])
    unsure = []
    for rule in on:
        try:
            words = "" if _off(rule.name) else GONE
        except Exception as error:
            # One that fails must not leave the rules after it on.
            logging.getLogger(__name__).error("A rule was not turned off\n%s", where(error))
            words = "It may still be on. Refresh to see."
        if words:
            unsure.append(f"“{_name(rule)}”: {words}")
    return AllOff(f"{_count(len(on) - len(unsure))} turned off.", unsure)


def _remove_subjects(call, request):
    return (_rule_subject(_rule(call, request.rule)),)


def _remove_review(call, request):
    rule = _rule(call, request.rule)
    state = _state(rule, _reading(rule.device_port, rule.command_template, asks=True))
    return (f"Removes “{_name(rule)}”. Its state is: {state}.\n"
            "What it did stays under Reports > History.")


@rules.action("rules.remove", ERASES, label="Remove", context=DOC, menu=TOOLS,
              subjects=_remove_subjects, review=_remove_review)
def remove(call, request: One) -> RuleResult:
    rule = _rule(call, request.rule)
    if _change("api_rules_remove", "/api/rules/remove", name=rule.name).get("status") != "removed":
        raise Refused("missing", GONE)
    return RuleResult(f"“{_name(rule)}” is removed.")
