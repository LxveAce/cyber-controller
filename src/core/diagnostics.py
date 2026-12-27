"""In-app diagnostics: the app's log lines, and a report a person can read and then send.

A ring keeps the newest log records of this run. ``build_report`` makes a report once, from a
person's note, the facts a caller hands in and this run's log or the end of the log file, with
all it was handed taken through ``src.core.redaction`` and its own words as written: what a
person reads is the text that is saved.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import stat
import sys
import urllib.parse
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import BinaryIO

from src.core import host_platform, kept_files, redaction
from src.core.command_secrets import REMOVED, without_secrets
from src.core.report_preview import MAX_ALLOW, _render_scalar, build_preview
from src.version import __version__

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_ISSUE_BASE = "https://github.com/LxveAce/cyber-controller/issues/new"

_RING: "RingLogHandler | None" = None

# Werkzeug colours its lines for a terminal. Anywhere else the codes are noise.
_TERMINAL_COLOUR = re.compile(r"\x1b\[[0-9;]*m")
# The name of a Quartermaster node command, wherever it stands in a word: ``#HUB`` of
# ``cmd=#HUB,6,<key>*69``. A name is letters, and ends where they do.
_NODE_NAME = re.compile(r"#[A-Za-z]*")


class LogLineFormatter(logging.Formatter):
    """Mask each record before the console, file or ring handler receives its text."""

    def __init__(self, fmt: str, datefmt: str | None = None, *, colour: bool = False) -> None:
        super().__init__(fmt, datefmt)
        self._colour = colour
        self.run = redaction.SecretRun()

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        # The app's formats end with the message. A timestamp must never consume a
        # pending password, even when the message is empty.
        header = self.formatMessage(record)
        start = len(header) - len(record.message) if header.endswith(record.message) else 0
        prefix = _TERMINAL_COLOUR.sub("", rendered[:start])
        plain = _TERMINAL_COLOUR.sub("", rendered[start:])
        masked = self.run.log_text(plain)
        return rendered if self._colour and masked == plain else prefix + masked


def first_word(command: str) -> str:
    """What a log line at INFO says of a command sent to a board: the first word of what may be
    recorded of it. The rest may hold a target's values, a network's name among them.

    A command with no space in it has its password in that word, so the word is taken from the
    command as the activity log records it (``without_secrets``) and ends at the first thing
    taken out: ``AT+CWSAP="net",[removed]`` and ``psk=[removed]``. A Quartermaster node command
    (``#HUB,6,<key>``) is given by its name alone: a word with a ``#`` in it ends at the name
    after the ``#``, ``cmd=#HUB`` of ``cmd=#HUB,6,<key>``."""
    recorded, removed = without_secrets(command)
    word = next(iter(recorded.split(maxsplit=1)), "")
    if removed:
        # A field taken out may have held the space the word ended at, so nothing after the
        # first one is given.
        kept, cut, _after = word.partition(REMOVED)
        word = kept + cut
    named = _NODE_NAME.search(word)
    return word[:named.end()] if named else word


@dataclass(frozen=True)
class _TerminalLine:
    owner: object
    incarnation: int
    port: str
    text: str
    byte_size: int


@dataclass(frozen=True)
class _TerminalSource:
    incarnation: int
    port: str
    lines: tuple[str, ...]
    truncated: bool
    key_before_start: bool


#: The most terminal lines the ring keeps for a report, the newest, and the most bytes they may
#: have together.
TERMINAL_LINES = 500
TERMINAL_BYTES = 128 * 1024


class RingLogHandler(logging.Handler):
    """Recent log records and a bounded, source-tagged tail of terminal lines."""

    def __init__(self, capacity: int = 500, *, terminal_bytes: int = TERMINAL_BYTES) -> None:
        super().__init__()
        self.setFormatter(LogLineFormatter(_LOG_FORMAT))
        self._buf: deque[str] = deque(maxlen=capacity)
        self._terminal: deque[_TerminalLine] = deque()
        self._runs: dict[tuple[object, int], redaction.SecretRun] = {}
        self._terminal_bytes = terminal_bytes
        self._terminal_size = 0
        self._terminal_truncated = False
        self._terminal_excluded = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._buf.append(self.format(record))
        except Exception:  # noqa: BLE001 — a logging handler must never raise
            pass

    def records(self) -> list[str]:
        with self.lock:
            if isinstance(self.formatter, LogLineFormatter):
                return [self.formatter.run.mask_echoes(record) for record in self._buf]
            return list(self._buf)

    def terminal_line(self, owner: object, incarnation: int, port: str, line: str) -> None:
        """Keep a reader line with its app-owned identity, never inferred from its text."""
        size = len(line.encode("utf-8", "replace"))
        with self.lock:
            source = (owner, incarnation)
            if source not in self._runs:
                if len(self._runs) >= TERMINAL_LINES:
                    self._terminal_truncated = True
                    return
                self._runs[source] = redaction.SecretRun()
            run = self._runs[source]
            line = run.log_text(_TERMINAL_COLOUR.sub("", line))
            size = max(size, len(line.encode("utf-8", "replace")))
            if size > self._terminal_bytes:
                # The reader normally caps a line. A larger adapter result could have a
                # BEGIN anywhere in it, so omit it and guard every later retained source.
                self._terminal.clear()
                self._terminal_size = 0
                self._terminal_truncated = True
                self._terminal_excluded = 0
                return
            while self._terminal and (self._terminal_size + size > self._terminal_bytes
                                      or len(self._terminal) >= TERMINAL_LINES):
                self._terminal_size -= self._terminal.popleft().byte_size
                self._terminal_truncated = True
                if self._terminal_excluded:
                    self._terminal_excluded -= 1
            self._terminal.append(_TerminalLine(owner, incarnation, port, line, size))
            self._terminal_size += size

    def exclude_terminal_history(self) -> None:
        """Start future reports after the current serial lines, leaving the ring intact."""
        with self.lock:
            self._terminal_excluded = len(self._terminal)

    def terminal_sources(self) -> tuple[_TerminalSource, ...]:
        with self.lock:
            snapshot = []
            for line in self._terminal:
                run = self._runs[line.owner, line.incarnation]
                snapshot.append(replace(line, text=run.mask_echoes(line.text)))
            excluded = self._terminal_excluded
            truncated = self._terminal_truncated

        # A key can continue past the cutoff, even after an apparent end marker.
        guarded = set()
        groups: dict[tuple[object, int], tuple[str, list[str]]] = {}
        for index, line in enumerate(snapshot):
            source = (line.owner, line.incarnation)
            if index < excluded:
                text = _TERMINAL_COLOUR.sub("", line.text)
                if next(redaction._key_lines(text), None) is not None:
                    guarded.add(source)
                continue
            _, lines = groups.setdefault(source, (line.port, []))
            if source not in guarded:
                lines.append(line.text)
        return tuple(_TerminalSource(source[1], port, tuple(lines), truncated, source in guarded)
                     for source, (port, lines) in groups.items())

    def clear(self) -> None:
        with self.lock:
            self._buf.clear()
            if isinstance(self.formatter, LogLineFormatter):
                self.formatter.run = redaction.SecretRun()
            self._runs.clear()
            self._terminal.clear()
            self._terminal_size = 0
            self._terminal_truncated = False
            self._terminal_excluded = 0


def install_ring_handler(capacity: int = 500, level: int = logging.INFO) -> RingLogHandler:
    """Attach the process-wide ring handler to the root logger. Calling it again is safe, and puts
    the handler back if something took it off the root logger in the meantime."""
    global _RING
    if _RING is None:
        _RING = RingLogHandler(capacity)
        _RING.setLevel(level)
    root = logging.getLogger()
    if _RING not in root.handlers:
        root.addHandler(_RING)
    return _RING


def get_ring_handler() -> "RingLogHandler | None":
    return _RING


def redact(text: str) -> str:
    """*text* with what a report takes out taken out, of this computer's home folder, user
    name and computer name and of every pattern the redactor knows."""
    return redaction.redact(text, redaction.Known.here()).text


#: The most characters a person's note may have.
NOTE_MOST = 4000
#: The facts a report writes with their values. Any other fact handed in is only named.
REPORT_FACTS = ("app", "version", "platform", "python", "frozen", "ui", "renderer", "devices",
                "connected", "ports")
#: Each kind the redactor takes out (``src.core.redaction``, where each has its mark), in the
#: words a report says it in, for one and for more, in the order a report names them.
KIND_WORDS: dict[str, tuple[str, str]] = {
    "secret": ("secret", "secrets"),
    "private-key": ("private key", "private keys"),
    "github-token": ("GitHub token", "GitHub tokens"),
    "email": ("email address", "email addresses"),
    "user": ("user name", "user names"),
    "computer": ("computer name", "computer names"),
    "network-name": ("network name", "network names"),
    "device-name": ("device name or serial number", "device names or serial numbers"),
    "address": ("address", "addresses"),
    "mac": ("MAC address", "MAC addresses"),
    "place": ("place", "places"),
    "home": ("path in your home folder", "paths in your home folder"),
    "path": ("path outside your home folder", "paths outside your home folder"),
    "hash-line": ("Wi-Fi password hash", "Wi-Fi password hashes"),
    "port": ("port name", "port names"),
}
#: The most bytes a report's text may have. Over it, the oldest log records go first.
REPORT_MOST = 512 * 1024
#: The most log records a report holds, the newest.
LOG_RECORDS = 300
#: The most of the end of the log file a report reads, in bytes.
LOG_FILE_TAIL = 512 * 1024

#: The file the app logs to, and the handler that writes it.
_LOG_FILE: tuple[str, logging.Handler] | None = None


def note_log_file(path: str | os.PathLike, handler: logging.Handler) -> None:
    """Say which file the app logs to and which handler writes it, so that a report can read
    its end while the handler is held."""
    global _LOG_FILE
    _LOG_FILE = (os.path.abspath(path), handler)


@dataclass(frozen=True)
class Report:
    """A diagnostics report, made once. ``text`` is what a person reads and what is saved;
    ``sha256`` and ``size`` are of its UTF-8 bytes. ``removed`` counts what was taken out by
    kind, ``not_looked_for`` the values the app was told of and did not look for, by kind."""

    text: str
    sha256: str
    size: int
    removed: dict[str, int]
    not_looked_for: dict[str, int]
    logs: str
    made_at: datetime


def build_report(note: str, *, facts: dict, logs: str, known: redaction.Known,
                 now: datetime | None = None, not_listed: tuple[str, ...] = (),
                 passed_over: tuple[str, ...] = ()) -> Report:
    """The report of *note*, *facts* and the log *logs* names, with what *known* holds and the
    redactor finds taken out. It writes no file and sends nothing. A note longer than
    ``NOTE_MOST`` characters is refused with ``ValueError("too_long")``, and a *logs* that is
    not ``this_run``, ``log_file`` or ``none`` with ``ValueError("logs")``. *not_listed* names
    the kinds of ``KIND_WORDS`` the caller could not list, and the head says so of each.
    *passed_over* holds the kind of each value the caller held and did not hand over, and the
    head counts each with the values the redactor did not look for."""
    if len(note) > NOTE_MOST:
        raise ValueError("too_long")
    if logs not in _LOGS:
        raise ValueError("logs")
    return _built(note, _fact_lines(facts, REPORT_FACTS), logs, known, now, not_listed,
                  passed_over)


def _built(note: str, fact_lines: list[_FactLine], logs: str, known: redaction.Known,
           now: datetime | None, not_listed: tuple[str, ...],
           passed_over: tuple[str, ...]) -> Report:
    """``build_report`` with the facts in *fact_lines*, and a note of any length: one longer
    than ``NOTE_MOST`` is cut once the redactor has read it whole."""
    made_at = now or datetime.now(timezone.utc)
    unlisted = [f"The app could not list all of its {KIND_WORDS[kind][1]}, so some may not have "
                "been looked for." for kind in sorted(set(not_listed), key=list(KIND_WORDS).index)]
    handed = _Pass(known)
    top = ["## What happened", _note(note, handed), "", "## This computer and this app",
           *(own + (handed(_Source("this computer and this app", given)) if given else "")
             for own, given in fact_lines)]
    # What was not looked for is of *known* alone, and of what the caller passed over.
    not_looked_for = redaction.redact("", known).not_looked_for
    for kind in passed_over:
        not_looked_for[kind] = not_looked_for.get(kind, 0) + 1
    log = _LOGS[logs]()
    records = log.records if log else []
    sizes: list[int] = []
    cut = 0
    while True:
        on = handed.going_on()
        text = _written(made_at, top, log, cut, on, not_looked_for, unlisted)
        data = _utf8(text)
        over = len(data) - REPORT_MOST
        if over <= 0 or cut == len(records):
            break
        sizes = sizes or [len(_utf8(_redacted(record, known).text)) + 1 for record in records]
        cut += _oldest_to_cut(sizes[cut:], over)
    return Report(data.decode("utf-8"), hashlib.sha256(data).hexdigest(), len(data),
                  on.removed, not_looked_for, logs, made_at)


@dataclass(frozen=True)
class _Source:
    """One app-supplied report boundary with fixed words for its count."""

    name: str
    text: str
    truncated: bool = False


@dataclass
class _Pass:
    """The redactor's pass over what a report was handed, one part at a time: the note, the
    facts not of the report's own and the log's records. The report's own words stand as
    written: a known name that is one of them would tell the reader the name by its mark. A
    port keeps the number it was given where it was first seen, and ``removed`` counts every
    part, as ``key_lines_by_source`` counts the lines that lost something to a private key in
    each known section. ``cut_only`` names each section of the terminal that lost lines to a
    key only because its oldest lines were let go: no first line of a key is in what was kept."""

    known: redaction.Known
    ports: tuple[str, ...] = ()
    removed: dict[str, int] = field(default_factory=dict)
    key_lines_by_source: dict[str, int] = field(default_factory=dict)
    cut_only: set[str] = field(default_factory=set)

    def __call__(self, source: _Source) -> str:
        # A ring tail can begin inside a key. An app-owned BEGIN holds its first possible
        # continuation lines; its own mark and count are removed before the report is written.
        prefix = "-----BEGIN PRIVATE KEY-----\n" if source.truncated else ""
        done = _redacted(prefix + source.text, self.known, self.ports)
        if source.truncated:
            removed = dict(done.removed)
            removed["private-key"] -= 1
            if not removed["private-key"]:
                del removed["private-key"]
            done = replace(done, text=done.text[len("<key>"):], removed=removed,
                           key_lines=done.key_lines - 1)
            if done.key_lines and "private-key" not in removed:
                self.cut_only.add(source.name)
        self.ports = done.ports
        for kind, count in done.removed.items():
            self.removed[kind] = self.removed.get(kind, 0) + count
        if done.key_lines:
            self.key_lines_by_source[source.name] = (self.key_lines_by_source.get(source.name, 0)
                                                     + done.key_lines)
        return done.text

    def going_on(self) -> _Pass:
        """A pass that goes on from where this one is, which stays as it is."""
        return replace(self, removed=dict(self.removed),
                       key_lines_by_source=dict(self.key_lines_by_source),
                       cut_only=set(self.cut_only))


def _note(note: str, handed: _Pass) -> str:
    """*note* as the redactor leaves it, or the report's words for none. A note longer than
    ``NOTE_MOST`` characters is cut once the redactor has read it whole, so that it keeps no
    half of a value."""
    if not note.strip():
        return "(no description given)"
    text = handed(_Source("your description", note))
    return text[:NOTE_MOST] if len(note) > NOTE_MOST else text


def _utf8(text: str) -> bytes:
    """*text* as UTF-8, with ``?`` for a character UTF-8 cannot hold: half of a pair, sent alone
    in a note's JSON, or a byte a path was read with."""
    return text.encode("utf-8", "replace")


def _written(made_at: datetime, top: list[str], log: _Log | None, cut: int, handed: _Pass,
             not_looked_for: dict[str, int], unlisted: list[str]) -> str:
    """The text of a report whose log has lost its *cut* oldest records, which go through
    *handed* after the note and the facts of *top*. *unlisted* says in the head what the caller
    could not list."""
    body = list(top)
    if log:
        cut_said = [] if not cut else [
            f"The oldest {'record was' if cut == 1 else f'{cut} records were'} left out to keep "
            f"the report under {REPORT_MOST // 1024} KiB."]
        body += ["", f"## {log.heading}", *cut_said, *log.said]
        if kept := log.records[cut:]:
            body.append(handed(_Source("the " + log.heading.lower(), "\n".join(kept))))
        elif not (log.records or log.said):
            body.append("Nothing was logged.")
        for number, terminal in enumerate(log.terminal, 1):
            source = f"terminal source {number}"
            body += ["", f"## Terminal source {number}",
                     f"Port: {json.dumps(handed(_Source(source, terminal.port)))}",
                     f"Link session: {terminal.incarnation}"]
            if terminal.key_before_start:
                body.append("Output withheld because a private key may have begun in the "
                            "serial lines excluded from this report.")
            else:
                body.append(handed(_Source(source, "\n".join(terminal.lines), terminal.truncated)))
    head = ["Cyber Controller diagnostics report",
            f"Made {made_at:%Y-%m-%d %H:%M:%S} UTC by Cyber Controller {__version__}.",
            "The app has not sent this report anywhere. It leaves this computer only if you send "
            "it.",
            f"Taken out before you saw it: {_counted(handed.removed)}." if handed.removed
            else "Nothing that the app looked for was found." if not_looked_for
            else "Nothing private that the app knows of was found."]
    if handed.key_lines_by_source.keys() - handed.cut_only:
        head.append("After a private key begins, possible key-data lines and up to "
                    f"{redaction.KEY_REACH} lines "
                    "after each are withheld wherever they occur in that source.")
    for source, count in handed.key_lines_by_source.items():
        if source in handed.cut_only:
            head.append("The oldest terminal lines were let go to keep the report small, and a "
                        "private key may have begun in one of them. No first line of a private "
                        f"key is in what was kept of {source}, but possible key-data lines and "
                        f"up to {redaction.KEY_REACH} lines after each are withheld there as if "
                        "one had begun.")
        head.append("Possible private-key data was withheld from "
                    f"{count} {'line' if count == 1 else 'lines'} in {source}.")
    if handed.cut_only:
        head.append("To make a report without this, close Cyber Controller and open it again. "
                    f"It keeps the last {TERMINAL_LINES} terminal lines, up to "
                    f"{TERMINAL_BYTES // 1024} KiB, for a report, and withholds nothing for this "
                    "reason until it lets one go.")
    if not_looked_for:
        head.append("Not looked for, as shorter than three letters (four for a secret), not "
                    f"text, past the first {redaction.MOST_VALUES:,} values, or a part of an "
                    f"address that is looked for only whole: {_counted(not_looked_for)}.")
    head += unlisted
    head.append("The app cannot take out a name or a secret it was never told, written in a form "
                "it does not know. Read the report before you send it.")
    return "\n".join([*head, "", *body, ""])


def _redacted(text: str, known: redaction.Known,
              ports: tuple[str, ...] = ()) -> redaction.Redacted:
    # A colour code can stand between a name and what reads it, as in "\x1b[33mCOM9".
    return redaction.redact(_TERMINAL_COLOUR.sub("", text), known, ports=ports)


def _oldest_to_cut(sizes: list[int], over: int) -> int:
    """How many of the oldest records, of these *sizes*, make up *over* bytes, one at least.
    Each record was measured alone, so a text cut by this can still be a little over."""
    total = 0
    for count, size in enumerate(sizes, 1):
        total += size
        if total >= over:
            return count
    return len(sizes)


def _counted(counts: dict[str, int]) -> str:
    """*counts* by kind in words, in the order of ``KIND_WORDS``."""
    order = list(KIND_WORDS)
    return ", ".join(f"{counts[kind]} {KIND_WORDS[kind][counts[kind] > 1]}"
                     for kind in sorted(counts, key=order.index))


#: A line of a report's facts: the report's own words, written as they are, then the words it
#: was handed, which go through the redactor.
_FactLine = tuple[str, str]


def _fact_lines(facts: dict, allow: tuple[str, ...]) -> list[_FactLine]:
    """The facts on *allow* one a line, the report's own beneath the caller's, and the names of
    the others in one line with no value. A fact of ``REPORT_FACTS`` is the report's own words,
    its name and its value; any other was handed in."""
    own = {"app": "Cyber Controller", "version": __version__, "platform": host_platform.description(),
           "python": platform.python_version(), "frozen": bool(getattr(sys, "frozen", False))}
    preview = build_preview({**own, **facts}, allow=allow)
    lines: list[_FactLine] = []
    for name, value in preview["included"].items():
        line = f"{name}: {_render_scalar(value)}"
        lines.append((line, "") if name in REPORT_FACTS else ("", line))
    if preview["omitted"]:
        lines.append(("Not included: ", ", ".join(preview["omitted"])))
    return lines


@dataclass(frozen=True)
class _Log:
    """A report's log section: its heading, the sentences that open it, and its records, the
    oldest first."""

    heading: str
    said: tuple[str, ...]
    records: list[str]
    terminal: tuple[_TerminalSource, ...] = ()


def _this_run() -> _Log:
    handler = get_ring_handler()
    return _Log("Log of this run", (), handler.records()[-LOG_RECORDS:] if handler else [],
                handler.terminal_sources() if handler else ())


#: The start of a record in the log file: its date and time, then the word that may name its
#: level, or logging's name of a level that has none, as ``Level 5``.
_RECORD_START = re.compile(
    r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\S*\s+(?P<level>Level (?P<number>\d+)|\S+)(?!\S)")


def _level_started(line: str) -> int | None:
    """The level of the record *line* starts, or None when it starts none: also when its word
    after the date and time names no level, as in a line of a tool's output a record holds."""
    if not (start := _RECORD_START.match(line)):
        return None
    if start["number"]:
        return int(start["number"])
    return logging.getLevelNamesMapping().get(start["level"])


def _end_of_log_file() -> _Log:
    """The newest records at INFO and above of the end of the file the app logs to. A line that
    starts no record is part of the record above it."""
    unread = _Log("End of the log file", ("The log file could not be read.",), [])
    if _LOG_FILE is None:
        return unread
    path, handler = _LOG_FILE
    try:
        why = _by_name(path) or _not_plain(os.lstat(path))
    except OSError:
        return unread
    if why:
        return _Log("End of the log file", (why,), [])
    # Hold the handler lock to prevent rollover while the file is open. On Windows a failed
    # rollover can lose a record and a backup.
    handler.acquire()
    try:
        with open(path, "rb", opener=_opened) as file:
            # Recheck the open file because the path may now point elsewhere.
            if why := _not_plain(os.fstat(file.fileno())):
                return _Log("End of the log file", (why,), [])
            lines = _whole_lines_at_the_end(file)
            if isinstance(handler.formatter, LogLineFormatter):
                lines = [handler.formatter.run.mask_echoes(line) for line in lines]
    except (OSError, UnicodeDecodeError):
        return unread
    finally:
        handler.release()
    records: list[tuple[bool, list[str]]] = []
    for line in lines:
        if (level := _level_started(line)) is not None:
            records.append((level < logging.INFO, [line]))
        elif records:
            records[-1][1].append(line)
    left_out = sum(len(record) for below, record in records if below)
    kept = ["\n".join(record) for below, record in records if not below]
    word = "line" if left_out == 1 else "lines"
    said = (f"Left out: {left_out} {word} below INFO.",) if left_out else ()
    return _Log("End of the log file", said, kept[-LOG_RECORDS:])


#: The start of a path in Windows' own spaces of devices: ``\\.\``, ``\\?\`` with no drive
#: after it, and the NT name space ``\??\``.
_DEVICE_SPACE = re.compile(r"[\\/]{2}(?:\.|\?(?![\\/][A-Za-z]:))[\\/]|[\\/]\?\?[\\/]")


#: The start of a network path, as Windows reads it: two slashes or more of either kind that do
#: not start a device path, or ``\\?\UNC\``. Three or more name no host, and Windows still hands
#: the path to the network. The host can be this computer, as ``localhost`` is, but the
#: path goes through the network all the same. On Linux and macOS a path that begins with two
#: slashes is on this computer.
_NETWORK_PATH = re.compile(r"[\\/]{2}(?:\?[\\/]UNC[\\/]|(?![.?][\\/]))", re.IGNORECASE)


def _by_name(path: str) -> str | None:
    """Why a log file at *path* is not read by its name alone, or None. On Windows a file on a
    network path is not read: a host that is gone can keep the question waiting, and the
    network is not asked. A name Windows can take for a device, also before a colon as in
    ``COM3:``, and a path in its spaces of devices are not read on any system, and nothing is
    asked of the system for them: on Windows, to ask is to open the device, a serial port among
    them."""
    if os.name == "nt" and _NETWORK_PATH.match(path):
        return "The log file is on a network path, so it was not read."
    if (kept_files.is_device_name(os.path.basename(path).split(":", 1)[0])
            or _DEVICE_SPACE.match(path)):
        return "The log file has a name that Windows can take for a device, so it was not read."
    return None


#: The bit of a reparse tag that says the file stands for another name, as a symbolic link and
#: a junction do (winnt.h, ``IsReparseTagNameSurrogate``).
_NAME_SURROGATE = 0x20000000


def _not_plain(found: os.stat_result) -> str | None:
    """Why a log file the system said *found* of is not read, or None for a plain file. A link
    is not followed: on Windows a reparse point whose tag stands for another name is a link
    too, and only Windows says that, in ``st_file_attributes`` and ``st_reparse_tag``. Any
    other reparse point is kept by a program of its own, as a folder that syncs keeps its
    files, and to read it can fetch it from another computer. A pipe or a terminal would hold
    the read, and with it every thread that logs."""
    reparse = getattr(found, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if stat.S_ISLNK(found.st_mode) or reparse and found.st_reparse_tag & _NAME_SURROGATE:
        return "The log file is a link, so it was not read."
    if reparse:
        return ("The log file is kept by another program, such as a folder that syncs, so it "
                "was not read.")
    if not stat.S_ISREG(found.st_mode):
        return "The log file is not a plain file, so it was not read."
    return None


def _opened_on_posix(path: str, _flags: int) -> int:
    """A descriptor of *path* to read, for ``open``: a link put at the path is not followed, a
    pipe is opened without waiting for a writer, and a terminal does not become the app's."""
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)


#: CreateFileW's FILE_FLAG_OPEN_REPARSE_POINT, which opens a link or any other reparse point
#: itself and follows none, and the share mode that lets every other program read, write and
#: delete the file while it is open here (WinBase.h, winnt.h).
_OPEN_REPARSE_POINT, _SHARE_ALL = 0x00200000, 0x7


def _opened_on_windows(path: str, _flags: int) -> int:
    """A descriptor of *path* to read, for ``open``: a link put at the path is opened itself and
    not followed. No pipe or terminal is kept at a path on a drive. The handle is the
    descriptor's once it is made, and closed here when it cannot be."""
    import _winapi
    import msvcrt
    handle = _winapi.CreateFile(path, _winapi.GENERIC_READ, _SHARE_ALL, 0, _winapi.OPEN_EXISTING,
                                _OPEN_REPARSE_POINT, 0)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


_opened = _opened_on_windows if os.name == "nt" else _opened_on_posix


def _whole_lines_at_the_end(file: BinaryIO) -> list[str]:
    """The lines that are whole in the last ``LOG_FILE_TAIL`` bytes *file* held when its end was
    measured. A line ends at a line feed only, as the app writes it: cut at any other break, a
    secret the redactor takes to the end of its line would lose only its first half."""
    end = file.seek(0, os.SEEK_END)
    start = max(0, end - LOG_FILE_TAIL)
    file.seek(start)
    data = file.read(end - start)
    # A read can start or end inside a multibyte character, especially while the last record is
    # still being written.
    whole = data[:data.rfind(b"\n") + 1]
    text = (whole.partition(b"\n")[2] if start else whole).decode("utf-8")
    return [line.removesuffix("\r") for line in text.split("\n")[:-1]]


#: The most facts of its own the dialog's report writes. The preview takes at most
#: ``MAX_ALLOW`` names to write, the report's ten among them. The facts it is then handed, these
#: and the report's five, stay under the most it takes, ``MAX_FIELDS``.
_EXTRA_MOST = MAX_ALLOW - len(REPORT_FACTS)

#: The logs a report can hold, by the word that asks for each.
_LOGS: dict[str, Callable[[], _Log | None]] = {
    "this_run": _this_run, "log_file": _end_of_log_file, "none": lambda: None}


def collect_report(user_note: str = "", *, include_logs: bool = True,
                   extra: dict | None = None) -> str:
    """Return the Qt dialog's report with up to ``_EXTRA_MOST`` named *extra* values as
    text. Trim the redacted note to ``NOTE_MOST`` characters because the dialog cannot
    report an overlong note.
    """
    given = list({str(name): value for name, value in (extra or {}).items()}.items())
    kept = dict(given[:_EXTRA_MOST])
    fact_lines = _fact_lines(kept, REPORT_FACTS + tuple(kept))
    if more := len(given) - len(kept):
        fact_lines.append((f"Left out: {more} more {'fact' if more == 1 else 'facts'}, past the "
                           f"first {_EXTRA_MOST}.", ""))
    return _built(user_note, fact_lines, "this_run" if include_logs else "none",
                  redaction.Known.here(), None, (), ()).text


def github_issue_url(title: str, body: str, *, max_body: int = 6000) -> str:
    """Build a prefilled GitHub 'new issue' URL. Body is truncated to keep the URL under GitHub's cap.

    The title is redacted here too: callers derive it from the user's raw note, and a prefilled title
    lands in a PUBLIC, search-indexed issue — an un-redacted email or token there would defeat the whole
    point of redacting the body.
    """
    if len(body) > max_body:
        body = body[:max_body] + "\n… (truncated — attach the full report file)"
    safe_title = redact(title or "Bug report")[:120] or "Bug report"
    query = urllib.parse.urlencode({"title": safe_title, "body": body})
    return f"{_ISSUE_BASE}?{query}"
