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
