"""The fake send isolates button readiness. OperateTab._send enforces arming and confirmation."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core import op_spec  # noqa: E402
from src.ui.qt.op_panel import OpPanel  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _CI:
    def __init__(self, name, description="", args=""):
        self.name = name
        self.description = description
        self.args = args


def _recorder():
    sent = []
    return sent, (lambda cmd, ci: sent.append((cmd, ci)))


def test_start_routes_the_resolved_command_through_the_guarded_send(qapp):
    ci = _CI("scan")
    sent, send = _recorder()
    panel = OpPanel(ci, send)
    panel._detail.start_requested.emit()
    assert sent == [(op_spec.op_command(ci), ci)]


def test_manual_op_sends_the_arg(qapp):
    ci = _CI("deauth", args="-t <bssid>")
    sent, send = _recorder()
    panel = OpPanel(ci, send)
    panel.set_arg("-t AA:BB:CC:DD:EE:FF")
    panel._detail.start_requested.emit()
    assert sent == [("deauth -t AA:BB:CC:DD:EE:FF", ci)]


def test_readiness_gate_disables_start_with_an_honest_reason(qapp):
    # An unready panel must ignore clicks even when the send callback has no guard.
    state = {"ready": False, "reason": "SAFE — arm to transmit"}
    sent, send = _recorder()
    ready = lambda: (state["ready"], state["reason"])  # noqa: E731
    panel = OpPanel(_CI("deauth", args="-t x"), send, ready_fn=ready)
    assert not panel._detail._btn.isEnabled()
    panel._detail._btn.click()
    assert sent == []

    state["ready"] = True
    panel.refresh_ready()
    assert panel._detail._btn.isEnabled()
    panel._detail._btn.click()
    assert len(sent) == 1


def test_help_and_modes_come_from_op_spec(qapp):
    sent, send = _recorder()
    assert OpPanel(_CI("scan"), send).detail.current_mode() == "Run"
    assert OpPanel(_CI("deauth", args="-t x"), send).detail.current_mode() == "Manual"


def test_stop_sends_the_stop_verb_only_when_configured(qapp):
    ci = _CI("sniff")
    sent, send = _recorder()
    panel = OpPanel(ci, send, stop_cmd="stop")
    panel.set_running(True)
    panel._detail.stop_requested.emit()
    assert sent == [("stop", ci)]

    sent2, send2 = _recorder()
    panel2 = OpPanel(_CI("scan"), send2)
    panel2._detail.stop_requested.emit()
    assert sent2 == []
