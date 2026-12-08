"""Recheck danger when a rule fires. With no firmware set, a known board name can raise the
generic rating just as for a typed send. An unarmed rule must then refuse the line even if
it was safe when enabled.
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule
from src.core.cross_comm_hub import CrossCommHub
from tests.test_web_send_gate import (  # noqa: F401
    _add_rule,
    _creds,
    _rules,
    _see_ap,
    _state,
    rig,
    settings,
)

SRC = Path(__file__).resolve().parents[1] / "src"


class Fires:
    """An AutoRouter asking the hub's own question of a board, with what it sent and refused."""

    def __init__(self, monkeypatch, device, saved):
        monkeypatch.setattr(app_settings, "load_settings", lambda: saved)
        hub = SimpleNamespace(dm=SimpleNamespace(get_device=lambda _port: device))
        self.bus = EventBus()
        self.sent: list[str] = []
        self.refused: list[str] = []
        self.bus.subscribe("route.refused", lambda _t, payload: self.refused.append(
            payload["reason"]))
        self.router = AutoRouter(
            self.bus,
            lambda _port, command: self.sent.append(command),
            needs_confirm=lambda port, command: CrossCommHub._needs_confirm(hub, port, command),
        )

    def rule(self, template, **extra):
        self.router.add_rule(RoutingRule(
            name="r", device_port="fake", command_template=template, cooldown=0, **extra))

    def see(self, ssid=""):
        self.bus.publish("target.added",
                         {"target_type": "ap", "mac": "02:00:00:00:00:01", "ssid": ssid})


@pytest.fixture
def fires(monkeypatch):
    made: list[Fires] = []

    def make(device, saved=None):
        made.append(Fires(monkeypatch, device, saved or {}))
        return made[-1]
    yield make
    for each in made:
        each.router.close()


def test_a_rule_that_fires_is_judged_by_the_boards_known_name(fires):
    device = SimpleNamespace(name="unknown", firmware="", relays="")
    run = fires(device)
    run.rule("START")
    device.name = "bluestress"

    run.see()

    assert run.sent == []
    assert run.refused == ["the command is dangerous and the rule was not armed for it"]


def _calls(node: ast.AST) -> set[str]:
    called = set()
    for each in ast.walk(node):
        if isinstance(each, ast.Call):
            func = each.func
            called.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return called


def _function(tree: ast.AST, *path: str) -> ast.AST:
    node = tree
    for name in path:
        node = next(each for each in ast.walk(node)
                    if isinstance(each, (ast.FunctionDef, ast.ClassDef)) and each.name == name)
    return node


def test_a_typed_send_and_a_rule_ask_one_reading_of_a_line_to_a_board():
    web = ast.parse((SRC / "ui" / "web" / "app.py").read_text(encoding="utf-8"))
    hub = ast.parse((SRC / "core" / "cross_comm_hub.py").read_text(encoding="utf-8"))

    assert "command_danger" not in _calls(web)
    assert "command_danger" not in _calls(hub)
    assert "device_danger" in _calls(_function(web, "create_app", "_danger_of"))
    assert "device_danger" in _calls(_function(hub, "CrossCommHub", "_needs_confirm"))


def test_a_rule_refused_by_the_boards_name_says_so_and_fires_once_armed(
        rig, monkeypatch):  # noqa: F811
    hub, conn, emitted = _rules(rig, monkeypatch, firmware="")
    assert _add_rule(rig, "START").get_json()["enabled"] is True
    rig.dm.get_device("COM7").name = "bluestress"

    _see_ap(rig)
    assert conn.wire == []
    lines = [data["line"] for event, data in emitted if event == "serial_output"]
    assert lines == ["[rule 'r' did not fire: the command is dangerous and the rule was not "
                     "armed for it]"]

    assert rig.post("/api/rules/toggle", {"name": "r", "enabled": False}).status_code == 200
    asked = rig.post("/api/rules/toggle", {"name": "r", "enabled": True})
    assert (asked.status_code, asked.get_json()["danger"]) == (403, "illegal-tx")
    assert rig.post("/api/rules/toggle",
                    {"name": "r", "enabled": True, "consent": True}).status_code == 200
    assert _state(rig)["armed_rules"] == ["r"]

    _see_ap(rig, mac="AA:BB:CC:DD:EE:01")
    assert conn.wire == ["START\n"]
    hub.close()


def test_a_board_with_a_firmware_or_with_none_is_judged_as_before(fires):
    by_firmware = fires(SimpleNamespace(name="bluestress", firmware="marauder", relays=""))
    by_firmware.rule("START")
    by_firmware.see()
    assert by_firmware.sent == ["START"]

    no_board = fires(None)
    no_board.rule("attack -t deauth")
    no_board.see()
    assert no_board.sent == []
    assert no_board.refused == ["the command is dangerous and the rule was not armed for it"]


def test_a_target_named_as_the_boards_firmware_s_transmit_is_not_sent(fires):
    run = fires(SimpleNamespace(name="bluestress", firmware="", relays=""))
    run.rule("{ssid}", confirmed=True)

    run.see(ssid="START")

    assert run.sent == []
    assert run.refused == ["the target's name reads as a dangerous command"]


def test_with_confirmations_off_a_rule_on_a_board_known_by_its_name_fires(fires):
    run = fires(SimpleNamespace(name="bluestress", firmware="", relays=""),
                {"safety": {"confirm_dangerous": False}})
    run.rule("START")

    run.see()

    assert run.sent == ["START"]
    assert run.refused == []
