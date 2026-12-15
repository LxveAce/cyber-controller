"""Case and whitespace must never lower a command's danger rating. Firmware may interpret
separators differently, so keep the highest rating across the original line and the parts
split at ;, & and the pipe character. Confirmation sends the original text. Exact catalog
entries keep their ratings.
"""
from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from src.core import safety
from src.protocols import PROTOCOLS, get_protocol, resolve_protocol_name
from src.protocols.base import BaseProtocol, CommandInfo, _normalized

CATALOGS = {firmware: get_protocol(firmware).cached_commands() for firmware in PROTOCOLS}
SEEDS = (150, 9150, 7)
RANK = {"": 0, "lab-only": 1, "illegal-tx": 2}


def _catalog_level(line, firmware):
    norm = " ".join(line.split()).casefold()
    for info in PROTOCOLS[firmware]().get_commands():
        if " ".join(info.name.split()).casefold() == norm:
            return info.danger
    return ""


def _judge(line, device):
    relevant = [device.firmware] if device.firmware else []
    named = resolve_protocol_name(device.name)
    if not device.firmware and named:
        relevant.append(named)
    segments = [part.strip() for part in line.split(";")]
    levels = [_catalog_level(part, firmware) for part in segments for firmware in relevant]
    return max((RANK.get(level, 0) for level in levels), default=0)


def test_a_marked_line_written_another_way_reads_no_lower_than_its_entry():
    marked = [(name, info.name) for name, cls in PROTOCOLS.items()
              for info in cls().get_commands()
              if info.danger and "<" not in info.name and "[" not in info.name]
    harmless = ("help", "status", "version")
    tested = 0
    misses = []
    kinds = {"exact": [0, 0], "case": [0, 0], "blanks": [0, 0],
             "second": [0, 0], "harmless": [0, 0]}
    for seed in SEEDS:
        rng = random.Random(seed)
        for _ in range(500):
            firmware, command = rng.choice(marked)
            name = rng.choice((firmware, "not-a-firmware", "bluestress"))
            set_firmware = rng.choice((firmware, ""))
            device = SimpleNamespace(firmware=set_firmware, name=name, relays="")
            kind, line = rng.choice((("exact", command), ("case", command.upper()),
                                     ("blanks", f"  {command}  "),
                                     ("second", f"help; {command}"),
                                     ("harmless", rng.choice(harmless))))
            expected_rank = _judge(line, device)
            actual_rank = RANK[safety.device_danger(line, device)]
            if actual_rank < expected_rank:
                misses.append((seed, vars(device), line, expected_rank, actual_rank))
                kinds[kind][1] += 1
            kinds[kind][0] += 1
            tested += 1
    print(f"GENERATOR seeds={SEEDS} cases={tested} misses={len(misses)} kinds={kinds}")
    for case in misses[:20]:
        print(f"MISS {case}")
    assert not misses, f"{len(misses)} of {tested} catalog-labelled lines read below the table"


@pytest.mark.parametrize(("line", "firmware", "danger"), [
    ("help; factory_reset", "bruce", "lab-only"),
    ("help;factory_reset", "bruce", "lab-only"),
    ("help && factory_reset", "bruce", "lab-only"),
    ("help | factory_reset", "bruce", "lab-only"),
    ("help & factory_reset", "bruce", "lab-only"),
    ("help || factory_reset", "bruce", "lab-only"),
    ("factory_reset; help", "bruce", "lab-only"),
    ("help; status; factory_reset", "bruce", "lab-only"),
    ("blescan -ds;help", "ghost-esp", "lab-only"),
    ("help; START", "bluestress", "illegal-tx"),
    ("STATUS; start", "bluestress", "illegal-tx"),
    ("subghz rx; subghz tx 433920000", "flipper", "lab-only"),
    ('ssid -a -n "x;probe"', "marauder", "lab-only"),
    ("help; factory_reset", "lxvenode", "lab-only"),
    ("help; IRSEND 7", "bruce", "lab-only"),
])
def test_a_second_command_after_a_separator_is_read_too(line, firmware, danger):
    assert safety.command_danger(line, firmware) == danger


def test_a_line_to_a_relayed_board_is_read_part_by_part():
    assert safety.command_danger("help; factory_reset", "lxvenode", "bruce") == "lab-only"


def test_a_board_the_app_does_not_know_reads_every_part():
    assert safety.worst_catalog_danger("help; factory_reset") == "lab-only"
    assert safety.worst_catalog_danger("help; Start") == "illegal-tx"


@pytest.mark.parametrize(("line", "firmware"), [
    ("help; scanall", "marauder"),
    ("nfc; emulate", "flipper"),
    ('AT+CWJAP="a;b","pw"', "esp_at"),
    ("help;", "bruce"),
    (";;help", "bruce"),
    ("scanall | ", "marauder"),
    ("help; Probes", "lxveos"),
    ("help; EVILPORTAL STOP", "lxveos"),
])
def test_ordinary_parts_still_read_harmless(line, firmware):
    assert safety.command_danger(line, firmware) == ""


class _NameBeginsWithAValue(BaseProtocol):
    """A catalog whose one name begins with a placeholder, which an empty text fills."""

    protocol_name = "a name that begins with a value"

    def parse_line(self, line):
        return None

    def get_commands(self):
        return [CommandInfo("<target> burst", danger="lab-only")]

    def format_command(self, cmd, args=None):
        return cmd


def test_an_empty_part_is_read_as_nothing():
    protocol = _NameBeginsWithAValue()
    assert safety._line_reading("7 burst; help", protocol) == "lab-only"
    for line in ("help;", "help; ;help", "help |  "):
        assert safety._line_reading(line, protocol) == "", line


def test_the_folded_lookup_reads_a_name_with_placeholders_before_a_name_the_line_begins_with():
    marauder = get_protocol("marauder")
    assert marauder.folded_command_info("CHANNEL  -S 6").name == "channel -s <ch>"
    assert marauder.folded_command_info("Settings -s 3 Enable").name == (
        "settings -s <key> enable")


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
