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
