"""Qt and the workspace must agree on when to ask for confirmation. Check the exact line for the
destination board, including changes in case, spacing and joined commands. All dialogs are
stubbed and Qt runs offscreen.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src.core import safety  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.protocols import PROTOCOL_DISPLAY_NAMES, PROTOCOLS, get_protocol  # noqa: E402

#: Catalog entries a board-independent check can miss.
MISSED = (("bluestress", "start"), ("ghost-esp", "SINKHOLE START"),
          ("bruce", "help; factory_reset"))

#: Every registered firmware with a catalog of its own.
FIRMWARES = sorted(name for name in PROTOCOLS if name not in ("generic", "raw"))


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _default_settings(monkeypatch):
    """Settings as a fresh install has them: a dangerous command is asked about."""
    import src.config.settings as settings
    import src.ui.qt.device_tab as device_tab
    import src.ui.qt.operate_tab as operate_tab

    for module in (settings, device_tab, operate_tab):
        monkeypatch.setattr(module, "load_settings", lambda: {})


class _Asker:
    def __init__(self, answer):
        self.answer = answer
        self.asked: list[str] = []

    def __call__(self, _parent, _title, text, *_rest):
        self.asked.append(text)
        return self.answer


def _answer(monkeypatch, answer) -> _Asker:
    asker = _Asker(answer)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(asker))
    return asker


class _Conn:
    is_connected = True

    def __init__(self):
        self.written: list[str] = []
        self.line_ending = "\n"

    def write(self, line):
        self.written.append(line)


def _no_arg_names(firmware):
    """The catalog entries of *firmware* that take no value."""
    return [ci for ci in get_protocol(firmware).get_commands()
            if not any(ch in ci.name for ch in "<>[]")]


def test_the_old_reading_alone_misses_what_the_one_reading_finds():
    for firmware, line in MISSED:
        info = get_protocol(firmware).command_info(line)
        assert safety.classify(line, info) == "", line
        assert safety.command_danger(line, firmware) != "", line


def _devices_tab(qapp, device, box=None):
    """Set the firmware box before selecting the board to reproduce a switch from another device."""
    from src.ui.qt.device_tab import DeviceTab

    dm = DeviceManager()
    tab = DeviceTab(dm)
    if box is not None:
        tab._firmware_combo.setCurrentText(PROTOCOL_DISPLAY_NAMES[box])
    dm.add_device(device)
    conn = _Conn()
    tab._active_port = device.port
    tab._active_conn = conn
    return tab, conn


def _type(tab, line):
    tab._cmd_input.setText(line)
    tab._on_send()


@pytest.mark.parametrize("firmware,line", MISSED)
def test_devices_send_asks_a_line_its_board_calls_dangerous(qapp, monkeypatch, firmware, line):
    tab, conn = _devices_tab(qapp, Device(port="COM7", firmware=firmware, connected=True))

    no = _answer(monkeypatch, QMessageBox.No)
    _type(tab, line)
    assert len(no.asked) == 1
    assert conn.written == []

    yes = _answer(monkeypatch, QMessageBox.Yes)
    _type(tab, line)
    assert len(yes.asked) == 1
    assert conn.written == [line]


def test_devices_send_reads_the_board_over_the_firmware_box(qapp, monkeypatch):
    tab, conn = _devices_tab(qapp, Device(port="COM7", firmware="bluestress", connected=True),
                             box="marauder")
    no = _answer(monkeypatch, QMessageBox.No)
    _type(tab, "start")
    assert len(no.asked) == 1
    assert conn.written == []


@pytest.mark.parametrize("line", ["START", "start"])
def test_devices_send_keeps_the_firmware_box_for_a_board_of_no_firmware(qapp, monkeypatch, line):
    tab, conn = _devices_tab(qapp, Device(port="COM7", connected=True), box="bluestress")
    no = _answer(monkeypatch, QMessageBox.No)
    _type(tab, line)
    assert len(no.asked) == 1
    assert conn.written == []


def test_devices_send_reads_the_line_once_its_value_is_filled(qapp, monkeypatch):
    from src.core.placeholders import substitute_tokens

    tab, conn = _devices_tab(qapp, Device(port="COM7", firmware="bruce", connected=True))
    monkeypatch.setattr(tab, "_resolve_placeholders",
                        lambda cmd, _ci: substitute_tokens(cmd, ["x; factory_reset"]))
    no = _answer(monkeypatch, QMessageBox.No)
    _type(tab, "display <option>")
    assert len(no.asked) == 1
    assert conn.written == []


@pytest.mark.parametrize("firmware", FIRMWARES)
def test_devices_send_asks_a_catalog_command_as_before(qapp, monkeypatch, firmware):
    tab, conn = _devices_tab(qapp, Device(port="COM7", firmware=firmware, connected=True))
    for ci in _no_arg_names(firmware):
        yes = _answer(monkeypatch, QMessageBox.Yes)
        _type(tab, ci.name)
        assert len(yes.asked) == bool(safety.classify(ci.name, ci)), ci.name
        assert conn.written[-1] == ci.name


class _OneBoard:
    def __init__(self, device, conn):
        self._device = device
        self._conn = conn

    def list_devices(self):
        return [self._device]

    def get_device(self, port):
        return self._device if port == self._device.port else None

    def get_connection(self, port):
        return self._conn if port == self._device.port else None


def _operate_tab(qapp, device):
    from src.ui.qt.operate_tab import OperateTab

    conn = _Conn()
    tab = OperateTab(_OneBoard(device, conn))
    tab._active_port = device.port
    return tab, conn


def _lxveos_safe():
    device = Device(port="COM23", firmware="lxveos", connected=True)
    device.arm_state = "safe"
    return device


def _refused(tab) -> bool:
    return "[blocked:" in tab._log.toPlainText()


@pytest.mark.parametrize("firmware,line", MISSED)
def test_operate_send_asks_a_line_its_board_calls_dangerous(qapp, monkeypatch, firmware, line):
    tab, conn = _operate_tab(qapp, Device(port="COM7", firmware=firmware, connected=True))

    no = _answer(monkeypatch, QMessageBox.No)
    tab._send(line)
    assert len(no.asked) == 1
    assert conn.written == []

    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._send(line)
    assert len(yes.asked) == 1
    assert conn.written == [line]


def test_operate_send_reads_the_line_once_its_value_is_filled(qapp, monkeypatch):
    from src.core import op_spec

    tab, conn = _operate_tab(qapp, Device(port="COM7", firmware="bruce", connected=True))
    entry = get_protocol("bruce").command_info("display <option>")
    no = _answer(monkeypatch, QMessageBox.No)
    tab._send(op_spec.op_command(entry, "x; factory_reset"), entry)
    assert len(no.asked) == 1
    assert conn.written == []


@pytest.mark.parametrize("firmware", FIRMWARES)
def test_operate_send_asks_a_catalog_command_as_before(qapp, monkeypatch, firmware):
    device = Device(port="COM7", firmware=firmware, connected=True)
    device.arm_state = "armed"
    tab, conn = _operate_tab(qapp, device)
    for ci in _no_arg_names(firmware):
        yes = _answer(monkeypatch, QMessageBox.Yes)
        tab._send(ci.name, ci)
        assert len(yes.asked) == bool(safety.classify(ci.name, ci)), ci.name
        assert conn.written[-1] == ci.name


def test_operate_lockout_refuses_on_an_unarmed_board_what_it_refused_before(qapp, monkeypatch):
    for ci in _no_arg_names("lxveos"):
        tab, conn = _operate_tab(qapp, _lxveos_safe())
        yes = _answer(monkeypatch, QMessageBox.Yes)
        tab._send(ci.name, ci)
        dangerous = bool(safety.classify(ci.name, ci))
        assert _refused(tab) is dangerous, ci.name
        assert conn.written == ([] if dangerous else [ci.name]), ci.name
        assert yes.asked == [], ci.name


@pytest.mark.parametrize("line", ["arm", "disarm", "arm 1234"])
def test_operate_arm_lines_are_never_asked_nor_refused(qapp, monkeypatch, line):
    tab, conn = _operate_tab(qapp, _lxveos_safe())
    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._send(line)
    assert yes.asked == []
    assert not _refused(tab)
    assert conn.written == [line]


@pytest.mark.parametrize("firmware", FIRMWARES)
def test_operate_stop_verb_is_asked_as_before(qapp, monkeypatch, firmware):
    from src.ui.qt.main_window import CyberControllerWindow

    stop = CyberControllerWindow._first_stop_verb(get_protocol(firmware))
    if stop is None:
        pytest.skip(f"{firmware} has no stop verb")
    device = Device(port="COM7", firmware=firmware, connected=True)
    device.arm_state = "safe"
    tab, conn = _operate_tab(qapp, device)
    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._send(stop.name, stop)
    assert len(yes.asked) == bool(safety.classify(stop.name, stop))
    assert not _refused(tab)
    assert conn.written == [stop.name]


def test_operate_asks_on_an_unarmed_board_and_sends_on_yes(qapp, monkeypatch):
    line = "help; badble"
    assert safety.classify(line) == ""
    assert safety.device_danger(line, _lxveos_safe()) != ""
    tab, conn = _operate_tab(qapp, _lxveos_safe())

    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._send(line)
    assert len(yes.asked) == 1
    assert not _refused(tab)
    assert conn.written == [line]


def _network_tab(qapp, *devices):
    from src.core.action_resolver import ActionResolver
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.network_tab import NetworkTab

    dm = DeviceManager()
    for device in devices:
        dm.add_device(device)
    sent: list[tuple[str, str]] = []
    tab = NetworkTab(dm, TargetPool(EventBus()), ActionResolver(dm),
                     lambda port, line: sent.append((port, line)))
    return tab, sent


@pytest.mark.parametrize("firmware,line", MISSED)
def test_network_command_asks_a_line_its_board_calls_dangerous(qapp, monkeypatch, firmware, line):
    tab, sent = _network_tab(qapp, Device(port="COM7", firmware=firmware, connected=True))

    no = _answer(monkeypatch, QMessageBox.No)
    tab._run_device_cmd("COM7", line)
    assert len(no.asked) == 1
    assert sent == []

    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._run_device_cmd("COM7", line)
    assert len(yes.asked) == 1
    assert sent == [("COM7", line)]


def test_network_command_with_no_device_manager_is_read_for_a_board_not_known(qapp, monkeypatch):
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.network_tab import NetworkTab

    sent: list[str] = []
    tab = NetworkTab(None, TargetPool(EventBus()), None, lambda _port, line: sent.append(line))
    assert safety.device_danger("start", None) == ""
    assert safety.device_danger("attack -t deauth", None)

    def send(line):
        try:
            tab._run_device_cmd("COM3", line)
        except AttributeError as exc:
            pytest.fail(f"the tab with no device manager raised: {exc}")

    no = _answer(monkeypatch, QMessageBox.No)
    send("start")
    assert no.asked == []
    assert sent == ["start"]

    send("attack -t deauth")
    assert len(no.asked) == 1
    assert sent == ["start"]

    _answer(monkeypatch, QMessageBox.Yes)
    send("attack -t deauth")
    assert sent == ["start", "attack -t deauth"]


def _menu_leaves(entries):
    """The commands of a board's menu, its submenus opened: (label, what a click does)."""
    for label, action in entries:
        if callable(action):
            yield label, action
        else:
            yield from _menu_leaves(action)


@pytest.mark.parametrize("firmware", FIRMWARES)
def test_network_menu_asks_a_catalog_command_as_before(qapp, monkeypatch, firmware):
    device = Device(port="COM7", firmware=firmware, connected=True)
    tab, sent = _network_tab(qapp, device)
    entries = {ci.name: ci for ci in _no_arg_names(firmware)}
    leaves = [(label, click) for label, click in _menu_leaves(tab._device_actions(device))
              if label in entries]
    assert {name for name, _click in leaves} == set(entries)
    for name, click in leaves:
        yes = _answer(monkeypatch, QMessageBox.Yes)
        click()
        assert len(yes.asked) == bool(safety.classify(name, entries[name])), name
        assert sent[-1] == ("COM7", name)


class _TargetGate:
    """Exercise the same target action from the Network and Targets tabs."""

    def __init__(self, door, monkeypatch, *devices):
        from src.core.action_resolver import ActionResolver
        from src.core.cross_comm import EventBus, TargetPool

        self.dispatched: list[tuple[str, str]] = []
        #: The lines of each action handed on, in the order they would be written.
        self.lines: list[tuple[str, ...]] = []

        def dispatch(action, port, _dm, **_kw):
            self.dispatched.append((action.name, port))
            self.lines.append((*action.pre_commands, action.command_template))
            return True

        self.dm = DeviceManager()
        for device in devices:
            self.dm.add_device(device)
        self.resolver = ActionResolver(self.dm)
        self.door = door
        if door == "network":
            from src.ui.qt.network_tab import NetworkTab

            monkeypatch.setattr("src.core.action_resolver.execute_action", dispatch)
            self.tab = NetworkTab(self.dm, TargetPool(EventBus()), self.resolver, None)
        else:
            import src.ui.qt.targets_tab as targets_tab

            monkeypatch.setattr(targets_tab, "_HAS_ACTION_RESOLVER", True)
            monkeypatch.setattr(targets_tab, "_execute_action_fn", dispatch)
            bus = EventBus()
            self.tab = targets_tab.TargetsTab(TargetPool(bus), bus, self.dm, self.resolver)

    def fire(self, action, port, target) -> bool:
        before = len(self.dispatched)
        if self.door == "network":
            self.tab._run_target_action(action, port, target)
        else:
            self.tab._execute_action(action, port, target)
        return len(self.dispatched) > before


DOORS = ("network", "targets")


def _plain_target(target_type, ssid="HomeNet"):
    from src.models.target import Target

    return Target(mac="AA:BB:CC:DD:EE:FF", target_type=target_type, ssid=ssid, channel=6,
                  rssi=-40, device_source="COM7", extra={"index": 0})


@pytest.mark.parametrize("door", DOORS)
def test_target_action_asks_a_line_its_board_calls_dangerous(qapp, monkeypatch, door):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    gate = _TargetGate(door, monkeypatch, Device(port="COM7", firmware="bluestress",
                                                 connected=True))
    join = TargetAction("Join", "join -a x;start", "x", ActionCategory.UTILITY)
    target = _plain_target(TargetType.AP)

    no = _answer(monkeypatch, QMessageBox.No)
    assert not gate.fire(join, "COM7", target)
    assert len(no.asked) == 1

    yes = _answer(monkeypatch, QMessageBox.Yes)
    assert gate.fire(join, "COM7", target)
    assert len(yes.asked) == 1
    assert gate.dispatched == [("Join", "COM7")]


@pytest.mark.parametrize("door", DOORS)
def test_target_action_reads_a_board_known_only_by_its_name(qapp, monkeypatch, door):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    gate = _TargetGate(door, monkeypatch, Device(port="COM7", name="bluestress", connected=True))
    join = TargetAction("Join", "join -a x;start", "x", ActionCategory.UTILITY)
    no = _answer(monkeypatch, QMessageBox.No)
    assert not gate.fire(join, "COM7", _plain_target(TargetType.AP))
    assert len(no.asked) == 1


@pytest.mark.parametrize("door", DOORS)
def test_target_action_reads_the_lines_before_its_command(qapp, monkeypatch, door):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    gate = _TargetGate(door, monkeypatch, Device(port="COM7", firmware="bluestress",
                                                 connected=True))
    join = TargetAction("Join", "STATUS", "x", ActionCategory.UTILITY, pre_commands=["start"])
    no = _answer(monkeypatch, QMessageBox.No)
    assert not gate.fire(join, "COM7", _plain_target(TargetType.AP))
    assert len(no.asked) == 1


def _firmwares_with_target_actions():
    from src.protocols import get_protocol_module

    return [fw for fw in FIRMWARES
            if getattr(get_protocol_module(fw), "TARGET_ACTIONS", None)]


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("firmware", _firmwares_with_target_actions())
def test_target_action_asks_what_the_workspace_asks(qapp, monkeypatch, door, firmware):
    from src.protocols import get_protocol_module

    gate = _TargetGate(door, monkeypatch, Device(port="COM7", firmware=firmware, connected=True))
    seen = 0
    for target_type in get_protocol_module(firmware).TARGET_ACTIONS:
        target = _plain_target(target_type)
        offered = [action for port_actions in gate.resolver.offers(target)
                   for action in port_actions.actions]
        rendered = gate.resolver.resolve(target).get("COM7", [])
        assert [a.name for a in offered] == [a.name for a in rendered]
        for offer, action in zip(offered, rendered):
            no = _answer(monkeypatch, QMessageBox.No)
            went = gate.fire(action, "COM7", target)
            assert len(no.asked) == bool(offer.danger), (target_type, action.name)
            assert went is not bool(offer.danger), (target_type, action.name)
            seen += 1
    assert seen


@pytest.mark.parametrize("door", DOORS)
def test_a_network_name_can_add_a_question_to_a_target_action(qapp, monkeypatch, door):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    gate = _TargetGate(door, monkeypatch, Device(port="COM7", firmware="bluestress",
                                                 connected=True))
    target = _plain_target(TargetType.AP, ssid="x;start")
    join = gate.resolver._render_action(
        TargetAction("Join", "join {ssid}", "x", ActionCategory.UTILITY), target)
    assert join.command_template == "join x;start"

    no = _answer(monkeypatch, QMessageBox.No)
    assert not gate.fire(join, "COM7", target)
    assert len(no.asked) == 1


@pytest.mark.parametrize("door", DOORS)
def test_target_action_question_names_each_line_a_yes_writes(qapp, monkeypatch, door):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    gate = _TargetGate(door, monkeypatch, Device(port="COM3", firmware="bluestress",
                                                 connected=True))
    join = TargetAction("Join", "STATUS", "x", ActionCategory.UTILITY, pre_commands=["start"])
    target = _plain_target(TargetType.AP)

    no = _answer(monkeypatch, QMessageBox.No)
    assert not gate.fire(join, "COM3", target)
    assert len(no.asked) == 1
    assert "start ; STATUS" in no.asked[0]

    yes = _answer(monkeypatch, QMessageBox.Yes)
    assert gate.fire(join, "COM3", target)
    assert yes.asked == no.asked
    assert gate.lines == [("start", "STATUS")]


@pytest.mark.parametrize("door", DOORS)
def test_target_action_of_one_line_and_no_number_is_asked_as_before(qapp, monkeypatch, door):
    from src.core.action_resolver import action_danger
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    gate = _TargetGate(door, monkeypatch, Device(port="COM3", firmware="bluestress",
                                                 connected=True))
    join = TargetAction("Join", "join -a x;start", "x", ActionCategory.UTILITY)
    danger = action_danger(("join -a x;start",), ActionCategory.UTILITY, "bluestress")
    no = _answer(monkeypatch, QMessageBox.No)
    gate.fire(join, "COM3", _plain_target(TargetType.AP))
    assert no.asked == [safety.lab_only_warning_text("join -a x;start", danger)]


@pytest.mark.parametrize("category,asked", [("UTILITY", 0), ("ATTACK", 1)])
def test_targets_tab_with_no_device_manager_says_so(qapp, monkeypatch, category, asked):
    from src.core.cross_comm import EventBus, TargetPool
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType
    from src.ui.qt.targets_tab import TargetsTab

    bus = EventBus()
    said: list[dict] = []
    monkeypatch.setattr(bus, "publish", lambda _topic, data: said.append(data))
    tab = TargetsTab(TargetPool(bus), bus, None, None)
    action = TargetAction("Review", "status", "x", ActionCategory[category])
    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._execute_action(action, "COM3", _plain_target(TargetType.AP))
    assert len(yes.asked) == asked
    assert [(data["status"], data["detail"]) for data in said] == [
        ("failed", "No device manager available")]


def _fallback(monkeypatch):
    """The Targets tab with no action resolver, on a BlueStress board: the tab and the connection
    its own fallback writes to."""
    import src.ui.qt.targets_tab as targets_tab

    gate = _TargetGate("targets", monkeypatch, Device(port="COM3", firmware="bluestress",
                                                      connected=True))
    conn = _Conn()
    monkeypatch.setattr(gate.dm, "get_connection", lambda _port: conn)
    monkeypatch.setattr(targets_tab, "_HAS_ACTION_RESOLVER", False)
    return gate.tab, conn


def test_targets_fallback_asks_about_the_line_a_network_name_fills_in(qapp, monkeypatch):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    tab, conn = _fallback(monkeypatch)
    join = TargetAction("Join", "join {ssid}", "x", ActionCategory.UTILITY)
    target = _plain_target(TargetType.AP, ssid="x;start")

    no = _answer(monkeypatch, QMessageBox.No)
    tab._execute_action(join, "COM3", target)
    assert len(no.asked) == 1
    assert "join x;start" in no.asked[0]
    assert conn.written == []

    _answer(monkeypatch, QMessageBox.Yes)
    tab._execute_action(join, "COM3", target)
    assert conn.written == ["join x;start"]


def test_targets_fallback_names_and_writes_the_filled_line(qapp, monkeypatch):
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType

    tab, conn = _fallback(monkeypatch)
    join = TargetAction("Join", "join {ssid} {channel} {mac}", "x", ActionCategory.ATTACK)
    yes = _answer(monkeypatch, QMessageBox.Yes)
    tab._execute_action(join, "COM3", _plain_target(TargetType.AP, ssid="Lab"))
    assert len(yes.asked) == 1
    assert "join Lab 6 AA:BB:CC:DD:EE:FF" in yes.asked[0]
    assert "{" not in yes.asked[0]
    assert conn.written == ["join Lab 6 AA:BB:CC:DD:EE:FF"]


@pytest.fixture
def workspace(monkeypatch, tmp_path):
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


def _doors_on(dm):
    """Both tabs share the manager and use the real action executor."""
    from src.core.action_resolver import ActionResolver
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.network_tab import NetworkTab
    from src.ui.qt.targets_tab import TargetsTab

    bus = EventBus()
    network = NetworkTab(dm, TargetPool(EventBus()), ActionResolver(dm), None)
    targets = TargetsTab(TargetPool(bus), bus, dm, ActionResolver(dm))
    return (("network", lambda action, target: network._run_target_action(action, "COM3",
                                                                          target)),
            ("targets", lambda action, target: targets._execute_action(action, "COM3", target)))


@pytest.mark.parametrize("door", DOORS)
def test_target_action_question_names_its_own_lines_when_the_list_changed_since(
        qapp, monkeypatch, workspace, door):
    """The network has been renamed since the menu opened. The question must describe the lines the
    click will actually send.
    """
    from src.core.action_resolver import ActionResolver
    from src.models.target import Target, TargetType

    ws, conn = workspace("marauder")
    target = Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, ssid="Lab", channel=6,
                    device_source="COM3", extra={"index": 0})
    clone = next(action for action in ActionResolver(ws.dm).resolve(target)["COM3"]
                 if action.name == "Beacon Clone")
    target.ssid = "Other"
    fire = dict(_doors_on(ws.dm))[door]

    no = _answer(monkeypatch, QMessageBox.No)
    fire(clone, target)
    assert len(no.asked) == 1
    assert 'ssid -a -n "Lab" ; attack -t beacon -l' in no.asked[0]
    assert "Other" not in no.asked[0]
    assert conn.wire == []


def test_target_action_question_takes_the_words_of_the_board_it_writes_to():
    """Two boards offer identical actions. Only the board with a warning about its network number
    should show one.
    """
    from src.core.action_resolver import OfferedAction, PortActions, ask_words_without_check
    from src.models.action import ActionCategory

    lines = ("select -a 0", "attack -t deauth")

    def offered(note):
        return OfferedAction(name="Deauth AP", category=ActionCategory.ATTACK, description="",
                             lines=lines, danger=safety.LAB_ONLY, needs_argument=False,
                             uses_index=True, chain_events=(), doubt="", note=note,
                             names=(), check="")

    offers = [PortActions("COM4", "bw16", (offered("COM4 acts on its own row 0."),)),
              PortActions("COM3", "marauder", (offered(""),))]
    words = ask_words_without_check(offers, "COM3", "Deauth AP", lines, safety.LAB_ONLY, {})
    assert words == safety.lab_only_warning_text("select -a 0 ; attack -t deauth",
                                                 safety.LAB_ONLY)


#: Qt sends without the preliminary number lookup used by the workspace.
NOT_ASKED = ("This window does not ask the board which network the number stands for now "
             "before it sends the action.")


def _words_here(route, module) -> str:
    if not route["check"]:
        return route["label"]
    note = module.NUMBER_NOTE.format(index=0) + "\n\n"
    assert note in route["label"]
    return route["label"].replace(note, NOT_ASKED + "\n\n")


def test_target_action_question_says_the_window_does_not_ask_the_board_its_number():
    """Replace the workspace lookup notice only where Qt skips that lookup. Preserve other board
    notes.
    """
    from src.core.action_resolver import OfferedAction, PortActions, ask_words_without_check
    from src.models.action import ActionCategory

    lines = ("select -a 0", "attack -t deauth")
    note = "The board acts on its own number 0. The app asks it first."
    warning = safety.lab_only_warning_text("select -a 0 ; attack -t deauth", safety.LAB_ONLY)
    read = "The board's list read at row 0: Lab"

    def words(check):
        offered = OfferedAction(name="Deauth AP", category=ActionCategory.ATTACK, description="",
                                lines=lines, danger=safety.LAB_ONLY, needs_argument=False,
                                uses_index=True, chain_events=(), doubt="", note=note,
                                names=((0, "Lab"),), check=check)
        return ask_words_without_check([PortActions("COM3", "marauder", (offered,))], "COM3",
                                       "Deauth AP", lines, safety.LAB_ONLY, {})

    assert words("info -a 0") == "\n\n".join((NOT_ASKED, warning, read))
    assert words("") == "\n\n".join((note, warning, read))


@pytest.mark.parametrize("firmware", _firmwares_with_target_actions())
def test_target_action_is_asked_with_the_workspaces_words_and_writes_what_they_name(
        qapp, monkeypatch, workspace, firmware):
    """Both tabs must show the planned lines in order. Refusal writes nothing. Confirmation sends
    those exact lines.
    """
    from src.core.action_resolver import ActionResolver
    from src.models.target import Target
    from src.protocols import get_protocol_module

    ws, conn = workspace(firmware)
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
        for route, action in zip(offered, rendered):
            words = _words_here(route, module)
            for door, fire in _doors_on(ws.dm):
                conn.wire.clear()
                no = _answer(monkeypatch, QMessageBox.No)
                fire(action, target)
                assert no.asked == ([words] if route["danger"] else []), (door, route["name"])
                if route["danger"]:
                    assert " ; ".join(route["lines"]) in no.asked[0]
                    assert conn.wire == [], (door, route["name"])
                conn.wire.clear()
                _answer(monkeypatch, QMessageBox.Yes)
                fire(action, target)
                written = [line.removesuffix(conn.line_ending) for line in conn.wire]
                assert written == route["lines"], (door, route["name"])
                seen += 1
    assert seen


#: The doubt a BW16's parser gives a row of a scan the app did not see start.
OUTSIDE = [{"reason": "outside", "numbers": [], "names": []}]

#: The two ways a person turns the questions off.
WARNINGS_OFF = ({"confirm": False}, {"suppress": True})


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


def _sent(conn) -> list[str]:
    return [line.removesuffix(conn.line_ending) for line in conn.wire]


@pytest.mark.parametrize("off", WARNINGS_OFF, ids=("confirm-off", "suppress-all"))
@pytest.mark.parametrize("door", DOORS)
def test_a_doubtful_row_is_asked_about_with_the_questions_turned_off(
        qapp, monkeypatch, workspace, door, off):
    """Turning off danger prompts cannot resolve uncertainty about which network a number
    identifies.
    """
    from src.core.action_resolver import ask_words

    ws, conn = workspace("bw16")
    target = _row()
    offered, deauth = _offered(ws, target, "Deauth (this index)")
    assert offered.doubt and offered.lines == ("AT+DEAUTHIDX=0",)
    fire = dict(_doors_on(ws.dm))[door]
    _safety(monkeypatch, **off)

    no = _answer(monkeypatch, QMessageBox.No)
    fire(deauth, target)
    assert no.asked == [ask_words(offered)]
    assert offered.doubt in no.asked[0]
    assert conn.wire == []

    yes = _answer(monkeypatch, QMessageBox.Yes)
    fire(deauth, target)
    assert yes.asked == no.asked
    assert conn.wire == ["AT+DEAUTHIDX=0" + conn.line_ending]


@pytest.mark.parametrize("door", DOORS)
def test_a_doubtful_row_is_asked_once_with_the_doubt_when_the_questions_are_on(
        qapp, monkeypatch, workspace, door):
    from src.core.action_resolver import ask_words

    ws, conn = workspace("bw16")
    target = _row()
    offered, deauth = _offered(ws, target, "Deauth (this index)")
    fire = dict(_doors_on(ws.dm))[door]

    no = _answer(monkeypatch, QMessageBox.No)
    fire(deauth, target)
    assert no.asked == [ask_words(offered)]
    assert offered.doubt in no.asked[0] and offered.danger
    assert conn.wire == []


@pytest.mark.parametrize("door", DOORS)
def test_a_row_in_no_doubt_goes_unasked_with_the_questions_off_as_before(
        qapp, monkeypatch, workspace, door):
    ws, conn = workspace("bw16")
    target = _row(doubt=None)
    offered, deauth = _offered(ws, target, "Deauth (this index)")
    assert not offered.doubt and offered.danger
    fire = dict(_doors_on(ws.dm))[door]
    _safety(monkeypatch, suppress=True)

    no = _answer(monkeypatch, QMessageBox.No)
    fire(deauth, target)
    assert no.asked == []
    assert conn.wire == ["AT+DEAUTHIDX=0" + conn.line_ending]


@pytest.mark.parametrize("door", DOORS)
def test_a_row_in_no_doubt_is_asked_with_the_questions_on_as_before(
        qapp, monkeypatch, workspace, door):
    from src.protocols import bw16

    ws, conn = workspace("bw16")
    target = _row(doubt=None)
    offered, deauth = _offered(ws, target, "Deauth (this index)")
    fire = dict(_doors_on(ws.dm))[door]

    no = _answer(monkeypatch, QMessageBox.No)
    fire(deauth, target)
    assert no.asked == ["\n\n".join((
        bw16.NUMBER_NOTE.format(index=0),
        safety.lab_only_warning_text("AT+DEAUTHIDX=0", offered.danger),
        "The board's list read at row 0: Lab"))]
    assert conn.wire == []
    _answer(monkeypatch, QMessageBox.Yes)
    fire(deauth, target)
    assert conn.wire == ["AT+DEAUTHIDX=0" + conn.line_ending]


@pytest.mark.parametrize("door", DOORS)
def test_an_action_on_no_number_has_no_doubt_on_a_doubtful_row(qapp, monkeypatch, workspace,
                                                                door):
    """Beacon Clone uses the network name, so an uncertain row number has no bearing on it."""
    from src.core.action_resolver import ask_words

    ws, conn = workspace("marauder")
    target = _row()
    offered, clone = _offered(ws, target, "Beacon Clone")
    assert not offered.uses_index and not offered.doubt and offered.danger
    fire = dict(_doors_on(ws.dm))[door]

    _safety(monkeypatch, suppress=True)
    off = _answer(monkeypatch, QMessageBox.No)
    fire(clone, target)
    assert off.asked == []
    assert _sent(conn) == list(offered.lines)

    conn.wire.clear()
    _safety(monkeypatch)
    on = _answer(monkeypatch, QMessageBox.No)
    fire(clone, target)
    assert on.asked == [ask_words(offered)]
    assert "row" not in on.asked[0]
    assert conn.wire == []


@pytest.mark.parametrize("firmware", _firmwares_with_target_actions())
def test_target_action_is_asked_where_the_workspace_asks_on_a_doubtful_row_too(
        qapp, monkeypatch, workspace, firmware):
    """Use the workspace route as the reference for both tabs, including uncertain scan rows with
    danger questions disabled.
    """
    from src.core.action_resolver import ActionResolver
    from src.protocols import get_protocol_module

    ws, conn = workspace(firmware)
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
        for route, action in zip(offered, rendered):
            for mode in ("on", "off"):
                _safety(monkeypatch, suppress=mode == "off")
                reply = ws.post("/api/targets/action", {
                    "target": target.key, "port": "COM3", "action": route["name"],
                    "lines": route["lines"]})
                asks = reply.status_code == 403 and reply.get_json()["needs_confirm"] is True
                assert asks is (bool(route["doubt"]) or (mode == "on" and bool(route["danger"])))
                for door, fire in _doors_on(ws.dm):
                    case = (door, mode, kind, bool(doubt), route["name"])
                    conn.wire.clear()
                    no = _answer(monkeypatch, QMessageBox.No)
                    fire(action, target)
                    assert no.asked == ([_words_here(route, module)] if asks else []), case
                    if asks:
                        assert conn.wire == [], case
                    conn.wire.clear()
                    _answer(monkeypatch, QMessageBox.Yes)
                    fire(action, target)
                    assert _sent(conn) == route["lines"], case
                seen.add((bool(route["doubt"]), mode, asks))
    assert seen
    assert (True, "off", True) in seen or not any(
        "{index}" in line for actions in module.TARGET_ACTIONS.values() for action in actions
        for line in (*action.pre_commands, action.command_template))


def _terminal(*devices):
    """Keep each connection so the test can check which port received the line."""
    from types import SimpleNamespace

    from PyQt5.QtWidgets import QComboBox, QLineEdit, QTextEdit

    dm = DeviceManager()
    for device in devices:
        dm.add_device(device)
    conns = {device.port: _Conn() for device in devices}
    target = QComboBox()
    target.addItem("Device(s)", "serial")
    window = SimpleNamespace(
        _pterm_input=QLineEdit(), _pterm_target=target, _pterm_tool_proc=None,
        _pterm_conns=conns, _pterm_port_colors={}, _pterm_checked_ports=lambda: [],
        _resolve_pterm_send_targets=lambda checked, connected: list(connected),
        _pterm_output=QTextEdit(), _dm=dm)
    return window, conns


def _terminal_send(window, line):
    from src.ui.qt.main_window import CyberControllerWindow

    window._pterm_input.setText(line)
    CyberControllerWindow._pterm_on_send(window)


def _quick_send(monkeypatch, device):
    from types import SimpleNamespace

    from PyQt5.QtWidgets import QInputDialog, QTextEdit

    from src.ui.qt.main_window import CyberControllerWindow

    dm = DeviceManager()
    dm.add_device(device)
    conn = _Conn()
    window = SimpleNamespace(_dm=dm, _device_tab=SimpleNamespace(
        _active_conn=conn, _active_port=device.port, _terminal=QTextEdit()))

    def send(line):
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_a: (line, True)))
        CyberControllerWindow._on_quick_send_command(window)
    return send, conn


@pytest.mark.parametrize("firmware,line", MISSED)
def test_terminal_asks_a_line_its_board_calls_dangerous(qapp, monkeypatch, firmware, line):
    window, conns = _terminal(Device(port="COM3", firmware=firmware, connected=True))

    no = _answer(monkeypatch, QMessageBox.No)
    _terminal_send(window, line)
    assert len(no.asked) == 1
    assert conns["COM3"].written == []

    yes = _answer(monkeypatch, QMessageBox.Yes)
    _terminal_send(window, line)
    assert yes.asked == no.asked
    assert conns["COM3"].written == [line]


def test_terminal_asks_once_by_the_worst_board_and_no_writes_to_none(qapp, monkeypatch):
    window, conns = _terminal(Device(port="COM3", firmware="marauder", connected=True),
                              Device(port="COM4", firmware="bluestress", connected=True))
    assert safety.device_danger("start", Device(port="COM3", firmware="marauder")) == ""

    no = _answer(monkeypatch, QMessageBox.No)
    _terminal_send(window, "start")
    assert len(no.asked) == 1
    assert conns["COM3"].written == conns["COM4"].written == []

    _answer(monkeypatch, QMessageBox.Yes)
    _terminal_send(window, "start")
    assert conns["COM3"].written == conns["COM4"].written == ["start"]


@pytest.mark.parametrize("firmware,line", MISSED)
def test_quick_send_asks_a_line_its_board_calls_dangerous(qapp, monkeypatch, firmware, line):
    send, conn = _quick_send(monkeypatch, Device(port="COM3", firmware=firmware, connected=True))

    no = _answer(monkeypatch, QMessageBox.No)
    send(line)
    assert len(no.asked) == 1
    assert conn.written == []

    yes = _answer(monkeypatch, QMessageBox.Yes)
    send(line)
    assert yes.asked == no.asked
    assert conn.written == [line]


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
def test_terminal_and_quick_send_ask_exactly_what_the_typed_route_asks(qapp, monkeypatch,
                                                                       tmp_path, seed):
    """Both send paths trim surrounding whitespace before checking the command."""
    from tests.test_web_send_gate import Rig

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]

    apps: list = []
    yes = _answer(monkeypatch, QMessageBox.Yes)
    wrong = []
    try:
        for firmware in FIRMWARES:
            route = Rig(monkeypatch, apps)
            route.open("COM3", firmware)
            route.start(clock=clock)
            device = Device(port="COM3", firmware=firmware, connected=True)
            window, conns = _terminal(device)
            quick, quick_conn = _quick_send(monkeypatch, device)
            for line in _spellings(firmware, seed):
                written = line.strip()
                reply = route.post("/api/command", {"port": "COM3", "command": written})
                assert reply.status_code in (200, 403), (firmware, line, reply.get_json())
                asks = reply.status_code == 403 and reply.get_json().get("needs_confirm") is True
                for door, send, conn in (("terminal", lambda: _terminal_send(window, line),
                                          conns["COM3"]),
                                         ("quick send", lambda: quick(line), quick_conn)):
                    yes.asked.clear()
                    conn.written.clear()
                    send()
                    if bool(yes.asked) != asks or conn.written != [written]:
                        wrong.append((door, firmware, line, asks, len(yes.asked),
                                      list(conn.written)))
    finally:
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()
    assert wrong == []


class _MacroBoard:
    def __init__(self, device):
        self._device = device
        self.conn = _Conn()

    def scan_ports(self):
        return [self._device]

    def get_device(self, port):
        return self._device if port == self._device.port else None

    def get_connection(self, port):
        return self.conn if port == self._device.port else None

    def bind(self, port):
        return self.conn if port == self._device.port else None


def _play(qapp, monkeypatch, tmp_path, firmware, macro, answer):
    """Play *macro* on a board of *firmware*. Gives the arm question's asker and the ``armed`` of
    every play the engine was handed."""
    from src.core.macro_recorder import MacroRecorder
    from src.ui.qt.macro_tab import MacroTab

    recorder = MacroRecorder(macros_dir=tmp_path / "macros")
    played: list[bool] = []
    monkeypatch.setattr(recorder, "play", lambda **kw: played.append(kw["armed"]))
    tab = MacroTab(recorder, _MacroBoard(Device(port="COM7", firmware=firmware, connected=True)))
    tab._port_combo.setCurrentIndex(tab._port_combo.findData("COM7"))
    tab._current_macro = macro
    asker = _answer(monkeypatch, answer)
    tab._on_play()
    return asker, played


def _recorded(*lines, firmware=""):
    from src.core.macro_recorder import Macro, MacroStep

    return Macro(name="Recording", device_protocol=firmware,
                 steps=[MacroStep(command=line) for line in lines])


def test_macro_play_asks_a_step_the_ports_board_calls_dangerous(qapp, monkeypatch, tmp_path):
    asker, played = _play(qapp, monkeypatch, tmp_path, "bluestress", _recorded("START"),
                          QMessageBox.No)
    assert len(asker.asked) == 1
    assert played == []

    asker, played = _play(qapp, monkeypatch, tmp_path, "bluestress", _recorded("START"),
                          QMessageBox.Yes)
    assert len(asker.asked) == 1
    assert played == [True]


def test_macro_play_reads_a_step_as_it_is_written(qapp, monkeypatch, tmp_path):
    asker, played = _play(qapp, monkeypatch, tmp_path, "lxveos",
                          _recorded("  probes  ", firmware="lxveos"), QMessageBox.No)
    assert len(asker.asked) == 1
    assert played == []


@pytest.mark.parametrize("file,asked", [("cc_marauder_targeted_deauth_template.json", True),
                                        ("cc_marauder_ap_scan.json", False)])
def test_macro_play_asks_the_starter_macros_as_before(qapp, monkeypatch, tmp_path, file, asked):
    import json
    from pathlib import Path

    from src.core.macro_recorder import Macro

    starter = Path(__file__).resolve().parent.parent / "src" / "core" / "default_macros" / file
    macro = Macro.from_dict(json.loads(starter.read_text(encoding="utf-8")))
    asker, played = _play(qapp, monkeypatch, tmp_path, "marauder", macro, QMessageBox.Yes)
    assert len(asker.asked) == asked
    assert played == [asked]


def test_macro_play_arms_a_macro_that_calls_itself_an_attack(qapp, monkeypatch, tmp_path):
    macro = _recorded("scanall", firmware="marauder-attack")
    asker, played = _play(qapp, monkeypatch, tmp_path, "marauder", macro, QMessageBox.Yes)
    assert len(asker.asked) == 1
    assert played == [True]


def test_macro_play_asks_when_one_step_of_several_is_dangerous(qapp, monkeypatch, tmp_path):
    asker, played = _play(qapp, monkeypatch, tmp_path, "bluestress",
                          _recorded("STATUS", "START"), QMessageBox.No)
    assert len(asker.asked) == 1
    assert played == []


def _safety(monkeypatch, confirm=True, suppress=False, acknowledged=True):
    """Settings as a person set them: the two Safety switches and the one-time notice."""
    import src.config.settings as settings
    import src.ui.qt.device_tab as device_tab
    import src.ui.qt.operate_tab as operate_tab

    state = {"_disclaimer_ack": acknowledged,
             "safety": {"confirm_dangerous": confirm, "suppress_all_warnings": suppress}}
    for module in (settings, device_tab, operate_tab):
        monkeypatch.setattr(module, "load_settings", lambda: state)


@pytest.mark.parametrize("confirm,suppress", [(True, True), (False, False)])
def test_macro_play_follows_the_setting_that_turns_questions_off(qapp, monkeypatch, tmp_path,
                                                                 confirm, suppress):
    _safety(monkeypatch, confirm=confirm, suppress=suppress)
    asker, played = _play(qapp, monkeypatch, tmp_path, "bluestress", _recorded("START"),
                          QMessageBox.No)
    assert asker.asked == []
    assert played == [True]


def test_macro_play_asks_until_the_notice_is_acknowledged_whatever_the_setting(
        qapp, monkeypatch, tmp_path):
    _safety(monkeypatch, suppress=True, acknowledged=False)
    asker, played = _play(qapp, monkeypatch, tmp_path, "bluestress", _recorded("START"),
                          QMessageBox.No)
    assert len(asker.asked) == 1
    assert played == []


def test_plain_catalog_commands_go_through_every_door_as_the_workspace_asks(qapp, monkeypatch,
                                                                            tmp_path):
    """Compare all eight Qt send paths with the workspace for each complete catalog command. Check
    the bytes sent after confirmation and when questions are disabled.
    """
    from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
    from src.models.action import ActionCategory, TargetAction
    from src.models.target import TargetType
    from src.ui.qt.macro_tab import MacroTab
    from src.ui.qt.operate_tab import OperateTab
    from tests.test_web_send_gate import Rig

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]

    apps: list = []
    asked_at: dict[str, set] = {}
    judged: set = set()
    wrong = []
    try:
        for firmware in FIRMWARES:
            route = Rig(monkeypatch, apps)
            route.open("COM3", firmware)
            route.start(clock=clock)
            device = Device(port="COM3", firmware=firmware, connected=True)
            device.arm_state = "armed"
            dev, dev_conn = _devices_tab(qapp, device)
            op_conn = _Conn()
            op = OperateTab(_OneBoard(device, op_conn))
            op._active_port = "COM3"
            net, net_sent = _network_tab(qapp, device)
            net_action = _TargetGate("network", monkeypatch, device)
            tgt_action = _TargetGate("targets", monkeypatch, device)
            board = _MacroBoard(device)
            recorder = MacroRecorder(macros_dir=tmp_path / firmware)
            monkeypatch.setattr(recorder, "play", lambda **kw: board.conn.written.extend(
                step.command for step in kw["macro"].steps))
            macro = MacroTab(recorder, board)
            macro._port_combo.setCurrentIndex(macro._port_combo.findData("COM3"))
            window, conns = _terminal(device)
            quick, quick_conn = _quick_send(monkeypatch, device)
            target = _plain_target(TargetType.AP)
            for ci in _no_arg_names(firmware):
                line = ci.name
                if not line.strip():
                    continue
                _safety(monkeypatch)
                reply = route.post("/api/command", {"port": "COM3", "command": line})
                asks = reply.status_code == 403 and reply.get_json().get("needs_confirm") is True
                if asks:
                    judged.add((firmware, line))
                action = TargetAction("Review", line, "", ActionCategory.UTILITY)
                doors = (
                    ("devices", lambda: _type(dev, line), dev_conn.written),
                    ("operate", lambda: op._send(line, ci), op_conn.written),
                    ("network command", lambda: net._run_device_cmd("COM3", line), net_sent),
                    ("network action", lambda: net_action.fire(action, "COM3", target),
                     net_action.lines),
                    ("targets action", lambda: tgt_action.fire(action, "COM3", target),
                     tgt_action.lines),
                    ("macro", lambda: (setattr(macro, "_current_macro", Macro(
                        name="Review", device_protocol=firmware,
                        steps=[MacroStep(command=line)])), macro._on_play()),
                     board.conn.written),
                    ("terminal", lambda: _terminal_send(window, line), conns["COM3"].written),
                    ("quick send", lambda: quick(line), quick_conn.written),
                )
                for mode in ("no", "yes", "off"):
                    _safety(monkeypatch, suppress=mode == "off")
                    asker = _answer(monkeypatch, QMessageBox.No if mode == "no" else
                                    QMessageBox.Yes)
                    for door, fire, written in doors:
                        asker.asked.clear()
                        written.clear()
                        fire()
                        lines = [item[-1] if isinstance(item, tuple) else item
                                 for item in written]
                        if asker.asked and mode != "off":
                            asked_at.setdefault(door, set()).add((firmware, line))
                        expect_asked = asks and mode != "off"
                        expect_written = [] if asks and mode == "no" else [line]
                        if bool(asker.asked) != expect_asked or lines != expect_written:
                            wrong.append((door, mode, firmware, line, len(asker.asked), lines))
    finally:
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()
    assert wrong == []
    assert judged
    assert {door: asked == judged for door, asked in asked_at.items()} == {
        door: True for door in ("devices", "operate", "network command", "network action",
                                "targets action", "macro", "terminal", "quick send")}


def test_the_workspace_terminal_and_console_ask_exactly_what_the_typed_route_asks(monkeypatch,
                                                                                  tmp_path):
    """The dock's terminal and Operate / Console read each line with the typed route's own
    reading and send it with the command of that reading. With the questions on, a line is
    reviewed exactly when the route asks; with them off, a labelled line is still reviewed.
    The board gets exactly the line."""
    from src.ui.web.workspace.handlers.wire_console import CONSOLE
    from src.ui.web.workspace.handlers.wire_terminal import TERMINAL
    from tests.workspace.test_wire_terminal import Desk

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]

    apps: list = []
    judged: set = set()
    reviewed_at: dict[str, set] = {}
    wrong = []
    desks = []
    try:
        for firmware in FIRMWARES:
            desk = Desk(monkeypatch, apps)
            desks.append(desk)
            conn = desk.board("COM3", firmware)
            desk.start(clock=clock)
            lines = [ci.name for ci in _no_arg_names(firmware) if ci.name.strip()]
            lines += [line for name, line in MISSED if name == firmware]
            for line in lines:
                for mode in ("on", "off"):
                    _safety(monkeypatch, suppress=mode == "off")
                    conn.wire.clear()
                    route = desk.client.post("/api/command", headers=desk.headers,
                                             json={"port": "COM3", "command": line})
                    asks = route.status_code == 403 and route.get_json().get("needs_confirm") is True
                    danger = route.get_json().get("danger", "") if asks else ""
                    if mode == "on" and asks:
                        judged.add((firmware, line))
                    for door, ids in (("terminal", TERMINAL), ("console", CONSOLE)):
                        conn.wire.clear()
                        desk.open_page(desk.page)
                        reading = desk.ask(ids["read"], port="COM3", command=line)().get_json()
                        reading = reading["result"]
                        post = desk.ask(reading["send"]["id"], port="COM3", command=line)
                        first = post()
                        reviewed = first.status_code == 428
                        sent = post(first.get_json()["decision"]) if reviewed else first
                        if reviewed and mode == "on":
                            reviewed_at.setdefault(door, set()).add((firmware, line))
                        expect = asks if mode == "on" else bool(reading["danger"])
                        if (reviewed != expect or reading["asks"] != asks
                                or (asks and reading["danger"] != danger)
                                or sent.status_code != 200
                                or conn.wire != [line + conn.line_ending]):
                            wrong.append((door, mode, firmware, line, asks, reviewed,
                                          sent.status_code, list(conn.wire)))
    finally:
        for desk in desks:
            if desk.hub is not None:
                desk.hub.close()
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()
    assert wrong == []
    assert judged
    assert reviewed_at == {"terminal": judged, "console": judged}
