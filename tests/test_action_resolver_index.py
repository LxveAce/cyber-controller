"""{index} substitution + guard + source-restriction in ActionResolver (coverage P3).

A scan index is only valid for the device that produced it, so index-based actions are: (a) dropped when no
index is known (instead of sending a literal/guessed {index}), and (b) only offered by the discovering device.
"""

from __future__ import annotations

import types


def _actions():
    from src.models.action import TargetAction
    from src.models.target import TargetType
    return {
        TargetType.AP: [
            TargetAction("Deauth", "attack -t deauth", "deauth", pre_commands=["select -a {index}"]),
            TargetAction("Info", "info", "ap info"),  # non-index action, always applicable
        ]
    }


def _resolver(monkeypatch, target_actions):
    from src.core import action_resolver as AR
    mod = types.SimpleNamespace(TARGET_ACTIONS=target_actions)
    monkeypatch.setattr(AR, "get_protocol_module", lambda name: mod)
    dev = types.SimpleNamespace(port="COM3", firmware="marauder", name="marauder")
    dm = types.SimpleNamespace(list_connected=lambda: [dev])
    return AR.ActionResolver(dm)


def test_index_action_dropped_without_index(monkeypatch):
    from src.models.target import Target, TargetType
    r = _resolver(monkeypatch, _actions())
    t = Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM3")
    names = [a.name for a in r.resolve(t).get("COM3", [])]
    assert "Info" in names           # non-index action still offered
    assert "Deauth" not in names     # index action dropped (no literal {index} sent)


def test_index_substituted_for_discovering_device(monkeypatch):
    from src.models.target import Target, TargetType
    r = _resolver(monkeypatch, _actions())
    t = Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM3")
    t.extra["index"] = 3
    deauth = next(a for a in r.resolve(t)["COM3"] if a.name == "Deauth")
    assert deauth.pre_commands == ["select -a 3"]   # {index} -> 3


def test_index_action_source_restricted(monkeypatch):
    from src.models.target import Target, TargetType
    r = _resolver(monkeypatch, _actions())
    # index known, but a DIFFERENT device discovered it -> COM3 must not offer the index action
    t = Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM9")
    t.extra["index"] = 3
    assert "Deauth" not in [a.name for a in r.resolve(t).get("COM3", [])]


def test_a_board_with_no_firmware_is_listed_by_the_name_it_was_given():
    from src.core.action_resolver import ActionResolver
    from src.core.device_manager import DeviceManager
    from src.models.device import Device
    from src.models.target import Target, TargetType
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM8", name="marauder", firmware="", connected=True))
    t = Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM8")
    assert ActionResolver(dm).resolve(t).get("COM8")


def test_render_strips_control_chars_from_ssid():
    # A scanned SSID with an embedded control char must not survive into a {ssid} command (it would trip
    # SerialConnection.write's injection guard). The resolver render path now strips control chars.
    from src.core.action_resolver import ActionResolver
    from src.models.action import TargetAction
    from src.models.target import Target, TargetType
    a = TargetAction("Beacon", "attack -t beacon -s {ssid}", "beacon clone")
    t = Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, ssid="Cof\x07fee\x00Shop")
    rendered = ActionResolver(None)._render_action(a, t)
    assert rendered.command_template == "attack -t beacon -s CoffeeShop"


def test_execute_action_stamps_firmware_terminator():
    # execute_action must stamp the device's firmware terminator (Flipper CR) before writing, so a routed
    # action on a non-active connection still executes.
    from src.core.action_resolver import execute_action
    from src.core.device_manager import DeviceManager, Origin
    from src.models.action import TargetAction
    from src.models.device import Device

    class _C:
        is_connected = True

        def __init__(self):
            self.line_ending = "\n"
            self.writes: list[str] = []

        def write(self, s):
            self.writes.append(s)

    conn = _C()
    dm = DeviceManager()
    dm.add_device(Device(port="COM5", firmware="flipper"))
    dm._connections["COM5"] = conn
    action = TargetAction("RFID Emulate", "rfid emulate", "x")
    assert execute_action(action, "COM5", dm, origin=Origin.PERSON) is True
    assert conn.line_ending == "\r" and conn.writes == ["rfid emulate"]


def test_execute_action_as_the_app_s_own_stops_at_a_board_it_has_not_identified():
    import pytest

    from src.core.action_resolver import execute_action
    from src.core.device_manager import DeviceManager, NotIdentified, Origin
    from src.models.action import TargetAction
    from src.models.device import Device

    class _C:
        is_connected = True
        line_ending = "\n"

        def __init__(self):
            self.writes: list[str] = []

        def write(self, s):
            self.writes.append(s)

    conn = _C()
    dm = DeviceManager()
    dm.add_device(Device(port="COM5", firmware="marauder"))
    dm._connections["COM5"] = conn
    action = TargetAction("Deauth", "attack -t deauth", "deauth", pre_commands=["select -a 0"])
    with pytest.raises(NotIdentified):
        execute_action(action, "COM5", dm, origin=Origin.AUTOMATIC)
    assert conn.writes == []


def test_execute_action_echoes_routed_command_to_activity_bus(monkeypatch):
    # A routed/AutoRouter send must ALSO surface in the app-wide activity bus (source "route") so the
    # always-visible bottom terminal echoes programmatic sends, not just hand-typed ones. Both the
    # pre-command and the main command are echoed. The bus stands in for the Qt one, so this
    # runs where Qt is not installed.
    import sys
    import types

    from src.core.action_resolver import execute_action
    from src.models.action import TargetAction

    seen: list[tuple[str, str]] = []
    fake_bus = types.SimpleNamespace(
        emit_line=lambda source, text, level="info": seen.append((source, text)))
    stand_in = types.ModuleType("src.core.activity_log")
    stand_in.activity_log = lambda: fake_bus
    monkeypatch.setitem(sys.modules, "src.core.activity_log", stand_in)

    from src.core.device_manager import DeviceManager, Origin
    from src.models.device import Device

    class _C:
        is_connected = True

        def __init__(self):
            self.line_ending = "\n"
            self.writes: list[str] = []

        def write(self, s):
            self.writes.append(s)

    conn = _C()
    dm = DeviceManager()
    dm.add_device(Device(port="COM5", firmware="marauder"))
    dm._connections["COM5"] = conn
    action = TargetAction("Deauth", "attack -t deauth", "deauth", pre_commands=["select -a 0"])
    assert execute_action(action, "COM5", dm, origin=Origin.PERSON) is True

    routed = [txt for src, txt in seen if src == "route"]
    assert any("select -a 0" in t for t in routed), "pre-command must be echoed to the activity bus"
    assert any("attack -t deauth" in t for t in routed), "main command must be echoed to the activity bus"
