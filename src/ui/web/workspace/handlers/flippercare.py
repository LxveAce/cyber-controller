"""Manage one Flipper over USB and keep its internal storage backups here."""

import os
import re
import secrets
import stat
from collections import deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Annotated

from src.core import qflipper_tool, tool_process
from src.core.redaction import Known, redact
from src.core.storage import paths
from src.security import win_acl

from ..kit.commands import (
    ERASES,
    WRITES,
    Key,
    Need,
    Offer,
    Paged,
    Panel,
    Refused,
    Shown,
    Sift,
    Subject,
)
from ..kit.listing import listed
from ..kit.web_context import Service

CHANNEL = "release"
MENU = ("Tools", "Devices", "Accessories", "Flipper Zero")
LOCAL = (Need("local", "Use this computer with remote access off."),)
RUN = Service("cc_flipper_run", "Flipper service")
UNKNOWN = "Device state unknown. Reconnect and check before retrying."
STORAGE = "Cannot verify the backup folder. Check local storage."
CHANGED = "The tool, device list or backup changed. Refresh and review again."
DATE = "%Y%m%dT%H%M%S%fZ"
ATTEMPT = re.compile(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{16}")
USB = "Disconnect other Flippers. Check the one attached before confirming."
panel = Panel("accessories", "flippercare", "Flipper Zero", above="wire-accessories")


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Browse:
    sift: Sift | None


@dataclass(frozen=True)
class Pick:
    key: Annotated[Key, re.compile(r"[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Backup:
    id: str
    date: str
    size: Annotated[int | None, Shown(unit="B")]
    status: str
    restore: Offer | None


@dataclass(frozen=True)
class Backups:
    note: Annotated[str, Shown(label="")]
    rows: Annotated[Paged[Backup], Shown(label="Backups", empty="")]


@dataclass(frozen=True)
class Operation:
    operation: Annotated[str, Shown(hidden=True)]
    outcome: Annotated[str, Shown(label="")]
    exit: int | None
    wrote: Annotated[bool | None, Shown(hidden=True)]
    next_check: Annotated[str, Shown(label="")]
    log: Annotated[list[str], Shown(label="Recent qFlipper output", empty="")]


def _digest(value):
    return sha256(repr(value).encode()).hexdigest()


def _info(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError
    return info


def _directory(path):
    if not stat.S_ISDIR(_info(path).st_mode):
        raise NotADirectoryError


def _private(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _directory(root)
    if os.name == "nt":
        if not win_acl.secure_dir(root).applied:
            raise PermissionError
    elif root.stat().st_uid != os.getuid() or stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise PermissionError


def _file(path):
    info = _info(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError
    return info


def _contents(folder):
    # Keep the completion record outside the tree passed to the restore command.
    _directory(folder)
    pending = [folder / "data"]
    entries = []
    size = 0
    while pending:
        parent = pending.pop()
        _directory(parent)
        for child in sorted(parent.iterdir()):
            name = child.relative_to(folder).as_posix()
            if stat.S_ISDIR(_info(child).st_mode):
                entries.append((name, None))
                pending.append(child)
            else:
                size += _file(child).st_size
                with child.open("rb") as stream:
                    entries.append((name, file_digest(stream, "sha256").hexdigest()))
    return size, _digest((folder.name, entries))


@dataclass(frozen=True)
class Copy:
    folder: Path
    date: str
    size: int | None
    digest: str

    def key(self, call):
        return _digest((call.user, call.document_id, self.folder, self.digest))


def _copy(folder):
    try:
        date = datetime.strptime(folder.name.split("-")[0], DATE).strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return Copy(folder, "Unknown date", None, "")
    size = None
    try:
        size, digest = _contents(folder)
        marker = folder / "finished"
        if size and _file(marker).st_size == 64 and marker.read_bytes() == digest.encode():
            return Copy(folder, date, size, digest)
    except OSError:
        return Copy(folder, date, size, "")
    return Copy(folder, date, size, "")


def _copies():
    root = paths.kept("flipper-backups")
    try:
        _directory(root)
    except FileNotFoundError:
        return
    for folder in sorted(root.iterdir(), reverse=True):
        if ATTEMPT.fullmatch(folder.name):
            yield _copy(folder)


@panel.query("accessories.flipper.backups", label="Refresh backups", menu=MENU, load="open",
             roles=("operator",), context=("document",), needs=LOCAL)
def backups(call, request: Browse) -> Backups:
    try:
        copies = list(_copies())
    except OSError:
        return Backups(STORAGE, listed([], request.sift))
    rows = [Backup(copy.key(call), copy.date, copy.size, "Finished" if copy.digest else "Not finished",
                   restore.offer(label="Restore", key=copy.key(call)) if copy.digest else None) for copy in copies]
    return Backups("Internal storage backups on this computer." if rows else "No backups saved here.",
                   listed(rows, request.sift))


def _last():
    try:
        last = next((copy for copy in _copies() if copy.digest), None)
    except OSError:
        return "Last finished backup unavailable."
    return f"Last finished backup here: {last.date}." if last else "No finished backup here."


def _selected(call, request):
    try:
        for copy in _copies():
            if copy.digest and copy.key(call) == request.key:
                return copy
    except OSError as error:
        raise Refused("missing", STORAGE) from error
    raise Refused("conflict", CHANGED)


def _op(call):
    return call.command["id"].rpartition(".")[2]


def _words(op, copy):
    if op == "install":
        return ("Download the official portable qFlipper for Windows (about 65 MB) to this computer. "
                "Verify the vendor SHA-256, extract it and start the CLI to check it.")
    if op == "restore":
        words = f"Restore {copy.date} ({copy.size} B). This can overwrite files in internal storage."
    elif op == "erase":
        words = "All files in internal storage will be lost. Firmware stays. " + _last()
    elif op == "wipe":
        words = ("All MCU flash, including firmware and internal storage, will be lost. "
                 "The microSD card stays. Reinstall firmware before use. " + _last())
    elif op == "backup":
        words = "Save internal storage in a new private, dated folder on this computer."
    else:
        words = "Download and install the official release. This replaces custom firmware."
    return f"Flipper Zero over USB. {words} {USB}"


@dataclass(frozen=True)
class Target:
    subject: Subject
    cli: str | None
    copy: Copy | None
    review: str


def _target(call, request):
    op = _op(call)
    cli = qflipper_tool.find_qflipper().cli
    if op == "install":
        if cli:
            raise Refused("conflict", "qFlipper-cli is already available. Check qFlipper.")
        if not qflipper_tool.can_provision():
            raise Refused("missing", "Install qFlipper-cli manually and add it to PATH.")
        target = (op, "Windows", qflipper_tool.default_qflipper_dir())
        return Target(Subject("flipper", _digest(target)), None, None, _words(op, None))
    if not cli:
        raise Refused("missing", "qFlipper-cli unavailable. Check qFlipper and install the CLI.")
    try:
        with open(cli, "rb") as stream:
            info = os.fstat(stream.fileno())
            identity = (info.st_dev, info.st_ino, info.st_mtime_ns, file_digest(stream, "sha256").hexdigest())
    except OSError as error:
        raise Refused("missing", "Cannot read qFlipper-cli. Check the installation.") from error
    copy = _selected(call, request) if op == "restore" else None
    root = paths.kept("flipper-backups") if op in ("backup", "restore") else None
    words = _words(op, copy)
    target = (op, cli, identity, "USB", call.services.boards(), root, copy, CHANNEL, words)
    return Target(Subject("flipper", _digest(target)), cli, copy, words)


def _subjects(call, request):
    return (_target(call, request).subject,)


def _checked(call, request):
    target = _target(call, request)
    if target.subject.encode() not in call.subjects:
        raise Refused("conflict", CHANGED)
    return target


def _review(call, request):
    return _checked(call, request).review


def _finish(folder):
    try:
        size, digest = _contents(folder)
        if not size:
            return "Backup not finished. No data was saved."
        with (folder / "finished").open("xb") as marker:
            marker.write(digest.encode())
    except OSError:
        return "Backup not finished. " + STORAGE
    return "Check the saved size in the backup list."


def _message(text, known, cli=None):
    # Mask whole paths before a user name or home abbreviation can split them.
    clean = redact(" ".join(text.split()), Known()).text
    clean = redact(clean, known).text
    if cli:
        clean = clean.replace(Path(cli).name, "qFlipper-cli")
    return clean if len(clean) <= 240 else clean[:239] + "…"


def _recent(lines, known, cli):
    # The runner echoes its command separately from the device's messages.
    tail = deque((line for item in lines if not isinstance(item, tool_process.CommandEcho)
                  for line in item.splitlines() if line.strip()), maxlen=8)
    return [_message(line, known, cli) for line in tail]


def _perform(call, request):
    op = _op(call)
    folder = None
    cli = None
    check = "Check the device before continuing."

    def check_stop():
        if call.stopped():
            raise Refused("conflict", "STOP ALL was pressed. qFlipper did not start.")

    def prepare():
        nonlocal folder, cli
        target = _checked(call, request)
        cli = target.cli
        if op in ("backup", "restore"):
            check_stop()
            root = paths.kept("flipper-backups")
            try:
                _private(root)
                if target.copy:
                    folder = target.copy.folder
                else:
                    folder = root / (datetime.now(UTC).strftime(DATE) + "-" + secrets.token_hex(8))
                    folder.mkdir(mode=0o700)
                    (folder / "data").mkdir(mode=0o700)
            except OSError as error:
                raise Refused("missing", STORAGE) from error
        check_stop()
        return cli, str(folder / "data") if folder else ""

    def completed():
        nonlocal check
        if op == "backup":
            check = _finish(folder)

    try:
        answer = call.services.get(RUN)(op, CHANNEL, prepare, completed)
    except qflipper_tool.FlipperBusy as error:
        raise Refused("conflict", "Flipper busy. Wait for the current operation.") from error
    if answer is None:
        raise Refused("conflict", "The app is closing.")
    private = (str(folder),) if folder else ()
    if cli:
        private += (cli,)
    known = replace(Known.here(), secrets=private)
    log = _recent(answer["log"], known, cli)
    if op == "install":
        outcome = "Tool finished."
        if not answer["ok"]:
            outcome = "Nothing was installed. " + _message(answer["error"], known)
        return Operation(op, outcome, None, None, "Check qFlipper for CLI availability.", log)
    code = answer["rc"]
    exit_code = None if isinstance(code, tool_process.Cut) else code
    if op == "backup" and not answer["ok"]:
        reason = "Tool did not start. " if code is tool_process.NOT_STARTED else ""
        return Operation(op, reason + "The backup stays in the list as Not finished.", exit_code, False,
                         "Check the USB connection and free space on this computer before retrying.", log)
    if code is tool_process.NOT_STARTED:
        return Operation(op, "Tool did not start.", None, False, "Check qFlipper-cli.", log)
    if not answer["ok"]:
        return Operation(op, UNKNOWN, exit_code, answer["wrote"], "Check the USB connection.", log)
    return Operation(op, "Tool finished.", exit_code, answer["wrote"], check, log)


@panel.action("accessories.flipper.install", WRITES, label="Get qFlipper-cli",
              menu_path=(*MENU, "Get qFlipper-cli"), context=("document",), needs=LOCAL,
              subjects=_subjects, review=_review)
def install(call, request: Empty) -> Operation:
    return _perform(call, request)


@panel.action("accessories.flipper.update", WRITES, label="Update/Repair (official firmware)",
              menu_path=(*MENU, "Update/Repair (official firmware)"), context=("document",), needs=LOCAL,
              subjects=_subjects, review=_review)
def update(call, request: Empty) -> Operation:
    return _perform(call, request)


@panel.action("accessories.flipper.backup", WRITES, label="Backup internal storage",
              menu_path=(*MENU, "Backup internal storage"), context=("document",), needs=LOCAL,
              subjects=_subjects, review=_review)
def backup(call, request: Empty) -> Operation:
    return _perform(call, request)


@panel.action("accessories.flipper.restore", WRITES, label="Restore internal storage",
              menu_path=(*MENU, "Restore internal storage"), context=("document",), needs=LOCAL,
              subjects=_subjects, review=_review)
def restore(call, request: Pick) -> Operation:
    return _perform(call, request)


@panel.action("accessories.flipper.erase", ERASES, label="Erase internal storage",
              menu_path=(*MENU, "Erase internal storage"), context=("document",), needs=LOCAL,
              subjects=_subjects, review=_review)
def erase(call, request: Empty) -> Operation:
    return _perform(call, request)


@panel.action("accessories.flipper.wipe", ERASES, label="Wipe MCU flash",
              menu_path=(*MENU, "Wipe MCU flash"), context=("document",), needs=LOCAL,
              subjects=_subjects, review=_review)
def wipe(call, request: Empty) -> Operation:
    return _perform(call, request)
