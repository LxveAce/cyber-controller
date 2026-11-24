"""In-app diagnostics and bug-report bundles.

A ring buffer quietly captures recent log records for the whole session; ``collect_report`` assembles a
REDACTED text bundle (version, platform, recent logs, plus the user's note) that the user can save, copy,
or attach to a GitHub issue and "send back for fixing". Redaction strips GitHub tokens, Bearer headers,
emails, key=value secrets, and — importantly for a tool run from a user profile — the home path and the
OS username, so a shared report doesn't leak PII.
"""

from __future__ import annotations

import getpass
import hashlib
import logging
import os
import platform
import re
import sys
import urllib.parse
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

from src.core import redaction
from src.core.report_preview import _render_scalar, build_preview
from src.version import __version__

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_ISSUE_BASE = "https://github.com/LxveAce/cyber-controller/issues/new"

_RING: "RingLogHandler | None" = None

# Two query values in a URL are live credentials: the one-time sign-in token and the Socket.IO
# session id.
_URL_SECRET = re.compile(r"""\b((?:token|sid)=)[^&\s"']+""")
# Werkzeug colours its lines for a terminal. Anywhere else the codes are noise.
_TERMINAL_COLOUR = re.compile(r"\x1b\[[0-9;]*m")


class LogLineFormatter(logging.Formatter):
    """The one way a log line is written, to the console, the log file and the ring: the values
    of ``token=`` and ``sid=`` taken out, and terminal colour codes too unless *colour* keeps
    them for the console."""

    def __init__(self, fmt: str, datefmt: str | None = None, *, colour: bool = False) -> None:
        super().__init__(fmt, datefmt)
        self._colour = colour

    def format(self, record: logging.LogRecord) -> str:
        line = _URL_SECRET.sub(r"\1<redacted>", super().format(record))
        return line if self._colour else _TERMINAL_COLOUR.sub("", line)


def first_word(command: str) -> str:
    """What a log line at INFO says of a command sent to a board: its first word. The rest may
    hold a target's values, a network's name among them."""
    return next(iter(command.split(maxsplit=1)), "")


class RingLogHandler(logging.Handler):
    """A logging handler that keeps the most recent formatted records in a fixed-size ring."""

    def __init__(self, capacity: int = 500) -> None:
        super().__init__()
        self.setFormatter(LogLineFormatter(_LOG_FORMAT))
        self._buf: deque[str] = deque(maxlen=capacity)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._buf.append(self.format(record))
        except Exception:  # noqa: BLE001 — a logging handler must never raise
            pass

    def records(self) -> list[str]:
        return list(self._buf)

    def clear(self) -> None:
        self._buf.clear()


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


# ── Redaction ────────────────────────────────────────────────────────

_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"gh[posru]_[A-Za-z0-9]{20,}"), "<github-token>"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "<github-token>"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+"), "Bearer <redacted>"),
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "<email>"),
    (re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key)\b\s*[=:]\s*\S+"), r"\1=<redacted>"),
    # MAC / BSSID. A scanned BSSID is directly geolocatable (WiGLE), so a diagnostics bundle that leaks
    # one discloses the user's physical location. (SSIDs are arbitrary strings and can't be regex-matched
    # safely — those are kept out of the INFO ring at the log source in cross_comm instead.)
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<mac>"),
]


def _redact_paths(text: str) -> str:
    """Replace the user's home directory with ~ and the OS username with <user>."""
    home = os.path.expanduser("~")
    for variant in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
        if variant and variant != "~":
            text = text.replace(variant, "~")
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if user and len(user) >= 3:
        text = re.sub(rf"(?<![\w]){re.escape(user)}(?![\w])", "<user>", text)
    return text


def redact(text: str) -> str:
    """Scrub secrets and PII from a diagnostics string. Safe on empty input."""
    if not text:
        return text
    text = _redact_paths(text)
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


# ── Report assembly ──────────────────────────────────────────────────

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
    "device-name": ("device name", "device names"),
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

_LOG_FILE: str | None = None


def note_log_file(path: str | os.PathLike) -> None:
    """Say which file the app logs to, so that a report can read its end."""
    global _LOG_FILE
    _LOG_FILE = os.path.abspath(path)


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
                 now: datetime | None = None) -> Report:
    """The report of *note*, *facts* and the log *logs* names, with what *known* holds and the
    redactor finds taken out. It writes no file and sends nothing. A note longer than
    ``NOTE_MOST`` characters is refused with ``ValueError("too_long")``."""
    if len(note) > NOTE_MOST:
        raise ValueError("too_long")
    made_at = now or datetime.now(timezone.utc)
    top = ["## What happened", note if note.strip() else "(no description given)",
           "", "## This computer and this app", *_fact_lines(facts)]
    log = None if logs == "none" else _LOGS[logs]()
    records = log.records if log else []
    sizes: list[int] = []
    cut = 0
    while True:
        text, redacted = _written(made_at, top, log, cut, known)
        data = text.encode("utf-8")
        over = len(data) - REPORT_MOST
        if over <= 0 or cut == len(records):
            break
        sizes = sizes or [len(_redacted(record, known).text.encode("utf-8")) + 1
                          for record in records]
        cut += _oldest_to_cut(sizes[cut:], over)
    return Report(text, hashlib.sha256(data).hexdigest(), len(data), redacted.removed,
                  redacted.not_looked_for, logs, made_at)


def _written(made_at: datetime, top: list[str], log: _Log | None, cut: int,
             known: redaction.Known) -> tuple[str, redaction.Redacted]:
    """The text of a report whose log has lost its *cut* oldest records, and what the redactor
    took out of it."""
    body = list(top)
    if log:
        cut_said = [] if not cut else [
            f"The oldest {'record was' if cut == 1 else f'{cut} records were'} left out to keep "
            f"the report under {REPORT_MOST // 1024} KiB."]
        body += ["", f"## {log.heading}", *cut_said, *log.said,
                 *(log.records[cut:] if log.records or log.said else ["Nothing was logged."])]
    redacted = _redacted("\n".join(body), known)
    head = ["Cyber Controller diagnostics report",
            f"Made {made_at:%Y-%m-%d %H:%M:%S} UTC by Cyber Controller {__version__}.",
            "The app has not sent this report anywhere. It leaves this computer only if you send "
            "it.",
            f"Taken out before you saw it: {_counted(redacted.removed)}." if redacted.removed
            else "Nothing private that the app knows of was found."]
    if redacted.not_looked_for:
        head.append("Not looked for, as shorter than three letters (four for a secret) or past "
                    f"the first {redaction.MOST_VALUES:,} values: "
                    f"{_counted(redacted.not_looked_for)}.")
    head.append("The app cannot take out a name or a secret it was never told, written in a form "
                "it does not know. Read the report before you send it.")
    return "\n".join([*head, "", redacted.text, ""]), redacted


def _redacted(text: str, known: redaction.Known) -> redaction.Redacted:
    # A colour code can stand between a name and what reads it, as in "\x1b[33mCOM9".
    return redaction.redact(_TERMINAL_COLOUR.sub("", text), known)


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


def _fact_lines(facts: dict) -> list[str]:
    """The facts on ``REPORT_FACTS`` one a line, the report's own beneath the caller's, and the
    names of the others in one line with no value."""
    own = {"app": "Cyber Controller", "version": __version__, "platform": platform.platform(),
           "python": platform.python_version(), "frozen": bool(getattr(sys, "frozen", False))}
    preview = build_preview({**own, **facts}, allow=REPORT_FACTS)
    lines = [f"{name}: {_render_scalar(value)}" for name, value in preview["included"].items()]
    if preview["omitted"]:
        lines.append("Not included: " + ", ".join(preview["omitted"]))
    return lines


@dataclass(frozen=True)
class _Log:
    """A report's log section: its heading, the sentences that open it, and its records, the
    oldest first."""

    heading: str
    said: tuple[str, ...]
    records: list[str]


def _this_run() -> _Log:
    handler = get_ring_handler()
    return _Log("Log of this run", (), handler.records()[-LOG_RECORDS:] if handler else [])


#: The start of a record in the log file: its date and time, then its level.
_RECORD_START = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\S*\s+(?P<level>\S+)")


def _end_of_log_file() -> _Log:
    """The newest records at INFO and above of the end of the file the app logs to. A line that
    does not start with a date is part of the record above it."""
    unread = _Log("End of the log file", ("The log file could not be read.",), [])
    if _LOG_FILE is None:
        return unread
    try:
        lines = _tail(_LOG_FILE).splitlines()
    except (OSError, UnicodeDecodeError):
        return unread
    records: list[tuple[bool, list[str]]] = []
    for line in lines:
        if start := _RECORD_START.match(line):
            level = logging.getLevelNamesMapping().get(start["level"], logging.INFO)
            records.append((level < logging.INFO, [line]))
        elif records:
            records[-1][1].append(line)
    left_out = sum(len(record) for below, record in records if below)
    kept = ["\n".join(record) for below, record in records if not below]
    word = "line" if left_out == 1 else "lines"
    said = (f"Left out: {left_out} {word} below INFO.",) if left_out else ()
    return _Log("End of the log file", said, kept[-LOG_RECORDS:])


def _tail(path: str) -> str:
    """The last ``LOG_FILE_TAIL`` bytes of *path*, from the first whole line in them."""
    with open(path, "rb") as file:
        start = max(0, file.seek(0, os.SEEK_END) - LOG_FILE_TAIL)
        file.seek(start)
        data = file.read(LOG_FILE_TAIL)
    # Read from inside the file, the first line is cut, maybe inside a letter.
    return (data.partition(b"\n")[2] if start else data).decode("utf-8")


_LOGS = {"this_run": _this_run, "log_file": _end_of_log_file}


def collect_report(
    user_note: str = "",
    *,
    include_logs: bool = True,
    max_log_lines: int = 200,
    extra: dict | None = None,
) -> str:
    """Assemble the full, redacted bug-report text."""
    try:
        from src.version import __version__
    except Exception:  # noqa: BLE001
        __version__ = "unknown"

    lines = [
        "# Cyber Controller bug report",
        f"generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}",
        f"version: {__version__}",
        f"platform: {platform.platform()}",
        f"python: {platform.python_version()}",
        f"frozen: {bool(getattr(sys, 'frozen', False))}",
    ]
    for key, val in (extra or {}).items():
        lines.append(f"{key}: {val}")
    lines += ["", "## What happened", (user_note or "").strip() or "(no description provided)"]

    if include_logs:
        handler = get_ring_handler()
        recs = handler.records() if handler else []
        lines += ["", "## Recent logs (most recent last)"]
        lines.append("\n".join(recs[-max_log_lines:]) if recs else "(no logs captured)")

    return redact("\n".join(lines))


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
