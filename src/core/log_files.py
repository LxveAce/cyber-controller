"""The app's log files. None is deleted by the app.

The log is written to one file. When that file is full it is set aside under its name with a
number after it, one more than the highest there, and a new file is begun. No other file is
renamed and none is removed. When there are as many files as are kept, the last of them takes
one line that says so, and nothing more is written to a file until a person deletes one. The
other handlers of the log, the console and the ring of recent lines, go on. Once a file is
deleted, the next line sets the full file aside and the log goes on, with a line that says how
many lines were not written.
"""
from __future__ import annotations

import logging
import os
import re
import stat
from contextlib import nullcontext
from datetime import datetime
from typing import List, NamedTuple, Optional

from src.core import diagnostics, kept_files
from src.core.storage import paths

#: How large a file of the log grows before it is set aside.
FILE_BYTES = 1024 * 1024
#: How many files of the log are kept, the one being written among them.
FILES = 32
#: The file the app writes its log to, in its log folder, unless it was started with another.
NAME = "cyber-controller.log"

_MIB = 1024 * 1024
#: No file of the log has a longer name: Windows and Linux give no file a longer one, and the app
#: never counts its files to a number of 234 digits. A longer name is no file of the log, and
#: its digits are never read as a number.
_LONGEST_NAME = 255


def full_words(files: int, file_bytes: int) -> str:
    """What the log says when *files* files of *file_bytes* each are full."""
    size = f"{file_bytes // _MIB} MiB" if file_bytes % _MIB == 0 else f"{file_bytes} bytes"
    return (f"The log file is full: {files} files of {size} are kept. Nothing more is written "
            "to a file until one is deleted.")


def _not_written_words(count: int, failed: bool, uncertain: bool) -> str:
    if uncertain:
        lines = "1 line may" if count == 1 else f"{count} lines may"
        return f"{lines} not have been written to a file."
    lines = "1 line was" if count == 1 else f"{count} lines were"
    return f"{lines} not written to a file{'' if failed else ' while the log was full'}."


def _number(name: str, base: str) -> Optional[int]:
    """The number of the file *name* when it is a full file set aside from *base*, else None."""
    stem, ending = os.path.splitext(base)
    found = re.fullmatch(re.escape(stem) + "-([0-9]+)" + re.escape(ending), name)
    return int(found.group(1)) if found else None


def _is_of(name: str, base: str) -> bool:
    """True for the name of a file of the log written to *base*: the file itself, one set aside
    from it, or one an earlier version of the app set aside as *base* with ``.1`` to ``.3``
    after it."""
    if len(name) > _LONGEST_NAME:
        return False
    return (name == base or _number(name, base) is not None
            or re.fullmatch(re.escape(base) + r"\.[0-9]+", name) is not None)


def plain_file(path: str) -> bool:
    """True for a file that is no folder and no link."""
    return os.path.isfile(path) and not os.path.islink(path)


class KeptLogHandler(logging.FileHandler):
    """Write the log to *filename*. A file that would pass *file_bytes* with the next line is
    set aside, and a new one is begun, while fewer than *files* files are there. A file that
    holds nothing yet takes any line.

    ``full`` is True while no file takes a line. ``not_written`` counts lines refused by a full
    log and lines that may not have reached a file after a write error."""

    def __init__(self, filename: str, file_bytes: int, files: int,
                 encoding: Optional[str] = None):
        super().__init__(filename, mode="a", encoding=encoding)
        self.file_bytes, self.files = file_bytes, files
        self.full = self.stream.tell() >= file_bytes and self._at_limit(self._names())
        self.not_written = 0
        self._failed = False
        self._uncertain = False

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record) + self.terminator
            if self.stream is None:
                self.stream = self._open()
            if not self._room_for(text):
                if not self.full:
                    self._put(self._said(full_words(self.files, self.file_bytes)))
                    self.full = True
                self.not_written += 1
                return
            self.full = False
            if self.not_written:
                self._put(self._said(_not_written_words(
                    self.not_written, self._failed, self._uncertain)))
                self.not_written, self._failed, self._uncertain = 0, False, False
            self._put(text)
        except Exception as error:
            self.not_written += 1
            self._failed = True
            # At the limit of the stack the report of the error fails the same way, and would
            # raise into the caller of logging.
            if not isinstance(error, RecursionError):
                self.handleError(record)

    def still_full(self) -> bool:
        """Whether no file takes a line now. ``full`` changes only with the next line, so a file
        deleted since then makes room already. A folder the system will not list leaves it
        as the last line found it."""
        try:
            return self.full and self._at_limit(self._names())
        except OSError:
            return self.full

    def _said(self, words: str) -> str:
        return self.format(logging.LogRecord(__name__, logging.WARNING, __file__, 0, words,
                                             None, None)) + self.terminator

    def _put(self, text: str) -> None:
        try:
            self.stream.write(text)
            self.flush()
        except Exception:
            self._uncertain = True
            raise

    def _room_for(self, text: str) -> bool:
        """Whether *text* is written, after the full file was set aside when it has to be."""
        size = self.stream.tell()
        if not self.full and (not size or size + len(text) <= self.file_bytes):
            return True
        names = self._names()
        if self._at_limit(names):
            return False
        self._set_aside(names)
        return True

    def _names(self) -> List[str]:
        """Every name of the log in its folder, a folder's and a link's among them, so that a
        file set aside passes over their numbers."""
        folder, base = os.path.split(self.baseFilename)
        return [name for name in os.listdir(folder) if _is_of(name, base)]

    def _at_limit(self, names: List[str]) -> bool:
        """Whether as many of *names* as are kept are files: the ones a person sees in the list
        and can delete."""
        folder = os.path.dirname(self.baseFilename)
        return sum(plain_file(os.path.join(folder, name)) for name in names) >= self.files

    def _set_aside(self, names: List[str]) -> None:
        folder, base = os.path.split(self.baseFilename)
        stem, ending = os.path.splitext(base)
        highest = max((n for n in (_number(name, base) for name in names) if n is not None),
                      default=0)
        self.stream.close()
        self.stream = None
        for number in range(highest + 1, highest + 1 + self.files):
            aside = os.path.join(folder, f"{stem}-{number}{ending}")
            # The name is taken only while nothing has it, so another run of the app that saw the
            # same highest number takes the next one, and no file is ever replaced.
            try:
                open(aside, "x").close()
            except FileExistsError:
                continue
            try:
                os.replace(self.baseFilename, aside)
            except OSError:
                # Another program holds the file: the lines go on in it, and the next tries again.
                os.remove(aside)
            break
        self.stream = self._open()


def folder() -> str:
    return str(paths.dir("logs"))


def writing() -> Optional[KeptLogHandler]:
    """The handler the app writes its log with, or None when it writes to no file."""
    found = [h for h in logging.getLogger().handlers if isinstance(h, KeptLogHandler)]
    return found[-1] if found else None


def _writes_to(handler: Optional[KeptLogHandler], path: str) -> bool:
    """True when *handler* writes to the file at *path*. The system says whether two names are
    one file, so the file is known however it was named at the start: in other letters, through
    a linked folder, or with a prefix."""
    try:
        return handler is not None and os.path.samefile(handler.baseFilename, path)
    except OSError:
        return False


def writes_here(handler: Optional[KeptLogHandler]) -> bool:
    """True when *handler* writes to the app's own file in the app's own folder."""
    return _writes_to(handler, os.path.join(folder(), NAME))


_FAULT_BYTES = 64 * 1024
_FAULT_LIMIT = 20
_FAULT_LINE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2},[0-9]{3})  "
    r"(ERROR   |WARNING )  ([\w.-]+)  (.*)"
)


class _Fault(NamedTuple):
    """Only the fixed prefix is safe to show in Home. Details can name local files or modules."""

    stage: str
    prefix: str
    detail: str = ""

    @property
    def message(self) -> str:
        return self.prefix + self.detail


LAUNCH_ERRORS = {
    "bootstrap": _Fault("startup", "Cyber Controller could not start"),
    "unknown_ui": _Fault("startup", "Unknown UI backend: ", "%s"),
    "fatal_ui": _Fault("startup", "Fatal error in UI"),
    "pywebview": _Fault("desktop", "The selected pywebview shell could not start;",
                        " run --ui web."),
    "qt_import": _Fault("desktop", "Qt desktop UI startup import failed (", "module: %s)"),
    "browser_import": _Fault("browser", "Browser UI startup import failed (", "module: %s)"),
}

LAUNCH_WARNINGS: dict[str, _Fault] = {
    "launcher_dialog": _Fault("startup", "Launcher dialog unavailable;", " defaulting to --ui web"),
    "webview_not_started": _Fault("desktop", "The system-webview shell did not start (", "rc=%s)"),
    "webview_failed": _Fault("desktop", "The system-webview shell failed (", "%s)."),
    "qt_window_failed": _Fault("desktop", "The Qt desktop window failed (", "%s)."),
    "no_window_shell": _Fault("desktop", "No native desktop window shell available;",
                              " falling back to the browser UI."),
    "browser_not_opened": _Fault("browser", "Browser did not open (", "%s).%s"),
    "shutdown_interrupted": _Fault("shutdown", "Shutdown interrupted; cleanup may be incomplete."),
}

_FAULT_MESSAGES = {
    ("cyber-controller", "ERROR"): LAUNCH_ERRORS.values(),
    ("cyber-controller", "WARNING"): LAUNCH_WARNINGS.values(),
    ("src.ui.web.desktop", "ERROR"): (
        _Fault("desktop", "pywebview is not installed "),
        _Fault("desktop", "Web server did not come up on 127.0.0.1:"),
    ),
    ("src.ui.web.desktop_qt", "ERROR"): (
        _Fault("desktop", "PyQtWebEngine is not installed "),
        _Fault("desktop", "Web server did not come up on 127.0.0.1:"),
    ),
    ("src.ui.web.server_lifecycle", "ERROR"): (
        _Fault("desktop", "Desktop web server stopped unexpectedly"),
    ),
}


def launcher_faults() -> list[dict]:
    """Times and stages only, from complete lines at the end of the app's own log."""
    return [{"at": row["at"], "stage": row["stage"]} for row in launcher_events() or ()]


def launcher_events() -> list[dict] | None:
    """Only trusted message prefixes leave the log. None means it could not be read."""
    path = os.path.join(folder(), NAME)
    try:
        if diagnostics._by_name(path) or diagnostics._not_plain(os.lstat(path)):
            return None
        writer = writing()
        with (writer.lock if writer else nullcontext()), open(
            path, "rb", buffering=0, opener=diagnostics._opened
        ) as file:
            if diagnostics._not_plain(os.fstat(file.fileno())):
                return None
            end = file.seek(0, os.SEEK_END)
            start = max(0, end - _FAULT_BYTES)
            file.seek(start)
            data = file.read(end - start)
        if start:
            data = data.partition(b"\n")[2]
        lines = data.rpartition(b"\n")[0].decode("utf-8").split("\n")
        faults = []
        for line in lines:
            match = _FAULT_LINE.fullmatch(line)
            if not match:
                continue
            stamp, level, logger, message = match.groups()
            for fault in _FAULT_MESSAGES.get((logger, level.rstrip()), ()):
                if message.startswith(fault.prefix):
                    at = datetime.fromisoformat(stamp).timestamp()
                    if at > 0:
                        faults.append({"at": at, "stage": fault.stage,
                                       "error": fault.prefix.rstrip(" (;:")})
                    break
    except (OSError, ValueError, OverflowError):
        return None
    return sorted(faults, key=lambda row: row["at"], reverse=True)[:_FAULT_LIMIT]


def known() -> List[dict]:
    """Every file of the log in the app's log folder, the newest first: its name, its size, when
    it was last written, and whether the app writes to it now. No path is given. A file that is
    deleted while the list is made is left out of it, and a folder the system will not list, or
    that is not there, lists nothing."""
    here = folder()
    try:
        names = os.listdir(here)
    except OSError:
        return []
    handler = writing()
    found = []
    for name in names:
        path = os.path.join(here, name)
        if not _is_of(name, NAME) or os.path.islink(path):
            continue
        try:
            there = os.stat(path)
        except OSError:
            continue
        if stat.S_ISREG(there.st_mode):
            found.append((there.st_mtime, name, {
                "name": name, "size": there.st_size, "written": int(there.st_mtime),
                "current": _writes_to(handler, path)}))
    return [row for _, _, row in sorted(found, key=lambda each: each[:2], reverse=True)]


def delete(name: str) -> bool:
    """Remove the file of the log called *name* from the app's log folder. False when the folder
    has no such file.

    A name is that of a file of the log and nothing else, and the system is asked nothing about
    any other: no folder or drive is in it, no colon, and no name a device has. A link is no
    file of the log. Raises ``NotDeleted`` for the file the app writes to now, and with the
    system's words when the system does not let the file go."""
    if not _is_of(name, NAME):
        return False
    path = os.path.join(folder(), name)
    if not plain_file(path):
        return False
    if _writes_to(writing(), path):
        raise kept_files.NotDeleted(
            f"{name} is the file the app is writing now, so it is not deleted.")
    return kept_files.remove_file(path, name)
