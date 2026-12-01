"""What an AutoRouter writes to a board, held against what it wrote before it said what it fired on.

Each case is one rule on one router and one target seen twice. The golden file holds what the
router's sink was handed and what ``route.refused`` said for each case, as recorded from the code
before a fire said what it fired on. A rule that is enabled and armed fires the same line to the
same port at the same moment, and a rule that does not fire is refused for the same reason.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core import cross_comm
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule
from src.core.safety import command_danger
from src.models.target import TargetType

GOLDEN = Path(__file__).parent / "fixtures" / "autorouter_wire.json"
PORT = "COMX"
AP = TargetType.AP


def _rule(name, **fields):
    base = dict(name=name, device_port=PORT, cooldown=0.0)
    base.update(fields)
    return RoutingRule(**base)


# The rule shapes the tests of the router build, and the danger of the armed and unarmed one.
RULES = {
    "deauth-ap": [_rule("r", target_type=AP, command_template="deauth {mac}", cooldown=30.0)],
    "nfc-name": [_rule("r", command_template="nfc emulate {ssid}")],
    "lab-channel": [_rule("r", target_type=AP, ssid_pattern="lab", min_rssi=-90,
                          command_template="channel {channel}")],
    "attack-channel": [_rule("r", target_type=AP, ssid_pattern="lab", min_rssi=-90,
                             command_template="attack {mac} ch {channel}")],
    "no-placeholder": [_rule("r", command_template="scansta")],
    "go-mac": [_rule("r", command_template="go {mac}")],
    "danger-unarmed": [_rule("r", command_template="attack -t deauth -c {channel}")],
    "danger-armed": [_rule("r", command_template="attack -t deauth -c {channel}", confirmed=True)],
    "name-only": [_rule("r", command_template="{ssid}")],
    "name-only-armed": [_rule("r", command_template="{ssid}", confirmed=True)],
    "floor-45": [_rule("r", target_type=AP, min_rssi=-45, command_template="deauth {mac}")],
    "disabled": [_rule("r", command_template="scansta", enabled=False)],
    "pair": [_rule("a", command_template="scansta"), _rule("b", command_template="go {mac}")],
}

TARGETS = {
    "ap-lab": {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:FF", "ssid": "lab-ap", "rssi": -50,
               "channel": 6, "device_source": "SRC1"},
    "ap-unknown-signal": {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:01", "ssid": "lab-ap",
                          "rssi": 0, "channel": 6, "device_source": "SRC1"},
    "ap-weak": {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:02", "ssid": "net", "rssi": -80,
                "channel": 1, "device_source": "SRC2"},
    "ap-line-end-in-name": {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:03",
                            "ssid": "foo\nreboot", "rssi": -30, "channel": 11,
                            "device_source": "SRC2"},
    "ap-name-is-a-command": {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:04",
                             "ssid": "attack -t deauth", "rssi": -30, "channel": 11,
                             "device_source": "SRC2"},
    "ap-bad-mac": {"target_type": "ap", "mac": "ZZ:not a mac", "ssid": "lab-x", "rssi": -50,
                   "channel": 6, "device_source": "SRC1"},
    "nfc": {"target_type": "nfc", "mac": "04:A2:2B:3C:4D:5E:6F", "ssid": "MyTag", "rssi": 0,
            "channel": 0, "device_source": "SRC3"},
    "ble": {"target_type": "ble", "mac": "AA:BB:CC:DD:EE:05", "ssid": "tag", "rssi": -60,
            "channel": 0, "device_source": ""},
    "subghz": {"target_type": "subghz", "mac": "433.92", "ssid": "", "rssi": 0, "channel": 0},
}


def _ok(sent):
    return lambda port, command: sent.append((port, command)) or ""


def _says_why(sent):
    return lambda port, command: sent.append((port, command)) or "no link to the board"


def _raises(sent):
    def send(port, command):
        sent.append((port, command))
        raise OSError("gone")
    return send


def _returns_none(sent):
    return lambda port, command: sent.append((port, command))


SENDERS = {"ok": _ok, "says-why": _says_why, "raises": _raises, "returns-nothing": _returns_none}
CONFIRMS = {"none": None, "typed": lambda _port, text: bool(command_danger(text))}


def observe(rules, target, confirm, sender, monkeypatch):
    """What the sink was handed and what ``route.refused`` said, for *target* seen twice."""
    monkeypatch.setattr(cross_comm, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    bus = EventBus()
    sent: list[tuple[str, str]] = []
    refused: list[dict] = []
    bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    router = AutoRouter(bus, SENDERS[sender](sent), needs_confirm=CONFIRMS[confirm])
    for rule in rules:
        router.add_rule(rule)
    for _ in range(2):
        bus.publish("target.added", dict(target))
    router.close()
    return {"sent": [list(item) for item in sent], "refused": refused}


def cases():
    """Every rule against every target, with a sink that writes, then the other sinks for a few."""
    for rule in RULES:
        for target in TARGETS:
            for confirm in CONFIRMS:
                yield rule, target, confirm, "ok"
    for rule in ("lab-channel", "danger-armed", "no-placeholder"):
        for target in ("ap-lab", "nfc"):
            for sender in ("says-why", "raises", "returns-nothing"):
                yield rule, target, "typed", sender


def case_id(rule, target, confirm, sender):
    return "|".join((rule, target, confirm, sender))


def test_the_golden_file_holds_every_case():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert sorted(golden) == sorted(case_id(*case) for case in cases())
    assert any(entry["sent"] for entry in golden.values())
    assert any(entry["refused"] for entry in golden.values())


@pytest.mark.parametrize("case", list(cases()), ids=lambda case: case_id(*case))
def test_the_router_writes_and_refuses_what_it_did(case, monkeypatch):
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    rule, target, confirm, sender = case
    assert observe(RULES[rule], TARGETS[target], confirm, sender, monkeypatch) == golden[
        case_id(*case)]
