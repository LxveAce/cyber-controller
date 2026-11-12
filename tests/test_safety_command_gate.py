"""The two questions every send path asks: how dangerous is this exact text on this firmware,
and does a person have to confirm it first."""
from __future__ import annotations

import pytest

from src.core.safety import (
    ILLEGAL_TX,
    LAB_ONLY,
    SAFE,
    command_danger,
    confirmation_required,
)


@pytest.mark.parametrize("command,firmware,expected", [
    ("attack -t deauth", "marauder", LAB_ONLY),
    ("attack -t deauth", "", LAB_ONLY),
    ("spoofat -t 0", "marauder", LAB_ONLY),
    ("scanall", "marauder", SAFE),
    ("START", "bluestress", ILLEGAL_TX),
    ("START", "marauder", SAFE),
    ("START", "", SAFE),
])
def test_danger_follows_the_firmware_catalog(command, firmware, expected):
    assert command_danger(command, firmware) == expected


@pytest.mark.parametrize("command", ["startportal", "evilportal", "subghz tx 433920000", "probe"])
def test_transmit_verbs_without_a_keyword_are_dangerous_on_unknown_firmware(command):
    assert command_danger(command, "") == LAB_ONLY


def test_a_longer_command_is_not_hidden_behind_a_short_catalog_entry():
    # Flipper lists a bare `nfc`. Typing more after it is a different command.
    assert command_danger("nfc emulate 04a1b2c3", "flipper") == LAB_ONLY


def test_a_catalog_name_labelled_safe_stays_safe_on_its_own_firmware():
    # LxveOS `probes` is a passive logger. The same word on an unknown board is not trusted.
    assert command_danger("probes", "lxveos") == SAFE
    assert command_danger("probes", "") == LAB_ONLY


def _settings(confirm=True, suppress=False, acknowledged=True):
    return {
        "safety": {"confirm_dangerous": confirm, "suppress_all_warnings": suppress},
        "_disclaimer_ack": acknowledged,
    }


def test_a_safe_command_never_needs_confirmation():
    assert confirmation_required(SAFE, _settings()) is False


@pytest.mark.parametrize("danger", [LAB_ONLY, ILLEGAL_TX])
def test_a_dangerous_command_needs_confirmation_by_default(danger):
    assert confirmation_required(danger, _settings()) is True
    assert confirmation_required(danger, None) is True


def test_turning_confirmation_off_removes_it():
    assert confirmation_required(LAB_ONLY, _settings(confirm=False)) is False
    assert confirmation_required(LAB_ONLY, _settings(confirm=False, acknowledged=False)) is False


def test_suppressing_warnings_counts_only_after_the_notice_was_acknowledged():
    assert confirmation_required(LAB_ONLY, _settings(suppress=True)) is False
    assert confirmation_required(LAB_ONLY, _settings(suppress=True, acknowledged=False)) is True


def test_the_gate_agrees_with_the_label_every_command_button_shows():
    # The command grid labels its buttons from the catalog. The server gate must reach the same
    # answer for the same text, or a button marked safe would be met with a confirmation.
    from src.core.quick_commands import quick_commands_for
    from src.protocols import PROTOCOLS

    checked = 0
    for firmware in PROTOCOLS:
        for button in quick_commands_for(firmware):
            assert command_danger(button.command, firmware) == button.danger, (
                f"{firmware}: {button.command!r}")
            checked += 1
    assert checked > 300
