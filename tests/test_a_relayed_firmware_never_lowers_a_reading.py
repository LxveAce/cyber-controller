"""Outside LxveNode, a relayed firmware can only raise a line's rating. Use its public
command_danger result so a relayed node retains its catalog minimum.

On a board that is no LxveNode, a relayed firmware named with the line is read beside the board's
own: the worse of the two holds, whichever way the line is written. Without a relayed name, and on
an LxveNode, every reading stays what it was. Those readings are kept in
``fixtures/command_readings_kept.json``: every catalog line and five spellings of every dangerous
catalog name, grouped by their row of readings. A row is the reading with no firmware set, then
with each firmware of the table's list, then ``|``, then on an LxveNode with each firmware of the
list relayed. ``0`` is harmless, ``1`` lab-only, ``2`` illegal-tx. A catalog whose label changes
on purpose changes its row there too.
"""
from __future__ import annotations

import json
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
