"""A catalog entry marked dangerous stays dangerous once its placeholders are filled in.

Catalog names carry placeholders (``spoofat -t <idx>``, ``rfid write [timeout]``). The command a
person actually sends has values in their place, so the lookup that finds a command's catalog
entry has to read a placeholder as "whatever was typed here".
"""
from __future__ import annotations

import re

import pytest

from src.core import safety
from src.core.broadcast import command_info_for
from src.protocols import PROTOCOLS, get_protocol

_PLACEHOLDER = re.compile(r"<[^<>]+>|\[[^\[\]]+\]")


def _annotated_templates():
    seen, found = set(), []
    for firmware, cls in PROTOCOLS.items():
        if cls in seen:
            continue
        seen.add(cls)
        for entry in cls().get_commands():
            if entry.danger and _PLACEHOLDER.search(entry.name):
                found.append((firmware, entry))
    return found


_ANNOTATED = _annotated_templates()


def test_the_walk_covers_real_templates():
    assert len(_ANNOTATED) >= 59


@pytest.mark.parametrize(
    "firmware,entry", _ANNOTATED, ids=[f"{fw}:{entry.name}" for fw, entry in _ANNOTATED])
def test_filled_in_template_keeps_its_danger(firmware, entry):
    concrete = _PLACEHOLDER.sub("7", entry.name)
    info = command_info_for(firmware, concrete)
    assert safety.classify(concrete, info) == entry.danger


@pytest.mark.parametrize("firmware,command", [
    ("marauder", "spoofat -t 0"),
    ("marauder", "findmy -t 12"),
    ("ghost-esp", "badusb type hello world"),
    ("flipper", "ir tx NEC 0x04 0x08"),
    ("esp_at", 'AT+CWSAP="lab net","secret12",6,3'),
    ("bruce", "rfid write"),
    ("bruce", "rfid write 30"),
])
def test_filled_in_commands_are_dangerous(firmware, command):
    assert safety.classify(command, command_info_for(firmware, command)) == safety.LAB_ONLY


def test_spacing_and_case_do_not_hide_a_template():
    assert command_info_for("marauder", "spoofat  -t   3").name == "spoofat -t <idx>"
    assert command_info_for("marauder", "SPOOFAT -T 3").name == "spoofat -t <idx>"


def test_a_template_with_its_arguments_left_off_still_matches():
    assert command_info_for("marauder", "spoofat -t").name == "spoofat -t <idx>"


def test_the_most_specific_template_wins():
    info = command_info_for("marauder", "evilportal -c setap 2")
    assert info.name == "evilportal -c setap <idx>"


def test_optional_arguments_may_be_given_or_left_off():
    for command in ("rfid autotest", "rfid autotest quick", "rfid autotest quick 30"):
        assert command_info_for("bruce", command).name == "rfid autotest [mode] [timeout]"
    assert command_info_for("bruce", "rfid autotestx") is None


def test_a_very_long_command_is_matched_in_linear_time():
    import time

    hostile = "nfc hardnested known " + "a " * 100_000
    started = time.perf_counter()
    command_info_for("ghost-esp", hostile)
    assert time.perf_counter() - started < 2.0


def test_exact_names_and_unknown_commands_are_unchanged():
    assert command_info_for("marauder", "scanall").name == "scanall"
    assert command_info_for("marauder", "no-such-verb 1 2") is None
    assert command_info_for("", "spoofat -t 0") is None


def test_a_safe_template_stays_safe():
    safe = next(
        entry for entry in get_protocol("marauder").get_commands()
        if _PLACEHOLDER.search(entry.name) and not safety.classify(entry.name, entry))
    concrete = _PLACEHOLDER.sub("7", safe.name)
    assert safety.classify(concrete, command_info_for("marauder", concrete)) == safety.SAFE
