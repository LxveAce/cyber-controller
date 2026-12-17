"""Reviewed local copies in a private store separate from interactive HTTP tiles."""

import errno
import json
import os
import secrets
import shutil
import sqlite3
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import Lock

from .. import map_tiles
from ..field import files
from . import place_packs as packs

MAX_VISIBLE = 64
MAX_BYTES = MAX_VISIBLE * packs.LIMIT
_LOCK = Lock()
_ERRORS = (ValueError, OSError, sqlite3.Error)


@dataclass(frozen=True, repr=False)
class Item:
    key: packs.Key
    status: str
    digest: str = ""
    size: int = 0


@dataclass(frozen=True, repr=False)
class Review:
    owner: str
    root: Path
    identity: tuple[int, int]
    rights: packs.Rights
    digest: str
    items: tuple[Item, ...]
    quota: int
    limit: int

    @property
    def needed(self):
        return sum(item.size for item in self.items if item.status == "missing")


@dataclass
class Counts:
    saved: int = 0
    present: int = 0
    failed: int = 0
    unattempted: int = 0
    saved_bytes: int = 0
    stopped: str = ""


def _hash(values):
    return sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _owner(review):
    return review.root / _hash(["offline", review.owner])


def _path(review, key):
    r = review.rights
    name = _hash([r.source, r.version, review.digest, r.credit, r.licence, r.notices, key])
    return _owner(review) / (name + ".tile")


def _allowed(pack):
    if type(pack) is not packs.Pack or not pack.rights.permits(copying=True):
        return False
    for value in (pack.rights.source, pack.rights.origin, pack.metadata.get("provider", "")):
        if not isinstance(value, str) or value.strip().casefold() in {
            *map_tiles.PROVIDERS, "interactive", "http-cache", "online"
        }:
            return False
    return True


def _status(path, digest):
    try:
        with packs.held(path) as (stream, verify):
            data = stream.read(packs.LIMIT + 1)
            verify()
    except FileNotFoundError:
        return "missing"
    except _ERRORS:
        return "corrupt"
    return "present" if sha256(data).hexdigest() == digest else "corrupt"


def _identity(root):
    info = packs.check_path(root, folder=True)
    return info.st_dev, info.st_ino


def review(pack, visible, *, root, owner, quota, limit=MAX_BYTES):
    """The host resolves the private store and visible keys for the active document."""
    root = packs.local_path(root)
    if (type(owner) is not str or not owner.strip() or type(quota) is not int or quota < 0
            or type(limit) is not int or not 0 <= limit <= MAX_BYTES
            or type(visible) not in (tuple, list) or not 1 <= len(visible) <= MAX_VISIBLE
            or not all(map(packs.valid_key, visible))):
        raise ValueError("Invalid local tile review")
    if not _allowed(pack):
        raise PermissionError("Source not cleared for local copies")
    pack.verify()
    if pack.folder and (root == pack.path or pack.path in root.parents):
        raise ValueError("Keep copies outside the source")
    identity = _identity(root)
    base = Review(owner, root, identity, pack.rights, pack.digest, (), quota, limit)
    items = []
    for key in dict.fromkeys(visible):
        try:
            tile = pack.get(*key)
            if tile is None:
                items.append(Item(key, "unavailable"))
                continue
            digest = sha256(tile.data).hexdigest()
            status = _status(_path(base, key), digest)
            items.append(Item(key, status, digest, len(tile.data)))
        except _ERRORS:
            items.append(Item(key, "unreadable"))
    return Review(owner, root, identity, pack.rights, pack.digest, tuple(items), quota, limit)


def _used(folder):
    try:
        packs.check_path(folder, folder=True)
    except FileNotFoundError:
        return 0
    total = 0
    with os.scandir(folder) as entries:
        for i, entry in enumerate(entries):
            if i >= 100000:
                raise ValueError("Too many local copies")
            total += packs.check_path(entry.path).st_size
    return total


def copy(pack, plan, *, authorized, cancelled):
    """Pass a live WRITES decision bound to this immutable review, including owner and caps."""
    result = Counts(unattempted=len(plan.items))

    def stop():
        if cancelled():
            return "cancelled"
        if (not _allowed(pack) or pack.rights != plan.rights or pack.digest != plan.digest
                or authorized(plan) is not True):
            return "refused"
        pack.verify()
        if _identity(plan.root) != plan.identity:
            return "changed"
        return ""

    if not 1 <= len(plan.items) <= MAX_VISIBLE or not 0 <= plan.limit <= MAX_BYTES:
        result.stopped = "refused"
        return result
    folder = _owner(plan)
    with _LOCK:
        try:
            result.stopped = stop()
            if result.stopped:
                return result
            used = _used(folder)
            for item in plan.items:
                result.stopped = stop()
                if result.stopped:
                    break
                path = _path(plan, item.key)
                try:
                    if not item.digest:
                        raise ValueError("Unavailable source tile")
                    tile = pack.get(*item.key)
                    if (tile is None or len(tile.data) != item.size or not 0 < item.size <= packs.LIMIT
                            or sha256(tile.data).hexdigest() != item.digest):
                        raise ValueError("Source tile changed")
                    status = _status(path, item.digest)
                    if status == "present":
                        result.present += 1
                    elif status != "missing" or item.status != "missing":
                        result.failed += 1
                    elif result.saved_bytes + item.size > plan.limit:
                        result.stopped = "limit"
                        break
                    elif used + item.size > plan.quota or shutil.disk_usage(plan.root).free < item.size:
                        result.stopped = "space"
                        break
                    else:
                        result.stopped = stop()
                        if result.stopped:
                            break
                        folder.mkdir(mode=0o700, exist_ok=True)
                        packs.check_path(folder, folder=True)
                        part = folder / (secrets.token_hex(16) + ".part")
                        files._write_private(files._open_private_append(part, exclusive=True), tile.data)
                        used += item.size
                        result.stopped = stop()
                        if result.stopped:
                            break
                        if _status(part, item.digest) != "present":
                            raise ValueError("Local copy failed verification")
                        files.promote(part, path)
                        result.saved += 1
                        result.saved_bytes += item.size
                except _ERRORS as exc:
                    result.failed += 1
                    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                        result.stopped = "space"
                result.unattempted -= 1
                if result.stopped:
                    break
        except _ERRORS:
            result.stopped = "changed"
    return result


def read(plan, key, *, authorized):
    """Return verified bytes only for a reviewed key and current local rights."""
    if not plan.rights.permits(copying=True) or authorized(plan) is not True:
        raise PermissionError("Local map access required")
    if _identity(plan.root) != plan.identity or not packs.valid_key(key):
        raise ValueError("Invalid local copy")
    item = next((i for i in plan.items if i.key == key), None)
    if not item or not item.digest:
        return None
    try:
        with packs.held(_path(plan, key)) as (stream, verify):
            data = stream.read(packs.LIMIT + 1)
            verify()
    except FileNotFoundError:
        return None
    if sha256(data).hexdigest() != item.digest:
        raise ValueError("Local copy changed")
    return data
