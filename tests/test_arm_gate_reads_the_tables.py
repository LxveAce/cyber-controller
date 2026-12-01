"""The arm gate reads what it says of a firmware from that firmware's table, so that each value
is said once, and it imports no parser."""
from __future__ import annotations

import ast
from pathlib import Path

from src.core import arm_gate
from src.protocols import PROTOCOLS, lxveos

ROOT = Path(__file__).resolve().parents[1]


def imported(path: str) -> set[str]:
    """Every module the source file at *path* imports, at its top or inside a function."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_the_arm_gate_imports_no_parser():
    assert not [name for name in imported("src/core/arm_gate.py")
                if name.startswith("src.protocols.")]


def test_the_firmwares_whose_answer_the_air_can_write_are_those_their_tables_name():
    assert arm_gate.AIR_WRITES == frozenset(
        name for name, cls in PROTOCOLS.items()
        if cls.HEARS is not None and cls.HEARS.air_writes) == {"lxveos"}


def test_what_prints_from_the_air_and_each_stop_line_are_the_tables():
    tables = [cls.HEARS for cls in PROTOCOLS.values() if cls.HEARS is not None]
    assert arm_gate.PRINTS_FROM_AIR == frozenset().union(*(t.from_air for t in tables))
    assert arm_gate.STOP_LINE == {name: line for t in tables
                                  for name, line in t.stop_lines.items()}
    assert arm_gate.STOP_LINE == {"the evil portal": "evilportal stop",
                                  "the karma access point": "evilportal stop",
                                  "the BLE keyboard": "badble stop"}


def test_the_board_s_console_splits_a_line_one_way_for_the_parser_and_the_gate():
    from src.core.esp_console import console_words

    assert lxveos.console_words is console_words
    assert arm_gate.console_words is console_words
