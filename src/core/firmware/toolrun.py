"""Start a tool, say how its run ended, and read from its lines whether its write had begun.

``run_write`` is the door for a tool that writes a board. It reads the digest of each file right
before the start and again after the end. On Windows it holds the files open from before the first
digest until the tool was seen gone, and meanwhile no process can write, rename or delete them. On
POSIX there is no hold: the files lie in a folder that only the app's user can enter, and a process
of the same user is not kept out. The hold keeps the files and not each folder above them: a
junction further up can be pointed elsewhere, and the tool then reads another file. The digests are
looks before and after. A file or a junction that was changed and put back between them is not seen,
and what the tool read is not proven.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from io import FileIO
from pathlib import Path
from typing import Literal

from src.core import admission, flash_core, tool_process
from src.core.firmware.backend import Commit, Stages
from src.security.win_acl import Protection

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
    #: The roles of the files that had another digest after the end, could not be read then, or were
    #: no longer what their path leads to. The tool may have ended with 0 all the same.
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
    end = _run(command, on_line, name=name, silence=silence, echo=echo, env=env, whole=whole)
    _tell_exit(on_line, end)
    return end


def run_write(admitted: admission.Admitted, port: str, on_line: Line, *, name: str,
              silence: float, echo: str = "", env: Mapping[str, str] | None = None,
              whole: float | None = None) -> ToolEnd:
    """Start the tool that the pass *admitted* is for, to write the board on *port*. The rest is
    as ``run_tool`` takes it. Where a file or its folder is not as it was checked, no tool is
    started and the mark in the pass is still good.

    Raises, with nothing started:
        NotAdmitted: *admitted* is no pass for this write now.
        StaleMark: the mark in the pass is spent, or its work has ended.
        TargetChanged: the board is another one than before.
    """
    entry = admission.enter(admitted, admission.Door.TOOL, port)
    held: dict[str, FileIO] = {}
    may_run = False
    try:
        if entry.files:
            _look_at(entry.folder, entry.files)
            _compare(entry.files, held)
        may_run = True
        end = _run(tool_process.Command(entry.argv, entry.mark), on_line, name=name,
                   silence=silence, echo=echo, env=env, whole=whole)
        may_run = isinstance(end, NotSeenGone) or isinstance(end, CutShort) and not end.gone
        # Only now: where an interrupt comes with this line, the files are closed all the same.
        _tell_exit(on_line, end)
        if isinstance(end, Ended | CutShort | NotSeenGone):
            end = replace(end, changed=_changed(entry.files, held))
        return end
    except _NotAsChecked as refused:
        return NotStarted(str(refused))
    except (tool_process.TargetChanged, tool_process.StaleMark):
        may_run = False
        raise
    finally:
        if may_run:
            _still_held.extend(held.values())
        else:
            for file in held.values():
                file.close()


#: The files of the runs that were not seen gone. What is left of such a tool may still read them,
#: so they stay open until the app ends.
_still_held: list[FileIO] = []


class _NotAsChecked(Exception):
    """The files of a write are not as they were checked. Its words are for the person."""


_NOT_CLOSED = ("The folder with the files for this write is not closed to other accounts on this "
               "computer.")
_NOT_CHECKED = "The folder for this write holds a file the app did not check."
_NOT_SEEN = "The app could not check the folder with the files for this write."


def _closed_to_others(mode: int, owner: int, user: int) -> bool:
    """Whether what has *mode* and belongs to *owner* is a folder that only *user* can enter."""
    return stat.S_ISDIR(mode) and owner == user and not mode & 0o077


def _look_at(folder: object, files: Mapping[str, admission.Staged]) -> None:
    """Hold *folder* to be closed to others, and to have all of *files* in it and no other file: a
    tool that is handed the folder reads whatever is there."""
    if not isinstance(folder, Protection):
        raise _NotAsChecked(_NOT_CLOSED)
    try:
        if os.name == "nt":
            closed = folder.applied
        else:
            # A Protection says nothing of a folder there, and the mode does.
            found = os.lstat(folder.path)
            closed = _closed_to_others(found.st_mode, found.st_uid, os.geteuid())
        if not closed:
            raise _NotAsChecked(_NOT_CLOSED)
        top = Path(os.path.abspath(folder.path))
        checked = [Path(os.path.abspath(staged.path)) for staged in files.values()]
        if not all(path.is_relative_to(top) for path in checked):
            raise _NotAsChecked(_NOT_SEEN)
        for found in _files_under(top):
            if not any(_is_the_file(found, path) for path in checked):
                raise _NotAsChecked(_NOT_CHECKED)
    except OSError as error:
        log.warning("the folder of a write could not be looked at", exc_info=True)
        raise _NotAsChecked(_NOT_SEEN) from error


def _is_the_file(found: Path, checked: Path) -> bool:
    """Whether both paths name one file. On Windows two that compare as equal can be two files: a
    folder can tell case apart, and Path folds signs that the file system keeps apart."""
    return found == checked and os.path.samestat(os.lstat(found), os.lstat(checked))


def _files_under(folder: Path) -> Iterator[Path]:
    """Each file in *folder* and below it, and each link to a folder, since a tool can read what
    is behind it."""
    def refuse(error: OSError) -> None:
        raise error

    for place, folders, names in os.walk(folder, onerror=refuse):
        yield from (Path(place, name) for name in names)
        for path in (Path(place, name) for name in folders):
            if path.is_symlink() or path.is_junction():
                yield path


def _compare(files: Mapping[str, admission.Staged], held: dict[str, FileIO]) -> None:
    """Open each of *files* on Windows, into *held*, and hold its digest to the one it was checked
    with."""
    role = ""
    try:
        if os.name == "nt":
            for role, staged in files.items():
                held[role] = _opened(staged.path)
        for role, staged in files.items():
            if _digest(staged.path, held.get(role)) != staged.sha256:
                raise _NotAsChecked(f"The {role} file for this write changed after it was checked.")
    except OSError as error:
        log.warning("the %s file of a write could not be held or read", role, exc_info=True)
        raise _NotAsChecked(f"The app could not keep the {role} file for this write from being "
                            "changed.") from error


def _changed(files: Mapping[str, admission.Staged], held: Mapping[str, FileIO]) -> tuple[str, ...]:
    """The roles of *files* that have another digest now, or cannot be read, or whose path leads to
    another file than the one that is held."""
    changed = []
    for role, staged in files.items():
        file = held.get(role)
        try:
            same = _digest(staged.path, file) == staged.sha256 and (
                file is None
                or os.path.samestat(os.fstat(file.fileno()), os.stat(staged.path)))
        except OSError:
            log.warning("the %s file of a write could not be read after it", role, exc_info=True)
            same = False
        if not same:
            changed.append(role)
    return tuple(changed)


def _digest(path: str, held: FileIO | None) -> str:
    if held is None:
        with _opened(path) as file:
            return hashlib.file_digest(file, "sha256").hexdigest()
    held.seek(0)
    return hashlib.file_digest(held, "sha256").hexdigest()


def _opened(path: str) -> FileIO:
    """The file at *path*, to read. A pipe or a device there is refused, since a read to its end may
    never return."""
    file = open(path, "rb", buffering=0,
                opener=_opened_on_windows if os.name == "nt" else _opened_on_posix)
    if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
        return file
    file.close()
    raise OSError("What lies in the place of the file is no plain file.")


def _opened_on_posix(path: str, _flags: int) -> int:
    """A descriptor to read *path*, for ``open``. No link put at the path is followed, and a pipe
    there is not waited for."""
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)


#: CreateFileW's share mode that lets others read the file and neither write, rename nor delete it
#: while it is open here, and its flag to open a link itself and follow none (winnt.h, WinBase.h).
_SHARE_READ, _OPEN_REPARSE_POINT = 0x1, 0x00200000


def _opened_on_windows(path: str, _flags: int) -> int:
    """A descriptor to read *path*, for ``open``, that keeps every other process from changing the
    file while it is open. The handle is the descriptor's once it is made."""
    import _winapi
    import msvcrt
    handle = _winapi.CreateFile(path, _winapi.GENERIC_READ, _SHARE_READ, 0, _winapi.OPEN_EXISTING,
                                _OPEN_REPARSE_POINT, 0)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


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
    return Ended(code, said) if gone else NotSeenGone(code, said)


def _tell_exit(on_line: Line, end: ToolEnd) -> None:
    if isinstance(end, Ended):
        _tell(on_line, f"[exit {end.code}]")


def _tell(on_line: Line, line: str) -> None:
    """Hand on a line about a run that is over. An error of the caller changes nothing of it."""
    try:
        on_line(line)
    except Exception:
        log.exception("the last line of a run could not be handed on")


#: How much of a line is held against a pattern. One with nested repeats can take minutes on a
#: long line. The rest may tell of a write, so a longer line never shows that none came.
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


def _read_whole(line: str) -> bool:
    return len(line) <= _READ_OF_A_LINE


def _fits(line: str, patterns: tuple[str, ...]) -> bool:
    return any(re.fullmatch(pattern, line[:_READ_OF_A_LINE]) for pattern in patterns)


def commit_of(end: ToolEnd, stages: Mapping[str, Stages] | None,
              command: Sequence[str]) -> Commit:
    """Whether the write of *command* had begun when its run ended so. *stages* are the tables of
    the version of the tool that ran, by command.

    A line that tells of a write counts in every kind of end. That no such line came proves
    nothing. Only a tool that ended by itself, was seen gone and said that it stopped before its
    write shows that none had begun, and only where the table knows every line it printed, those
    after the stop too: a line it does not know may tell of a write."""
    if isinstance(end, NotStarted | StoppedBeforeStart):
        return Commit.NOT_BEGUN
    table = _table_of(stages, command)
    if table is None:
        return Commit.NOT_TOLD
    lines = _lines(end)
    if any(_fits(line, table.writing) for line in lines):
        return Commit.BEGUN
    if (isinstance(end, Ended) and any(_fits(line, table.stopped_before) for line in lines)
            and all(_read_whole(line) and _fits(line, table.before + table.stopped_before)
                    for line in lines)):
        return Commit.NOT_BEGUN
    return Commit.NOT_TOLD


def observed_in(end: ToolEnd, stages: Mapping[str, Stages] | None,
                command: Sequence[str]) -> Literal["no_write_seen", "nothing_told"]:
    """What was seen of the write where ``commit_of`` cannot tell. "no_write_seen" needs a table
    for *command* and the whole output of the tool, each line read to its end."""
    table = _table_of(stages, command)
    all_came = isinstance(end, Ended) or (
        isinstance(end, CutShort) and end.gone and end.by != "app error")
    if table is None or not all_came:
        return "nothing_told"
    if any(not _read_whole(line) or _fits(line, table.writing) for line in _lines(end)):
        return "nothing_told"
    return "no_write_seen"
