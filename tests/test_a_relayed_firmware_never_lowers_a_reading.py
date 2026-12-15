"""Outside LxveNode, a relayed firmware can only raise a line's rating. Use its public
command_danger result so a relayed node retains its catalog minimum.

fixtures/command_readings_kept.json groups catalog lines and five spellings of dangerous
names by expected rating. Each row starts with no firmware, then each listed firmware, then
a pipe and the same list relayed through a node. Ratings are 0 harmless, 1 lab-only and 2
illegal-tx. Update the row for intentional catalog changes.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from src.core import safety
from src.protocols import PROTOCOLS, get_protocol

RANK = {"": 0, "lab-only": 1, "illegal-tx": 2}
LEVEL = {"0": "", "1": "lab-only", "2": "illegal-tx"}
KEPT = json.loads(
    (Path(__file__).parent / "fixtures" / "command_readings_kept.json").read_text("utf-8"))
BOARDS = ("marauder", "bluestress")


def _spellings(name):
    return (name, name.upper(), name.swapcase(), f"  {name}  ", f"help; {name}")


def _relayed_names():
    for relayed in PROTOCOLS:
        for info in get_protocol(relayed).cached_commands():
            plain = safety.command_danger(info.name, "lxvenode", relayed)
            if plain:
                yield relayed, info.name, plain


def test_a_relayed_name_written_any_way_reads_no_lower_than_either_firmware_reads_it():
    names = list(_relayed_names())
    assert len(names) > 100
    below = []
    for relayed, name, plain in names:
        for board in BOARDS:
            for line in _spellings(name):
                got = safety.command_danger(line, board, relayed)
                own = safety.command_danger(line, board)
                if RANK[got] < max(RANK[plain], RANK[own]):
                    below.append((board, relayed, line, got, plain, own))
    assert not below, f"{len(below)} read lower, among them {below[:5]}"


@pytest.mark.parametrize(("line", "board", "relayed", "danger"), [
    ("factory_reset", "marauder", "bruce", "lab-only"),
    ("FACTORY_RESET", "marauder", "bruce", "lab-only"),
    ("start", "marauder", "bluestress", "illegal-tx"),
    ("START", "marauder", "bluestress", "illegal-tx"),
    ("help; Start", "", "bluestress", "illegal-tx"),
    ("saeflood <password>", "marauder", "ghost-esp", "illegal-tx"),
    ("START", "bluestress", "marauder", "illegal-tx"),
])
def test_a_board_that_is_no_node_reads_the_worse_of_its_firmware_and_the_relayed_one(
        line, board, relayed, danger):
    assert safety.command_danger(line, board, relayed) == danger


def test_a_harmless_line_stays_harmless_with_a_relayed_firmware_named():
    assert safety.command_danger("help", "marauder", "bruce") == ""
    assert safety.command_danger("STATUS", "marauder", "bluestress") == ""


NAMES = sorted({info.name for firmware in PROTOCOLS
                for info in get_protocol(firmware).cached_commands()})
NOT_NODES = ("", *(firmware for firmware in PROTOCOLS if firmware != "lxvenode"))
SEEDS = (31, 4099)
_BLANKS = (" ", "\t", "  ")
_JOINS = (";", "&", "|", "&&", "||", "; ")


def _respelled(name, rng):
    """One way of writing a catalog line that is not the catalog's own."""
    case = "".join(ch.upper() if rng.randrange(2) else ch.lower() for ch in name)
    return rng.choice((
        case,
        rng.choice(_BLANKS) + case + rng.choice(_BLANKS),
        rng.choice(_BLANKS).join(name.split(" ")),
        "help" + rng.choice(_JOINS) + case,
        case + rng.choice(_JOINS) + "help",
    ))


@pytest.mark.parametrize("line", ["start", "START", "help; start"])
def test_a_node_named_as_the_relayed_firmware_keeps_its_floor(line):
    assert safety.command_danger(line, "lxvenode") == "illegal-tx"
    assert safety.command_danger(line, "marauder") == ""
    assert safety.command_danger(line, "marauder", "lxvenode") == "illegal-tx"


def test_with_a_node_relayed_no_line_reads_below_the_node_or_the_board():
    below = []
    read = 0
    rngs = [random.Random(seed) for seed in SEEDS]
    for name in NAMES:
        for line in (name, *(_respelled(name, rng) for rng in rngs)):
            node = RANK[safety.command_danger(line, "lxvenode")]
            for board in NOT_NODES:
                got = RANK[safety.command_danger(line, board, "lxvenode")]
                read += 1
                if got < max(node, RANK[safety.command_danger(line, board)]):
                    below.append((line, board, got, node))
    assert read > 30000
    assert not below, f"{len(below)} of {read} read lower, among them {below[:5]}"


@pytest.mark.parametrize("seed", SEEDS)
def test_with_any_firmware_relayed_no_line_reads_below_either_firmwares_own(seed):
    rng = random.Random(seed)
    relays = tuple(PROTOCOLS)
    below = []
    for _ in range(4000):
        board, relayed, name = rng.choice(NOT_NODES), rng.choice(relays), rng.choice(NAMES)
        line = rng.choice((name, _respelled(name, rng)))
        got = RANK[safety.command_danger(line, board, relayed)]
        own = RANK[safety.command_danger(line, board)]
        far = RANK[safety.command_danger(line, relayed)]
        if got < max(own, far):
            below.append((line, board, relayed, got, own, far))
    assert not below, f"{len(below)} read lower, among them {below[:5]}"


@pytest.mark.parametrize("seed", SEEDS)
def test_with_neither_firmware_a_node_a_line_reads_the_worse_of_the_two_catalogs(seed):
    rng = random.Random(seed)
    changed = []
    for board in NOT_NODES:
        for relayed in NOT_NODES[1:]:
            for name in rng.sample(NAMES, 8):
                line = rng.choice((name, _respelled(name, rng)))
                was = safety.worst_of(safety._line_reading(line, get_protocol(board)),
                                      safety._line_reading(line, get_protocol(relayed)))
                if safety.command_danger(line, board, relayed) != was:
                    changed.append((line, board, relayed, was))
    assert not changed, f"{len(changed)} changed, among them {changed[:5]}"


def _kept():
    firmwares = KEPT["firmwares"]
    for row, lines in KEPT["readings"].items():
        plain, node = row.split("|")
        for line in lines:
            yield firmwares, line, plain, node


def test_every_kept_line_with_no_relayed_firmware_reads_as_kept():
    changed = []
    for firmwares, line, plain, _node in _kept():
        for firmware, code in zip(["", *firmwares], plain, strict=True):
            if safety.command_danger(line, firmware) != LEVEL[code]:
                changed.append((line, firmware, LEVEL[code]))
    assert not changed, f"{len(changed)} changed, among them {changed[:5]}"


def test_every_kept_line_on_a_node_reads_as_kept():
    changed = []
    lines = 0
    for firmwares, line, _plain, node in _kept():
        lines += 1
        for relayed, code in zip(firmwares, node, strict=True):
            if safety.command_danger(line, "lxvenode", relayed) != LEVEL[code]:
                changed.append((line, relayed, LEVEL[code]))
    assert lines > 1000
    assert not changed, f"{len(changed)} changed, among them {changed[:5]}"
