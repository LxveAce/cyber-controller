"""A write that esptool itself ended with an error says whether the board was changed."""
import sys
import time

import pytest

from src.core import flash_core
from src.core.flash_engine import FlashEngine, RestoreOutcome
from tests.test_flash_tool_ended import (
    BEFORE_THE_WRITE,
    CHIP,
    PORT,
    READ,
    ROM_ERASES,
    WORKS,
    WRITING_4,
    WRITING_5,
    Esptool,
    empty_stores,  # noqa: F401 - an autouse fixture
    kept_backup,
)

NO_ANSWER = "A fatal error occurred: Failed to connect to ESP32: No serial data received."
LOST = "A fatal error occurred: Lost connection."
WRITES = ("flash", "file", "restore")


def _failed(monkeypatch, work, lines, code=2):
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), (lines, code))
    outcome = WORKS[work][0](esptool)
    assert not outcome.ok and not outcome.stopped and len(esptool.ran) == 2
    return outcome


@pytest.mark.parametrize("work", WRITES)
@pytest.mark.parametrize("before", [[], CHIP], ids=["no answer", "before the write"])
def test_an_esptool_that_never_began_wrote_nothing(monkeypatch, work, before):
    assert _failed(monkeypatch, work, [*before, NO_ANSWER]).wrote is False


@pytest.mark.parametrize("work", WRITES)
@pytest.mark.parametrize("line", [WRITING_4, WRITING_5, ROM_ERASES],
                         ids=["4.7.0", "5.3.0", "a loader in ROM"])
def test_an_esptool_that_began_has_written(monkeypatch, work, line):
    assert _failed(monkeypatch, work, [*CHIP, *BEFORE_THE_WRITE, line, LOST]).wrote is True


@pytest.mark.parametrize("work", WRITES)
@pytest.mark.parametrize("lines", [BEFORE_THE_WRITE, BEFORE_THE_WRITE[:2]],
                         ids=["compressed", "as it is"])
def test_an_error_in_the_first_block_may_have_changed_the_board(monkeypatch, work, lines):
    """esptool 5.6.0 says that it writes only after the first block has gone to the board."""
    assert _failed(monkeypatch, work, [*CHIP, *lines, LOST]).wrote is None


@pytest.mark.parametrize("work, first", [("file", "Flash failed."), ("restore", "Restore failed.")])
def test_a_write_that_never_began_still_says_why(monkeypatch, work, first):
    outcome = _failed(monkeypatch, work, [NO_ANSWER])

    assert outcome.message == f"{first} esptool said: " + NO_ANSWER.partition(": ")[2]


#: A program in esptool's place. It answers the reading of the board. As it writes it says so,
#: leaves the file that shows it did, and does not end by itself.
STAYS = f"""
import sys, time
from pathlib import Path
if "write_flash" not in sys.argv:
    print(*{READ!r}, sep="\\n")
    sys.exit(0)
print(*{[*CHIP, WRITING_5]!r}, sep="\\n", flush=True)
Path(sys.argv[1]).touch()
time.sleep(60)
"""


class _Held:
    """What ``WORKS`` starts, with a real program for esptool and a reader that fails once, on
    the line *at*, when the program has already said that it writes."""

    def __init__(self, monkeypatch, tmp_path, at):
        self.engine, self.heard, self.at = FlashEngine(), [], at
        self.wrote = tmp_path / "it said that it writes"
        script = tmp_path / "stays.py"
        script.write_text(STAYS, encoding="utf-8")
        monkeypatch.setattr(flash_core, "esptool_argv", lambda *args: [
            sys.executable, str(script), str(self.wrote), *args])
        self.writing = False

    def progress(self, _percent, message):
        self.heard.append(message)
        self.writing = self.writing or "write_flash" in message
        if not self.writing or message.strip() != self.at.strip():
            return
        self.at = ""
        until = time.monotonic() + 30
        while not self.wrote.exists():
            assert time.monotonic() < until, "the program never said that it writes"
            time.sleep(0.01)
        raise RuntimeError("the reader failed")


@pytest.mark.parametrize("work", WRITES)
@pytest.mark.parametrize("at, wrote", [(CHIP[-1], None), (WRITING_5, True)],
                         ids=["before the word was read", "as the word was read"])
def test_a_run_the_app_lost_hold_of_is_not_said_to_have_written_nothing(
        monkeypatch, tmp_path, work, at, wrote):
    kept_backup()
    held = _Held(monkeypatch, tmp_path, at)

    outcome = WORKS[work][0](held)

    assert held.wrote.exists() and "[error] the reader failed" in held.heard
    assert any(line.startswith("Writing at") for line in held.heard) is (wrote is True)
    assert (outcome.ok, outcome.stopped, outcome.wrote) == (False, "", wrote)


def test_a_flash_that_worked_has_written(monkeypatch):
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), ([*BEFORE_THE_WRITE, WRITING_5], 0))

    assert WORKS["restore"][0](esptool) == RestoreOutcome(True, wrote=True, chip="esp32")
    assert esptool.ran[1][esptool.ran[1].index("--port") + 1] == PORT
