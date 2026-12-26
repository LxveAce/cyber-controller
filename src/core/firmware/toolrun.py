"""Start a tool, say how its run ended, and read from its lines whether its write had begun."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from src.core import flash_core, tool_process
from src.core.firmware.backend import Commit, Stages

log = logging.getLogger(__name__)

Line = Callable[[str], object]
CutBy = Literal["silent", "cancelled", "timed out", "output held", "app error"]


@dataclass(frozen=True, slots=True)
class NotStarted:
    """No tool was started."""

    #: One whole sentence for the person.
    why: str


@dataclass(frozen=True, slots=True)
class StoppedBeforeStart:
    """The work was asked to stop first. No tool was started."""


@dataclass(frozen=True, slots=True)
class Ended:
    """The tool ended by itself and was seen gone."""

    code: int
    #: The lines the tool printed, without the codes for a terminal, and nothing the app said.
    said: tuple[str, ...]
    #: The roles of the files that had another digest after the end, or could not be read then. The
    #: tool may have ended with 0 all the same.
    changed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CutShort:
    """The app ended the tool."""

    by: CutBy
    said: tuple[str, ...]
    #: Whether the tool and all it started were seen gone.
    gone: bool
    changed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NotSeenGone:
    """The tool ended by itself, and something of it was not seen to end."""

    code: int
    said: tuple[str, ...]
    changed: tuple[str, ...] = ()


ToolEnd = NotStarted | StoppedBeforeStart | Ended | CutShort | NotSeenGone

#: How the runner answers for a tool that the app ended. They are numbers that a tool can end with
#: by itself, so an answer has to be one of these and not equal to one.
_CUTS: tuple[tuple[tool_process.Cut, CutBy], ...] = (
    (tool_process.SILENT, "silent"), (tool_process.CANCELLED, "cancelled"),
    (tool_process.TIMED_OUT, "timed out"), (tool_process.OUTPUT_HELD, "output held"))


def run_tool(command: tool_process.Command, on_line: Line, *, name: str, silence: float,
             echo: str = "", env: Mapping[str, str] | None = None,
             whole: float | None = None) -> ToolEnd:
    """Start a tool that reads a board or touches only this computer. *name* is what a person
    reads for it. The rest is as ``tool_process.run`` takes it.

    Raises:
        TypeError: *command* does not say what it touches, or it is a write.
        TargetChanged: the board is another one than before. Nothing was started.
    """
    if not isinstance(command, tool_process.Command):
        raise TypeError(f"A tool is started from a Command, not from {type(command).__name__}.")
    if not isinstance(command.touches, tool_process.Touch):
        raise TypeError("A command that writes a board needs a pass and is no command for "
                        "run_tool.")
    return _run(command, on_line, name=name, silence=silence, echo=echo, env=env, whole=whole)


def _run(command: tool_process.Command, on_line: Line, *, name: str, silence: float, echo: str,
         env: Mapping[str, str] | None, whole: float | None) -> ToolEnd:
    noted: list[str] = []
    handed_on = 0

    def heard(line: str) -> None:
        nonlocal handed_on
        of_the_app = isinstance(line, (tool_process.CommandEcho, tool_process.RunnerNotice))
        kind = type(line) if of_the_app else str
        noted.append(kind(flash_core._plain(line)))
        on_line(noted[-1])
        handed_on += 1

    code = None
    try:
        code = tool_process.run(command, heard, echo=echo or "$ " + " ".join(command), name=name,
                                silence=silence, env=env, whole=whole)
    except Exception as error:
        # The runner raises these two before it starts a tool, with no more said than the echo.
        # Later on they can only come from on_line, and a tool was started.
        if (isinstance(error, (tool_process.TargetChanged, tool_process.StaleMark))
                and len(noted) < 2):
            raise
        log.exception("the run of %s ended in an error of the app", name)
        _tell(on_line, tool_process.RunnerNotice(f"[error] {error}"))

    notice = noted[-1] if noted and isinstance(noted[-1], tool_process.RunnerNotice) else ""
    if notice.startswith(tool_process.CANCELLED_MARK):
        return StoppedBeforeStart()
    if code is tool_process.NOT_STARTED or code is None and notice.startswith("[error] "):
        return NotStarted(f"The program {name} could not be started.")
    if code is None and not handed_on:
        return NotStarted(f"The app failed before it started {name}.")
    said = tuple(line for line in noted if type(line) is str)
    if code is None:
        # The runner ends the tool when it raises, and does not say whether it saw it gone.
        return CutShort("app error", said, gone=False)
    gone = flash_core.stream_result(code, noted).seen_gone
    for cut, by in _CUTS:
        if code is cut:
            return CutShort(by, said, gone)
    if not gone:
        return NotSeenGone(code, said)
    _tell(on_line, f"[exit {code}]")
    return Ended(code, said)


def _tell(on_line: Line, line: str) -> None:
    """Hand on a line about a run that is over. An error of the caller changes nothing of it."""
    try:
        on_line(line)
    except Exception:
        log.exception("the last line of a run could not be handed on")


#: How much of a line is held against a pattern. One with nested repeats can take minutes on a
#: long line.
_READ_OF_A_LINE = 512


def _table_of(stages: Mapping[str, Stages] | None, command: Sequence[str]) -> Stages | None:
    """What *stages* holds for *command*. A name stands for the command when each of its words is
    an argument. The one with the most words is meant, and two with as many leave it open."""
    words = {name: name.split() for name in stages or {}}
    named = [name for name in words if words[name] and set(words[name]) <= set(command)]
    most = max((len(words[name]) for name in named), default=0)
    longest = [name for name in named if len(words[name]) == most]
    return stages[longest[0]] if len(longest) == 1 else None


def _lines(end: Ended | CutShort | NotSeenGone) -> list[str]:
    return [line for line in end.said if line.strip()]


def _fits(line: str, patterns: tuple[str, ...]) -> bool:
    return any(re.fullmatch(pattern, line[:_READ_OF_A_LINE]) for pattern in patterns)


def commit_of(end: ToolEnd, stages: Mapping[str, Stages] | None,
              command: Sequence[str]) -> Commit:
    """Whether the write of *command* had begun when its run ended so. *stages* are the tables of
    the version of the tool that ran, by command.

    A line that tells of a write counts in every kind of end. That no such line came proves
    nothing. Only a tool that ended by itself, was seen gone and said that it stopped before its
    write shows that none had begun."""
    if isinstance(end, NotStarted | StoppedBeforeStart):
        return Commit.NOT_BEGUN
    table = _table_of(stages, command)
    if table is None:
        return Commit.NOT_TOLD
    lines = _lines(end)
    if any(_fits(line, table.writing) for line in lines):
        return Commit.BEGUN
    if isinstance(end, Ended):
        for line in lines:
            if _fits(line, table.stopped_before):
                return Commit.NOT_BEGUN
            if not _fits(line, table.before):
                break
    return Commit.NOT_TOLD


def observed_in(end: ToolEnd, stages: Mapping[str, Stages] | None,
                command: Sequence[str]) -> Literal["no_write_seen", "nothing_told"]:
    """What was seen of the write where ``commit_of`` cannot tell. "no_write_seen" needs a table
    for *command* and the whole output of the tool."""
    table = _table_of(stages, command)
    all_read = isinstance(end, Ended) or (
        isinstance(end, CutShort) and end.gone and end.by != "app error")
    if table is None or not all_read or any(_fits(line, table.writing) for line in _lines(end)):
        return "nothing_told"
    return "no_write_seen"
