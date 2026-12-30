"""Route firmware profiles to flash_core and the device backends. The core checks
download hosts and paths and stages verified bundle files before flashing.

For esptool writes the engine relies on these rules.

    * esptool ``write_flash -z --flash_size detect --before default_reset
      --after hard_reset`` (the ``--flash_size detect`` patch prevents a 4MB board
      boot-looping on a 16MB-header image — the single most important reliability flag);
    * the board is asked for its chip and flash size with ``esptool flash_id`` before every
      flash, and what it says counts over the chip a profile names;
    * correct per-chip bootloader offsets (0x1000 / 0x0 / **0x2000 for C5**);
    * child-process kill+reap on error so the serial port is released.
"""

from __future__ import annotations

import contextvars
import functools
import json
import logging
import os
import re
import secrets
import shutil
import string
import tarfile
import tempfile
import threading
import time
import zlib
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Callable, Container, Mapping, NamedTuple, Optional

from src.core import backup as flash_backups
from src.core import (
    downloads,
    firmware_file,
    firmware_files,
    flash_backends,
    flash_core,
    kept_files,
    profile_loader,
    qflipper_tool,
    redaction,
    releases,
    tool_process,
)
from src.core.port_arbitration import (
    PortArbiter,
    PortBusy,
    PortUnavailable,
    canonical_port,
    desktop_ports,
)

log = logging.getLogger(__name__)


class _PortBusy(Exception):
    """Raised internally when a serial port is already mid flash/backup/erase (see the busy-guard).
    Its words, where it has any, say what holds the port instead of work that runs."""

    def __init__(self, words: str = "", name: str = "") -> None:
        super().__init__(words)
        #: Which of the names that were asked for is taken, as it was asked for.
        self.name = name


_AnotherBoard = tool_process.PortChanged


def another_board(port: str) -> str:
    return (f"The board on {port} changed or could not be confirmed. The next tool did not "
            "start. Refresh and choose the board again. The app compares USB vendor and "
            "product IDs and the serial number. Identical adapters or a missing serial number "
            "can hide a swap. It cannot detect a cable move while a tool holds the port.")


class _StoppedBeforeTheDrive(Exception):
    """Raised by the mark of an image's write to a drive when its work was asked to stop: the
    drive was not touched."""

ProgressCallback = Callable[[int, str], None]  # (percent, message)

# Consume the fractional part so "27.6%" gives 27. Matching digits immediately before % would
# give 6.
_RE_PROGRESS = re.compile(r"(\d+)(?:\.\d+)?\s*%")


class FlashStatus(Enum):
    IDLE = "idle"
    FLASHING = "flashing"
    BACKING_UP = "backing_up"
    DONE = "done"
    ERROR = "error"


@dataclass(frozen=True)
class FlashOutcome:
    """Synchronous ``flash`` returns ``ok``."""

    ok: bool
    #: The last word for the person: why nothing was written, or why it failed. Empty when the
    #: progress messages said all there is to say.
    message: str = ""
    #: True means esptool wrote or said it began to, or another write tool succeeded. False
    #: means the operation ended before the write. A bare backend result, an exception or a
    #: failed non-esptool run can leave the write uncertain (None).
    wrote: bool | None = None
    #: esptool said, of every region it wrote, that the hash in flash matched the image's.
    verified: bool = False
    #: The chip that the board said it is, or that the profile names, as esptool calls it.
    chip: str = ""
    #: The builds there are for that chip, as ``{"name", "label"}``, when one has to be named.
    choose_from: tuple = ()
    #: The port was taken by another flash, backup or erase, so this flash did not start. The
    #: other one goes on, and this answer says nothing about how it ends.
    busy: bool = False
    #: Why the board's chip could not be read, in ``flash_core``'s word for it, when that is
    #: what ended the flash.
    not_read: str = ""
    #: The mode a firmware of parts was flashed in or refused in: "app", the app alone, or
    #: "full", the app with the files the board starts from. Empty for a firmware that comes as
    #: one whole image, and for a flash that ended before it came to that.
    mode: str = ""
    #: The other mode, where it gets past what refused this flash. Empty otherwise.
    try_mode: str = ""
    #: How the work was stopped where its tool did not end by itself: ``STOPPED_SILENT`` when
    #: the app ended a tool that printed nothing for too long. Empty otherwise.
    stopped: str = ""
    backup_name: str = ""
    # Flash outcomes compare by result, regardless of which release was written.
    #: The release of what was written, by its tag: the release of the kept copy, where it was
    #: one. Empty where nothing was written.
    release: str = field(default="", compare=False)
    #: When the kept copy that was written was kept, in ISO 8601 and UTC. Empty where none was.
    kept_copy: str = field(default="", compare=False)
    #: Why GitHub was not asked, or gave no release, by its name in ``releases``.
    not_asked: str = field(default="", compare=False)
    #: Until when GitHub takes no more requests, in ISO 8601 and UTC, where it said so.
    wait_until: str = field(default="", compare=False)


STOPPED_SILENT = flash_core.TOOL_STOPPED_SILENT
STOPPED_CANCELLED = flash_core.TOOL_STOPPED_CANCELLED
STOPPED_TIMED_OUT = flash_core.TOOL_STOPPED_TIMED_OUT
STOPPED_OUTPUT_HELD = flash_core.TOOL_STOPPED_OUTPUT_HELD
STOPPED_NOT_GONE = flash_core.TOOL_STOPPED_NOT_GONE
#: Cancelling mid-write requires explicit confirmation. Some tools can't be stopped.
ASKED, NOT_RUNNING, NOT_MEANT, CANNOT_STOP = "asked", "not running", "confirm", "cannot stop"


class BuildList(NamedTuple):
    """The builds a picker offers (``FlashEngine.builds_of``), and what is known of the list."""

    builds: list
    #: Why there is no list, or why it is one GitHub gave earlier. Empty otherwise.
    problem: str = ""
    #: When GitHub gave the list, in ISO 8601 and UTC. Empty where none came from GitHub.
    asked: str = ""
    #: Why GitHub was not asked, by its name in ``releases``, and until when it takes no more.
    not_asked: str = ""
    wait_until: str = ""
    release: str = ""

    @property
    def fetched(self) -> bool:
        """Whether a list was given: GitHub's, or the one it gave last where it cannot be asked."""
        return not self.not_asked or bool(self.asked)


class _OfItsRelease:
    """What the running flash came to know of its release, for its outcome (``_do_flash``):
    why GitHub was not asked, for any end, and the release and the kept copy of what it
    writes, for an end that wrote."""

    def __init__(self) -> None:
        self.chip = ""
        self.not_asked: dict = {}
        self.writes: dict = {}

    def onto(self, outcome: FlashOutcome) -> FlashOutcome:
        return replace(outcome, **self.not_asked, **(self.writes if outcome.wrote else {}))


_OF_ITS_RELEASE: contextvars.ContextVar[Optional[_OfItsRelease]] = contextvars.ContextVar(
    "of_its_release", default=None)


def _noted() -> _OfItsRelease:
    """What the running flash notes of its release. A handler that runs outside
    ``_do_flash`` notes it where nothing reads it."""
    return _OF_ITS_RELEASE.get() or _OfItsRelease()


def _not_asked_by(not_asked: releases.NotAsked) -> None:
    _noted().not_asked.update(not_asked=not_asked.why, wait_until=not_asked.wait_until)


def _as_outcome(result) -> FlashOutcome:
    """A backend's answer as a record. Most backends still answer yes or no, and a yes or no
    does not say whether anything was written."""
    return result if isinstance(result, FlashOutcome) else FlashOutcome(ok=bool(result))


@dataclass(frozen=True)
class BackupOutcome:
    ok: bool
    #: The last word for the person: why no backup was made, or what to know of the one that
    #: was. Empty when there is nothing to add.
    message: str = ""
    #: The backup's name in the store, when one was made.
    name: str = ""
    chip: str = ""
    #: How many bytes were read from the board into the backup.
    size: int = 0
    sha256: str = ""
    #: False means a 4 MB estimate, which can truncate a larger backup. True means the size came
    #: from the board. None means no backup was made.
    size_detected: bool | None = None
    #: Why the board's chip could not be read, when that is what ended it.
    not_read: str = ""
    #: The port was taken by other work, so this did not start.
    busy: bool = False
    #: As ``FlashOutcome.stopped``.
    stopped: str = ""


@dataclass(frozen=True)
class RestoreOutcome:
    ok: bool
    message: str = ""
    #: Whether esptool wrote or said it began to. False when the restore ended before that. None
    #: when it is not known, because something failed that was not esptool.
    wrote: bool | None = False
    #: esptool said, of all it wrote, that the hash in flash matched the backup's.
    verified: bool = False
    chip: str = ""
    not_read: str = ""
    busy: bool = False
    #: As ``FlashOutcome.stopped``.
    stopped: str = ""


@dataclass(frozen=True)
class EraseOutcome:
    ok: bool
    message: str = ""
    #: Whether esptool was asked to erase. False when the erase ended before that. None when it
    #: is not known.
    started: bool | None = False
    chip: str = ""
    not_read: str = ""
    busy: bool = False
    #: As ``FlashOutcome.stopped``.
    stopped: str = ""


NO_CHIP = ("Nothing was written. The board did not answer, so its chip is not known. Hold BOOT "
           "while you press Flash, and check the cable and the port.")
#: What did not happen, for each thing that needs the board's chip before it starts, and for
#: the read of a board's table before an app is written.
_NOT_DONE = {"flash": "Nothing was written.", "backup": "No backup was made.",
             "erase": "Nothing was erased.", "restore": "Nothing was written.",
             "board": "The board was not read.", "table": "Nothing was written."}
#: What is said instead for work whose tool writes to the board or erases it, when the app
#: ended the tool and did not see it gone: the tool may have printed more than the app read.
_NOT_KNOWN = {"flash": "Whether anything was written is not known.",
              "restore": "Whether anything was written is not known.",
              "erase": "Whether the erase began is not known."}
_WRITE_BEGUN = ("The write had begun, so the board may not start until it is flashed again, "
                "and it can be flashed again.")
_WRITE_CANCELLED = ("Cancelled while it was writing. The board may not start until it is "
                    "flashed again, and it can be flashed again.")
#: Once the chip has the command, it erases to the end whatever becomes of esptool.
_ERASE_BEGUN = "The erase was already with the board, so it may run to its end."


def _cancelled(doing: str) -> str:
    """The words for work that was cancelled before it changed anything on the board."""
    return f"Cancelled. {_NOT_DONE[doing]}"


def _after_a_cancel(ended: str) -> str:
    """What follows the words for work that was cancelled, by what the app said as it ended
    esptool for it: nothing where it ended none, and else to press the board's reset button,
    after the note that the tool was not seen to end, where it was not."""
    if not ended:
        return ""
    held = f" {tool_process.NOT_SEEN_GONE}" if ended.endswith(tool_process.NOT_SEEN_GONE) else ""
    return f"{held} {flash_core.PRESS_RESET}"


def _cut_short(said, doing: str) -> "tuple[str, bool | None, str] | None":
    """What work whose run of esptool the app cut short comes to, by the lines of the run: the
    words for it, whether esptool had begun to change the board's flash, and the record's
    ``stopped``. None when the app did not cut the run short.

    esptool began when it said so. It did not when it did not say so and the app read all it
    printed. For a tool the app did not see gone, which may have printed more, that is not
    known where the tool writes or erases.

    For a silent esptool the words are what the app said, then what the run left of the board.
    A cancel is said as one, but for an erase that was already with the board. Whenever the app
    ended esptool, the board's reset button is to be pressed."""
    why = flash_core.ended_said(said)
    cancelled = flash_core.cancelled(said)
    if not why and not cancelled:
        return None
    if flash_core.began_to_change(said):
        began = True
        left = _ERASE_BEGUN if doing == "erase" else (
            _WRITE_CANCELLED if cancelled else _WRITE_BEGUN)
    elif doing in _NOT_KNOWN and why.endswith(tool_process.NOT_SEEN_GONE):
        began, left = None, _NOT_KNOWN[doing]
    else:
        began, left = False, _NOT_DONE[doing]
    if cancelled:
        words = left if began else f"Cancelled. {left}"
        return words + _after_a_cancel(why), began, STOPPED_CANCELLED
    return f"{why} {left} {flash_core.PRESS_RESET}", began, STOPPED_SILENT


def _failed_after_writing(code: int, said) -> bool | None:
    """Whether a write that ended with the error *code*, and that the app did not cut short,
    changed the board, by the lines esptool *said*."""
    if flash_core.began_to_change(said):
        return True
    # esptool names the range it is about to erase, and 5.6.0 says that it writes only
    # after the first block has gone to the board. An error between the two may have changed it.
    named = any(flash_core._plain(line).startswith("Flash will be erased from ") for line in said)
    # Below zero esptool gave no exit code: the app lost hold of the run, or a signal ended it.
    # It may have said more than was read.
    return None if named or code < 0 else False


def _backup_size_bytes(size: str) -> int:
    """The byte count passed to esptool for a plain backup."""
    if size.upper().endswith("MB"):
        return int(size[:-2]) * 1024 * 1024
    return int(size, 0)


def _backup_place(path: str) -> str:
    """A private backup path without the computer user's name."""
    homes = (os.path.expanduser("~"), os.environ.get("USERPROFILE", ""),
             os.environ.get("HOME", ""))
    shown = redaction.from_home(os.path.normpath(path), homes)
    return shown if shown != os.path.normpath(path) else Path(path).name


def _discard_backup_stage(stage: str) -> list[str]:
    """Remove a private image and sidecar; return paths the system kept."""
    left = []
    for path in (stage, stage + ".meta"):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            left.append(path)
    return left


def _publish_backup_pair(stage: str, output: str) -> list[str]:
    """Move a complete staged pair into place, restoring any prior pair on failure.

    Return prior private paths that the system would not remove after publication.
    """
    meta = output + ".meta"
    aside = stage + ".previous"
    aside_meta = aside + ".meta"
    moves = []
    planned = [(output, aside), (meta, aside_meta),
               (stage, output), (stage + ".meta", meta)]
    for source, destination in planned:
        if source in (output, meta) and not os.path.exists(source):
            continue
        try:
            os.replace(source, destination)
        except OSError as refused:
            rollback_errors = []
            for previous, current in reversed(moves):
                try:
                    os.replace(current, previous)
                except OSError as rollback_error:
                    rollback_errors.append(rollback_error.strerror or "a system error")
            places = ", ".join(
                f"{Path(path).name} {'exists' if os.path.exists(path) else 'is missing'}"
                for path in (stage, stage + ".meta", output, meta, aside, aside_meta))
            reason = refused.strerror or "a system error"
            if rollback_errors:
                reason += "; restoration was refused: " + ", ".join(rollback_errors)
            raise OSError(
                refused.errno, f"Backup pair was not published: {reason}. {places}"
            ) from refused
        moves.append((source, destination))
    left = []
    for path in (aside, aside_meta):
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                left.append(path)
    return left


#: What a record's ``stopped`` holds for work that ended because its board was not read, by
#: why it was not.
_STOPPED_BY = {flash_core.ENDED: STOPPED_SILENT, flash_core.CANCELLED: STOPPED_CANCELLED}


def _unread(board: "flash_core.Board") -> dict:
    """The fields of a record of work that ended because its board was not read."""
    return {"not_read": board.why, "stopped": _STOPPED_BY.get(board.why, "")}


def _board_not_read(port: str, board: "flash_core.Board", doing: str = "flash") -> str:
    """The words for a board whose chip could not be read, by the reason it gives.

    Holding BOOT helps a board that did not answer, and is said for that one alone.
    """
    first = _NOT_DONE[doing]
    if board.why == flash_core.ENDED:
        return f"{board.said} {first} {flash_core.PRESS_RESET}"
    if board.why == flash_core.CANCELLED:
        return _cancelled(doing) + _after_a_cancel(board.said)
    if board.why == flash_core.NO_PORT:
        return (f"{first} The port {port} could not be opened, so the board was not asked. "
                "Another program may have it open, or the board is no longer plugged in."
                + (f" The system said: {board.said}" if board.said else ""))
    if board.why == flash_core.NO_TOOL:
        return (f"{first} esptool could not be started, so the board was not asked."
                + (f" It said: {board.said}" if board.said else ""))
    if board.why == flash_core.UNKNOWN_CHIP:
        return (f"{first} The board answered, and its chip is not one this esptool knows."
                + (f" esptool said: {board.said}" if board.said else ""))
    if board.why == flash_core.NOT_READ:
        return (f"{first} esptool could not read the board."
                + (f" It said: {board.said}" if board.said else ""))
    if doing == "flash":
        return NO_CHIP
    return (f"{first} The board did not answer, so its chip is not known. Hold BOOT while you "
            "start it again, and check the cable and the port.")


def board_not_read(port: str, board: "flash_core.Board") -> str:
    """The words for a board that was asked what it is and could not be read."""
    return _board_not_read(port, board, "board")


def _not_gone(port: str) -> str:
    """The words for new work on *port* while a tool the app ended there is not seen gone."""
    return (f"A tool the app ended on {port} has not gone yet and may still hold the port. "
            "Unplug the board, or close the app and open it again.")


def _not_for_chip(requested: str, chip: str) -> str:
    return (f"Nothing was written. {requested} is not a build for an "
            f"{flash_core.chip_label(chip)}, which is what this board is. Choose a build for "
            "it and press Flash again.")


def _not_in_the_release(requested: str, chip: str) -> str:
    return (f"Nothing was written. {requested} is not in the latest release of this firmware. "
            f"Choose one of its builds for an {flash_core.chip_label(chip)} and press Flash "
            "again.")


def _no_build_for(chip: str) -> str:
    return (f"Nothing was written. This firmware has no build for an "
            f"{flash_core.chip_label(chip)}, which is what this board is.")


def _choose_a_build(chip: str, count: int) -> str:
    return (f"Nothing was written yet. This firmware has {count} builds for an "
            f"{flash_core.chip_label(chip)}. Choose the one for your board and press Flash again.")


def _nothing_in(files) -> str:
    """The name of the first of *files* that holds nothing or cannot be read, or "".

    esptool skips a file of no bytes with a warning and ends well. So a flash of an empty file
    read "Flash complete", and a full flash with an empty app wrote the boot files, verified
    them, and read "verified" for a board with no app on it.
    """
    for path in files:
        try:
            if os.path.getsize(path) == 0:
                return os.path.basename(path)
        except OSError:
            return os.path.basename(path)
    return ""


def _nothing_to_write(name: str) -> str:
    return (f"Nothing was written. {name} is empty or cannot be read, so there is nothing in "
            "it to write.")


def _no_such_backup(name: str) -> str:
    return f"Nothing was written. There is no backup called {name}."


def _backup_changed(name: str) -> str:
    return (f"Nothing was written. {name} no longer matches the SHA-256 that was recorded when "
            "it was taken, so it is not the backup it was. Take a new one.")


_NO_DIGEST = "Nothing was written. A valid SHA-256 is required for this image."


def _not_the_one_reviewed(name: str) -> str:
    return (f"Nothing was written. {name} is not the one reviewed: its SHA-256 changed after the "
            "review. Review it again.")


def _backup_with_no_record(name: str) -> str:
    return (f"Nothing was written. {name} has no record of the chip it was taken from and of "
            "its SHA-256, so it cannot be held against the board.")


def _backup_of_another_chip(name: str, taken_from: str, port: str, chip: str) -> str:
    return (f"Nothing was written. {name} was taken from an {flash_core.chip_label(taken_from)}, "
            f"and the board on {port} is an {flash_core.chip_label(chip)}.")


def _backup_too_large(name: str, size: int, flash_mb: int) -> str:
    return (f"Nothing was written. {name} holds {size} bytes, and the board has {flash_mb}MB of "
            f"flash, which is {flash_mb * 1024 * 1024}.")


def _esptool_said(first: str, lines) -> str:
    """*first*, and esptool's own word on what went wrong when it gave one."""
    why = flash_core.fatal_said(lines)
    return f"{first} esptool said: {why}" if why else first


def _too_large(needs_mb: int, has_mb: int) -> str:
    return (f"Nothing was written. This build needs {needs_mb}MB of flash and the board has "
            f"{has_mb}MB, so it would not boot. Choose a build made for a {has_mb}MB board.")


_BAD_PRIMARY_TABLE = ("Nothing was written. The image's partition table has an invalid primary "
                      "bootloader or partition-table record.")


def _no_such_file(name: str) -> str:
    return f"Nothing was written. There is no firmware file called {name}."


def _file_for_another_chip(name: str, built_for: str, port: str, chip: str) -> str:
    return (f"Nothing was written. {name} was built for an {flash_core.chip_label(built_for)}, "
            f"and the board on {port} is an {flash_core.chip_label(chip)}. "
            "Choose a file built for this board and chip.")


def _file_not_known(name: str, found: str, port: str, flash_mb: Optional[int]) -> str:
    """The words for a file that is not known, with a place offered only where one would be
    taken: a board that did not say how large its flash is gets nothing at a place."""
    if flash_mb:
        then = "It can be written as it is, at a place you name."
    else:
        then = (f"It is not written at a place either: the board on {port} did not say how "
                "large its flash is.")
    return f"Nothing was written. {name} is not known for what it is: {found}. {then}"


def _file_in_intel_hex(name: str) -> str:
    return (f"Nothing was written. {name} is in Intel HEX form. Such a file carries the "
            "addresses its bytes go to, and it would be written by those and not where the app "
            "or you say. Turn it into a binary file first, and flash that.")


def _file_past_the_end(name: str, size: int, at: int, flash_mb: int) -> str:
    where = "" if at == 0 else f" from {hex(at)} on"
    return (f"Nothing was written. {name} holds {size} bytes{where}, and the board has "
            f"{flash_mb}MB of flash, which is {flash_mb * 1024 * 1024}.")


def _no_place(place) -> str:
    return (f"Nothing was written. {place} is no place in a flash. A place is a whole number "
            f"that is a multiple of {hex(flash_core.SECTOR_BYTES)}, as in 0x10000.")


def _no_flash_size_for_a_place(name: str, port: str, at: int) -> str:
    return (f"Nothing was written. The board on {port} did not say how large its flash is, so "
            f"nothing can tell whether {name} would end inside it from {hex(at)} on.")


class NotAPlace(ValueError):
    """What was named as a place in a flash is none. What it says is for the person."""


def place_named(place) -> Optional[int]:
    """Where in a flash *place* says a file is to be written, or None when it names no place.
    Raises ``NotAPlace`` for anything else. A request and the engine both read a place here.

    None names no place, and neither does text with nothing in it. A place is a whole number,
    or text that reads as one the way esptool reads an address. It is zero or more, and a
    multiple of 0x1000: esptool erases whole sectors of that size, so a write that began
    inside one would erase what lies before it there.
    """
    if place is None or (isinstance(place, str) and not place.strip()):
        return None
    try:
        at = place if type(place) is int else int(place, 0)
    except (TypeError, ValueError):
        raise NotAPlace(_no_place(place)) from None
    if at < 0 or at % flash_core.SECTOR_BYTES:
        raise NotAPlace(_no_place(place))
    return at


def written_as_it_is_at(what: firmware_file.FirmwareFile, at: Optional[int]) -> Optional[int]:
    """Where a kept file that says it is *what* is written as it is, for the *at* that
    ``place_named`` gave: *at* itself, or None where the file is written as it is with no place.
    The image the ROM of an ESP8266 loads goes to 0 that way, because esptool sets the flash
    size in its header there, and keeps nothing as it is. The engine writes by this, and a
    request asks the person by it."""
    if at == 0 and what.kind == firmware_file.ESP8266_IMAGE:
        return None
    return at


def _table_not_read(port: str) -> str:
    return (f"Nothing was written. The partition table of the board on {port} could not be "
            "read, and an app goes to the place that table gives.")


def _no_place_for_an_app(port: str, why: str) -> str:
    return f"Nothing was written. An app alone would not start on the board on {port}: {why}."


def _app_too_large(name: str, size: int, partition: str, room: int) -> str:
    return (f"Nothing was written. {name} holds {size} bytes, and the partition "
            f"{firmware_file.shown_partition(partition)} of "
            f"the board holds {room}.")


def _no_tool(tool: str) -> str:
    return (f"Nothing was written. This firmware is flashed with {tool}, which this computer "
            "does not have.")


def _no_qflipper_cli(gui: str | None) -> str:
    """What is said where qFlipper-cli is not found. The Flipper Zero card offers Get qFlipper
    only where no qFlipper is found at all; where the app with a window is, that app can install
    the package itself, with the resources qFlipper-cli leaves out."""
    then = (f" The qFlipper app is at {gui}: open it and use Install from file on the package, "
            "for a full install with its resources." if gui else
            " Get qFlipper, on the Flipper Zero card of the Dashboard, fetches it.")
    return ("Nothing was written. qFlipper-cli, which writes the firmware, was not found on this "
            "computer." + then)


def _not_fetched(label: str, why) -> str:
    return f"Nothing was written. {label} could not be fetched: {why}"


NO_RELEASE = ("Nothing was written. The app has no release to download this firmware from, and "
              "no file was given.")


def _no_release(not_asked: releases.NotAsked, firmware: str) -> str:
    return f"Nothing was written. {not_asked.reason(firmware)}"


def _no_build_in_the_release(chip: str) -> str:
    named = f" for {flash_core.chip_label(chip)}" if chip else ""
    return f"Nothing was written. The latest release of this firmware has no build{named}."


def _not_a_build_of_this_firmware(requested: str) -> str:
    return (f"Nothing was written. {requested} is not a build in the latest release of this "
            "firmware. Choose one of its builds and press Flash again.")


def _fits_more_than_one(requested: str) -> str:
    return (f"Nothing was written. {requested} fits more than one build of this firmware. "
            "Choose one.")


def _builds_named(cands, requested: str) -> list:
    """The builds among *cands* that *requested* names, case ignored: the build whose whole
    name it is, else the builds of the chip it is, else the builds in whose name it stands as
    whole pieces. A piece begins at the name's start or after ``_``, ``-`` or ``.``, and ends
    at one of them or at the name's end, so "CC2652R" is no piece of "CC2652R7_...zip"."""
    req = requested.strip().lower()
    whole = [build for build in cands if build.get("name", "").lower() == req]
    if whole:
        return whole
    of_chip = [build for build in cands if build.get("chip", "").lower() == req]
    if of_chip:
        return of_chip
    pieces = re.compile(rf"(?:^|[_.-]){re.escape(req)}(?:[_.-]|$)")
    return [build for build in cands if pieces.search(build.get("name", "").lower())]


def _one_build_for(boards: str) -> str:
    return (f"Nothing was written. This firmware's one build here is for {boards}. Name it to "
            "flash it.")


def _no_board_takes(build: dict, boards: list[str]) -> str:
    return (f"Nothing was written. This profile's board rules do not accept {build['name']} for "
            f"{' or '.join(boards)}. Choose a build accepted by this profile.")


_NO_PROFILE_BUILDS = ("This profile's board rules do not accept any build in this release. "
                      "Nothing is offered for flashing.")


#: The keys of a board that name the file of the release it takes.
_BOARD_FILES = ("dfu_package", "uf2_asset")


def _boards_of(build: dict, profile: "FirmwareProfile") -> tuple[list[str], list[str]]:
    """The names of *profile*'s boards of *build*'s chip that take it, and of those that take
    another file or are flashed with another tool."""
    takes: list[str] = []
    others: list[str] = []
    for board in profile.boards:
        if board.get("chip") != build.get("chip"):
            continue
        its = (board.get("backend", profile.backend) == profile.backend
               and all(board.get(key) in (None, build["name"]) for key in _BOARD_FILES))
        (takes if its else others).append(board.get("name", ""))
    return takes, others


def _board_rules_allow(build: dict, profile: "FirmwareProfile") -> bool:
    takes, others = _boards_of(build, profile)
    return bool(takes) or not others


def _choose_one_of(count: int, chip: str) -> str:
    named = f" for {flash_core.chip_label(chip)}" if chip else ""
    return (f"Nothing was written yet. This firmware has {count} builds{named}. Choose the one "
            "for your board and press Flash again.")


def _not_kept(not_kept, name: str, not_asked: releases.NotAsked, firmware: str) -> str:
    """The words for a flash that GitHub could not be asked for, and that has no kept copy of
    *name* to write, or one whose bytes have changed."""
    if not_kept.changed:
        return (f"Nothing was written. The copy of {name} kept on this computer has changed. Its "
                "SHA-256 differs. Delete it, and flash again when GitHub can be asked.")
    return (f"Nothing was written. {not_asked.reason(firmware)} No copy of {name} is kept on "
            "this computer.")


def _flashed_a_kept_copy(name: str, kept, not_asked: releases.NotAsked) -> str:
    """The words for a good end of a flash of the kept copy of *name*, whose record is *kept*,
    and why it was that copy."""
    when = flash_core.downloads.kept_on(kept)
    return (f"Flashed the copy of {name} from release {kept.release}, kept on this computer on "
            f"{when:%Y-%m-%d} at {when:%H:%M}. {not_asked.fact()}")


def _kept_release(kept, build: dict) -> str:
    """The release of the copy of *build* among the *kept* downloads that a flash which cannot
    ask GitHub would take: the file it is handed (``flash_core.kept_name``), by its record
    (``downloads.kept_for``). "" where none is. Its bytes are not hashed."""
    try:
        name = flash_core.kept_name(build)
    except flash_core.downloads.Refused:
        return ""
    address = flash_core.downloads.Address.of(build)
    return next((record.release for kept_as, record in kept
                 if kept_as == name and flash_core.downloads.kept_on(record) is not None
                 and flash_core.downloads.kept_for(record, address, address.said)), "")


def _fetching_nothing_if(kept: bool):
    """Where *kept*, nothing is fetched while this lasts, and every file is a kept copy
    (``flash_core.only_what_is_kept``)."""
    return flash_core.only_what_is_kept() if kept else nullcontext()


def _not_downloaded(build: str, why) -> str:
    return f"Nothing was written. {build} could not be downloaded: {why}"


def _boot_files_unavailable(why: Exception, *, archive: bool) -> str:
    if archive:
        reason = "The app could not extract the boot files from the board archive"
        advice = "Check the archive for this board and the free space on disk."
    else:
        reason = "The app could not fetch the boot files"
        advice = "Check the connection and retry the full flash."
    detail = why.strerror if isinstance(why, OSError) and why.strerror else str(why)
    detail = " ".join(redaction.redact(detail, redaction.Known()).text.split())
    if detail:
        reason += f" ({detail})"
    return f"Nothing was written. {reason}. {advice}"


def _not_the_pinned_file(name: str) -> str:
    return (f"Nothing was written. {name} does not match the SHA-256 this firmware pins, so it is "
            "not the file that was meant.")


def _no_firmware_in(name: str, why) -> str:
    return f"Nothing was written. The firmware could not be taken out of {name}: {why}"


def _transport_not_wired(transport: str) -> str:
    return (f"Nothing was written. Only nrfutil's DFU over a serial port is wired, and this "
            f"profile asks for {transport}.")


def _no_package_made_of(name: str) -> str:
    return f"Nothing was written. nrfutil could not make a package of {name}."


#: Without python-magic, cc2538-bsl recognises Intel HEX by these lowercase suffixes. It treats
#: other files as raw binary (cc2538_bsl.py, FirmwareFile).
_CC2538_HEX_ENDINGS = ("hex", "ihx", "ihex")


def _named_as_a_raw_binary(name: str) -> str:
    endings = [f".{ending}" for ending in _CC2538_HEX_ENDINGS]
    return (f'Nothing was written. cc2538-bsl goes by a file\'s name, and "{name}" does not end '
            f'in {", ".join(endings[:-1])} or {endings[-1]}.')


def _not_started(program: str, doing: str = "flash") -> str:
    if doing == "flash":
        return flash_core.tool_not_started(program)
    return f"{_NOT_DONE[doing]} The program {program} could not be started."


#: Each kind of file (``firmware_file``), as a sentence names it.
_A_FILE_OF = {
    firmware_file.WHOLE: "a whole image for the ESP32 family",
    firmware_file.APP: "an app for the ESP32 family",
    firmware_file.PARTITIONS: "a partition table",
    firmware_file.ESP8266_IMAGE: "an image for an ESP8266",
    firmware_file.INTEL_HEX: "an Intel HEX file",
    firmware_file.UF2: "a UF2 file",
    firmware_file.DFUSE: "a DfuSe file",
    firmware_file.NRF_DFU_PACKAGE: "an nRF DFU package",
    firmware_file.FLIPPER_PACKAGE: "a Flipper package",
    firmware_file.ARCHIVE: "an archive",
    firmware_file.UNKNOWN: "a file of no kind this app knows",
}
#: How a tool that takes a raw binary is said to take it: by the marks the file does not have.
_TAKES_A_RAW_BINARY = "a raw binary with no mark of another kind"


def _not_taken(label: str, takes, name: str, kind: str) -> str:
    taken = " or ".join(_TAKES_A_RAW_BINARY if each == firmware_file.UNKNOWN else words
                        for each, words in _A_FILE_OF.items() if each in takes)
    return f'Nothing was written. {label} takes {taken}, and "{name}" is {_A_FILE_OF[kind]}.'


#: The file a board in UF2 bootloader mode shows in the top folder of its drive, and two of the
#: lines it holds (microsoft/uf2, ``README.md``).
_UF2_INFO, _UF2_INFO_SAYS = "INFO_UF2.TXT", ("Model", "Board-ID")
NO_UF2_BOARD = ("Nothing was written. No board in bootloader mode was found. Put the board in "
                "bootloader mode, so that it shows up as a drive, and flash again.")


def _uf2_information_files(drive: str) -> list[str]:
    try:
        names = os.listdir(drive)
    except OSError:
        return []
    return [name for name in names if name.isascii() and name.upper() == _UF2_INFO
            and os.path.isfile(os.path.join(drive, name))]


def _uf2_board(drive: str, info_name: str) -> str:
    """*drive*, with the Model and the Board-ID its ``INFO_UF2.TXT`` gives. A board wrote that
    file, so only plain text of it is shown."""
    try:
        with open(os.path.join(drive, info_name), "rb") as info:
            lines = info.read(4096).decode("utf-8", "replace").splitlines()
    except OSError:
        lines = []
    said = []
    for line in lines:
        key, _, value = line.partition(":")
        value = "".join(sign for sign in value if sign.isprintable() and sign != "�").strip()
        if key.strip() in _UF2_INFO_SAYS and value:
            said.append(f"{key.strip()}: {value}")
    return f"{drive} ({', '.join(said)})" if said else drive


def _more_than_one_uf2_board(drives) -> str:
    return ("Nothing was written. More than one board is in bootloader mode: "
            f"{', '.join(_uf2_board(drive, info) for drive, info in drives)}. "
            "Leave one plugged in and flash "
            "again.")


def _uf2_drives(candidates: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    # A mount can be a link to another mount of the same board.
    found: dict[str, tuple[str, str]] = {}
    ambiguous: list[str] = []
    for drive in candidates:
        infos = _uf2_information_files(drive)
        if len(infos) > 1:
            ambiguous.append(drive)
        elif infos:
            found.setdefault(os.path.realpath(drive), (drive, infos[0]))
    return list(found.values()), ambiguous


def _copied_to_the_drive(drive: str) -> str:
    return f"Copied to {drive}. The app cannot see whether the board took the file."


def _uf2_copy_stopped(drive: str, why) -> str:
    return (f"Flash failed. The copy to {drive} did not end, so part of the file may be on the "
            f"board. The system said: {why}")


#: Only these scratch prefixes belong to the app. Keep them in sync with _in_a_scratch_folder
#: and flash_core.flash_suicide. The hash workers share the naming
#: scheme so a later flash can clean up files held for a day after an unconfirmed tool exit.
_A_BUILD, _A_FILE, _AN_NRF_PACKAGE = "cc-flash-", "cc-file-", "cc_nrf_dfu_"
CRACK_SCRATCH_FOLDER = "cc-crack-"
_A_FLIPPER_PACKAGE = qflipper_tool.PACKAGE_FOLDER
_SCRATCH_NAMES = (_A_BUILD, _A_FILE, _A_FLIPPER_PACKAGE, _AN_NRF_PACKAGE,
                  flash_core.STAGED_BUNDLE_FOLDER, CRACK_SCRATCH_FOLDER)
#: A folder a flash made, by its whole name: ``tempfile`` adds eight signs of its own
#: (``_RandomNameSequence``), and a folder of another name is none of the app's.
_A_FLASHS_FOLDER = re.compile(
    "(?:" + "|".join(map(re.escape, _SCRATCH_NAMES)) + ")[a-z0-9_]{8}")
#: How long a folder of a flash is left before a later flash removes it: far longer than a
#: flash writes, so that none is taken from under one that runs.
_LEFT_FOR_SECONDS = 24 * 60 * 60


def _remove_what_flashes_left(now: float) -> None:
    """Remove the folders of flashes in the temp folder that have not changed since more than
    ``_LEFT_FOR_SECONDS`` before *now*: they were left when the system did not let them go, and
    may hold a copy of a firmware the person has deleted since. Each one that cannot be removed
    is passed over, and a later flash tries again. Nothing of it is said to the person."""
    try:
        with os.scandir(tempfile.gettempdir()) as entries:
            found = [entry for entry in entries if _A_FLASHS_FOLDER.fullmatch(entry.name)]
    except OSError:
        return
    for entry in found:
        # Skip files and directory links because rmtree refuses both.
        try:
            if now - entry.stat().st_mtime > _LEFT_FOR_SECONDS:
                shutil.rmtree(entry.path)
        except OSError:
            pass


def _no_folder(why: str) -> str:
    return (f"Nothing was written. The app could not make a folder for this flash in the temp "
            f"folder. The system said: {why}.")


def _in_a_scratch_folder(
        name: str, progress: ProgressCallback | None,
        work: Callable[[str], FlashOutcome | RestoreOutcome],
        refuse: Callable[[str], RestoreOutcome] | None = None,
        ) -> FlashOutcome | RestoreOutcome:
    """Do *work* in a folder that only this flash has, called *name* and what ``tempfile``
    adds, and remove the folder when the work ends, however it ends. One that the system does
    not let go of is left, and that is logged: it changes nothing of what was written. The
    folders earlier flashes left are removed first (``_remove_what_flashes_left``). A folder
    that cannot be made ends the flash before anything is done, with the system's reason."""
    _remove_what_flashes_left(time.time())
    try:
        folder = tempfile.mkdtemp(prefix=name)
    except OSError as exc:
        message = _no_folder(exc.strerror)
        if refuse:
            if progress:
                progress(0, message)
            return refuse(message)
        return FlashEngine._refused(progress, message)
    try:
        return work(folder)
    finally:
        try:
            shutil.rmtree(folder)
        except OSError:
            # A scanner can hold a file open just after a tool read it.
            log.warning("the folder %s of a flash could not be removed, and is left", folder,
                        exc_info=True)


def _in_a_folder_of_its_own(name: str):
    """Run a flash handler in a folder that only this flash has (``_in_a_scratch_folder``),
    called *name*, and hand the handler that folder after its other arguments. The copies of
    the files the flash writes go into it (``flash_core.copies_into``), and what it makes for
    its tool."""

    def made(handler):
        @functools.wraps(handler)
        def in_its_folder(self, port, profile, progress):
            return _in_a_scratch_folder(
                name, progress, lambda scratch: handler(self, port, profile, progress, scratch))

        return in_its_folder

    return made


class _Ready(NamedTuple):
    """A tool that is there and the file it is to be handed."""

    #: The program that was found, or "" for a backend that starts none.
    tool: str
    path: str
    #: The file's name, as a person knows it: the build's own, or the name of a file given.
    name: str
    #: What the file is (``firmware_file``), one of the kinds the backend takes.
    kind: str


def _build_not_an_app(name: str, found: str) -> str:
    return (f"Nothing was written. {name} is not an app alone, and an app alone is what goes "
            f"into the board's app partition. It is {found}.")


_NO_APP_ALONE = ("Nothing was written. This firmware comes as one whole image, so there is no "
                 "app alone to write. Flash it in full.")

#: The options of esptool's write that erase the whole flash first.
_ERASE_OPTIONS = frozenset({"--erase-all", "-e"})

_NO_ERASE_FOR_AN_APP = ("Nothing was written. An app alone cannot be flashed with the whole flash "
                        "erased first. Ask for a full flash, or leave the erase out.")


_NO_SIZE_FOR_A_FULL_FLASH = (
    "Nothing was written. The board did not say how much flash it has, so the app cannot tell "
    "whether the partition table of a full flash fits it, and a table that reaches past the end "
    "of the flash leaves a board that does not start. Reconnect the board and try again, or "
    "flash the app alone to a board already running this firmware.")


def _no_full_flash(chip: str) -> str:
    return (f"Nothing was written. The profile has no boot files for {flash_core.chip_label(chip)}. "
            "App only requires a board already running this firmware. "
            "For a first installation, check the board maker's documentation.")


@dataclass
class FirmwareProfile:
    """Keep the engine's flat fields and the JSON profile's id, boards, firmware_urls,
    protocol and default_baud. ``core_id`` selects the :mod:`src.core.flash_core`
    profile.
    """

    name: str = ""
    id: str = ""
    board: str = ""
    backend: str = "esptool"
    protocol: str = ""
    files: dict[str, str] = field(default_factory=dict)
    baud: int = 921600
    chip: str = "auto"
    erase_first: bool = False
    extra_args: list[str] = field(default_factory=list)
    flash_mode: str = "full"  # 'full' (blank board) or 'app' (update only)
    local_path: str = ""
    variant: str = ""  # explicit release-asset variant (_builds_named). Empty = per-chip default.
                       # CYD and M5 boards can share a chip ID but need different display
                       # drivers. The wrong variant can leave the screen white.
    boards: list = field(default_factory=list)
    firmware_urls: dict = field(default_factory=dict)
    default_baud: int = 921600
    core_id: str = "custom"
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_file(cls, path: str | Path) -> "FirmwareProfile":
        """Load a profile from a JSON file (rich schema preserved)."""
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        json_id = data.get("id", path.stem)
        # Flat profiles can carry files, chip and baud directly.
        files = data.get("files", {}) if isinstance(data.get("files"), dict) else {}
        return cls(
            name=data.get("name", path.stem),
            id=json_id,
            board=data.get("board", ""),
            backend=data.get("backend", "esptool"),
            protocol=data.get("protocol") or "",
            files=files,
            # default_baud sets the serial monitor speed. Flashing can use a different baud
            # rate.
            baud=int(data.get("flash_baud") or data.get("baud") or 921600),
            chip=data.get("chip") or profile_loader.select_chip(data),
            erase_first=bool(data.get("erase_first", False)),
            extra_args=data.get("extra_args", []) if isinstance(data.get("extra_args"), list) else [],
            flash_mode=data.get("flash_mode", "full"),
            local_path=data.get("local_path", ""),
            variant=data.get("variant", ""),
            boards=profile_loader.list_boards(data),
            firmware_urls=data.get("firmware_urls", {}) if isinstance(data.get("firmware_urls"), dict) else {},
            default_baud=profile_loader.default_baud(data),
            core_id=profile_loader.core_id_for(json_id),
            raw=data,
        )


def write_mode(value: object) -> str:
    """The mode an esptool flash is written in: *value* where it is "app" or "full", else "full"."""
    return value if value in ("app", "full") else "full"


def supported_boards_text(profile: FirmwareProfile) -> str:
    """List each supported board's name and esptool chip id for the tooltip. Return an
    empty string for profiles without boards, such as custom or non-ESP images, so the
    UI can omit the tooltip.
    """
    seen: list[str] = []
    for b in profile.boards:
        if not isinstance(b, dict):
            continue
        name = str(b.get("name") or "").strip()
        chip = str(b.get("chip") or "").strip()
        if name and chip:
            label = f"{name} ({chip})"
        elif name:
            label = name
        elif chip:
            label = chip
        else:
            continue
        if label not in seen:
            seen.append(label)
    if not seen:
        return ""
    return "Supported boards:\n" + "\n".join(f"• {s}" for s in seen)


def _norm_chip(chip: str) -> str:
    """Normalize an esptool chip id for comparison: lowercase, alphanumerics only, so
    ``esp32-s3`` / ``ESP32_S3`` / ``esp32s3`` all compare equal."""
    return "".join(c for c in str(chip).lower() if c.isalnum())


def chip_match(connected_chip: str | None, profile: FirmwareProfile) -> str:
    """Advisory compatibility of a firmware profile with the connected board's chip.

    Returns ``'match'`` (the profile supports this chip), ``'mismatch'`` (the profile
    lists boards but none use this chip), or ``'neutral'`` (can't say — the chip is
    unknown, or the profile lists no chips / a non-ESP target). Purely advisory: the UI
    colours a hint from this and must NEVER block on it, because chip detection over a
    shared USB-serial adapter is often ambiguous.
    """
    norm = _norm_chip(connected_chip or "")
    if not norm or norm == "unknown":
        return "neutral"
    chips = {_norm_chip(b.get("chip")) for b in profile.boards
             if isinstance(b, dict) and b.get("chip")}
    chips.discard("")
    if not chips:
        return "neutral"
    return "match" if norm in chips else "mismatch"


def _support_from_zip_members(variant: dict, cache: str, on_line: Callable[[str], None]) -> dict:
    """Map offsets to files from the same cached board zip as the app.
    ``flash_core._expand_per_board_zip`` lists the support members. Skip only an absent
    optional member such as the SPIFFS console image, which the board can boot without.
    Missing required files could leave the board unbootable. Raise for those and for all
    other failures, including a refused download of a present optional file.
    """
    support: dict = {}
    asset_name = variant.get("zip_name") or variant["name"]
    for m in variant["support_members"]:
        try:
            path = flash_core.download_and_extract(variant["url"], cache, asset_name, m["member"], on_line)
        except flash_core.NotInTheArchive:
            if m.get("optional"):
                on_line(f"[info] optional member {m['member']} not in the zip; skipping")
                continue
            raise
        except flash_core.downloads.NotKept as not_kept:
            # Where nothing is fetched, one that was not in the zip was never kept either.
            if not m.get("optional") or not_kept.changed:
                raise
            on_line(f"[info] optional member {m['member']} has no copy kept; skipping")
            continue
        support[m["offset"]] = path
    return support


def _percent_adapter(progress: ProgressCallback | None) -> Callable[[str], None]:
    """Wrap a (percent, message) callback as flash_core's on_line(str) callback,
    parsing esptool progress percentages out of the streamed lines."""
    last = {"pct": -1}

    def on_line(line: str) -> None:
        if progress is None:
            return
        m = _RE_PROGRESS.search(line)
        if m:
            pct = int(m.group(1))
            if pct != last["pct"]:
                last["pct"] = pct
                progress(pct, line)
                return
        progress(max(last["pct"], 0), line)

    return on_line


def _sd_line_progress_adapters(
    progress: ProgressCallback | None,
) -> tuple[Callable[[str], None], Callable[[float], None]]:
    """Combine SD log lines and byte progress (0 to 1) into ``(percent, message)``. Keep
    the latest of each so either callback can emit a full pair.
    """
    state = {"pct": 0, "msg": ""}

    def on_line(msg: str) -> None:
        state["msg"] = msg
        if progress is not None:
            progress(state["pct"], msg)

    def on_progress(frac: float) -> None:
        state["pct"] = max(0, min(100, int(frac * 100)))
        if progress is not None:
            progress(state["pct"], state["msg"])

    return on_line, on_progress


@dataclass(eq=False)
class _Work:
    """The work that holds a port, and what a cancel needs to know of it."""

    #: The name a person knows the job by: the port that was named, or else its tool's name.
    port: str
    #: What it is: "flash", "board", "backup", "restore", "erase" or "flash-file", or, when
    #: the engine itself names it, "detect" or "sd-image".
    kind: str
    #: The id its route gave it, or "" for work that was given none.
    id: str
    #: When it began, as ``time.time()`` gives it.
    since: float
    #: A tool has the board to write to it or to erase it, or is about to have it.
    writing: bool = False
    #: Something the app can stop has the board, or none has it yet. The Realtek tool runs
    #: under the runner but a user's cancel does not stop its write. The Rayhunter install,
    #: a copy to a UF2 drive and an image written to a drive are outside the runner.
    can_stop: bool = True
    #: Set once the work is asked to stop. The runner of its tools looks at it.
    stop: threading.Event = field(default_factory=threading.Event)
    #: The trees of its tools on the port that the app ended and did not see gone
    #: (``tool_process``).
    held: list = field(default_factory=list)
    #: The work has ended. It holds its port on while a tree it left is not seen gone.
    over: bool = False
    ownership: ExitStack = field(default_factory=ExitStack)
    image: tuple[str, str] | None = None
    #: Names this one hold of the port. ``id`` can be empty, and two holds can share it.
    key: str = field(default_factory=lambda: secrets.token_hex(8))
    #: Every name it is held under, ``port`` first. The engine finds it by each of them.
    names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.names = self.names or (self.port,)

    def check_image(self) -> None:
        if self.image is None:
            return
        path, digest = self.image
        try:
            if flash_core._sha256_file(path) == digest:
                return
        except OSError:
            pass
        raise tool_process.TargetChanged(_not_the_one_reviewed(os.path.basename(path)))


class FlashEngine:
    """Route each flash to its profile's backend."""

    Busy = _PortBusy

    def __init__(self, *, arbiter: PortArbiter = desktop_ports) -> None:
        self._status = FlashStatus.IDLE
        self._arbiter = arbiter
        self._lock = threading.Lock()
        self._current_thread: threading.Thread | None = None
        # Two tools writing on the same UART can brick the board. Lock here so the UI and API
        # share the exclusion while other ports remain available.
        self._busy_ports: dict[str, _Work] = {}
        #: The work each thread does, and what a thread hands on to the work it is about to do.
        self._here = threading.local()
        #: Set once the app closes (``cancel_all``): work that comes in is then asked to stop as
        #: it comes in, until a window that is opened after lets work in again.
        self._closing = False
        self._backends: dict[str, Callable[[str, "FirmwareProfile", ProgressCallback | None],
                                           "bool | FlashOutcome"]] = {
            "esptool": self._flash_esptool,
            "qflipper": self._flash_qflipper,
            "adb": self._flash_adb,
            "sd": self._flash_sd,
            "sd-image": self._flash_sd,
            "rtl8720": self._flash_rtl8720,
            # Argument and flow tests cover these backends. Hardware validation is pending.
            "cc2538_bsl": self._flash_cc2538_bsl,  # cc2538-bsl -> TI CC2652P (Sniffle)
            "hackrf_spiflash": self._flash_hackrf_spiflash,  # HackRF SPI flash (PortaPack Mayhem)
            "dfu": self._flash_dfu,   # dfu-util → RP2040/Pi Pico in DFU + generic USB-DFU
            "uf2": self._flash_uf2,   # UF2 mass-storage → RP2040-family / UF2 bootloaders
            "nrf_dfu": self._flash_nrf_dfu,  # Nordic nRF52 DFU .zip → ChameleonUltra / Nordic dongle DFU
        }

    @property
    def status(self) -> FlashStatus:
        return self._status

    def load_profile(self, path: str | Path) -> FirmwareProfile:
        return FirmwareProfile.from_file(path)

    def is_port_busy(self, port: str) -> bool:
        """Include serial writers and scanner links before a route disconnects a port."""
        if not port:
            return False
        with self._lock:
            try:
                return self._holder(port) is not None or self._arbiter.is_reserved(port)
            except ValueError:
                return True

    def active_ports(self) -> list[str]:
        """Snapshot active flashes, backups and erases by port for callers such as
        /api/health. Shared ``status`` can read DONE when one port finishes while
        another is still writing. For idle ports a stopped tool may still hold, see
        ``held_ports``.
        """
        return self._ports(over=False)

    def stoppable_jobs(self) -> dict[str, str]:
        """Only jobs with an exact stop target before the write begins."""
        with self._lock:
            return {work.port: work.id for work in dict.fromkeys(self._busy_ports.values())
                    if work.id and work.can_stop and not work.over and not work.writing}

    def close_work(self) -> tuple[dict, ...]:
        """Snapshot board jobs and whether a tool has begun to write or erase."""
        with self._lock:
            for port in tuple(self._busy_ports):
                self._holder(port)
            return tuple({"port": work.port, "kind": work.kind, "id": work.id, "key": work.key,
                          "writing": work.writing, "over": work.over}
                         for work in dict.fromkeys(self._busy_ports.values()))

    def wait_for_close(self, timeout: float) -> None:
        """Wait for board jobs and tools still holding a port, up to the close ceiling."""
        deadline = time.monotonic() + timeout
        while running := self.close_work():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("still running after the close wait: "
                                   + ", ".join(row["port"] for row in running))
            time.sleep(min(0.05, remaining))

    def wait_for_writes(self, timeout: float) -> None:
        """Wait for tools that are writing. A port that only ended work still holds is let be."""
        deadline = time.monotonic() + timeout
        while running := [row["port"] for row in self.close_work()
                          if row["writing"] and not row["over"]]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("still writing after the close wait: " + ", ".join(running))
            time.sleep(min(0.05, remaining))

    def held_ports(self) -> list[str]:
        """The ports no work runs on that a tool the app ended there and did not see gone may
        still hold. They are busy until it is seen gone."""
        return self._ports(over=True)

    def _ports(self, *, over: bool) -> list[str]:
        with self._lock:
            return sorted(work.port for work in dict.fromkeys(self._busy_ports.values())
                          if self._holder(work.port) and work.over == over)

    def busy_words(self, port: str, running: str) -> str:
        """The words for *port*, which is busy: *running*, the words of whoever asks, for work
        that runs on it, and for a tool the app ended there and did not see gone, the words
        that say so and what frees the port."""
        with self._lock:
            try:
                work = self._holder(port)
            except ValueError:
                return "Invalid port identifier."
            if work is not None:
                return _not_gone(port) if work.over else running
            if port and self._arbiter.is_reserved(port):
                return f"Port {port} is in use. Close its link or wait for the operation to end."
            return running

    def _holder(self, port: str) -> "_Work | None":
        """The work that holds *port*, with the engine's lock held: work that runs, or work that
        is over and left a tool that the app ended and did not see gone. The port is let go of
        the first time each such tool is seen gone, with every other name the work is held under."""
        if not port:
            return None
        port = canonical_port(port)
        work = self._busy_ports.get(port)
        if work is not None and work.over and all(tree.gone() for tree in work.held):
            for tree in work.held:
                tree.close()
            work.ownership.close()
            for name in work.names:
                del self._busy_ports[name]
            return None
        return work

    @contextmanager
    def _port_guard(self, port: str, kind: str = "", work_id: str = "",
                    same_board: Callable[[], bool] | None = None, *, also: str = ""):
        """Reserve *port* for this thread's *kind* of work, its route's *work_id* and
        its tools. Raise :class:`_PortBusy` if occupied. Skip falsy ports. Portless
        flashes use the tool name from ``flash_backends.held_as``. If the app ended a
        tool without seeing it exit, keep the reservation after work ends.

        *also* is a second name for the same work: a tool that finds its board itself is held
        by its own name beside the port that was named. Both are taken in one step or neither
        is, and the first that is taken is the one the error names.

        Check *same_board* under reservation and before each tool opens the port. A lease
        excludes other app work but cannot prevent a device from being unplugged.
        """
        if not port:
            yield
            return
        asked: dict[str, str] = {}
        for name in (port, also) if also else (port,):
            try:
                asked.setdefault(canonical_port(name), name)
            except ValueError as error:
                raise _PortBusy(str(error), name) from error
        names = tuple(asked)
        work = _Work(names[0], kind, work_id, time.time(), names=names)
        with self._lock:
            with ExitStack() as leases:
                for name in names:
                    holder = self._holder(name)
                    if holder is not None:
                        raise _PortBusy(_not_gone(name) if holder.over else "", asked[name])
                    try:
                        lease = self._arbiter.reserve(name, require_unbound=True)
                    except (PortBusy, PortUnavailable) as error:
                        raise _PortBusy(str(error), asked[name]) from error
                    leases.callback(lease.close)
                work.ownership = leases.pop_all()
            self._busy_ports.update(dict.fromkeys(names, work))
            if self._closing:
                work.stop.set()
        before = getattr(self._here, "work", None)
        self._here.work = work

        def check_target() -> bool:
            work.check_image()
            return same_board is None or same_board()

        try:
            with tool_process.for_work(work.stop, work.held, check=check_target):
                tool_process.check_port()
                yield
        finally:
            self._here.work = before
            with self._lock:
                # Over also for work that lets go of its port here: its marks are stale.
                work.over = True
                if not work.held:
                    work.ownership.close()
                    for name in names:
                        del self._busy_ports[name]

    def cancel(self, port: str, work_id: str = "", *, meant: bool = False) -> str:
        """Ask the work on *port* to stop, and say what came of it: ``ASKED``; ``NOT_RUNNING``
        when no work runs on the port, or the work that runs on it is not *work_id*;
        ``CANNOT_STOP`` for work whose tool nothing the app has can stop, which goes on to its
        end; ``NOT_MEANT`` for work that writes, unless *meant* says that a stop in the middle of
        the write is meant. With no *work_id* the work is named by its port alone.

        Work that was asked to stop starts no tool and no step, and the tool it runs is ended
        with everything it started. A write cut in its middle can leave a board that does not
        start until it is flashed again. The work ends with its own last word: this answer is
        no proof that it has stopped."""
        with self._lock:
            try:
                work = self._holder(port)
            except ValueError:
                return NOT_RUNNING
            if work is None or work.over or (work_id and work_id != work.id):
                return NOT_RUNNING
            if not work.can_stop:
                return CANNOT_STOP
            if work.writing and not meant:
                return NOT_MEANT
            work.stop.set()
        log.info("the %s on %s was asked to stop", work.kind, port)
        return ASKED

    def cancel_all(self) -> None:
        """Ask all work to stop that does not write: a reading, a backup, and work whose tool
        does not have the board yet. A write goes on. Closing asks it, and work that comes in
        after, by a request that was let in before, is asked to stop as it comes in."""
        with self._lock:
            self._closing = True
            for work in dict.fromkeys(self._busy_ports.values()):
                if not work.writing:
                    work.stop.set()

    def stop_for_close(self, reviewed: Container[str]) -> None:
        """Ask all work to stop, but of the work that writes only what *reviewed* names by its
        ``key`` in ``close_work``. Looking and asking are one step: a job that has begun to write
        since the review, or that has taken the port of a reviewed one, is left to finish."""
        with self._lock:
            asked = [work for work in dict.fromkeys(self._busy_ports.values())
                     if not work.over and work.can_stop
                     and (not work.writing or work.key in reviewed)]
            for work in asked:
                work.stop.set()
        for work in asked:
            log.info("the %s on %s was asked to stop", work.kind, work.port)

    def let_work_in(self) -> None:
        """Let work run again that comes in after ``cancel_all``: a window is opened on this
        engine after another one closed, as when the first could not show the workspace."""
        with self._lock:
            self._closing = False

    def _left_on_the_port(self) -> str:
        """The words that end the work of this thread before it starts its next tool, while a
        tool it ran before may still hold the port: the app ended what was left of that tool
        and did not see it gone. Empty when the work holds no port, or when each such tool is
        gone by now."""
        work = getattr(self._here, "work", None)
        if work is None or all(tree.gone() for tree in work.held):
            return ""
        return _not_gone(work.port)

    def _writing(self, stoppable: bool = True) -> tool_process.WriteMark | None:
        """Note that the work of this thread is writing, just before a tool gets the board, in
        one step with a look at whether it was asked to stop, and give the mark for that
        write. So a cancel finds the work writing, or stops it before the tool is started, and
        never both. None when it was asked to stop: no tool is started and nothing was
        written. A tool that is not *stoppable* cannot be cut by a user's cancel once it has
        the board, and the work stays so until it ends, whatever a later mark says.

        Work that holds no port is noted nowhere, nothing can ask it to stop, and it still gets
        a mark."""
        work = getattr(self._here, "work", None)
        if work is None:
            return tool_process._write_mark("work that holds no port", lambda: True)
        tool_process.check_port()
        with self._lock:
            if work.stop.is_set():
                return None
            work.writing, work.can_stop = True, work.can_stop and stoppable
            return tool_process._write_mark(f"{work.kind} on {work.port}",
                                             lambda: not work.over)

    @classmethod
    def _cancelled_here(cls, progress: ProgressCallback | None,
                        chip: str = "") -> FlashOutcome | None:
        """The end of a flash whose work was asked to stop, looked at before a step that starts
        no tool: the release, a download. Nothing was written. None when the flash goes on."""
        if not tool_process.stop_asked():
            return None
        return cls._refused(progress, _cancelled("flash"), chip=chip, stopped=STOPPED_CANCELLED)

    def _cancelled_at_the_write(
            self, progress: ProgressCallback | None, chip: str = "", *,
            stoppable: bool = True) -> FlashOutcome | tool_process.WriteMark:
        """Note the work of this thread as writing (``_writing``), just before a tool gets the
        board, and give the mark for that write. Or, for work that was asked to stop, the end
        of the flash: nothing was written, and no tool is started. So too while a tool the work
        ran before may still hold the port (``_left_on_the_port``)."""
        if held := self._left_on_the_port():
            return self._refused(progress, held, chip=chip)
        mark = self._writing(stoppable)
        if mark is None:
            return self._refused(progress, _cancelled("flash"), chip=chip,
                                 stopped=STOPPED_CANCELLED)
        return mark

    def flash(
        self,
        port: str,
        profile: FirmwareProfile,
        progress_callback: ProgressCallback | None = None,
        *,
        async_: bool = False,
    ) -> bool | None:
        """Return success synchronously or None for ``async_=True``."""
        if async_:
            t = threading.Thread(
                target=self._do_flash, args=(port, profile, progress_callback), daemon=True
            )
            t.start()
            self._current_thread = t
            return None
        return self.flash_outcome(port, profile, progress_callback).ok

    def flash_outcome(
        self,
        port: str,
        profile: FirmwareProfile,
        progress_callback: ProgressCallback | None = None,
        *,
        work_id: str = "",
        pre_backup: bool = False,
        same_board: Callable[[], bool] | None = None,
    ) -> FlashOutcome:
        """Report the refusal reason, any builds to choose from, the detected chip and
        whether esptool verified its writes. *work_id* comes from the route. ``flash``
        returns only the success flag for synchronous calls. *same_board* is asked as for
        :meth:`_port_guard`.
        """
        # _do_flash keeps the shape its stand-ins have, so the id goes to it on the thread.
        self._here.work_id = work_id
        self._here.same_board = same_board
        if pre_backup:
            return _as_outcome(self._do_flash(port, profile, progress_callback, pre_backup=True))
        return _as_outcome(self._do_flash(port, profile, progress_callback))

    def _do_flash(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        *, pre_backup: bool = False,
    ) -> FlashOutcome:
        backend = self._backend_for(profile)
        same_board = vars(self._here).pop("same_board", None)
        backup_name = ""
        try:
            # A flash with no port is held under its tool, which finds its board itself.
            with self._port_guard(port or flash_backends.held_as(backend), "flash",
                                  vars(self._here).pop("work_id", ""),
                                  same_board if port else None):
                if pre_backup:
                    if not port or backend != "esptool":
                        return FlashOutcome(False, "A pre-flash backup needs an esptool serial port. Nothing was written.", wrote=False)
                    if progress:
                        progress(0, "Backing up the board before flashing")
                    with self._lock:
                        self._status = FlashStatus.BACKING_UP
                    try:
                        backup = self._backup_into_the_store(
                            port, lambda _pct, msg: progress(0, msg) if progress else None,
                            "before flash", 921600)
                    except _AnotherBoard:
                        raise
                    except Exception:
                        log.exception("pre-flash backup failed")
                        backup = BackupOutcome(False, message="The backup could not finish.")
                    if not backup.ok or backup.size_detected is not True:
                        reason = backup.message or "The board's flash size could not be confirmed."
                        with self._lock:
                            self._status = FlashStatus.ERROR
                        return FlashOutcome(False, f"Pre-flash backup did not pass: {reason} Nothing was written.",
                                            wrote=False, backup_name=backup.name)
                    backup_name = backup.name
                    if progress:
                        progress(0, f"Backup saved as {backup_name}. Starting flash")
                with self._lock:
                    self._status = FlashStatus.FLASHING
                try:
                    handler = self._backends.get(backend)
                    if handler is None:
                        if progress:
                            progress(0, f"Unknown backend: {profile.backend}")
                        outcome = FlashOutcome(False, wrote=False)
                    else:
                        noted = _OfItsRelease()
                        token = _OF_ITS_RELEASE.set(noted)
                        try:
                            # qFlipper finds its own board even when no port was named.
                            tools = (nullcontext() if port or backend == "qflipper"
                                     else tool_process.off_the_port())
                            with tools, downloads.for_work(self._here.work.stop):
                                outcome = noted.onto(_as_outcome(handler(port, profile, progress)))
                        except downloads.Cancelled:
                            outcome = noted.onto(self._refused(
                                progress, _cancelled("flash"), chip=noted.chip,
                                stopped=STOPPED_CANCELLED))
                        finally:
                            _OF_ITS_RELEASE.reset(token)
                except _AnotherBoard:
                    raise
                except Exception as exc:  # never let a backend exception leak unlabelled
                    log.exception("flash failed")
                    if progress:
                        progress(0, f"Error: {exc}")
                    outcome = FlashOutcome(False)
                with self._lock:
                    self._status = FlashStatus.DONE if outcome.ok else FlashStatus.ERROR
                return replace(outcome, backup_name=backup_name)
        except _AnotherBoard:
            with self._lock:
                self._status = FlashStatus.ERROR
            return replace(self._refused(progress, another_board(port)), backup_name=backup_name)
        except _PortBusy as taken:
            if not port:
                return replace(self._refused(progress, flash_backends.another_flash(backend)),
                               busy=True)
            if progress:
                progress(0, str(taken) or (
                    f"Port {port} is busy with another flash/backup/erase — aborted so a second "
                    f"esptool can't fight the first over the same port (a known way to brick it)."))
            return FlashOutcome(False, wrote=False, busy=True)

    @classmethod
    def _backend_for(cls, profile: FirmwareProfile) -> str:
        """The backend a flash of *profile* goes to. A profile can carry a UF2 sub-family (e.g.
        Meshtastic's nRF52840/RP2040/RP2350 boards flash by drag-drop, while the profile's
        default backend is esptool for the ESP32 family). If the SELECTED chip is in that
        sub-family, it goes to the uf2 backend so we never try to esptool-write a .uf2."""
        return cls._uf2_family_backend(profile) or (profile.backend or "esptool").lower()

    @staticmethod
    def _uf2_family_backend(profile: FirmwareProfile) -> str | None:
        """Return ``"uf2"`` for chips listed in ``chip_uf2_boards`` even if the profile
        defaults to esptool. Boards such as Meshtastic's nRF52840, RP2040 and RP2350
        take UF2 files by drive copy. Never hand them to esptool. Check locally and
        return None for other chips.
        """
        chip = (profile.chip or "").lower()
        if not chip or chip == "auto":
            return None
        uf2 = (profile.raw.get("resolver_params", {}) or {}).get("chip_uf2_boards", {}) or {}
        if chip in (uf2.get("boards_by_chip", {}) or {}):
            return "uf2"
        return None

    @_in_a_folder_of_its_own(_A_BUILD)
    def _flash_esptool(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        on_line = _percent_adapter(progress)

        # A profile can't identify the connected board and may omit supported chips. Read the
        # chip and flash size before downloading. Without a reply, don't download or write
        # anything.
        on_line("[chip] detecting...")
        tool_process.check_port()
        board = flash_core.read_board(port, on_line)
        if not board.chip:
            return self._refused(progress, _board_not_read(port, board), **_unread(board))
        chip, flash_mb = board.chip, board.flash_mb
        _noted().chip = chip
        on_line(f"[chip] using {chip}" + (f", with {flash_mb}MB of flash" if flash_mb else ""))
        if profile.chip not in ("", "auto", chip):
            on_line(f"[chip] the profile names {profile.chip}, and the board says it is {chip}")
        #: What every exit before the write answers with: the flash failed, nothing was written.
        unwritten = FlashOutcome(False, wrote=False, chip=chip)

        core_id = profile.core_id if profile.core_id in flash_core.PROFILES else "custom"
        if profile.local_path:
            core_id = "custom"
        elif core_id == "custom":
            on_line("[error] no flash-core profile for this firmware and no local .bin provided")
            return unwritten
        core = flash_core.get_profile(core_id)
        # A local file is written whole from the start of the flash, whatever its profile or the
        # app's own profile of such a file says or leaves out.
        image_model = (flash_core.IMAGE_MERGED if profile.local_path
                       else getattr(core, "image_model", None))
        mode = write_mode(profile.flash_mode)
        if mode == "app" and self._erases_the_flash(profile):
            return self._refused(
                progress, _NO_ERASE_FOR_AN_APP, chip=chip,
                mode="app" if image_model == flash_core.IMAGE_MULTI else "",
                try_mode="full" if profile.local_path or core.has_boot_chain(chip) else "")
        if mode == "app" and image_model == flash_core.IMAGE_MERGED:
            return self._refused(progress, _NO_APP_ALONE, chip=chip, try_mode="full")

        # A local merged image can also boot-loop on a smaller board. Apply the same size check
        # as for downloads.
        if profile.local_path:
            options = self._write_options(profile, on_line)
            image = self._merged_image(image_model, profile.local_path, chip)
            return self._flash_with_size_warning(
                image, on_line, progress,
                lambda capture, mark: core.flash_local(
                    port, chip, profile.local_path, capture, baud=profile.baud,
                    extra_args=options or None, mark=mark),
                flash_mb=flash_mb, chip=chip, files=(profile.local_path,),
            )

        if mode == "full" and not core.has_boot_chain(chip):
            return self._refused(progress, _no_full_flash(chip), chip=chip, mode="full",
                                 try_mode="app")
        # A full write in separate files puts down a partition table, which has to fit the
        # board's flash. Without the size there is nothing to hold it against.
        in_files = getattr(core, "image_model", None) == flash_core.IMAGE_MULTI
        if mode == "full" and in_files and not flash_mb:
            on_line("[error] the board did not say how much flash it has")
            return self._refused(progress, _NO_SIZE_FOR_A_FULL_FLASH, chip=chip, mode="full",
                                 try_mode="app")

        # A requested full erase is part of the write. Refusal here or by esptool leaves the
        # flash intact.
        options = self._write_options(profile, on_line)

        firmware = profile.name or core_id
        if cancelled := self._cancelled_here(progress, chip):
            return cancelled
        try:
            on_line(f"[release] fetching latest {core_id} release...")
            # When GitHub is unavailable, use the last release response and write only a cached
            # copy.
            with releases.asking() as asked:
                tag, assets = core.latest_release()
        except Exception as exc:
            not_given = releases.why_no_release(exc)
            _not_asked_by(not_given)
            return self._refused(progress, _no_release(not_given, firmware), chip=chip)
        _noted().writes.update(release=tag)
        not_asked = asked.not_asked
        if not_asked is not None:
            _not_asked_by(not_asked)
            on_line(f"[release] {not_asked.fact()} The list of builds kept on this computer is "
                    "used, and nothing is downloaded.")
        variant = self._build_for_board(core, assets, chip, profile.variant, on_line, progress)
        if isinstance(variant, FlashOutcome):
            return variant
        if not variant:
            # Only a successful lookup with no assets can indicate a source-only release. If
            # other chips have builds, report the missing chip instead.
            rp = profile.raw.get("resolver_params") or {}
            if not assets and rp.get("on_error") == "source_only_empty":
                on_line(f"[error] {core_id} publishes no prebuilt firmware binaries (source-only) "
                        "— build it from source; there is nothing for the flasher to download")
                return unwritten
            on_line(f"[error] no firmware asset for chip {chip} in the {core_id} release")
            return self._refused(progress, _no_build_for(chip), chip=chip)

        try:
            cache = flash_core.cache_dir()
        except OSError:
            return self._refused(progress, (
                "Nothing was written. The app could not open the downloads folder. "
                "Check free space and folder permissions."), chip=chip)
        if cancelled := self._cancelled_here(progress, chip):
            return cancelled
        name = variant["name"]
        build = {**variant, "firmware": core_id, "release": tag}
        if not_asked is None:
            try:
                # Batch and single flashes share the archive selection logic. Boards in a
                # chip-wide archive reuse one download, but each job checks and writes its own
                # copy.
                with flash_core.copies_into(scratch):
                    app_path = flash_core.download_variant_image(build, cache, on_line)
            except flash_core.downloads.Refused as refused:
                # A rejected download may be oversized, fail verification or exceed local
                # storage. Report the refusal without falling back to a cached copy.
                return self._refused(progress, str(refused), chip=chip)
            except Exception as exc:
                not_asked = releases.not_asked_for(exc)
                if not_asked is None:
                    on_line(f"[error] download failed: {exc}")
                    return self._refused(progress, _not_downloaded(name, exc), chip=chip)
                _not_asked_by(not_asked)
                if not_asked.why not in releases.CANNOT_BE_ASKED:
                    return self._refused(progress, _no_release(not_asked, firmware), chip=chip)
                on_line(f"[download] {not_asked.fact()} A copy kept on this computer is looked "
                        "for.")
        kept = None
        if not_asked is not None:
            try:
                with flash_core.copies_into(scratch), flash_core.only_what_is_kept() as taken:
                    app_path = flash_core.download_variant_image(build, cache, on_line)
            except flash_core.downloads.NotKept as not_kept:
                return self._refused(progress, _not_kept(not_kept, name, not_asked, firmware),
                                     chip=chip)
            except flash_core.downloads.Refused as refused:
                return self._refused(progress, str(refused), chip=chip)
            kept = taken[0]
            _noted().writes.update(release=kept.release, kept_copy=releases.iso(
                flash_core.downloads.kept_on(kept).timestamp()))
        #: The last word of a good end: what was written, where it is a kept copy.
        done = "" if kept is None else _flashed_a_kept_copy(name, kept, not_asked)

        # A digest mismatch can indicate tampering. Reject even a cached image before esptool
        # runs.
        if variant.get("sha256"):
            try:
                flash_core.verify_sha256(app_path, variant["sha256"], on_line)
            except OSError:
                return self._refused(progress, _nothing_to_write(name), chip=chip)
            except ValueError:
                return self._refused(progress, _not_the_pinned_file(name), chip=chip)

        # Build names can be ambiguous or newer than the profile. Check the header too because
        # esptool won't inspect a header at 0x1000 inside a merged image.
        try:
            with open(app_path, "rb") as file:
                what = firmware_file.read(file.read(firmware_file.HEAD))
        except OSError:
            return self._refused(progress, _nothing_to_write(name), chip=chip)
        if what.chip and what.chip != chip:
            return self._refused(
                progress, _file_for_another_chip(name, what.chip, port, chip), chip=chip,
                mode=mode if core.image_model == flash_core.IMAGE_MULTI else "")

        if mode == "app":
            if what.kind != firmware_file.APP:
                return self._refused(
                    progress, _build_not_an_app(name, what.found or f"a {what.kind}"),
                    chip=chip, mode="app")
            full = core.has_boot_chain(chip)
            then = ("Flash this firmware in full first." if full
                    else "Set the board up with the firmware's own installer first.")

            def write(files_at: dict, app_at: int) -> FlashOutcome:
                return replace(self._flash_with_size_warning(
                    None, on_line, progress,
                    lambda capture, mark: core.flash_assets(
                        port, chip, app_path, capture, mode="full" if files_at else "app",
                        baud=profile.baud, support=files_at or None, app_offset=hex(app_at),
                        extra_args=options or None, mark=mark),
                    done, flash_mb=flash_mb, chip=chip, files=(app_path, *files_at.values())),
                    mode="app")

            return self._write_an_app(
                port, board, app_path, name, scratch, progress, on_line, write,
                lambda message: self._refused(progress, message, chip=chip, mode="app",
                                              try_mode="full" if full else ""),
                then)

        bundled = bool(variant.get("support_members"))
        if not bundled and (cancelled := self._cancelled_here(progress, chip)):
            return cancelled
        try:
            with flash_core.copies_into(scratch), _fetching_nothing_if(kept is not None):
                if bundled:
                    # A kept app and its boot files must come from the same archive, even
                    # when another archive has since appeared at that address.
                    of_the_app = variant
                    if kept is not None:
                        archive = flash_core.downloads.Address(kept.address)
                        archive.said = flash_core.downloads.Said(archive=kept.archive)
                        of_the_app = {**variant, "url": archive}
                    support = _support_from_zip_members(of_the_app, cache, on_line)
                elif variant.get("boot_files"):
                    # The release of the app to be written. A kept copy is of its own.
                    of_the_app = {**variant, "release": tag if kept is None else kept.release}
                    support = flash_core.pinned_boot_files(of_the_app, cache, on_line, flash_mb)
                else:
                    support = core.support_files(chip, cache, on_line)
        except flash_core.downloads.NotKept as not_kept:
            return self._refused(
                progress, _not_kept(not_kept, not_kept.name, not_asked, firmware), chip=chip)
        except flash_core.downloads.Refused as refused:
            return self._refused(progress, str(refused), chip=chip)
        except Exception as exc:
            return self._refused(progress, _boot_files_unavailable(exc, archive=bundled),
                                 chip=chip, mode=mode)

        if getattr(core, "backend", "") == "qflipper":
            return self._flipper_from_esptool(app_path, name, scratch, progress, on_line, chip,
                                              done)
        app_offset = variant.get("offset") or core.app_offset(chip)

        # An oversized merged image can verify and still boot-loop. Refuse before writing when
        # the board size is known. Otherwise report the mismatch as a failure after the write.
        # Boot files in their own files are held against the board as such an image would be.
        if in_files:
            image = flash_core.read_boot_files(support or {}, chip)
        else:
            image = self._merged_image(getattr(core, "image_model", None), app_path, chip)
        outcome = self._flash_with_size_warning(
            image, on_line, progress,
            lambda capture, mark: core.flash_assets(
                port, chip, app_path, capture, mode=mode, baud=profile.baud,
                support=support, app_offset=app_offset, extra_args=options or None, mark=mark,
            ),
            done, flash_mb=flash_mb, chip=chip, files=(app_path, *(support or {}).values()),
        )
        if core.image_model != flash_core.IMAGE_MULTI:
            return outcome
        return replace(outcome, mode=mode)

    @staticmethod
    def _erases_the_flash(profile: FirmwareProfile) -> bool:
        """Whether *profile* has the whole flash erased in the write, by erase_first or by an
        option of its own."""
        return profile.erase_first or bool(_ERASE_OPTIONS & set(profile.extra_args))

    @staticmethod
    def _write_options(profile: FirmwareProfile, on_line: Callable[[str], None]) -> list[str]:
        """The options *profile* adds to esptool's write, with the full erase when it asks for one.

        erase_first clears what a merged or app reflash does not overwrite: NVS, SPIFFS, user
        data. It goes to the write as ``--erase-all``, so that there is one esptool call:
        esptool checks the images and the board, then erases the whole flash, then writes. An
        erase of its own before the write left an erased board behind whenever the write then
        did not happen.
        """
        options = list(getattr(profile, "extra_args", None) or [])
        if getattr(profile, "erase_first", False) and not _ERASE_OPTIONS & set(options):
            on_line("[erase] the whole flash is erased before the write, in the same esptool call")
            options.append("--erase-all")
        return options

    @staticmethod
    def _refused(progress: ProgressCallback | None, message: str, *, chip: str = "",
                 choose_from=(), not_read: str = "", mode: str = "",
                 try_mode: str = "", stopped: str = "") -> FlashOutcome:
        """Refuse before writing and report why."""
        if progress:
            progress(0, message)
        builds = tuple({"name": build["name"], "label": build.get("label", "")}
                       for build in choose_from if build.get("name"))
        return FlashOutcome(False, message=message, wrote=False, chip=chip, choose_from=builds,
                            not_read=not_read, mode=mode, try_mode=try_mode, stopped=stopped)

    @classmethod
    def _tool_ended(cls, code: int, program: str,
                    progress: ProgressCallback | None, *, seen_gone: bool = True,
                    whole: float | None = None) -> FlashOutcome:
        """End a flash whose tool *program* was to be started on the board. ``wrote`` is
        ``flash_core.tool_ended``'s: True for a tool that ended well, None for one that ended
        with an error or was ended, and False for one that could not be started. The flash went
        well by its exit code. No tool's own word that the board holds what it was handed is
        read, so nothing is verified.

        Both runners preserve the runner's typed answer, distinct from a process exit code.
        A Realtek run also says whether the tree was seen gone and what whole limit it used."""
        ended = flash_core.tool_ended(code, program, seen_gone=seen_gone, whole=whole,
                                      on_port=tool_process._on_the_port())
        if progress:
            progress(100 if ended.ok else 0, "Flash complete" if ended.ok else ended.message)
        return FlashOutcome(ended.ok, message=ended.message, wrote=ended.wrote,
                            stopped=ended.stopped)

    def _flipper_from_esptool(self, package: str, name: str, scratch: str,
                              progress: ProgressCallback | None,
                              on_line: Callable[[str], None], chip: str,
                              done: str) -> FlashOutcome:
        """The end of a flash the esptool way of a firmware whose core writes with qFlipper-cli:
        the CLI found or fetched and the firmware taken out of *package*, then the one Flipper
        write (``_flipper_writes``). *chip* is the one esptool read, and *done* the last word
        of a good end, as on the esptool write."""
        cli = self._qflipper_cli(progress, on_line, chip)
        if isinstance(cli, FlashOutcome):
            return cli
        dfu = self._firmware_dfu(package, name, scratch, progress, on_line, chip)
        if isinstance(dfu, FlashOutcome):
            return dfu
        outcome = replace(self._flipper_writes(cli, dfu, on_line, progress), chip=chip)
        if outcome.ok and done:
            if progress:
                progress(100, done)
            outcome = replace(outcome, message=done)
        return outcome

    def _flipper_writes(self, cli: str, dfu: str, on_line: Callable[[str], None],
                        progress: ProgressCallback | None) -> FlashOutcome:
        """Hold the Flipper, then mark the write and start qFlipper-cli *cli* on the firmware
        *dfu* (``_tool_writes``). Every route that writes a Flipper ends here, with the CLI and
        the file made ready before it, so nothing between the mark and the start looks
        anything up. A Flipper that another run of qFlipper-cli holds is refused with nothing
        noted as writing."""
        on_line(f"[qflipper] using {cli}")
        try:
            with ExitStack() as local:
                work = getattr(self._here, "work", None)
                ownership = work.ownership if work else local
                ownership.enter_context(qflipper_tool.the_flipper("firmware flash"))
                return self._tool_writes(cli, qflipper_tool.build_firmware_argv(cli, dfu),
                                         on_line, progress)
        except qflipper_tool.FlipperBusy as busy:
            return self._refused(progress, f"Nothing was written. {busy}")

    def _tool_writes(self, program: str, argv: list, on_line: Callable[[str], None],
                     progress: ProgressCallback | None) -> FlashOutcome:
        """Mark the work as writing (``_cancelled_at_the_write``), run the tool *program* by
        *argv* on the board, and end the flash by what came of it (``_tool_ended``). A tool that
        a cancel kept from starting wrote nothing: the runner says so in the run's one line."""
        mark = self._cancelled_at_the_write(progress)
        if isinstance(mark, FlashOutcome):
            return mark
        said: list[str] = []

        def capture(line: str) -> None:
            said.append(line)
            on_line(line)

        result = flash_core.stream_result(flash_core._run_stream(
            tool_process.Command(argv, mark), capture, result=True), said)
        code, seen_gone = result
        if flash_core.cancelled(said) and not flash_core.ended_said(said):
            return self._refused(progress, _cancelled("flash"), stopped=STOPPED_CANCELLED)
        return self._tool_ended(code, program, progress, seen_gone=seen_gone)

    def _build_for_board(self, core, assets, chip, requested, on_line, progress):
        """The build to write to a board with *chip*, or the refusal that says why none is.

        A build that was named has to be among the builds for the chip. With none named, the
        only build for the chip is taken, and where there are several the person is asked: the
        app cannot know which board this is, and another board's build leaves a blank screen or
        a board that does not start. Returns None when there is no build for the chip at all.
        """
        cands = core.variants_for_chip(assets, chip)
        if requested:
            named = self._named_build(cands, requested, on_line, progress, chip)
            if named or not cands:
                return named
            count = len(cands)
            builds = f"{count} build{'' if count == 1 else 's'}"
            if self._is_a_build_for_another_chip(core, assets, chip, requested):
                on_line(f"[variant] {requested} is not for {chip}, which has {builds}")
                reason = _not_for_chip(requested, chip)
            else:
                on_line(f"[variant] {requested} is not in this release; {chip} has {builds}")
                reason = _not_in_the_release(requested, chip)
            return self._refused(progress, reason, chip=chip, choose_from=cands)
        if len(cands) > 1:
            on_line(f"[variant] {len(cands)} builds for {chip} and none chosen")
            return self._refused(progress, _choose_a_build(chip, len(cands)), chip=chip,
                                 choose_from=cands)
        if cands:
            on_line(f"[variant] {cands[0]['name']} — {cands[0].get('label', '')} "
                    f"(the only build for {chip})")
            return cands[0]
        return None

    @staticmethod
    def _is_a_build_for_another_chip(core, assets, chip: str, requested: str) -> bool:
        """True when *requested* names a build this release has for a chip other than *chip*,
        the way ``_builds_named`` finds one for the board's own chip. A name the release
        does not have at all is another matter: the list a picker was filled from can be
        older than the release."""
        for other in flash_core.CHIP_IDS:
            if other == chip:
                continue
            try:
                builds = core.variants_for_chip(assets, other)
            except Exception:
                continue
            if _builds_named(builds, requested):
                return True
        return False

    def _merged_image(self, image_model: str | None, image_path: str,
                      chip: str) -> flash_core.MergedImage | None:
        """What the merged image at *image_path* says about the flash it needs, or None when the
        file is not a merged image or cannot be read.

        Only a merged image carries its bootloader and its partition table. An app image's own
        header does not govern the flash size, so a multi-file firmware is never held against
        a board here."""
        if image_model != flash_core.IMAGE_MERGED:
            return None
        try:
            with open(image_path, "rb") as fh:
                return flash_core.read_merged_image(fh.read(flash_core.MERGED_IMAGE_HEAD), chip)
        except OSError:
            return None

    def _flash_with_size_warning(
        self,
        image: flash_core.MergedImage | None,
        on_line: Callable[[str], None],
        progress: ProgressCallback | None,
        run: Callable[[Callable[[str], None], tool_process.WriteMark], int],
        done: str = "",
        *,
        flash_mb: int | None = None,
        chip: str = "",
        files: tuple = (),
    ) -> FlashOutcome:
        """Compare a merged image's flash requirements with the board's capacity.
        A 16 MB build can write and verify on a 4 MB board yet fail to boot.
        What an image asks is in
        ``flash_core.MergedImage``: its partition table always, and its bootloader's header where
        esptool does not set that to the board's size in the write. The work is noted as
        writing just before *run* is made, and *run* is handed the mark for its write. Work
        that was asked to stop is not noted, and *run* is not made.

        *flash_mb* is the size the board gave when its chip was read. With it the image is held
        against the board before anything is written. Without it the size is the one esptool
        detects during the write, so the verdict arrives after the bytes are on the board. So
        does the verdict on a header that esptool said it left as it was.
        Never patch the image header here. The bytes written must stay unchanged.

        *files* are the files esptool is about to be handed. One that is empty or cannot be
        read ends the flash here, because esptool would skip it and end well.

        *done* is the last word of a good end where there is more to say than that it is
        complete: what was written.

        The outcome also says whether esptool verified every region it wrote. A write the app
        ended has written something once esptool said it began to, and is verified in no
        part."""
        empty = _nothing_in(files)
        if empty:
            on_line(f"[error] {empty} is empty or cannot be read")
            return self._refused(progress, _nothing_to_write(empty), chip=chip)
        if image is not None and image.invalid_table:
            on_line("[error] invalid primary record in the image's partition table")
            return self._refused(progress, _BAD_PRIMARY_TABLE, chip=chip)
        needs_mb = flash_core.flash_needed_mb(image)
        if needs_mb and flash_mb and needs_mb > flash_mb:
            on_line(f"[error] the image needs {needs_mb}MB of flash, the board has {flash_mb}MB")
            return self._refused(progress, _too_large(needs_mb, flash_mb), chip=chip)
        detected_mb: list[int | None] = [None]
        header_kept = [False]
        regions = flash_core.WrittenRegions()
        said: list[str] = []

        def capture(line: str) -> None:
            if not isinstance(line, tool_process.CommandEcho):
                mb = flash_core.parse_detected_flash_mb(line)
                if mb:
                    detected_mb[0] = mb
                if flash_core.header_was_kept(line):
                    header_kept[0] = True
            regions.line(line)
            said.append(line)
            on_line(line)

        mark = self._cancelled_at_the_write(progress, chip)
        if isinstance(mark, FlashOutcome):
            return mark
        result = flash_core.stream_result(run(capture, mark), said)
        rc = result.code
        if rc is tool_process.NOT_STARTED:
            return self._refused(progress, _not_started("esptool"), chip=chip)
        cut = _cut_short(said, "flash")
        if cut:
            message, wrote, stopped = cut
            if progress:
                progress(0, message)
            return FlashOutcome(False, message=message, wrote=wrote, chip=chip, stopped=stopped)
        if not result.seen_gone:
            return replace(self._tool_ended(rc, "esptool", progress, seen_gone=False), chip=chip)
        needs_mb = flash_core.flash_needed_mb(image, header_kept=header_kept[0])
        warn = flash_core.flash_size_mismatch_warning(needs_mb, detected_mb[0]) if rc == 0 else None
        if warn:
            on_line(warn)
            message = (f"Flash failed: the firmware was written, but it needs {needs_mb}MB "
                       f"of flash and this board has {detected_mb[0]}MB, so it will not boot. "
                       f"Flash a build made for a {detected_mb[0]}MB board.")
            if progress:
                progress(0, message)
            return FlashOutcome(False, message=message, wrote=True, chip=chip)
        if progress:
            progress(100 if rc == 0 else 0,
                     (done or "Flash complete") if rc == 0 else "Flash failed")
        return FlashOutcome(rc == 0, message=done if rc == 0 else "",
                            wrote=rc == 0 or _failed_after_writing(rc, said),
                            verified=rc == 0 and regions.verified, chip=chip)

    @classmethod
    def _named_build(cls, cands, requested, on_line, progress, chip):
        """The build among *cands* that *requested* names (``_builds_named``), the refusal when
        it fits more than one, or None when it fits none.

        The first of several that fitted was taken before, in the order GitHub lists them:
        "CC2652R" took a CC2652R7 file, and "cyd_2432S028" could take the 2-USB board's display
        driver. The build taken is always logged, so a wrong pick is seen.
        """
        fits = _builds_named(cands, requested)
        if len(fits) == 1:
            on_line(f"[variant] {fits[0]['name']} (matched '{requested}')")
            return fits[0]
        if fits:
            on_line(f"[variant] {requested} fits {len(fits)} builds")
            return cls._refused(progress, _fits_more_than_one(requested), chip=chip,
                                choose_from=fits)
        return None

    def _build_named_for(self, core, assets, profile: "FirmwareProfile",
                         on_line: Callable[[str], None], progress: ProgressCallback | None):
        """The build to download for *profile* on a backend that is not esptool, or the refusal
        that says why there is none.

        The rule is :meth:`_build_for_board`'s: a build that was named has to be among the
        builds, the one build is taken, and where there are several the flash ends and gives
        them back to choose from. These backends cannot ask a board what it is, so the builds
        are those for the chip the profile names, and all of them where it names none. For
        the same reason the one build is not taken unnamed where another board of its chip
        takes another file or another tool (``_boards_of``): the board could be that one.
        """
        chip = profile.chip if profile.chip not in ("", "auto") else ""
        builds = core.variants_for_chip(assets, chip) if chip else list(assets)
        selectable = [build for build in builds if _board_rules_allow(build, profile)]
        if len(builds) > 1 and not selectable:
            on_line("[variant] no build is accepted by this profile's board rules")
            return self._refused(progress, f"Nothing was written. {_NO_PROFILE_BUILDS}", chip=chip)
        if profile.variant:
            named = self._named_build(builds, profile.variant, on_line, progress, chip)
            if named:
                if isinstance(named, FlashOutcome):
                    allowed = {build["name"] for build in selectable}
                    return replace(named, choose_from=tuple(
                        build for build in named.choose_from if build["name"] in allowed))
                if not _board_rules_allow(named, profile):
                    _takes, others = _boards_of(named, profile)
                    on_line(f"[variant] {named['name']} is not accepted for "
                            f"{', '.join(others)}")
                    return self._refused(progress, _no_board_takes(named, others), chip=chip)
                return named
            if builds:
                on_line(f"[variant] {profile.variant} is not among the {len(builds)} builds")
                return self._refused(progress, _not_a_build_of_this_firmware(profile.variant),
                                     choose_from=selectable)
        elif len(builds) == 1:
            takes, others = _boards_of(builds[0], profile)
            if not takes and others:
                on_line(f"[variant] {builds[0]['name']} is not accepted for "
                        f"{', '.join(others)}")
                return self._refused(progress, _no_board_takes(builds[0], others), chip=chip)
            if takes and others:
                on_line(f"[variant] {builds[0]['name']} is for {', '.join(takes)}, and not for "
                        f"{', '.join(others)}")
                return self._refused(progress, _one_build_for(" or ".join(takes)), chip=chip,
                                     choose_from=builds)
            on_line(f"[variant] {builds[0]['name']} (the only build)")
            return builds[0]
        elif builds:
            on_line(f"[variant] {len(builds)} builds and none chosen")
            return self._refused(progress, _choose_one_of(len(builds), chip),
                                 choose_from=selectable)
        return self._refused(progress, _no_build_in_the_release(chip))

    def _tool_and_file(self, backend: str, profile: "FirmwareProfile",
                       progress: ProgressCallback | None, on_line: Callable[[str], None],
                       scratch: str, first: str = "",
                       also: frozenset = frozenset()) -> "_Ready | FlashOutcome":
        """The program *backend* starts and the file of the build *profile* names, or the
        refusal that says why there are none. Every backend that is not esptool and is handed
        one file of a release comes here.

        A profile that can find no file of its release (``profile_loader.why_no_file``) ends
        here before anything else, so that no program is looked for and nothing is fetched.
        The program is looked for first, by the names of the backend's record with *first*
        before them, so that nothing is downloaded for a flash that could not start it. qFlipper
        is found its own way, and fetched first where ``CC_QFLIPPER_AUTOFETCH`` allows it.

        The file is the build's own: a build that names a member of an archive gets that member
        (``flash_core.download_variant_image``), and the SHA-256 a build pins is held against
        it. It is this flash's own copy of the download, in *scratch*, and so is what is checked
        and what the tool is handed. A file the profile names in ``local_path`` is checked as a
        download is. The file is known by its bytes (``firmware_file.read_path``), and one that
        is empty, cannot be read or is no kind the backend takes, or *also*, is refused before
        the tool is started.
        """
        no_file = profile_loader.why_no_file(profile.raw)
        if no_file:
            on_line(f"[{backend}] {no_file.key}: {no_file.reason}")
            return self._refused(progress, f"Nothing was written. {no_file.reason}")
        record = flash_backends.BACKENDS[backend]
        tool = ""
        if backend == "qflipper":
            tool = self._qflipper_cli(progress, on_line)
            if isinstance(tool, FlashOutcome):
                return tool
        elif record.tool:
            tool = flash_backends.program(backend, first)
        if record.tool and not tool:
            return self._refused(progress, _no_tool(record.tool))

        if profile.local_path:
            path, name = profile.local_path, os.path.basename(profile.local_path)
            on_line(f"[{backend}] using local file: {path}")
        else:
            core_id = profile.core_id if profile.core_id in flash_core.PROFILES else "custom"
            if core_id == "custom":
                return self._refused(progress, NO_RELEASE)
            core = flash_core.get_profile(core_id)
            if cancelled := self._cancelled_here(progress):
                return cancelled
            try:
                on_line(f"[release] fetching latest {core_id} release...")
                tag, assets = core.latest_release()
            except Exception as exc:
                not_given = releases.why_no_release(exc)
                _not_asked_by(not_given)
                return self._refused(progress, _no_release(not_given, profile.name or core_id))
            build = self._build_named_for(core, assets, profile, on_line, progress)
            if isinstance(build, FlashOutcome):
                return build
            name = os.path.basename(build.get("zip_member") or build["name"])
            of_its_release = {**build, "firmware": core_id, "release": tag}
            if cancelled := self._cancelled_here(progress):
                return cancelled
            try:
                with flash_core.copies_into(scratch):
                    path = flash_core.download_variant_image(of_its_release,
                                                             flash_core.cache_dir(), on_line)
            except flash_core.downloads.Refused as refused:
                return self._refused(progress, str(refused))
            except Exception as exc:
                on_line(f"[{backend}] download failed: {exc}")
                return self._refused(progress, _not_downloaded(build["name"], exc))
            if build.get("sha256"):
                try:
                    flash_core.verify_sha256(path, build["sha256"], on_line)
                except (OSError, ValueError) as exc:
                    on_line(f"[{backend}] {exc}")
                    return self._refused(progress, _not_the_pinned_file(name))
        try:
            what = None if _nothing_in((path,)) else firmware_file.read_path(path)
        except OSError:
            what = None
        if what is None:
            return self._refused(progress, _nothing_to_write(name))
        takes = record.takes | also
        if what.kind not in takes:
            on_line(f"[{backend}] {name} is {what.kind}: {what.found}")
            return self._refused(progress, _not_taken(record.label, takes, name, what.kind))
        return _Ready(tool, path, name, what.kind)

    def _qflipper_cli(self, progress: ProgressCallback | None, on_line: Callable[[str], None],
                      chip: str = "") -> "str | FlashOutcome":
        """qFlipper-cli, found, or fetched where ``CC_QFLIPPER_AUTOFETCH`` allows it, or the
        refusal that says why there is none. A fetch can take minutes, so it is done before
        the write is noted: until then a cancel is taken as it is asked, and the app's close
        stops the work."""
        found = qflipper_tool.find_qflipper()
        tool = found.cli
        if not tool and os.environ.get("CC_QFLIPPER_AUTOFETCH", "").lower() in (
                "1", "true", "yes"):
            try:
                tool = qflipper_tool.provision_qflipper(on_line)
            except Exception as exc:  # noqa: BLE001 — what the fetch met is said
                # A fetch cut short by a stop that was asked ends cancelled, as one that
                # leaves by downloads.Cancelled does.
                if cancelled := self._cancelled_here(progress, chip):
                    on_line(f"[qflipper] the fetch of qFlipper-cli ended: {exc}")
                    return cancelled
                return self._refused(progress, _not_fetched(
                    flash_backends.BACKENDS["qflipper"].label, exc), chip=chip)
        if not tool:
            return self._refused(progress, _no_qflipper_cli(found.gui), chip=chip)
        return tool

    def _firmware_dfu(self, package: str, name: str, scratch: str,
                      progress: ProgressCallback | None, on_line: Callable[[str], None],
                      chip: str = "") -> "str | FlashOutcome":
        """The firmware.dfu of the Flipper *package*, taken out into *scratch*, which goes when
        the flash ends, or the refusal that says why it could not be. An empty one is refused
        here, before the Flipper is held or the write marked, as esptool's files are."""
        try:
            dfu = qflipper_tool.extract_firmware_dfu(package, scratch)
        except (OSError, EOFError, RuntimeError, tarfile.TarError, zlib.error) as exc:
            return self._refused(progress, _no_firmware_in(name, exc), chip=chip)
        if _nothing_in((dfu,)):
            return self._refused(progress, _nothing_to_write(f"The firmware.dfu in {name}"),
                                 chip=chip)
        qflipper_tool.say_what_the_cli_leaves_out(package, on_line)
        return dfu

    def list_variants(self, profile: "FirmwareProfile", chip: str | None = None) -> list[dict]:
        """Return the selectable firmware variants (``{name, label, chip, url}``) for *profile*'s
        firmware on *chip*, so a UI can offer a board picker. Empty list if not a download profile
        or the release can't be fetched (offline). Never raises."""
        return self.builds_of(profile, chip).builds

    def builds_of(self, profile: "FirmwareProfile", chip: str | None = None) -> BuildList:
        """The builds of ``list_variants``, why there are none when the list could not be had,
        and what is known of the list.

        The problem is empty when the release was read. An empty list with no problem is a
        firmware that has no builds to choose from. Where GitHub cannot be asked, the list it
        gave last is given, and the problem says so. Each build says under ``kept`` the
        release of the copy of it kept on this computer that a flash would write where GitHub
        cannot be asked, by its record and with no hash, and "" where a flash writes none.
        Never raises.
        """
        core_id = profile.core_id if profile.core_id in flash_core.PROFILES else "custom"
        if core_id == "custom":
            return BuildList([])
        core = flash_core.get_profile(core_id)
        firmware = profile.name or core_id
        try:
            # A picker takes the answer GitHub gave a few minutes ago. A flash asks again.
            with releases.asking(releases.PICKER_SECONDS) as asked:
                tag, assets = core.latest_release()
        except Exception as exc:  # noqa: BLE001 — offline / API error is non-fatal for a picker
            log.debug("list_variants(%s) release fetch failed: %s", core_id, exc)
            not_given = releases.why_no_release(exc)
            return BuildList([], not_given.reason(firmware), not_asked=not_given.why,
                             wait_until=not_given.wait_until)
        # Unless the chip is pinned, show builds for every chip. The first board in a profile
        # can belong to a different family.
        if chip:
            chips = [chip]
        elif profile.chip and profile.chip not in ("", "auto"):
            chips = [profile.chip]
        else:
            chips = sorted({str(b.get("chip")).strip() for b in (profile.boards or [])
                            if isinstance(b, dict) and b.get("chip")}) or ["esp32"]
        out: list[dict] = []
        seen: set = set()
        for c in chips:
            try:
                for v in core.variants_for_chip(assets, c):
                    key = v.get("name")
                    if key not in seen:
                        seen.add(key)
                        out.append(v)
            except Exception as exc:  # noqa: BLE001
                log.debug("list_variants(%s,%s) failed: %s", core_id, c, exc)
        selectable = [build for build in out if _board_rules_allow(build, profile)]
        compatibility_problem = _NO_PROFILE_BUILDS if out and not selectable else ""
        out = selectable
        # Only esptool can flash a cached build when GitHub is unavailable.
        kept = flash_core.downloads.kept()
        out = [{**build, "kept": _kept_release(kept, {**build, "firmware": core_id})
                if self._backend_for(replace(profile, chip=build.get("chip") or "")) == "esptool"
                else ""} for build in out]
        given, not_asked = asked.answer, asked.not_asked
        if not_asked is None:
            return BuildList(out, compatibility_problem,
                             asked="" if given is None else releases.iso(given.given), release=tag)
        return BuildList(
            out, f"{not_asked.reason(firmware)} This is the list GitHub gave "
                 f"{releases.given_at(given.given)}."
                 f"{' ' + compatibility_problem if compatibility_problem else ''}",
            releases.iso(given.given), not_asked.why, not_asked.wait_until, release=tag)

    def detect_chip(self, port: str, on_line: Optional[Callable[[str], None]] = None) -> Optional[str]:
        """Read the real esptool chip id ('esp32', 'esp32s3', 'esp32c3', ...) via a NON-destructive
        ``chip_id`` probe — it does NOT overwrite firmware. Returns None if it can't connect (port busy,
        wrong port, or a board that won't auto-enter download mode). Backs the flash tab's read-only
        "Detect chip" so the firmware hints stop guessing "unknown chip" for every classic ESP32 on a
        shared CP210x/CH340 UART bridge."""
        return flash_core.detect_chip(port, on_line or (lambda _l: None))

    @_in_a_folder_of_its_own(_A_FLIPPER_PACKAGE)
    def _flash_qflipper(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        """Use headless qFlipper-cli to write firmware.dfu from Momentum, Unleashed or
        RogueMaster .tgz web updates. The GUI has no ``--install`` option and opens
        without flashing. ``_run_stream`` handles stdin and process cleanup.

        Get qFlipper on the Flipper tab installs it under
        ~/.cyber-controller/tools/qflipper. It ships separately.
        ``CC_QFLIPPER_AUTOFETCH=1`` allows on-demand installation in place of the
        missing-tool prompt.
        """
        on_line = _percent_adapter(progress)
        ready = self._tool_and_file("qflipper", profile, progress, on_line, scratch)
        if isinstance(ready, FlashOutcome):
            return ready
        dfu = self._firmware_dfu(ready.path, ready.name, scratch, progress, on_line)
        if isinstance(dfu, FlashOutcome):
            return dfu
        return self._flipper_writes(ready.tool, dfu, on_line, progress)

    @_in_a_folder_of_its_own(_A_BUILD)
    def _flash_dfu(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        """USB-DFU flashing via ``dfu-util``.

        HW-validation pending — argv/flow unit-tested only. Targets: RP2040/Pi Pico in
        DFU + generic USB-DFU.

        Resolve the tool and image with _tool_and_file. flash_core._run_stream handles
        stdin and process cleanup. Read options from profile.raw.
        ``dfu_alt`` (the DFU alt
        setting, default 0) and ``dfu_id`` ("VID:PID" passed to ``-d`` to disambiguate the
        device). ``-R`` resets the target after a successful download. We NEVER report success
        when ``dfu-util`` is missing or nothing was flashed.
        """
        on_line = _percent_adapter(progress)
        ready = self._tool_and_file("dfu", profile, progress, on_line, scratch)
        if isinstance(ready, FlashOutcome):
            return ready
        alt = profile.raw.get("dfu_alt", 0)
        dfu_id = profile.raw.get("dfu_id")  # "VID:PID"
        argv = [ready.tool, "-a", str(alt)]
        if dfu_id:
            argv += ["-d", dfu_id]
        argv += ["-D", ready.path, "-R"]
        return self._tool_writes(ready.tool, argv, on_line, progress)

    @_in_a_folder_of_its_own(_A_BUILD)
    def _flash_cc2538_bsl(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        """TI CC13xx/CC26xx ROM-serial-bootloader flashing via ``cc2538-bsl``.

        HW-validation pending — argv/flow unit-tested only. Target: TI CC2652P / CC1352 dongles
        (the SONOFF CC2652P USB Dongle Plus is the primary board; prefer the sultanqasim fork,
        which carries the CC2652P reset-after-flash fix). Only this backend supports the TI ROM
        bootloader used by Z-Stack coordinators and CatSniffer.

        Look for the tool and resolve the Intel-HEX image (``_tool_and_file``). The tool can go
        by the ending of a file's name, so an Intel HEX file under another ending is refused.
        Run cc2538-bsl through flash_core._run_stream. The BSL entry
        trigger comes from ``profile.raw['bsl_trigger']`` (default the Sonoff USB auto-trigger
        ``--bootloader-sonoff-usb``); ``-ewv`` = erase+write+verify. We NEVER report success when
        ``cc2538-bsl`` is missing or nothing was flashed.
        """
        on_line = _percent_adapter(progress)
        ready = self._tool_and_file("cc2538_bsl", profile, progress, on_line, scratch)
        if isinstance(ready, FlashOutcome):
            return ready
        if os.path.splitext(ready.path)[1][1:] not in _CC2538_HEX_ENDINGS:
            return self._refused(progress, _named_as_a_raw_binary(ready.name))
        trigger = profile.raw.get("bsl_trigger", "sonoff-usb")
        argv = [ready.tool, "-p", port]
        if trigger == "sonoff-usb":
            argv.append("--bootloader-sonoff-usb")
        argv += ["-ewv", ready.path]
        return self._tool_writes(ready.tool, argv, on_line, progress)

    @_in_a_folder_of_its_own(_A_BUILD)
    def _flash_hackrf_spiflash(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        """HackRF SPI-flash write via ``hackrf_spiflash`` (PortaPack Mayhem etc.).

        HW-validation pending — argv/flow unit-tested only. HackRF uses libusb. The shared
        backend signature includes port, which this backend ignores. _tool_and_file
        extracts the .bin from the release zip. flash_core._run_stream runs
        hackrf_spiflash with -R to reset into the new firmware after writing.
        We NEVER report success when ``hackrf_spiflash`` is missing
        or nothing was flashed. CC only *writes* the image — Mayhem's on-device apps are the
        transmitters.
        """
        on_line = _percent_adapter(progress)
        ready = self._tool_and_file("hackrf_spiflash", profile, progress, on_line, scratch)
        if isinstance(ready, FlashOutcome):
            return ready
        argv = [ready.tool, "-R", "-w", ready.path]
        return self._tool_writes(ready.tool, argv, on_line, progress)

    @_in_a_folder_of_its_own(_AN_NRF_PACKAGE)
    def _flash_nrf_dfu(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        """Nordic nRF52 DFU flashing via ``adafruit-nrfutil`` (or legacy ``nrfutil`` 6.x).

        HW-validation pending — argv/flow unit-tested only. Targets: nRF52840 Nordic-DFU ``.zip``
        packages (ChameleonUltra, stock Nordic dongle DFU). Nordic DFU uses its
        own serial or BLE protocol. Standard USB dfu-util cannot handle it.
        _tool_and_file resolves the tool and zip for flash_core._run_stream.
        Read these options from profile.raw:
        ``nrf_dfu_tool`` (``adafruit-nrfutil``|``nrfutil``; auto-detected if unset),
        ``nrf_dfu_transport`` (``serial``|``ble`` — only serial is wired), ``nrf_dfu_baud`` (default
        115200) and ``nrf_dfu_flow_control`` (0/1, adafruit-nrfutil only). We NEVER report success
        when the tool is missing or nothing was flashed. Entering DFU mode + the actual write are
        BENCH-GATED (need a real nRF52840); BLE-DFU and nrfutil v7's different CLI are out of scope.
        """
        on_line = _percent_adapter(progress)
        transport = profile.raw.get("nrf_dfu_transport", "serial")
        if transport != "serial":
            return self._refused(progress, _transport_not_wired(transport))
        # Nordic DFU requires a ZIP. The nRF Sniffer ships raw HEX, while Chameleon and RNode
        # include the package.
        gen_cfg = profile.raw.get("nrf_dfu_pkg_generate")
        ready = self._tool_and_file(
            "nrf_dfu", profile, progress, on_line, scratch,
            first=profile.raw.get("nrf_dfu_tool") or "",
            also=frozenset({firmware_file.INTEL_HEX}) if gen_cfg else frozenset())
        if isinstance(ready, FlashOutcome):
            return ready
        tool, pkg_path = ready.tool, ready.path
        # Keep the package private to this job so a parallel flash can't replace it.
        if ready.kind == firmware_file.INTEL_HEX:
            pkg_path = self._nrf_dfu_pkg_from_hex(tool, pkg_path, gen_cfg, scratch, on_line)
            if not pkg_path:
                return self._cancelled_here(progress) or self._refused(
                    progress, _no_package_made_of(ready.name))
        baud = profile.raw.get("nrf_dfu_baud", 115200)
        if "adafruit" in os.path.basename(tool).lower():
            argv = [tool, "dfu", "serial", "-pkg", pkg_path, "-p", port, "-b", str(baud)]
            fc = profile.raw.get("nrf_dfu_flow_control")
            if fc is not None:
                argv += ["-fc", str(fc)]
        else:
            # legacy Nordic nrfutil 6.x uses the "usb-serial" subcommand shape.
            argv = [tool, "dfu", "usb-serial", "-pkg", pkg_path, "-p", port]
        return self._tool_writes(tool, argv, on_line, progress)

    def _nrf_dfu_pkg_from_hex(
        self, tool: str, hex_path: str, cfg: dict, out_dir: str, on_line: Callable[[str], None]
    ) -> str | None:
        """Build a Nordic DFU ``.zip`` from a raw ``.hex`` via the tool's pkg-generate step.

        HW-validation pending — argv/flow unit-tested only. Firmware that ships a raw ``.hex``
        (the nRF Sniffer for 802.15.4) can't be flashed by Nordic DFU directly — DFU only takes a
        signed ``.zip`` package — so we wrap the hex first. ``cfg`` is the profile's
        ``nrf_dfu_pkg_generate`` block: ``hw_version`` (default 52), ``sd_req`` (SoftDevice
        requirement, default ``0x00`` = no SoftDevice). Classic Nordic ``nrfutil`` and the
        ``adafruit-nrfutil`` fork spell this command differently, so we branch on the tool. The
        package is made in *out_dir*. Returns the package path, or ``None`` (never a false
        success) if the generate step fails.
        """
        out_zip = os.path.join(out_dir, "pkg.zip")
        hw = str(cfg.get("hw_version", 52))
        sd = str(cfg.get("sd_req", "0x00"))
        if "adafruit" in os.path.basename(tool).lower():
            # Adafruit's genpkg uses zero-padded decimal digits for the device type. Hardware
            # version 52 becomes 0x0052.
            argv = [tool, "dfu", "genpkg", "--dev-type", f"0x{int(hw):04d}",
                    "--application", hex_path, out_zip]
        else:
            argv = [tool, "pkg", "generate", "--hw-version", hw, "--sd-req", sd,
                    "--application", hex_path, out_zip]
        on_line(f"[nrf_dfu] building DFU package from raw hex {os.path.basename(hex_path)}")
        # Packaging uses local files only. The port stays closed.
        with tool_process.off_the_port():
            result = flash_core.stream_result(flash_core._run_stream(
                tool_process.Command(argv, tool_process.Touch.COMPUTER), on_line, result=True))
        if result.code != 0 or not result.seen_gone:
            on_line("[nrf_dfu] pkg generate failed — cannot build the DFU package from the hex.")
            return None
        return out_zip

    @_in_a_folder_of_its_own(_A_BUILD)
    def _flash_uf2(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        """UF2 mass-storage flashing (drag-drop a ``.uf2`` onto the bootloader volume).

        HW-validation pending — detection/copy logic unit-tested. Targets: RP2040-family
        and other UF2 bootloaders (which mount as a removable FAT volume, e.g. ``RPI-RP2``).

        We resolve the ``.uf2`` (``_tool_and_file``) and find the board: a drive that holds
        ``INFO_UF2.TXT``, among the removable volumes or at ``profile.raw['uf2_target']`` where
        the profile names one. With none, or with more than one, nothing is written. The file
        is copied onto the one drive, then the OS write cache is flushed, best-effort, so the
        bytes land before the board reboots and unmounts. The copy is all the app sees: whether
        the board took the file is not known, and the answer says so.
        """
        on_line = _percent_adapter(progress)
        ready = self._tool_and_file("uf2", profile, progress, on_line, scratch)
        if isinstance(ready, FlashOutcome):
            return ready
        target = profile.raw.get("uf2_target")
        selected = profile.raw.get("uf2_selected_drive")
        # Resolve mount aliases so one board can't appear twice.
        boards, ambiguous = _uf2_drives(
            [target] if target and not selected else self._uf2_candidate_volumes())
        if ambiguous:
            return self._refused(progress, (
                "Nothing was written. The UF2 information file has more than one spelling on "
                f"{ambiguous[0]}. Keep one INFO_UF2.TXT file on that drive and flash again."))
        if selected:
            boards = [board for board in boards if board[0] == selected]
            if not boards:
                return self._refused(progress, (
                    "Nothing was written. The selected UF2 drive is no longer an identified "
                    "bootloader drive. Refresh the drive list and choose again."))
        if not boards:
            return self._refused(progress, NO_UF2_BOARD)
        if len(boards) > 1:
            return self._refused(progress, _more_than_one_uf2_board(boards))
        drive, _info = boards[0]
        on_line(f"[uf2] found UF2 bootloader volume: {drive}")
        # A copy starts no tool, so its mark is handed to nothing.
        if isinstance(ended := self._cancelled_at_the_write(progress, stoppable=False),
                      FlashOutcome):
            return ended
        try:
            # Copy only the bytes. The board can restart on the last block and unmount before a
            # timestamp update.
            dest = shutil.copyfile(ready.path, os.path.join(drive, os.path.basename(ready.path)))
        except OSError as exc:
            on_line(f"[uf2] copy to {drive} failed: {exc}")
            message = _uf2_copy_stopped(drive, exc.strerror or exc)
            if progress:
                progress(0, message)
            return FlashOutcome(False, message=message, wrote=None)
        on_line(f"[uf2] copied {ready.path} -> {dest}")
        # Flush promptly because some UF2 bootloaders reset as soon as the file arrives.
        try:
            if hasattr(os, "sync"):
                os.sync()
        except Exception:
            pass
        message = _copied_to_the_drive(drive)
        if progress:
            progress(100, message)
        return FlashOutcome(True, message=message, wrote=True)

    def _uf2_candidate_volumes(self) -> list[str]:
        """On Windows consider every drive root. On POSIX check ``/media``,
        ``/run/media`` and ``/Volumes`` plus one nested level for per-user mounts.
        """
        candidates: list[str] = []
        if os.name == "nt":
            candidates.extend(f"{letter}:\\" for letter in string.ascii_uppercase)
        else:
            for root in ("/media", "/run/media", "/Volumes"):
                try:
                    children = [os.path.join(root, e) for e in os.listdir(root)]
                except OSError:
                    continue
                candidates.extend(children)
                for child in children:  # /media/<user>/<label>, /run/media/<user>/<label>
                    try:
                        candidates.extend(os.path.join(child, e) for e in os.listdir(child))
                    except OSError:
                        continue
        return candidates

    def uf2_drives(self) -> list[dict[str, str]]:
        boards, _ambiguous = _uf2_drives(self._uf2_candidate_volumes())
        return [{"drive": drive, "label": _uf2_board(drive, info)} for drive, info in boards]

    def _flash_adb(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None
    ) -> FlashOutcome:
        """Install nothing. RayHunter is installed over the network from the Orbic card, and
        another firmware on the adb backend is told what the firmware list says of its row.
        Either way no program is looked for, nothing is fetched and nothing is started."""
        from src.core import flash_badges

        if profile.core_id != "rayhunter":
            return self._refused(progress, "Nothing was written. " + flash_badges.OWN_FLOW)
        return self._refused(progress, (
            "Nothing was written. RayHunter is installed over the network from the Orbic card on "
            "the Dashboard, not from the firmware list."))

    @_in_a_folder_of_its_own(_A_BUILD)
    def _flash_rtl8720(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None,
        scratch: str,
    ) -> FlashOutcome:
        from src.core.backends import rtl8720_backend as rtl

        on_line = _percent_adapter(progress)
        tool = rtl.find_ambd_tool()
        if not tool:
            on_line("[rtl8720] " + rtl.ambd_install_guidance())
            return self._refused(progress, _no_tool(flash_backends.BACKENDS["rtl8720"].tool))

        bundle_dir = profile.local_path if profile.local_path else None
        if bundle_dir and os.path.isdir(bundle_dir):
            on_line(f"[rtl8720] using local bundle dir: {bundle_dir}")
        else:
            # Each profile has its own pinned bundle even when the backend is shared.
            core_id = profile.core_id if profile.core_id in flash_core.PROFILES else "rtl8720"
            core = flash_core.get_profile(core_id)
            if cancelled := self._cancelled_here(progress):
                return cancelled
            try:
                on_line(f"[rtl8720] resolving {core_id} AmebaD bundle...")
                _tag, assets = core.latest_release()
            except Exception as exc:
                not_given = releases.why_no_release(exc)
                _not_asked_by(not_given)
                return self._refused(progress, _no_release(not_given, profile.name or core_id))
            kept_in = os.path.join(flash_core.cache_dir(), f"{core_id}_bundle")
            os.makedirs(kept_in, exist_ok=True)
            for a in assets:
                if cancelled := self._cancelled_here(progress):
                    return cancelled
                try:
                    # This flash's own copy of each file, in its folder, is what is checked, and
                    # the tool is handed that folder.
                    with flash_core.copies_into(scratch):
                        p = flash_core.download_to(a["url"], kept_in, a["name"], on_line)
                except flash_core.downloads.Refused as refused:
                    return self._refused(progress, str(refused))
                except Exception as exc:
                    on_line(f"[rtl8720] firmware download failed: {exc}")
                    return self._refused(progress, _not_downloaded(a["name"], exc))
                # ImageTool accepts changed bytes. Verify the bundle against its pins first.
                if a.get("sha256"):
                    try:
                        flash_core.verify_sha256(p, a["sha256"], on_line)
                    except (OSError, ValueError) as exc:
                        on_line(f"[rtl8720] {exc}")
                        return self._refused(progress, _not_the_pinned_file(a["name"]))
            bundle_dir = scratch

        mark = self._cancelled_at_the_write(progress, stoppable=False)
        if isinstance(mark, FlashOutcome):
            return mark
        try:
            # auto=True: the BW16 auto-enters download mode via DTR/RTS (validated on HW).
            result = rtl.flash_ambd(port, bundle_dir, auto=True, on_line=on_line, mark=mark)
        except FileNotFoundError as exc:
            # No tool, or a bundle that is not whole: flash_ambd starts nothing then.
            return self._refused(progress, f"Nothing was written. {exc}")
        except Exception as exc:
            on_line(f"[rtl8720] flash failed: {exc}")
            if progress:
                progress(0, "Flash failed")
            return FlashOutcome(False)
        return self._tool_ended(result.code, tool, progress, seen_gone=result.seen_gone,
                                whole=result.limit)

    def _flash_sd(
        self, port: str, profile: FirmwareProfile, progress: ProgressCallback | None
    ) -> FlashOutcome:
        """Write nothing, and say what the firmware list says of the row. An SD image needs a
        removable drive chosen and confirmed, which a flash does not carry: :meth:`flash_sd_image`
        is that writer."""
        from src.core import flash_badges

        # The list knows a firmware with no image by its id in small letters, with "_" for "-".
        no_image = profile.id.replace("-", "_").lower() in flash_badges.NO_FLASHABLE_IMAGE
        return self._refused(progress, "Nothing was written. " + (
            flash_badges.NO_IMAGE if no_image else flash_badges.SD_CARD))

    def discover_sd_images(
        self, profile_id: str, progress_callback: ProgressCallback | None = None
    ) -> list[dict]:
        """Ask ``sd_backend.discover_images`` over the network for Pi images to offer
        with :meth:`flash_sd_image`. The serial path has only a port and cannot select a
        drive.
        """
        from src.core.backends import sd_backend

        on_line, _ = _sd_line_progress_adapters(progress_callback)
        return sd_backend.discover_images(profile_id, on_line)

    def flash_sd_image(
        self,
        profile_id: str,
        asset: dict,
        device: str,
        progress_callback: ProgressCallback | None = None,
        *,
        confirmed: bool = False,
        verify: bool = True,
        expected_target: Mapping,
        work_id: str = "",
    ) -> bool:
        """Image a Raspberry-Pi SD firmware to a removable *device*: download -> decompress ->
        block-write -> read-back verify, via the hardened :mod:`sd_backend` pipeline.

        This is the real "SD flow" the serial Flash path can't drive (it only has a port). *device*
        must be a removable target from ``sd_backend.detect_sd_cards`` and *expected_target* its
        record from that listing — the writer lists the drive again, compares it with the record
        and refuses fixed, system and boot disks. Returns True on success.

        Raises :class:`ValueError` unless ``confirmed=True``: the ENTIRE target drive is erased, so
        nothing is written without an explicit confirmation (mirrors ``sd_backend.flash_sd`` and
        ``os_catalog.flash_os_image``)."""
        if not confirmed:
            raise ValueError("flash_sd_image requires confirmed=True — the entire target drive "
                             "will be erased")
        from src.core.backends import sd_backend

        on_line, on_progress = _sd_line_progress_adapters(progress_callback)

        def before_open() -> None:
            # Nothing the app has stops the write once it has the drive. The image writer is
            # no tool, so the mark is handed to nothing.
            if self._writing(stoppable=False) is None:
                raise _StoppedBeforeTheDrive

        try:
            # Reserve the card across the write. Jobs on different cards can still run together.
            with self._port_guard(device, "sd-image", work_id):
                with self._lock:
                    self._status = FlashStatus.FLASHING
                try:
                    target = sd_backend.DriveTarget.from_card(expected_target)
                    if target.device != device:
                        raise ValueError(f"the chosen drive is {target.device!r}, "
                                         f"not {device!r}")
                    rc = sd_backend.flash_sd(profile_id, asset, target, on_line, on_progress,
                                             confirmed=True, verify=verify,
                                             before_open=before_open)
                    ok = rc == 0
                except _StoppedBeforeTheDrive:
                    on_line(_cancelled("flash"))
                    ok = False
                except Exception as exc:  # never let a backend exception leak unlabelled
                    log.exception("SD image flash failed")
                    on_line(f"[sd] flash failed: {exc}")
                    ok = False
                with self._lock:
                    self._status = FlashStatus.DONE if ok else FlashStatus.ERROR
                return ok
        except _PortBusy:
            on_line(f"[sd] target {device} is busy with another flash/backup/erase — aborted.")
            return False

    def detect_cyd(self, port: str, *, flash_probe: bool = True,
                   read_secs: float = 6.0, progress: Callable[[str], None] | None = None,
                   same_board: Callable[[], bool] | None = None, work_id: str = ""):
        """Flash the bundled probe if requested and return its panel report as a
        ``CydResult``. Share the flash, backup and erase reservation because two esptool
        runs on one port can brick the board. Raise :class:`_PortBusy` on contention, and
        :class:`_AnotherBoard`, with nothing written, when *same_board* says the board on the
        port is no longer the one asked for (see :meth:`_port_guard`). Its route calls
        this work *work_id*.
        """
        from src.core.cyd_detect import detect_cyd as _detect_cyd
        with self._port_guard(port, "detect", work_id, same_board):
            with self._lock:
                self._status = FlashStatus.FLASHING
            try:
                mark = self._writing() if flash_probe else None
                if flash_probe and mark is None:
                    raise RuntimeError("Detection probe was cancelled before its write started.")
                # The default retry rereads a missed report without reflashing.
                result = _detect_cyd(port, flash_probe=flash_probe, mark=mark,
                                     read_secs=read_secs, progress=progress)
            except Exception:
                # Polling clients need ERROR when a probe raises, even if cleanup succeeds.
                with self._lock:
                    self._status = FlashStatus.ERROR
                raise
            with self._lock:
                self._status = FlashStatus.DONE
            return result

    def _on_the_port(self, port: str, progress: ProgressCallback | None, status: FlashStatus,
                     work, busy, failed, *, kind: str, work_id: str,
                     same_board: Callable[[], bool] | None = None):
        """Do *work* with *port* held for it, and keep the engine's state.

        *busy* is the answer when the port is taken by other work: that work goes on, and this
        did not start. *failed* makes the answer when *work* raised, without its private text. The
        port is held for work of *kind*, which its route calls *work_id*. When *same_board* says
        that the board on the port is no longer the one asked for, the answer is *busy* with the
        words of :func:`another_board`, not marked busy: nothing started.
        """
        try:
            with self._port_guard(port, kind, work_id, same_board):
                with self._lock:
                    self._status = status
                try:
                    outcome = work()
                except tool_process.TargetChanged:
                    raise
                except Exception:  # noqa: BLE001 - log the full error, return a bounded answer
                    log.exception("work on %s failed", port)
                    outcome = failed("The app cannot tell how far the work got. Check the "
                                     "diagnostic report for details.")
                    if progress:
                        progress(0, outcome.message)
                with self._lock:
                    self._status = FlashStatus.DONE if outcome.ok else FlashStatus.ERROR
                return outcome
        except tool_process.TargetChanged as error:
            with self._lock:
                self._status = FlashStatus.ERROR
            refused = replace(busy, busy=False, message=str(error) or another_board(port))
            if progress:
                progress(0, refused.message)
            return refused
        except _PortBusy as taken:
            if str(taken):
                busy = replace(busy, message=str(taken))
            if progress:
                progress(0, busy.message)
            return busy

    def board(self, port: str, progress_callback: ProgressCallback | None = None, *,
              work_id: str = "") -> "flash_core.Board | None":
        """Ask the board on *port* what it is: its chip and the size of its flash, or why it
        could not be read. Nothing is written. The port is held while it is asked, as for any
        other work on it. None when the port is busy with other work."""
        try:
            with self._port_guard(port, "board", work_id):
                return flash_core.read_board(port, _percent_adapter(progress_callback))
        except _PortBusy as taken:
            if progress_callback:
                progress_callback(0, str(taken)
                                  or f"Port {port} is busy with another flash/backup/erase.")
            return None

    def backup_outcome(self, port: str, progress_callback: ProgressCallback | None = None, *,
                       label: str = "", baud: int = 921600, work_id: str = "",
                       same_board: Callable[[], bool] | None = None) -> BackupOutcome:
        """Read the whole flash of the board on *port* into the store of backups, and say what
        it came to.

        The board is read for its chip and the size of its flash first. A board that cannot be
        read is not backed up, and the answer says why. The backup's name is held before the
        flash is read, so two backups never share a name, and nothing of the backup is in the
        store while it is read. A file that is not as long as the flash is a backup that failed,
        and so is one whose record could not be written. Nothing of a backup that failed is
        left in the store, and nothing of another backup is removed with it.
        """
        return self._on_the_port(
            port, progress_callback, FlashStatus.BACKING_UP,
            lambda: self._backup_into_the_store(port, progress_callback, "", baud, label=label),
            BackupOutcome(False, busy=True, message=(
                f"Port {port} is busy with another flash/backup/erase. No backup was made.")),
            lambda why: BackupOutcome(False, message=f"Backup failed. {why}"),
            kind="backup", work_id=work_id, same_board=same_board)

    def _backup_into_the_store(self, port: str, progress: ProgressCallback | None,
                               suffix: str, baud: int, *, label: str = "") -> BackupOutcome:
        on_line = _percent_adapter(progress)

        def ended(message: str, **what) -> BackupOutcome:
            if progress:
                progress(0, message)
            return BackupOutcome(False, message=message, **what)

        tool_process.check_port()
        board = flash_core.read_board(port, on_line)
        if not board.chip:
            return ended(_board_not_read(port, board, "backup"), **_unread(board))
        if held := self._left_on_the_port():
            return ended(held, chip=board.chip)
        if board.flash_mb:
            size, detected = hex(board.flash_mb * 1024 * 1024), True
        else:
            size, detected = self._assumed_4mb(on_line)
        try:
            # Only an app-generated suffix belongs in a path that tools or file warnings may log.
            path = flash_backups.new_path(board.chip, suffix)
        except OSError as refused:
            return ended("No backup was made. The store of backups could not be written to, so "
                         "the board's flash was not read. The system said: "
                         f"{refused.strerror}.", chip=board.chip)
        said: list[str] = []
        made = False

        def capture(line: str) -> None:
            said.append(line)
            on_line(line)

        try:
            tool_process.check_port()
            result = flash_core.stream_result(flash_core._run_stream(tool_process.Command(
                flash_core.esptool_argv("--chip", board.chip, "--port", port, "--baud",
                                        str(baud), "read_flash", "0x0", size, path),
                tool_process.Touch.READS_BOARD), capture, result=True), said)
            code = result.code
            got = os.path.getsize(path) if os.path.isfile(path) else 0
            if code is tool_process.NOT_STARTED:
                return ended(_not_started("esptool", "backup"), chip=board.chip)
            cut = _cut_short(said, "backup")
            if cut:
                return ended(cut[0], chip=board.chip, stopped=cut[2])
            if not result.seen_gone:
                return ended(f"No backup was made. {tool_process.NOT_SEEN_GONE}",
                             chip=board.chip, stopped=STOPPED_NOT_GONE)
            if code != 0:
                return ended(_esptool_said("Backup failed.", said), chip=board.chip)
            if got != int(size, 16):
                return ended(f"Backup failed. The file came out {got} bytes long, and the flash "
                             f"has {int(size, 16)}. It was removed.", chip=board.chip)
            kept_files.secure_file(path)
            try:
                sha = flash_backups.write_meta(path, chip=board.chip, port=port, flash_size=size,
                                               size_detected=detected, label=label or suffix)
            except OSError as refused:
                # Without a record the backup can't be matched to a board for restore. Don't
                # keep an unusable backup.
                return ended("Backup failed. The record of the backup could not be written, so "
                             f"the backup was removed. The system said: {refused.strerror}.",
                             chip=board.chip)
            made = True
        finally:
            flash_backups.let_go(path, made=made)
        message = "" if detected else (
            "The size of the flash could not be read, so 4 MB were read. If the board has more, "
            "this backup is cut short.")
        if progress:
            progress(100, "Backup complete" + (f". {message}" if message else ""))
        return BackupOutcome(True, message=message, name=os.path.basename(path), chip=board.chip,
                             size=got, sha256=sha, size_detected=detected)

    def restore_outcome(self, port: str, name: str,
                        progress_callback: ProgressCallback | None = None, *,
                        baud: int = 921600, work_id: str = "",
                        same_board: Callable[[], bool] | None = None,
                        sha256: str = "") -> RestoreOutcome:
        """Write the backup called *name* back to the board on *port*, and say what it came to.

        Nothing is written when the store has no such backup, when the file no longer matches
        the SHA-256 its record holds or has no record, when the copy made for this restore is not
        the required *sha256*, when the board cannot be read, when the backup was taken
        from another chip than the board is, and when it is larger than the
        board's flash. The file is written as it is (``flash_core.AS_IT_IS``), so that the
        board gets back the bytes that were read from it, and esptool checks the hash of what
        it wrote in the same call.
        """
        if not flash_core.valid_sha256(sha256):
            if progress_callback:
                progress_callback(0, _NO_DIGEST)
            return RestoreOutcome(False, message=_NO_DIGEST, wrote=False)
        return self._on_the_port(
            port, progress_callback, FlashStatus.FLASHING,
            lambda: _in_a_scratch_folder(
                _A_FILE, progress_callback,
                lambda scratch: self._restore_from_the_store(
                    port, name, progress_callback, baud, scratch, sha256),
                lambda message: RestoreOutcome(False, message=message, wrote=False)),
            RestoreOutcome(False, busy=True, message=(
                f"Port {port} is busy with another flash/backup/erase. Nothing was written.")),
            lambda why: RestoreOutcome(False, wrote=None, message=f"Restore failed. {why}"),
            kind="restore", work_id=work_id, same_board=same_board)

    def _restore_from_the_store(self, port: str, name: str, progress: ProgressCallback | None,
                                baud: int, scratch: str, sha256: str) -> RestoreOutcome:
        on_line = _percent_adapter(progress)

        def refused(message: str, **what) -> RestoreOutcome:
            if progress:
                progress(0, message)
            return RestoreOutcome(False, message=message, **what)

        path = flash_backups.path_of(name)
        if path is None:
            return refused(_no_such_backup(name))
        try:
            copy = flash_core.copy_into(path, scratch)
        except OSError:
            return refused(_nothing_to_write(name))
        if _nothing_in((copy,)):
            return refused(_nothing_to_write(name))
        record = flash_backups._read_meta(path)
        if not record.get("sha256") or not record.get("chip"):
            return refused(_backup_with_no_record(name))
        try:
            staged = flash_backups._sha256_file(copy)
        except OSError:
            return refused(_nothing_to_write(name))
        if staged != record["sha256"]:
            return refused(_backup_changed(name))
        if staged != sha256:
            return refused(_not_the_one_reviewed(name))
        self._here.work.image = copy, staged
        tool_process.check_port()
        board = flash_core.read_board(port, on_line)
        if not board.chip:
            return refused(_board_not_read(port, board, "restore"), **_unread(board))
        if record["chip"] != board.chip:
            return refused(_backup_of_another_chip(name, record["chip"], port, board.chip),
                           chip=board.chip)
        size = os.path.getsize(copy)
        if board.flash_mb and size > board.flash_mb * 1024 * 1024:
            return refused(_backup_too_large(name, size, board.flash_mb), chip=board.chip)
        if record.get("size_detected") == "False":
            on_line("[restore] this backup was taken with a guessed flash size of 4 MB. If the "
                    "board has more, only its first 4 MB are written back.")
        said: list[str] = []
        regions = flash_core.WrittenRegions()

        def capture(line: str) -> None:
            said.append(line)
            regions.line(line)
            on_line(line)

        if held := self._left_on_the_port():
            return refused(held, chip=board.chip)
        mark = self._writing()
        if mark is None:
            return refused(_cancelled("restore"), chip=board.chip, stopped=STOPPED_CANCELLED)
        result = flash_core.stream_result(flash_core._run_stream(tool_process.Command(
            flash_core.esptool_argv("--chip", board.chip, "--port", port, "--baud", str(baud),
                                    "write_flash", "-z", *flash_core.AS_IT_IS, "0x0", copy),
            mark), capture, result=True), said)
        code = result.code
        if code is tool_process.NOT_STARTED:
            return refused(_not_started("esptool", "restore"), chip=board.chip)
        cut = _cut_short(said, "restore")
        if cut:
            message, wrote, stopped = cut
            if progress:
                progress(0, message)
            return RestoreOutcome(False, message=message, wrote=wrote, chip=board.chip,
                                  stopped=stopped)
        if not result.seen_gone:
            ended = self._tool_ended(code, "esptool", progress, seen_gone=False)
            return RestoreOutcome(False, message=ended.message, wrote=None, chip=board.chip,
                                  stopped=ended.stopped)
        if code != 0:
            message = _esptool_said("Restore failed.", said)
            if progress:
                progress(0, message)
            return RestoreOutcome(False, message=message,
                                  wrote=_failed_after_writing(code, said), chip=board.chip)
        if progress:
            progress(100, "Restore complete")
        return RestoreOutcome(True, wrote=True, verified=regions.verified, chip=board.chip)

    def erase_outcome(self, port: str, progress_callback: ProgressCallback | None = None, *,
                      chip: str = "auto", work_id: str = "",
                      same_board: Callable[[], bool] | None = None) -> EraseOutcome:
        """Erase the whole flash of the board on *port*, and say what it came to.

        With no chip given the board is read first, and a board that cannot be read is not
        erased. A chip that is given is taken as given. Destructive: a caller asks the person
        first.
        """
        return self._on_the_port(
            port, progress_callback, FlashStatus.FLASHING,
            lambda: self._erase_the_board(port, progress_callback, chip),
            EraseOutcome(False, busy=True, message=(
                f"Port {port} is busy with another flash/backup/erase — erase aborted.")),
            lambda why: EraseOutcome(False, started=None, message=f"Erase failed. {why}"),
            kind="erase", work_id=work_id, same_board=same_board)

    def _erase_the_board(self, port: str, progress: ProgressCallback | None,
                         chip: str) -> EraseOutcome:
        on_line = _percent_adapter(progress)
        if not chip or chip == "auto":
            tool_process.check_port()
            board = flash_core.read_board(port, on_line)
            if not board.chip:
                message = _board_not_read(port, board, "erase")
                if progress:
                    progress(0, message)
                return EraseOutcome(False, message=message, **_unread(board))
            chip = board.chip
        said: list[str] = []

        def capture(line: str) -> None:
            said.append(line)
            on_line(line)

        if held := self._left_on_the_port():
            if progress:
                progress(0, held)
            return EraseOutcome(False, message=held, chip=chip)
        mark = self._writing()
        if mark is None:
            message = _cancelled("erase")
            if progress:
                progress(0, message)
            return EraseOutcome(False, message=message, chip=chip, stopped=STOPPED_CANCELLED)
        result = flash_core.stream_result(flash_core.erase(port, chip, capture, mark), said)
        code = result.code
        if code is tool_process.NOT_STARTED:
            message = _not_started("esptool", "erase")
            if progress:
                progress(0, message)
            return EraseOutcome(False, message=message, chip=chip)
        cut = _cut_short(said, "erase")
        if cut:
            message, started, stopped = cut
            if progress:
                progress(0, message)
            return EraseOutcome(False, message=message, started=started, chip=chip,
                                stopped=stopped)
        if not result.seen_gone:
            ended = self._tool_ended(code, "esptool", progress, seen_gone=False)
            return EraseOutcome(False, message=ended.message, started=None, chip=chip,
                                stopped=ended.stopped)
        message = "" if code == 0 else _esptool_said("Erase failed.", said)
        if progress:
            progress(100 if code == 0 else 0, message or "Erase complete")
        return EraseOutcome(code == 0, message=message, started=True, chip=chip)

    def flash_file_outcome(self, port: str, name: str,
                           progress_callback: ProgressCallback | None = None, *,
                           baud: int = 921600, place=None, work_id: str = "",
                           same_board: Callable[[], bool] | None = None,
                           sha256: str = "") -> FlashOutcome:
        """Write the firmware file kept as *name* to the board on *port*, and say what it came
        to.

        The file says what it is (``firmware_file``), and that decides where it goes. A whole
        image goes to the start of the flash, held against the board's flash as a downloaded
        one is. An app goes into the partition the board's own table gives for one, with the
        data emptied that says which slot the board starts, so that it starts what was just
        written. The image the ROM of an ESP8266 loads goes to the start of the flash as well.

        Nothing is written when the store has no such file, when the file is empty, when the
        board cannot be read, when the file was built for another chip than the board is, when
        it does not fit, and when it is not known for what it is.

        With *place* (``place_named`` says what one is), the file is written where the place
        says and not where its kind would put it, with the bytes it has. The checks stay: the
        file was not built for another chip, and it ends inside the flash. So a board that did
        not say how large its flash is gets nothing at a place. A whole image at the start of
        the flash is held against the board as it is without a place, and the size in its
        bootloader's header binds, because the write keeps it. The image the ROM of an ESP8266
        loads goes at 0 as it goes without a place, with esptool setting the size in its
        header. A caller asks the person first.

        A file in Intel HEX form is written neither way. esptool writes such a file where the
        file's own records say, so the app could not say where its bytes go.

        The kept file is copied first, into a folder that only this flash has. Every check is
        made on that copy and esptool is handed that copy, so what was checked is what is
        written, whatever happens to the kept file while the board is read. The folder is
        removed when the work ends. One that the system does not let go of is left, and that
        is logged: it changes nothing of what was written. The copy must match the required
        *sha256* before any board read or write.
        """
        if not flash_core.valid_sha256(sha256):
            return self._refused(progress_callback, _NO_DIGEST)

        def work() -> FlashOutcome:
            return _in_a_scratch_folder(_A_FILE, progress_callback, lambda scratch: (
                self._flash_a_file(port, name, scratch, progress_callback, baud, place, sha256)))

        return self._on_the_port(
            port, progress_callback, FlashStatus.FLASHING, work,
            FlashOutcome(False, wrote=False, busy=True, message=(
                f"Port {port} is busy with another flash/backup/erase. Nothing was written.")),
            lambda why: FlashOutcome(False, wrote=None, message=f"Flash failed. {why}"),
            kind="flash-file", work_id=work_id, same_board=same_board)

    def _flash_a_file(self, port: str, name: str, scratch: str,
                      progress: ProgressCallback | None, baud: int, place,
                      sha256: str) -> FlashOutcome:
        on_line = _percent_adapter(progress)

        def refused(message: str, **what) -> FlashOutcome:
            return self._refused(progress, message, **what)

        kept = firmware_files.path_of(name)
        if kept is None:
            return refused(_no_such_file(name))
        try:
            path = flash_core.copy_into(kept, scratch)
        except FileNotFoundError:
            return refused(_no_such_file(name))
        except OSError as exc:
            return refused(flash_core.downloads.not_copied(name, exc.strerror))
        if _nothing_in((path,)):
            return refused(_nothing_to_write(name))
        self._here.work.image = path, sha256
        self._here.work.check_image()
        with open(path, "rb") as file:
            head = file.read(firmware_file.HEAD)
        what = firmware_file.read(head)
        # esptool would write such a file by the file's own addresses, with or without a place.
        if what.kind == firmware_file.INTEL_HEX:
            return refused(_file_in_intel_hex(name))
        try:
            at = place_named(place)
        except NotAPlace as none:
            return refused(str(none))
        tool_process.check_port()
        board = flash_core.read_board(port, on_line)
        if not board.chip:
            return refused(_board_not_read(port, board), **_unread(board))
        chip, size = board.chip, os.path.getsize(path)
        if what.chip and what.chip != chip:
            return refused(_file_for_another_chip(name, what.chip, port, chip), chip=chip)
        custom = flash_core.get_profile("custom")
        said: list[str] = []

        def heard(line: str) -> None:
            said.append(line)
            on_line(line)

        def write(image, files_at: dict, app_at: int, run=None) -> FlashOutcome:
            """Write the copy at *app_at* with *files_at* beside it, as a firmware of the list
            is written, or the way *run* writes it."""
            if board.flash_mb and app_at + size > board.flash_mb * 1024 * 1024:
                return refused(_file_past_the_end(name, size, app_at, board.flash_mb), chip=chip)
            outcome = self._flash_with_size_warning(
                image, heard, progress,
                run or (lambda capture, mark: custom.flash_local(
                    port, chip, path, capture, app_offset=hex(app_at), baud=baud,
                    support=files_at or None, mark=mark)),
                flash_mb=board.flash_mb, chip=chip)
            if not outcome.ok and not outcome.message:
                return replace(outcome, message=_esptool_said("Flash failed.", said))
            return outcome

        at = written_as_it_is_at(what, at)
        if at is not None:
            image = (flash_core.read_merged_image(head, chip)
                     if what.kind == firmware_file.WHOLE else None)
            if image is not None and image.invalid_table:
                on_line("[error] invalid primary record in the image's partition table")
                return refused(_BAD_PRIMARY_TABLE, chip=chip)
            # esptool holds no file against a flash whose size it could not read.
            if not board.flash_mb:
                return refused(_no_flash_size_for_a_place(name, port, at), chip=chip)
            if image is not None:
                # At zero esptool keeps the header. Else the file is raw bytes.
                image = (image._replace(header_is_set_in_the_write=False)
                         if at == 0 else None)

            def as_it_is(capture: Callable[[str], None], mark: tool_process.WriteMark) -> int:
                on_line(f"[file] {name} is written as it is, from {hex(at)} on")
                return flash_core._run_stream(tool_process.Command(flash_core.esptool_argv(
                    "--chip", chip, "--port", port, "--baud", str(baud),
                    "write_flash", "-z", *flash_core.AS_IT_IS, hex(at), path), mark), capture)

            return write(image, {}, at, as_it_is)
        if what.kind in (firmware_file.WHOLE, firmware_file.ESP8266_IMAGE):
            return write(flash_core.read_merged_image(head, chip), {}, 0)
        if what.kind != firmware_file.APP or not what.chip:
            return refused(_file_not_known(name, what.found, port, board.flash_mb), chip=chip)
        return self._write_an_app(
            port, board, path, name, scratch, progress, on_line,
            lambda files_at, app_at: write(None, files_at, app_at),
            lambda message: refused(message, chip=chip))

    def _write_an_app(self, port: str, board: "flash_core.Board", path: str, name: str,
                      scratch: str, progress: ProgressCallback | None,
                      on_line: Callable[[str], None], write: Callable[[dict, int], FlashOutcome],
                      refused: Callable[[str], FlashOutcome], then: str = "") -> FlashOutcome:
        """Write the app at *path*, known as *name*, into the partition the board's own table
        gives for one, with the data emptied that says which slot the board starts, so that it
        starts what was just written. ``write(files_at, app_at)`` writes both in one go, the
        data among *files_at* by its place. The data is made in *scratch*.

        Nothing is written when the board's table cannot be read, when it gives no place that
        the board would start an app from, and when the app is larger than that place.
        *refused* ends the flash with the words for each. *then* says what the person can do
        instead, after each of them. Without it, a board with no place for an app is told to
        take a whole image first.
        """
        chip, size = board.chip, os.path.getsize(path)

        def no(message: str, instead: str = then) -> FlashOutcome:
            return refused(f"{message} {instead}" if instead else message)

        said: list[str] = []

        def of_the_table(line: str) -> None:
            """Send a line of the table's read on. esptool counts that read up to 100, and the
            percent of a flash is the percent of its write."""
            said.append(line)
            if progress:
                progress(0, line)

        if held := self._left_on_the_port():
            # The other mode gets no further: the port is held whatever is written.
            return replace(refused(held), try_mode="")
        tool_process.check_port()
        table = flash_core.read_partition_table(port, chip, of_the_table, scratch)
        cut = _cut_short(said, "table")
        if cut:
            return replace(refused(cut[0]), stopped=cut[2])
        if table is None:
            return no(_table_not_read(port))
        room = firmware_file.app_place(
            table, board.flash_mb * 1024 * 1024 if board.flash_mb else None)
        if isinstance(room, firmware_file.NoPlace):
            return no(_no_place_for_an_app(port, room.why),
                      then or "Flash a whole image to it first.")
        if size > room.size:
            return no(_app_too_large(name, size, room.name, room.size))
        on_line(f"[file] {name} is an app, and goes into the partition "
                f"{firmware_file.shown_partition(room.name)} "
                f"at {hex(room.offset)}")
        if room.which_slot is None:
            return write({}, room.offset)
        # The name of a kept file ends in .bin, so this is not the copy's.
        empty = os.path.join(scratch, "which-slot-emptied")
        with open(empty, "wb") as f:
            f.write(b"\xff" * firmware_file.SLOT_DATA_BYTES)
        return write({hex(room.which_slot): empty}, room.offset)

    def backup(
        self,
        port: str,
        output_path: str | Path,
        progress_callback: ProgressCallback | None = None,
        *,
        chip: str = "auto",
        size: str = "detect",
        baud: int = 921600,
    ) -> bool:
        """Read flash into the exact *output_path* with esptool. Detect the chip
        for chip='auto' and the size for size='detect' (the default).

        With no chip given, the board is read for its chip and its flash size in one call. A
        board that cannot be read is not taken for an ESP32: nothing is read from it, and the
        reason is said.

        A fixed 4 MB read silently truncates a larger board's backup. esptool
        reports no error and a restore cannot recover bytes beyond 0x400000.
        See :mod:`src.core.backup` for listings, sidecars and restore.
        """
        try:
            with self._port_guard(port, "backup"):
                with self._lock:
                    self._status = FlashStatus.BACKING_UP
                on_line = _percent_adapter(progress_callback)
                board = None
                if not chip or chip == "auto":
                    board = self._board_for(port, on_line, progress_callback, "backup")
                    if board is None:
                        return False
                    chip = board.chip
                said: list[str] = []

                def capture(line: str) -> None:
                    said.append(line)
                    on_line(line)

                # Flag the 4 MB fallback when detection fails. A larger board's backup may be
                # incomplete.
                size_detected = True
                if not size or size in ("detect", "auto"):
                    if board is None:
                        detected = self._detect_flash_size(port, chip, capture)
                        if detected is None:
                            if progress_callback:
                                cut = _cut_short(said, "backup")
                                progress_callback(0, cut[0] if cut else tool_process.NOT_SEEN_GONE)
                            with self._lock:
                                self._status = FlashStatus.ERROR
                            return False
                        size, size_detected = detected
                    elif board.flash_mb:
                        size = hex(board.flash_mb * 1024 * 1024)
                    else:
                        size, size_detected = self._assumed_4mb(on_line)
                output_path = str(output_path)
                ok = False
                rc = None
                result = None
                cut = None
                failure = "Backup failed"
                stage = None
                left_previous = []
                try:
                    stage_fd, stage = tempfile.mkstemp(
                        prefix=f".{Path(output_path).name}.", suffix=".part",
                        dir=str(Path(output_path).parent),
                    )
                    os.close(stage_fd)
                    argv = tool_process.Command(flash_core.esptool_argv(
                        "--chip", chip, "--port", port, "--baud", str(baud),
                        "read_flash", "0x0", size, stage,
                    ), tool_process.Touch.READS_BOARD)
                    result = flash_core.stream_result(
                        flash_core._run_stream(argv, capture, result=True), said)
                    rc = result.code
                    cut = _cut_short(said, "backup") if isinstance(rc, tool_process.Cut) else None
                    if rc == 0 and result.seen_gone and not cut:
                        expected = _backup_size_bytes(size)
                        actual = os.path.getsize(stage)
                        if actual != expected:
                            failure = f"Backup failed: read {actual} bytes; expected {expected}."
                        else:
                            self._write_backup_meta(stage, chip=chip, port=port,
                                                    flash_size=size, size_detected=size_detected)
                            left_previous = _publish_backup_pair(stage, output_path)
                            ok = True
                    elif not result.seen_gone:
                        failure = f"No backup was made. {tool_process.NOT_SEEN_GONE}"
                except OSError as exc:
                    failure = f"Backup failed: {exc.strerror or 'the system refused'}"
                    log.warning("Plain backup could not finish", exc_info=True)
                finally:
                    left_stage = _discard_backup_stage(stage) if stage else []
                left = ([f"Previous backup copy remains at {_backup_place(path)}"
                         for path in left_previous] +
                        [f"Incomplete file remains at {_backup_place(path)}"
                         for path in left_stage])
                if left:
                    failure += ". " + ". ".join(left)
                if progress_callback:
                    if cut and not ok:
                        progress_callback(0, cut[0] + (
                            " " + ". ".join(left) if left else ""))
                    elif not ok and result is not None and not result.seen_gone:
                        progress_callback(0, failure)
                    elif ok and left:
                        progress_callback(100, "Backup complete. " + ". ".join(left))
                    elif ok and not size_detected:
                        progress_callback(100, "Backup complete — ⚠ flash size not detected (assumed 4 MB, "
                                               "may be truncated on a larger board)")
                    else:
                        progress_callback(100 if ok else 0, "Backup complete" if ok else failure)
                with self._lock:
                    self._status = FlashStatus.DONE if ok else FlashStatus.ERROR
                return ok
        except _PortBusy:
            if progress_callback:
                progress_callback(0, f"Port {port} is busy with another flash/backup/erase — backup aborted.")
            return False

    def _board_for(self, port: str, on_line: Callable[[str], None],
                   progress: ProgressCallback | None, doing: str) -> "flash_core.Board | None":
        """Ask the board on *port* what it is, for a backup or an erase that was told no chip.

        A board that cannot be read is not taken for an ESP32. The reason is said, the engine
        ends in its error state, and None comes back, so that nothing is started.
        """
        tool_process.check_port()
        board = flash_core.read_board(port, on_line)
        if board.chip:
            return board
        if progress:
            progress(0, _board_not_read(port, board, doing))
        with self._lock:
            self._status = FlashStatus.ERROR
        return None

    @staticmethod
    def _assumed_4mb(on_line: Callable[[str], None]) -> tuple[str, bool]:
        """The size a backup reads when the board did not say how large its flash is: 4 MB, and
        the word that it is a guess."""
        on_line("[backup] WARNING: could NOT detect flash size — assuming a 4 MB read. If this "
                "board is LARGER than 4 MB, this backup will be TRUNCATED and cannot fully "
                "restore it. Re-run once the board answers flash_id, or pass an explicit size.")
        return "0x400000", False

    @staticmethod
    def _detect_flash_size(port: str, chip: str,
                           on_line: Callable[[str], None]) -> tuple[str, bool] | None:
        """Detect the chip's real flash size via ``esptool flash_id`` and return ``(hex_byte_count,
        detected)``. Falls back to 0x400000 (4 MB) if detection yields nothing — so an undetectable
        board still backs up its first 4 MB rather than failing, while >4 MB boards get a FULL image.

        ``detected=False`` means the 4 MB is a GUESS, not a read value: the caller MUST surface that
        loudly, because a silent 4 MB read of a larger board produces a truncated backup that can never
        fully restore it — the exact data-loss hazard this backup path exists to prevent.

        None when the app cut the run short: its last line in *on_line* says why, and the chip is
        left in esptool's loader, so nothing is to be read from it."""
        lines: list[str] = []

        def cap(s: str) -> None:
            lines.append(s)
            on_line(s)

        try:
            result = flash_core.stream_result(flash_core._run_stream(tool_process.Command(
                flash_core.esptool_argv("--chip", chip, "--port", port, "flash_id"),
                tool_process.Touch.READS_BOARD), cap, result=True), lines)
            if not result.seen_gone:
                return None
        except Exception as exc:  # noqa: BLE001 — detection is best-effort; fall back to 4 MB
            on_line(f"[backup] flash-size detection failed ({exc}); assuming 4 MB")
        if _cut_short(lines, "backup"):
            return None
        size_map = {"1MB": "0x100000", "2MB": "0x200000", "4MB": "0x400000",
                    "8MB": "0x800000", "16MB": "0x1000000", "32MB": "0x2000000"}
        for line in lines:
            if "Detected flash size:" in line:
                key = line.split(":")[-1].strip()
                if key in size_map:
                    return size_map[key], True
                on_line(f"[backup] WARNING: unrecognized flash size {key!r} from esptool — assuming 4 MB. "
                        "A board larger than 4 MB will have a TRUNCATED backup that cannot fully restore it.")
                return "0x400000", False
        return FlashEngine._assumed_4mb(on_line)

    @staticmethod
    def _write_backup_meta(backup_path: str, *, chip: str, port: str, flash_size: str,
                           size_detected: bool) -> None:
        """Use the ``key=value`` format read by :mod:`src.core.backup`. Record chip,
        port, size, size_detected, SHA-256 and timestamp in ``<backup>.meta``. Listings
        and restores must warn that a 4 MB guess (size_detected=False) may mean
        truncation.
        """
        flash_backups.write_meta(backup_path, chip=chip, port=port, flash_size=flash_size,
                                 size_detected=size_detected)

    def erase(
        self,
        port: str,
        progress_callback: ProgressCallback | None = None,
        *,
        chip: str = "auto",
    ) -> bool:
        """Erase the entire flash with esptool. Detect the chip for chip='auto'.
        Destructive — callers should confirm with the user first.

        A board that cannot be read is not taken for an ESP32: nothing is erased, and the
        reason is said. ``erase_outcome`` gives the whole answer."""
        return self.erase_outcome(port, progress_callback, chip=chip).ok
