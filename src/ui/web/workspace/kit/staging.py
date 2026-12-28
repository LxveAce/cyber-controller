"""Temporary copies for the file controls of open documents."""

import os
import re
import secrets
import stat
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from typing import BinaryIO
from urllib.parse import unquote

from flask import abort, jsonify, request, session

from src.core import kept_files, local_paths
from src.core.redaction import Known, redact
from src.core.storage import paths
from src.security import win_acl
from src.ui.web.firmware_files_api import _waits_for_no_piece_without_end, declared_length

from .commands import FILE_GONE, FileRef, Refused, describe

MIB = 1024 * 1024
SESSION_BYTES = 128 * MIB
APP_BYTES = 256 * MIB
EXPIRED = "The selection expired after ten minutes. Choose the file again."
CHANGED = "The file changed or stopped arriving, so choose it again."
STORAGE = "Check local storage and choose again."
EXACT = "Send the file with its exact size."


def session_id():
    # The csrf nonce already rotates on sign-in, including the desktop bootstrap.
    return sha256(f"{session.get('cred_gen')}:{session['csrf']}".encode()).digest()


@dataclass(frozen=True)
class Owner:
    login: bytes
    user: str
    document: str
    command: str
    field: str
    revision: int


@dataclass
class Copy:
    owner: Owner
    ref: FileRef
    deadline: float
    handle: BinaryIO | None = None
    digest: str = ""
    busy: bool = True
    revoked: bool = False
    previewed: bool = False
    first: str = ""
    preview: object | None = None


def _temporary():
    folder = paths.kept("workspace-stage")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PermissionError
    if os.name == "nt":
        if not win_acl.secure_dir(folder).applied:
            raise PermissionError
    elif info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError
    return tempfile.TemporaryFile(dir=folder)


class Store:
    def __init__(self, clock=monotonic, *, retire=None, alternatives=()):
        self.alternatives = frozenset(alternatives)
        self.pending = {}
        self.retire = retire
        self.clock = clock
        self.lock = threading.Lock()
        self.copies = {}
        self.timer = None
        self.closed = False

    def _tick(self):
        with self.lock:
            if self.timer is not threading.current_thread():
                return
            self.timer = None
            self._sweep()

    def _sweep(self):
        now = self.clock()
        for item in list(self.copies.values()):
            if item.revoked or item.deadline <= now:
                item.revoked = True
                # Readers and writers give back their own handle in finally. Keep
                # counting those bytes even when the key is no longer usable.
                if not item.busy:
                    self.copies.pop(item.ref.key)
                    if item.handle is not None:
                        item.handle.close()
        if self.copies and not self.closed and self.timer is None:
            self.timer = threading.Timer(60, self._tick)
            self.timer.daemon = True
            self.timer.start()
        if (not self.copies or self.closed) and self.timer:
            self.timer.cancel()
            self.timer = None

    def revoke(self, login=None, document=None, *, stop=False):
        if self.retire:
            self.retire(login, document)
        with self.lock:
            self.closed |= stop
            for owner in list(self.pending):
                if ((login is None or login == owner.login) and (document is None or document == owner.document)):
                    self.pending.pop(owner)
            for item in self.copies.values():
                if ((login is None or item.owner.login == login)
                        and (document is None or item.owner.document == document)):
                    item.revoked = True
            self._sweep()

    def clear_field(self, owner):
        with self.lock:
            self.pending.pop(owner, None)
            for item in self.copies.values():
                if item.owner == owner:
                    item.revoked = True
            self._sweep()

    def clear(self, owner, key):
        with self.lock:
            item = self.copies.get(key)
            if item and item.owner == owner:
                for copy in self.copies.values():
                    if copy.owner == owner and copy.first == item.first:
                        copy.revoked = True
            self._sweep()

    def _replace(self, owner):
        def matches(other):
            return ((other.login, other.document, other.field) == (owner.login, owner.document, owner.field)
                    and (other.command == owner.command or {other.command, owner.command} <= self.alternatives))

        for other in list(self.pending):
            if matches(other):
                self.pending.pop(other)
        for item in self.copies.values():
            if matches(item.owner):
                item.revoked = True
        self._sweep()

    @contextmanager
    def selection(self, owner):
        # A replacement or Clear may arrive even before the first byte does.
        ticket = object()
        with self.lock:
            self._replace(owner)
            self.pending[owner] = ticket

        def check():
            with self.lock:
                if self.pending.get(owner) is not ticket:
                    raise Refused("missing", FILE_GONE)

        try:
            yield ticket, check
            check()
        finally:
            with self.lock:
                if self.pending.get(owner) is ticket:
                    self.pending.pop(owner)

    def _reserve(self, owner, name, size, first, count, total, ticket=None):
        with self.lock:
            self._sweep()
            if self.closed:
                raise Refused("conflict", "The application is closing.")
            if ticket is not None and self.pending.get(owner) is not ticket:
                raise Refused("missing", FILE_GONE)
            if first:
                leader = self._get(owner, first)
                if not leader or leader.first != first or leader.previewed:
                    raise Refused("missing", FILE_GONE)
                group = [c for c in self.copies.values() if c.first == first]
                if len(group) >= count:
                    raise Refused("invalid", f"Choose up to {count} files at a time.")
                if total and sum(c.ref.size for c in group) + size > total:
                    raise Refused("invalid", "Choose a smaller group and save it separately.")
            elif ticket is None:
                self._replace(owner)
            used = sum(c.ref.size for c in self.copies.values())
            mine = sum(c.ref.size for c in self.copies.values() if c.owner.login == owner.login)
            if mine + size > SESSION_BYTES or used + size > APP_BYTES:
                raise Refused("conflict", "Clear another selection and try again.")
            key = secrets.token_hex(32)
            item = Copy(owner, FileRef(key, name, size), leader.deadline if first else self.clock() + 600,
                        first=first or key)
            self.copies[key] = item
            self._sweep()
            return item

    def receive(self, owner, name, size, read, check, *, first="", count=100, total=None, ticket=None):
        item = self._reserve(owner, name, size, first, count, total, ticket)
        ready = False
        try:
            item.handle = _temporary()
            digest = sha256()
            left = size
            while left:
                self.verify(item)
                asked = min(left, 65536)
                chunk = read(asked)
                if not chunk or len(chunk) > asked:
                    raise Refused("invalid", CHANGED)
                if item.handle.write(chunk) != len(chunk):
                    raise OSError
                digest.update(chunk)
                left -= len(chunk)
            item.handle.seek(0)
            check()
            with self.lock:
                self._valid(item)
                item.digest = digest.hexdigest()
                ready = True
                return item
        finally:
            with self.lock:
                item.busy = False
                item.revoked |= not ready
                self._sweep()

    def _valid(self, item):
        if item.deadline <= self.clock():
            raise Refused("missing", EXPIRED)
        if item.revoked:
            raise Refused("missing", FILE_GONE)

    def verify(self, item):
        with self.lock:
            self._valid(item)

    def _get(self, owner, key):
        # Keep the reason for this caller if the sweep closes its expired file.
        item = self.copies.get(key)
        self._sweep()
        if not item or item.owner != owner or not item.digest:
            return None
        self._valid(item)
        if item.busy:
            raise Refused("conflict", "Wait for the current transfer.")
        return item

    def find(self, user, document_id, key, *, command, field, revision):
        owner = Owner(session_id(), user, document_id, command, field, revision)
        with self.lock:
            item = self._get(owner, key)
            return item.ref if item else None

    def reviewed_from(self, owners, key):
        with self.lock:
            item = self.copies.get(key)
            if not item or item.owner not in owners:
                raise Refused("missing", FILE_GONE)
        return self.reviewed(item.owner, key)

    def reviewed(self, owner, key):
        with self.lock:
            item = self._get(owner, key)
            if not item or not item.previewed:
                raise Refused("missing", FILE_GONE)
            return item

    @contextmanager
    def borrow(self, owner, key, *, claim=False):
        with self.lock:
            item = self._get(owner, key)
            if not item or (claim and not item.previewed):
                raise Refused("missing", FILE_GONE)
            item.busy = True
        try:
            item.handle.seek(0)
            yield item
            if not claim:
                with self.lock:
                    self._valid(item)
                    item.previewed = True
        finally:
            with self.lock:
                item.busy = False
                item.revoked |= claim
                self._sweep()


def register(app, bp, services, current, book, requires_auth):
    store = app.extensions["cc_staged"]
    field = services.field
    fields = {}
    for module in book.declared.values():
        for command in module:
            for key in command.ids:
                for spec in describe(command, key)["request"]:
                    multiple = spec["type"] == "list"
                    field_spec = spec["of"] if multiple else spec
                    if field_spec["type"] == "file" and not spec.get("hidden") and field_spec.get("high"):
                        count = min(100, spec.get("high", 100)) if multiple else 1
                        total = spec.get("totalBytes")
                        most = field_spec["high"]
                        fields[key, spec["name"]] = min(most, total or most), count, total

    def access():
        doc = request.headers.get("X-Workspace-Document", "")
        command = request.headers.get("X-Stage-Command")
        name = request.headers.get("X-Stage-Field")
        if request.query_string or not doc or (command, name) not in fields:
            abort(400, "Choose a file on this page.")
        _, document, _, allowed = current(doc)
        if request.headers.get("X-Workspace-Revision") != str(document.revision):
            abort(409, "The document changed.")
        if not allowed.capabilities["local"]:
            abort(403, "Use this computer with remote access off.")
        if allowed.role != "operator":
            abort(403, "An operator must choose the file.")
        view = book.registry.snapshot(allowed)
        if command in view["disabled"] or not any(
                c["id"] == command and document.context in c["context"] for c in view["commands"]):
            abort(403, "Command unavailable.")
        return Owner(session_id(), session["user"], doc, command, name, document.revision)

    def admit():
        origin = request.host_url.rstrip("/")
        if (request.headers.get("Origin", origin) != origin
                or request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            abort(403, "Sign in and reopen this page.")
        owner = access()
        if field.limited():
            abort(429, "Rate limited.")
        return owner

    @bp.post("/api/work/stage")
    @app.around(_waits_for_no_piece_without_end)
    @requires_auth
    @field.requires_csrf_header
    def stage():
        owner = admit()
        most, count, total = fields[owner.command, owner.field]
        first = request.headers.get("X-Stage-First", "")
        if first and count == 1:
            abort(400, "Choose one file.")
        length = declared_length(request.environ.get("CONTENT_LENGTH"), most)
        if (request.mimetype != "application/octet-stream" or "Transfer-Encoding" in request.headers
                or "Content-Encoding" in request.headers):
            abort(415, EXACT)
        if length is None:
            abort(411, EXACT)
        if not length:
            abort(400, "Choose a nonempty file.")
        if length > most:
            abort(413, f"Choose a file up to {most / MIB:g} MiB.")
        raw = request.headers.get("X-Filename", "")
        try:
            name = unquote(raw, errors="strict")
        except UnicodeError:
            name = ""
        if (not raw.isascii() or re.search(r"%(?![a-fA-F0-9]{2})", raw) or len(name.encode()) > 255
                or not local_paths.is_local_filename(name) or kept_files.is_device_name(name)):
            abort(400, "Choose one file with a simple name.")
        try:
            item = store.receive(owner, name, length, request.environ["wsgi.input"].read, access,
                                 first=first, count=count, total=total)
        except TimeoutError:
            abort(408, "No data arrived for 30 seconds.")
        except OSError:
            abort(503, STORAGE)
        return jsonify(key=item.ref.key, name=redact(name, Known()).text, size=length, sha256=item.digest)

    @bp.post("/api/work/stage/clear")
    @requires_auth
    @field.requires_csrf_header
    def clear_stage():
        owner = admit()
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"key"} or not isinstance(data["key"], str):
            abort(400, FILE_GONE)
        store.clear(owner, data["key"])
        return jsonify(cleared=True)
