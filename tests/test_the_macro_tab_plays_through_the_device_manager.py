"""The desktop macro tab plays a macro through the device manager, holding the port for the run
and naming the connected board's firmware, as the web page does."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core.device_manager import Origin  # noqa: E402
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep  # noqa: E402
from src.models.device import Device  # noqa: E402


class _Board:
    """A device manager with one connected board, keeping each call the tab makes of it."""

    def __init__(self, device):
        self.device = device
        self.binding = object()
        self.calls: list[tuple] = []

    def scan_ports(self):
        return [self.device]

    def get_device(self, port):
        return self.device if port == self.device.port else None

    def get_connection(self, _port):
        raise AssertionError("the tab writes to the connection itself")

    def bind(self, port):
        return self.binding if port == self.device.port else None

    def send_text(self, port, text, **kwargs):
        self.calls.append(("send", port, text, kwargs))
        return True

    def hold(self, port, bound, **kwargs):
        self.calls.append(("hold", port, bound, kwargs.get("on_stop")))
        return "held"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_the_macro_tab_sends_through_the_manager_and_holds_the_port(qapp, tmp_path):
    from src.ui.qt.macro_tab import MacroTab

    board = _Board(Device(port="COM7", firmware="ghost_esp", connected=True))
    recorder = MacroRecorder(macros_dir=tmp_path)
    handed: list[dict] = []
    recorder.play = lambda **kwargs: handed.append(kwargs)
    tab = MacroTab(recorder, board)
    tab._port_combo.setCurrentIndex(tab._port_combo.findData("COM7"))
    tab._current_macro = Macro("scan", steps=[MacroStep("scanap")])
    tab._var_ssid.setText("lab")

    tab._on_play()

    [play] = handed
    assert (play["port"], play["firmware"]) == ("COM7", "ghost_esp")
    # The values go with the macro, so the engine can name one that would break a line.
    assert play["macro"] is tab._current_macro and play["variables"] == {"TARGET_SSID": "lab"}
    play["send_command"]("scanap")
    stop = object()
    assert play["hold"](stop) == "held"
    assert board.calls == [
        ("send", "COM7", "scanap", {"origin": Origin.STEP, "bound": board.binding}),
        ("hold", "COM7", board.binding, stop)]
