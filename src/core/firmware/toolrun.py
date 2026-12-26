"""How the run of a tool ended, and what its lines tell of the write it was started for."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from src.core.firmware.backend import Commit, Stages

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
