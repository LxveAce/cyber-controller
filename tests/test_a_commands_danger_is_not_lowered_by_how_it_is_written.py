"""A command reads at least as dangerous as the catalog entry it spells, however it is written.

Written in another case or with blanks around it or inside it, a command reads as its catalog
entry. What a firmware does with a command written that way is not known, so the careful reading
holds for every firmware: a yes is asked, and the yes sends the line as typed. The line as it is
written is still read as before, so no line reads lower, and a line as the catalog writes it
reads exactly as before.
"""
from __future__ import annotations

import pytest

from src.core import safety
from src.protocols import PROTOCOLS, get_protocol
from src.protocols.base import _normalized

CATALOGS = {firmware: get_protocol(firmware).cached_commands() for firmware in PROTOCOLS}


@pytest.mark.parametrize(("line", "firmware", "danger"), [
    ("SINKHOLE START", "ghost-esp", "lab-only"),
    ("sinkhole   start", "ghost-esp", "lab-only"),
    ("  nfctest  ", "ghost-esp", "lab-only"),
    ("start", "bluestress", "illegal-tx"),
    ("Start", "bluestress", "illegal-tx"),
    (" START", "bluestress", "illegal-tx"),
    ("start", "lxvenode", "illegal-tx"),
    ("RandApMac", "marauder", "lab-only"),
    ("FACTORY_RESET", "bruce", "lab-only"),
    ("BLESCAN -DS", "ghost-esp", "lab-only"),
    ("blescan -ds 7", "ghost-esp", "lab-only"),
])
def test_a_command_in_another_case_or_with_blanks_reads_as_its_entry(line, firmware, danger):
    assert safety.command_danger(line, firmware) == danger


def test_a_board_the_app_does_not_know_reads_a_spelling_as_every_catalog_would():
    assert safety.worst_catalog_danger("start") == "illegal-tx"


@pytest.mark.parametrize(("line", "firmware"), [
    ("startx", "bluestress"),
    ("START", "marauder"),
    ("START", ""),
    ("startwd", "ghost-esp"),
    ("startwd", "lxvenode"),
    ("probes", "lxveos"),
    ("evilportal stop", "lxveos"),
    ("SCANALL", "marauder"),
    ("join -a START", "bluestress"),
    ('ssid -a -n "START"', "marauder"),
    ("arm 5", "lxveos"),
    ("disarm", "lxveos"),
])
def test_an_ordinary_line_still_reads_harmless(line, firmware):
    assert safety.command_danger(line, firmware) == ""


@pytest.mark.parametrize(("line", "firmware", "danger"), [
    ("STARTX", "bluestress", "illegal-tx"),
    ("Probes", "lxveos", "lab-only"),
    ("EVILPORTAL STOP", "lxveos", "lab-only"),
    ("ATTACK -T SAE jam", "marauder", "illegal-tx"),
    ("defend;help", "lxveos", "lab-only"),
    ("startportal", "bluestress", "lab-only"),
])
def test_the_line_as_written_still_reads_as_before(line, firmware, danger):
    assert safety.command_danger(line, firmware) == danger


def _today(line, protocol):
    return safety._reading(line, protocol.command_info(line))


def test_every_catalog_line_reads_as_its_entry_on_every_firmware():
    names = [info.name for entries in CATALOGS.values() for info in entries]
    for firmware, entries in CATALOGS.items():
        protocol = get_protocol(firmware)
        if firmware == "lxvenode":
            protocols = [cls() for cls in dict.fromkeys(PROTOCOLS.values())]
            for name in names:
                today = safety.worst_of(*(_today(name, each) for each in protocols))
                assert safety.command_danger(name, firmware) == today, (firmware, name)
            continue
        for info in entries:
            assert safety.command_danger(info.name, firmware) == _today(info.name, protocol), (
                firmware, info.name)


def _table_lines(module):
    for actions in module.TARGET_ACTIONS.values():
        for action in actions:
            yield from action.pre_commands
            yield action.command_template
    for pre, command in module.BROADCAST_CAPABILITIES.values():
        yield from pre
        yield command


def test_every_action_and_broadcast_line_reads_as_before_on_every_firmware():
    import re

    from src.protocols import get_protocol_module

    lines = {re.sub(r"\{[^{}]+\}", "7", line)
             for firmware in PROTOCOLS
             for module in [get_protocol_module(firmware)]
             if module is not None and hasattr(module, "TARGET_ACTIONS")
             for line in _table_lines(module)}
    lines = {line for line in lines if line.isprintable()}
    assert len(lines) >= 40
    for firmware in PROTOCOLS:
        if firmware == "lxvenode":
            continue
        protocol = get_protocol(firmware)
        for line in lines:
            assert safety.command_danger(line, firmware) == _today(line, protocol), (
                firmware, line)


def test_no_catalog_holds_two_names_that_are_one_once_folded():
    for firmware, entries in CATALOGS.items():
        written: dict[str, set[str]] = {}
        for info in entries:
            written.setdefault(_normalized(info.name), set()).add(info.name)
        assert {folded: names for folded, names in written.items() if len(names) > 1} == {}, (
            firmware)


def _word_prefix_pairs():
    """Catalog prefixes without a word break, such as start and startwd."""
    names = sorted({info.name for entries in CATALOGS.values() for info in entries})
    for firmware, entries in CATALOGS.items():
        for short in entries:
            folded = _normalized(short.name)
            for name in names:
                longer = _normalized(name)
                if longer != folded and longer.startswith(folded) and longer[len(folded)] != " ":
                    yield firmware, short, name


def test_a_name_that_begins_with_another_is_not_read_as_it():
    pairs = list(_word_prefix_pairs())
    assert len(pairs) > 100
    for firmware, short, name in pairs:
        entry = get_protocol(firmware).folded_command_info(name)
        assert entry is None or _normalized(entry.name) != _normalized(short.name), (
            firmware, short.name, name)


def test_the_folded_lookup_reads_the_longest_name_a_line_begins_with():
    ghost = get_protocol("ghost-esp")
    assert ghost.folded_command_info("BLESCAN  -DS 7").name == "blescan -ds"
    assert ghost.folded_command_info("  Sinkhole Start  ").name == "sinkhole start"
    assert ghost.folded_command_info("startwd").name == "startwd"
    assert get_protocol("bluestress").folded_command_info("startwd") is None
