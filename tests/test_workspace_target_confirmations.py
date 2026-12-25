from __future__ import annotations

import pytest

from src.core import safety
from src.core.action_resolver import ActionResolver
from src.core.device_manager import DeviceManager
from src.models.device import Device
from src.protocols import get_protocol_module
from tests.test_workspace_command_confirmations import (
    FIRMWARES,
    _default_settings,  # noqa: F401
    _no_arg_names,
    _safety,
)


def _lxveos_safe():
    device = Device(port="COM23", firmware="lxveos", connected=True)
    device.arm_state = "safe"
    return device


def test_board_specific_danger():
    line = "help; badble"
    assert safety.classify(line) == ""
    assert safety.device_danger(line, _lxveos_safe()) != ""
    assert safety.device_danger("start", None) == ""
    assert safety.device_danger("attack -t deauth", None)
    assert safety.device_danger("start", Device(port="COM3", firmware="marauder")) == ""


def _firmwares_with_target_actions():
    return [fw for fw in FIRMWARES
            if getattr(get_protocol_module(fw), "TARGET_ACTIONS", None)]


def _plain_target(target_type, ssid="HomeNet"):
    from src.models.target import Target

    return Target(mac="AA:BB:CC:DD:EE:FF", target_type=target_type, ssid=ssid, channel=6,
                  rssi=-40, device_source="COM7", extra={"index": 0})


@pytest.fixture(name="workspace")
def _workspace(monkeypatch, tmp_path):
    """Set test credentials before constructing the workspace with a fake port."""
    from tests.test_web_target_actions import Workspace

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    apps: list = []
    made: list = []
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]

    def start(firmware):
        ws = Workspace(monkeypatch, apps)
        conn = ws.board("COM3", firmware)
        ws.start(clock=clock)
        made.append(ws)
        return ws, conn

    yield start
    for ws in made:
        ws.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


#: The doubt a BW16's parser gives a row of a scan the app did not see start.
OUTSIDE = [{"reason": "outside", "numbers": [], "names": []}]


def _row(doubt=OUTSIDE, mac="AA:BB:CC:DD:EE:FF", kind=None):
    """Row 0 of the scan of the board on COM3, named Lab, in doubt as *doubt* says or not."""
    from src.models.target import Target, TargetType

    return Target(mac=mac, target_type=kind or TargetType.AP, ssid="Lab", channel=6,
                  device_source="COM3", extra={"index": 0, **({"doubt": doubt} if doubt else {})})


def _offered(ws, target, name):
    """The action *name* as the board on COM3 offers it for *target*, and as a click hands it on."""
    from src.core.action_resolver import ActionResolver

    resolver = ActionResolver(ws.dm)
    offered = next(action for action in resolver.offers(target)[0].actions if action.name == name)
    clicked = next(action for action in resolver.resolve(target)["COM3"] if action.name == name)
    return offered, clicked


def test_only_actions_using_an_uncertain_index_inherit_doubt(workspace):
    ws, _ = workspace("bw16")
    offered, _ = _offered(ws, _row(), "Deauth (this index)")
    assert offered.doubt and offered.lines == ("AT+DEAUTHIDX=0",)
    offered, _ = _offered(ws, _row(doubt=None), "Deauth (this index)")
    assert not offered.doubt and offered.danger
    ws, _ = workspace("marauder")
    offered, _ = _offered(ws, _row(), "Beacon Clone")
    assert not offered.uses_index and not offered.doubt and offered.danger


@pytest.mark.parametrize("firmware", _firmwares_with_target_actions())
def test_offers_match_resolved_actions(firmware):
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware=firmware, connected=True))
    resolver = ActionResolver(dm)
    seen = 0
    for target_type in get_protocol_module(firmware).TARGET_ACTIONS:
        target = _plain_target(target_type)
        offered = [action for port_actions in resolver.offers(target)
                   for action in port_actions.actions]
        rendered = resolver.resolve(target).get("COM7", [])
        assert [a.name for a in offered] == [a.name for a in rendered]
        seen += len(offered)
    assert seen


@pytest.mark.parametrize("firmware", _firmwares_with_target_actions())
def test_workspace_actions_include_number_checks(workspace, firmware):
    from src.models.target import Target

    ws, _ = workspace(firmware)
    resolver = ActionResolver(ws.dm)
    module = get_protocol_module(firmware)
    seen = 0
    for kind in module.TARGET_ACTIONS:
        target = Target(mac="AA:BB:CC:DD:EE:FF", target_type=kind, ssid="Lab", channel=6,
                        device_source="COM3", extra={"index": 0})
        ws.pool.add(target)
        boards = ws.actions(target.key).get_json()["boards"]
        offered = boards[0]["actions"] if boards else []
        rendered = resolver.resolve(target).get("COM3", [])
        assert [a["name"] for a in offered] == [a.name for a in rendered]
        for route in offered:
            if route["check"]:
                note = module.NUMBER_NOTE.format(index=0) + "\n\n"
                assert note in route["label"]
            seen += 1
    assert seen


@pytest.mark.parametrize("firmware", _firmwares_with_target_actions())
def test_workspace_asks_about_uncertain_rows_even_with_warnings_off(monkeypatch, workspace, firmware):
    ws, _ = workspace(firmware)
    resolver = ActionResolver(ws.dm)
    module = get_protocol_module(firmware)
    seen = set()
    rows = [(kind, doubt) for kind in module.TARGET_ACTIONS for doubt in (OUTSIDE, None)]
    for n, (kind, doubt) in enumerate(rows):
        target = _row(doubt=doubt, mac=f"AA:BB:CC:DD:EE:{n:02X}", kind=kind)
        ws.pool.add(target)
        boards = ws.actions(target.key).get_json()["boards"]
        offered = boards[0]["actions"] if boards else []
        rendered = resolver.resolve(target).get("COM3", [])
        assert [a["name"] for a in offered] == [a.name for a in rendered]
        for route in offered:
            for mode in ("on", "off"):
                _safety(monkeypatch, suppress=mode == "off")
                reply = ws.post("/api/targets/action", {
                    "target": target.key, "port": "COM3", "action": route["name"],
                    "lines": route["lines"]})
                asks = reply.status_code == 403 and reply.get_json()["needs_confirm"] is True
                assert asks is (bool(route["doubt"]) or (mode == "on" and bool(route["danger"])))
                seen.add((bool(route["doubt"]), mode, asks))
    assert seen
    assert (True, "off", True) in seen or not any(
        "{index}" in line for actions in module.TARGET_ACTIONS.values() for action in actions
        for line in (*action.pre_commands, action.command_template))


def _spellings(firmware, seed):
    """Vary case and whitespace and join each complete command to help in both orders."""
    import random
    import re

    names = [ci.name for ci in _no_arg_names(firmware) if ci.name.strip()]
    rng = random.Random(seed)
    lines = set(names)
    for name in names:
        mixed = "".join((ch.upper() if rng.getrandbits(1) else ch.lower()) if ch.isalpha() else ch
                        for ch in name)
        spaced = re.sub(r" +", lambda _m: " " * rng.randint(2, 4), name)
        lines.update((name.lower(), name.upper(), mixed, spaced, f"  {name}  "))
        for joint in ";&|":
            lines.update((f"help {joint} {name}", f"{name} {joint} help"))
    return sorted(lines)


@pytest.mark.parametrize("seed", [1729, 4242])
def test_typed_route_accepts_or_requests_confirmation_for_each_spelling(monkeypatch, tmp_path, seed):
    from tests.test_web_send_gate import Rig

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]

    apps: list = []
    try:
        for firmware in FIRMWARES:
            route = Rig(monkeypatch, apps)
            route.open("COM3", firmware)
            route.start(clock=clock)
            for line in _spellings(firmware, seed):
                written = line.strip()
                reply = route.post("/api/command", {"port": "COM3", "command": written})
                assert reply.status_code in (200, 403), (firmware, line, reply.get_json())
    finally:
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()
