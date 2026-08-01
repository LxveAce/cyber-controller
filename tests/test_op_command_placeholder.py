"""Operate and the Devices terminal must send identical bytes, even when a placeholder sits between
fixed arguments.
"""
from __future__ import annotations

from src.core.op_spec import op_command
from src.core.placeholders import sanitize_arg, substitute_tokens


class _CI:
    def __init__(self, name, args=""):
        self.name = name
        self.args = args


def test_plain_verb_unchanged():
    assert op_command(_CI("deauth")) == "deauth"
    assert op_command(_CI("deauth"), "-t AA:BB") == "deauth -t AA:BB"
    assert op_command(_CI("deauth"), "deauth -t AA:BB") == "deauth -t AA:BB"
    assert op_command(_CI("scan"), "  ") == "scan"


def test_single_placeholder_resolves():
    assert op_command(_CI("ir tx_from_file <path>"), "capture.ir") == "ir tx_from_file capture.ir"


def test_single_placeholder_takes_the_whole_arg():
    # A single field can contain spaces.
    assert op_command(_CI("loader open <app>"), "My App") == "loader open My App"


def test_multi_placeholder_midstring():
    assert op_command(_CI("add -c -b <mac> -ap <idx>"), "AA:BB 3") == "add -c -b AA:BB -ap 3"


def test_multi_placeholder_last_absorbs_remainder():
    assert op_command(_CI("subghz scan <start> <stop>"), "433 434") == "subghz scan 433 434"


def test_repeated_token():
    assert op_command(_CI("led -r <v> -g <v> -b <v>"), "10 20 30") == "led -r 10 -g 20 -b 30"


# An empty result cancels the send. Never send a literal placeholder or a partial command.
def test_no_arg_on_templated_verb_sends_nothing():
    assert op_command(_CI("ir tx_from_file <path>")) == ""
    assert op_command(_CI("add -c -b <mac> -ap <idx>")) == ""


def test_under_filled_arg_sends_nothing_like_terminal_cancel():
    assert op_command(_CI("gpio set <pin> <0/1>"), "5") == ""
    assert op_command(_CI("join -a <idx> -p <pwd>"), "3") == ""       # no empty-password send
    assert op_command(_CI("loader open <app>"), "  ") == ""


def test_never_leaves_a_literal_placeholder_on_the_wire():
    for name, arg in [("ir tx_from_file <path>", ""), ("gpio set <pin> <0/1>", "5"),
                      ("add -c -b <mac> -ap <idx>", "AA:BB"), ("loader open <app>", "<>")]:
        out = op_command(_CI(name), arg)
        assert "<" not in out and ">" not in out


# Strip angle brackets so a value can't introduce another placeholder.
def test_value_is_sanitized():
    assert op_command(_CI("loader open <app>"), "<evil>") == "loader open evil"


def test_cross_surface_equality_with_devices_resolution():
    name = "add -c -b <mac> -ap <idx>"
    # Use the Devices terminal's per-field substitution as the reference.
    devices = substitute_tokens(name, [sanitize_arg("AA:BB"), sanitize_arg("3")])
    operate = op_command(_CI(name), "AA:BB 3")
    assert operate == devices == "add -c -b AA:BB -ap 3"


def test_device_tab_delegates_to_the_same_primitives():
    import pytest
    pytest.importorskip("PyQt5.QtWidgets")
    from src.core.placeholders import placeholder_tokens
    from src.ui.qt.device_tab import DeviceTab
    assert DeviceTab._substitute_tokens is substitute_tokens
    assert DeviceTab._sanitize_arg is sanitize_arg
    assert DeviceTab._placeholder_tokens is placeholder_tokens
