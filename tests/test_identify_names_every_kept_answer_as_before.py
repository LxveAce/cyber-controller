"""Every kept answer that named a firmware before names it still.

``tests/fixtures/identify_kept_answers.json`` holds, for every list of lines written in these
tests that named a firmware when Identify read it as a board's answer to ``help``, what the code
before the rules on firmwares with no command line made of it: the firmware, whether it was
identified, the health, the banner and the firmware left on the device. Once on a board not
yet known, once on a board known as Marauder. The table was made by running that code itself
over the same texts. A text is found by the digest of its lines: one moved is still held, one
edited since is not.

The table names each text that is not held to what it gave, with its kind:

- ``cli``: a firmware with a command line claims a line of it, and it named a firmware with
  none, whose lines outnumbered. A firmware with no command line cannot answer ``help``, and a
  name another device sent can hold its line. Now it names the firmware with a command line.
- ``kept``: on a board known as Marauder it named a firmware with no command line, and no
  firmware with a command line claims a line of it. Such lines never rename a board known to run
  a firmware with a command line: Marauder is kept, and it is not proven.
- ``two``: two firmwares with a command line each claim a line of it. A name another device
  sent can hold a line, so on a board not yet known the count cannot say which line is the
  board's own, and it names nothing.
"""
from __future__ import annotations

import ast
import hashlib
import json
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
    """Every list or tuple of strings written in the tests: the answers boards gave, and more."""
    for path in sorted(TESTS.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, (ast.List, ast.Tuple)) and node.elts
                    and all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                            for e in node.elts)):
                yield [e.value for e in node.elts]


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
                    "the app took neither. STOP ALL sends this board nothing until it is named. "
                    "Identify can name it when its answer names one firmware."), where
                assert device.firmware == had, where
            else:
                kinds["kept"] += 1
                assert (result.identified, result.firmware, result.not_sure) == (
                    False, "", "no-cli"), where
                assert result.note.endswith(" The app kept ESP32 Marauder."), where
                assert (device.firmware, device.driver_type) == ("marauder", "text-cli"), where
    assert len(held) == len(TABLE) == 172
    assert kinds["kept"] >= 30
    assert kinds["two"] == 2
