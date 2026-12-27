"""Start a tool, say how its run ended, and read from its lines whether its write had begun.

``run_write`` is the door for a tool that writes a board. It reads the digest of each file right
before the start and again after the end. On Windows it holds the files open from before the first
digest until the tool was seen gone, and meanwhile no process can write, rename or delete them. On
POSIX there is no hold: the files lie in a folder that only the app's user can enter, and a process
of the same user is not kept out. The hold keeps the files and not each folder above them: a
junction further up can be pointed elsewhere, and the tool then reads another file. A tool that is
handed a folder reads whatever is there, so what lies in it is counted, last right before the start
and again after the end. The digests and the counts are looks before and after. What was changed or
added and put back between them is not seen, and what the tool read is not proven.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from io import FileIO
from pathlib import Path
from typing import Literal

from src.core import admission, flash_core, tool_process
from src.core.firmware.backend import Commit, Stages
from src.core.tool_process import RawLine
from src.security.win_acl import Protection

log = logging.getLogger(__name__)

# Keep a URL together, including a path in its query. A directory starts at a
# filesystem root, never at the slash inside a word or fraction.
_DIRECTORY = re.compile(
    r"""(?P<url>\b[A-Za-z][\w+.-]*://[^\s'"]+)"""
    r"""|(?<![\w:/\\])(?:[A-Za-z]:)?\\[^'"\r\n:/]*\\"""
    r"""|(?<![\w:/\\])(?:[A-Za-z]:)?/[^'"\r\n:]*/"""
)


def _short_paths(record: logging.LogRecord) -> bool:
    """Shorten the rendered traceback, including filenames quoted by OSError and its causes."""
    if record.exc_info:
        text = logging.Formatter().formatException(record.exc_info)
        record.exc_text = _DIRECTORY.sub(r"\g<url>", text)
    return True


log.addFilter(_short_paths)

Line = Callable[[str], object]
CutBy = Literal["silent", "cancelled", "timed out", "output held", "app error"]

#: Stands for what a tool may have printed and nobody read. No proof gets past it.
_UNREAD = RawLine("", whole=False)


def _printed() -> tuple[RawLine, ...]:
    """The field of an end for the lines as the tool printed them. ``commit_of`` and
    ``observed_in`` read these, and a check of the output does where a line proves something. They
    can hold a whole path, so they are never shown, logged or kept. ``said`` is for that."""
    return field(default=(_UNREAD,), repr=False, compare=False)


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
    #: The lines the tool printed as a person gets them, with names in place of paths, without the
    #: codes for a terminal, and nothing the app said.
    said: tuple[str, ...]
    #: The roles of the files that had another digest after the end or were no longer what their
    #: path leads to, and "folder" where their folder held a file the app had not checked. The tool
    #: may have ended with 0 all the same.
    changed: tuple[str, ...] = ()
    #: Whether a file or the folder could not be looked at after the end.
    unsure: bool = False
    printed: tuple[RawLine, ...] = _printed()
    stopped_child: bool = False


@dataclass(frozen=True, slots=True)
class CutShort:
    """The app asked the tool to end, or what the tool had started."""

    by: CutBy
    said: tuple[str, ...]
    #: Whether the tool and all it started were seen gone.
    gone: bool
    changed: tuple[str, ...] = ()
    unsure: bool = False
    printed: tuple[RawLine, ...] = _printed()


@dataclass(frozen=True, slots=True)
class NotSeenGone:
    """The tool ended by itself, and something of it was not seen to end."""

    code: int
    said: tuple[str, ...]
    changed: tuple[str, ...] = ()
    unsure: bool = False
    printed: tuple[RawLine, ...] = _printed()


ToolEnd = NotStarted | StoppedBeforeStart | Ended | CutShort | NotSeenGone

#: How the runner answers for a tool that the app asked to end, and None for no answer. They are
#: numbers that a tool can end with by itself, so an answer has to be one of these and not equal to
#: one.
_CUTS: tuple[tuple[tool_process.Cut | None, CutBy], ...] = (
    (tool_process.SILENT, "silent"), (tool_process.CANCELLED, "cancelled"),
    (tool_process.TIMED_OUT, "timed out"), (tool_process.OUTPUT_HELD, "output held"),
    (None, "app error"))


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
    end = _run(command, on_line, tool_process.Seen(), name=name, silence=silence, echo=echo,
               env=env, whole=whole)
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
    seen = tool_process.Seen()

    def look() -> None:
        if entry.files:
            _look_at(entry.folder, entry.files)

    try:
        look()
        _compare(entry.files, held)
        end = _run(tool_process.Command(entry.argv, entry.mark), on_line, seen, name=name,
                   silence=silence, echo=echo, env=env, whole=whole, at_the_start=look)
        _tell_exit(on_line, end)
        if isinstance(end, Ended | CutShort | NotSeenGone):
            changed, unsure = _changed(entry.folder, entry.files, held)
            end = replace(end, changed=changed, unsure=unsure)
        return end
    except _NotAsChecked as refused:
        return NotStarted(str(refused))
    finally:
        try:
            _let_go(held.values(), seen)
        except BaseException:
            _let_go(held.values(), seen)
            raise


#: The files of the runs that were not seen gone. What is left of such a tool may still read them,
#: so they stay open until it is seen gone, or else until the app ends.
_still_held: list[FileIO] = []


def _let_go(files: Iterable[FileIO], seen: tool_process.Seen) -> None:
    """Close *files* once nothing is left of the run that *seen* is of, which can be now."""
    files = tuple(files)

    def close() -> None:
        for file in files:
            file.close()
        _still_held[:] = [file for file in _still_held if not file.closed]

    if seen.gone:
        close()
    else:
        _still_held.extend(file for file in files if file not in _still_held)
        if seen.left is not None:
            seen.left.once_gone(close)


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
        if not all(Path(os.path.abspath(staged.path)).is_relative_to(top)
                   for staged in files.values()):
            raise _NotAsChecked(_NOT_SEEN)
        if _holds_another(folder, files):
            raise _NotAsChecked(_NOT_CHECKED)
    except OSError as error:
        log.warning("the folder of a write could not be looked at", exc_info=True)
        raise _NotAsChecked(_NOT_SEEN) from error


def _holds_another(folder: Protection, files: Mapping[str, admission.Staged]) -> bool:
    """Whether *folder* holds a file that is none of *files*."""
    checked = [Path(os.path.abspath(staged.path)) for staged in files.values()]
    return not all(any(_is_the_file(found, path) for path in checked)
                   for found in _files_under(Path(os.path.abspath(folder.path))))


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


def _changed(folder: object, files: Mapping[str, admission.Staged],
             held: Mapping[str, FileIO]) -> tuple[tuple[str, ...], bool]:
    """The roles of *files* that have another digest now, or whose path leads to another file than
    the one that is held, and "folder" where *folder* holds one more. And whether any of it could
    not be looked at: what that was is not known, so it is not said to have changed."""
    def same(role: str) -> bool:
        file = held.get(role)
        return _digest(files[role].path, file) == files[role].sha256 and (
            file is None
            or os.path.samestat(os.fstat(file.fileno()), os.stat(files[role].path)))

    looks = {role: partial(same, role) for role in files}
    if files:
        looks["folder"] = lambda: not _holds_another(folder, files)
    changed, unsure = [], False
    for what, unchanged in looks.items():
        try:
            if not unchanged():
                changed.append(what)
        except OSError:
            log.warning("the %s of a write could not be looked at after it", what, exc_info=True)
            unsure = True
    return tuple(changed), unsure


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


def _run(command: tool_process.Command, on_line: Line, seen: tool_process.Seen, *, name: str,
         silence: float, echo: str, env: Mapping[str, str] | None, whole: float | None,
         at_the_start: Callable[[], object] = lambda: None) -> ToolEnd:
    """*seen* is filled as the run goes. *at_the_start* is called last before the tool is started,
    and what it raises is raised on."""
    said: list[str] = []

    def heard(line: str) -> None:
        of_the_app = isinstance(line, (tool_process.CommandEcho, tool_process.RunnerNotice))
        line = (type(line) if of_the_app else str)(flash_core._plain(line))
        if not of_the_app:
            said.append(line)
        on_line(line)
        if isinstance(line, tool_process.CommandEcho):
            at_the_start()

    try:
        code = tool_process.run(command, heard, echo=echo or "$ " + " ".join(command), name=name,
                                silence=silence, env=env, whole=whole, seen=seen)
    except Exception as error:
        # Once a tool was started these can only come from on_line, and would say that none was.
        if not seen.started and isinstance(error, (
                tool_process.TargetChanged, tool_process.StaleMark, _NotAsChecked)):
            raise
        code = seen.code
        log.exception("the run of %s met an error of the app", name)
        # Without the words of the error, which can name a file by its whole path.
        _tell(on_line, tool_process.RunnerNotice(
            f"[error] The app failed in the run of {name} ({type(error).__name__})."))

    if code is tool_process.NOT_STARTED:
        return NotStarted(f"The program {name} could not be started.")
    if not seen.started and code is tool_process.CANCELLED:
        return StoppedBeforeStart()
    if not seen.started and code is None:
        return NotStarted(f"The app failed before it started {name}.")
    printed = tuple(RawLine(flash_core._plain(line.text), line.whole) for line in seen.lines)
    lines = {"said": tuple(said), "printed": printed if seen.all_read else (*printed, _UNREAD)}
    if seen.stopped_child and seen.gone and code is tool_process.OUTPUT_HELD:
        _tell(on_line, tool_process.RunnerNotice("[note] The app stopped a program the tool started."))
    for cut, by in _CUTS:
        if code is cut:
            return CutShort(by, gone=seen.gone, **lines)
    if not seen.gone:
        return NotSeenGone(code, **lines)
    return Ended(code, stopped_child=seen.stopped_child, **lines)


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


def tells_of_writes(stages: Mapping[str, Stages] | None, command: Sequence[str]) -> bool:
    """Whether *stages* names a line that *command* prints as it writes."""
    table = _table_of(stages, command)
    return table is not None and bool(table.writing)


def _lines(end: Ended | CutShort | NotSeenGone) -> list[RawLine]:
    """The lines that tell something, or may have."""
    return [line for line in end.printed if line.text.strip() or not line.whole]


def _read_whole(line: RawLine) -> bool:
    return line.whole and len(line.text) <= _READ_OF_A_LINE


def _fits(line: RawLine, patterns: tuple[str, ...]) -> bool:
    return any(re.fullmatch(pattern, line.text[:_READ_OF_A_LINE]) for pattern in patterns)


def completed(end: Ended | CutShort, stages: Mapping[str, Stages] | None,
              command: Sequence[str]) -> bool:
    table = _table_of(stages, command)
    return table is not None and any(_read_whole(line) and _fits(line, table.completed)
                                     for line in _lines(end))


def commit_of(end: ToolEnd, stages: Mapping[str, Stages] | None,
              command: Sequence[str]) -> Commit:
    """Whether the write of *command* had begun when its run ended so. *stages* are the tables of
    the version of the tool that ran, by command.

    A line that tells of a write counts in every kind of end, also one that was cut off or could not
    be read to its last byte. Such a line shows nothing else. That no line of a write came proves
    nothing. Only a tool that ended by itself, was seen gone and said that it stopped before its
    write shows that none had begun, and only where the table knows every line it printed in its
    place: up to the first stop one from before the write, and from there on one of a stop or one
    that comes after it. A line it does not know may tell of a write, and a line from before the
    write that comes after a stop shows a tool that went on. What reads like a stop can be the name
    of a file with a line end in it."""
    if isinstance(end, NotStarted | StoppedBeforeStart):
        return Commit.NOT_BEGUN
    table = _table_of(stages, command)
    if table is None:
        return Commit.NOT_TOLD
    lines = _lines(end)
    if any(_fits(line, table.writing) for line in lines):
        return Commit.BEGUN
    stop = next((at for at, line in enumerate(lines) if _fits(line, table.stopped_before)), None)
    if (isinstance(end, Ended) and not end.stopped_child and stop is not None
            and all(map(_read_whole, lines))
            and all(_fits(line, table.before) for line in lines[:stop])
            and all(_fits(line, table.stopped_before + table.after_stop)
                    for line in lines[stop:])):
        return Commit.NOT_BEGUN
    return Commit.NOT_TOLD


def observed_in(end: ToolEnd, stages: Mapping[str, Stages] | None,
                command: Sequence[str]) -> Literal["no_write_seen", "nothing_told"]:
    """What was seen of the write where ``commit_of`` cannot tell. "no_write_seen" needs a table
    for *command* and all that the tool printed up to its last look, each line read to its end. A
    tool that was not seen gone may have printed more since.

    Unlike there, the order of the lines counts for nothing: a line of a write is looked for in
    every place, after a stop as well, and to pass over any of them would be the less careful."""
    table = _table_of(stages, command)
    if table is None or isinstance(end, NotStarted | StoppedBeforeStart):
        return "nothing_told"
    if any(not _read_whole(line) or _fits(line, table.writing) for line in _lines(end)):
        return "nothing_told"
    return "no_write_seen"
