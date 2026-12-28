"""The fixture indexes replies by digest so moving a list between tests preserves the comparison.
Each entry records the result on an unknown board and on a known Marauder. A nearby device can
supply a line in its name. The cli cases therefore prefer a firmware that can answer help. The
kept cases retain Marauder without confirming it. In the 'two' cases, competing CLI replies
prove neither identity.
"""
from __future__ import annotations

import ast
import hashlib
import json
from functools import cache
from pathlib import Path

from src.core.handshake import probe_device
from src.models.device import Device
from src.protocols import driver_type_for

PORT = "NO-SUCH-PORT-FOR-A-TEST"
TESTS = Path(__file__).parent
TABLE = json.loads((TESTS / "fixtures" / "identify_kept_answers.json").read_text("utf-8"))
BOARDS = {"unknown": "", "marauder": "marauder"}


class _Board:
    """A board that answers ``help`` with the kept lines, at once, and ``status`` with nothing."""

    def __init__(self, answer: list[str]) -> None:
        self.answer, self._cbs = answer, []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def remove_line_callback(self, cb) -> None:
        self._cbs.remove(cb)

    def write(self, command: str) -> None:
        for line in (self.answer if command == "help" else []):
            for cb in list(self._cbs):
                cb(line)


def kept_texts():
    for lines in _answers():
        yield list(lines)


@cache
def _answers():
    """Every list or tuple of strings written in the tests: the answers boards gave, and more."""
    answers = []
    for path in sorted(TESTS.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, (ast.List, ast.Tuple)) and node.elts
                    and all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                            for e in node.elts)):
                answers.append(tuple(e.value for e in node.elts))
    return tuple(answers)


def digest(lines: list[str]) -> str:
    return hashlib.sha256(json.dumps(lines).encode("utf-8")).hexdigest()


def identify(lines: list[str], firmware: str):
    device = Device(port=PORT, firmware=firmware)
    result = probe_device(_Board(lines), device, admitted=lambda put: put(), timeout=0, settle=0)
    return result, device


def test_every_kept_answer_names_what_it_named_before():
    held, kinds = set(), {"cli": 0, "kept": 0, "two": 0}
    for lines in kept_texts():
        entry = TABLE.get(digest(lines))
        if entry is None or digest(lines) in held:
            continue
        held.add(digest(lines))
        for board, had in BOARDS.items():
            if board not in entry:
                continue
            firmware, identified, health, banner, left, *kind = entry[board]
            result, device = identify(lines, had)
            now = (result.firmware, result.identified, result.health, result.banner,
                   device.firmware)
            where = f"{entry['where']} on a board {board}"
            if not kind:
                assert now == (firmware, identified, health, banner, left), where
            elif kind == ["cli"]:
                kinds["cli"] += 1
                assert result.identified, where
                assert driver_type_for(result.firmware) == "text-cli", where
                assert (device.firmware, device.driver_type) == (result.firmware, "text-cli")
            elif kind == ["two"]:
                kinds["two"] += 1
                assert (result.identified, result.firmware, result.not_sure) == (
                    False, "", "two"), where
                assert result.note.startswith(f"{PORT} printed lines that name both "), where
                assert result.note.endswith(
                    ". A device nearby can send a name that looks like a firmware's own line, so "
                    + ("the app took neither and kept ESP32 Marauder. This answer does not prove "
                       "it." if had else
                       "the app took neither. While the board has no name, a new press of STOP "
                       "ALL sends it nothing. Identify can name it when its answer names one "
                       "firmware.")), where
                assert device.firmware == had, where
            else:
                kinds["kept"] += 1
                assert (result.identified, result.firmware, result.not_sure) == (
                    False, "", "no-cli"), where
                assert result.note.endswith(" The app kept ESP32 Marauder."), where
                assert (device.firmware, device.driver_type) == ("marauder", "text-cli"), where
    assert len(held) == len(TABLE) == 172
    assert kinds["kept"] >= 30
    assert kinds["two"] == 4


def test_a_board_known_to_run_the_firmware_a_kept_answer_names_is_proven_by_it_as_before():
    proven = set()
    for lines in kept_texts():
        entry = TABLE.get(digest(lines))
        if entry is None or digest(lines) in proven:
            continue
        firmware, identified, health, banner, left, *kind = entry["unknown"]
        if kind or not identified or driver_type_for(firmware) != "text-cli":
            continue
        proven.add(digest(lines))
        result, device = identify(lines, firmware)
        assert (result.firmware, result.identified, result.health, result.banner,
                device.firmware) == (firmware, identified, health, banner, left), entry["where"]
        assert result.not_sure != "two", entry["where"]
    assert len(proven) == 139
