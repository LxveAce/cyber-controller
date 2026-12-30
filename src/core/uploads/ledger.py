"""The record of what was sent where, and what each service answered."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path

from src.core.field import files
from src.core.wardrive_upload import AUTH, DONE, DUPLICATE, NOTHING, REJECTED, RETRY, UNCONFIRMED

PENDING = "pending"
SETTLED = (DONE, DUPLICATE, REJECTED, NOTHING)
WAITING = (PENDING, RETRY, AUTH)
STATES = SETTLED + WAITING + (UNCONFIRMED,)

DETAIL_LIMIT = 160
REF_LIMIT = 64
_LABEL_LIMIT = 200
_DIGEST = re.compile(r"[0-9a-f]{64}")


def digest_of(value) -> str:
    """A SHA-256 hex digest in the one spelling the ledger keeps, or "" for anything else."""
    spelled = value.strip().lower() if isinstance(value, str) else ""
    return spelled if _DIGEST.fullmatch(spelled) else ""


def _short(value, limit: int) -> str:
    said = "".join(c if c.isprintable() else " " for c in str(value or ""))
    return " ".join(said.split())[:limit]


def _label(value) -> str:
    if not isinstance(value, str) or not value or len(value) > _LABEL_LIMIT:
        raise ValueError("expected a short name")
    return value


def _whole(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _entry(row) -> dict | None:
    if not isinstance(row, dict) or row.get("state") not in STATES:
        return None
    entry = {
        "state": row["state"],
        "detail": _short(row.get("detail"), DETAIL_LIMIT),
        "ref": _short(row.get("ref"), REF_LIMIT),
        "time": _whole(row.get("time")),
        "tries": _whole(row.get("tries")),
    }
    if "sent" in row:
        entry["sent"] = _whole(row["sent"])
    if digest_of(row.get("sha256")):
        entry["sha256"] = digest_of(row["sha256"])
    return entry


def _read(document) -> tuple[dict[str, dict[str, dict]], bool]:
    """The rows of a stored ledger that can be used, and whether that was all of them."""
    listed = document.get("files") if isinstance(document, dict) else None
    if not isinstance(listed, dict):
        return {}, False
    kept: dict[str, dict[str, dict]] = {}
    complete = True
    for file_key, services in listed.items():
        if not isinstance(services, dict):
            complete = False
            continue
        for service, row in services.items():
            entry = _entry(row)
            if entry is None:
                complete = False
            else:
                kept.setdefault(file_key, {})[service] = entry
    return kept, complete


class Ledger:
    """Each finished file's outcome at each service, kept across restarts.

    A ledger that cannot be read in full is kept beside the new one before the first save.
    The warning applies to the entire session, even after that save."""

    def __init__(self, path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._files: dict[str, dict[str, dict]] = {}
        self._aside: bytes | Path | None = None
        try:
            stored = self._path.read_bytes()
        except FileNotFoundError:
            self.incomplete = False
            return
        except OSError:
            name = f"{self._path.stem}.unreadable-{secrets.token_hex(6)}"
            self._aside = self._path.with_name(name)
        else:
            try:
                self._files, complete = _read(json.loads(stored.decode("utf-8")))
            except (ValueError, RecursionError):
                complete = False
            if not complete:
                self._aside = stored
        self.incomplete = self._aside is not None

    def get(self, file_key: str) -> dict[str, dict]:
        """The file's entry per service: ``state``, ``detail``, ``ref``, ``time``, ``tries``, for
        a batch a service confirmed in part ``sent``, and ``sha256`` once the file's bytes were
        read for queueing."""
        with self._lock:
            return {service: dict(entry) for service, entry in self._files.get(file_key, {}).items()}

    def entries(self) -> dict[str, dict[str, dict]]:
        with self._lock:
            return {
                file_key: {service: dict(entry) for service, entry in services.items()}
                for file_key, services in self._files.items()
            }

    def match(self, file_key: str, service: str, sha256: str) -> tuple[str, str]:
        """Find the ledger key and status for these bytes without claiming a new row."""
        digest = digest_of(sha256)
        with self._lock:
            original = self._files.get(file_key, {}).get(service)
            if original is None:
                return file_key, "new"
            if not digest:
                return file_key, "unknown"
            if original.get("sha256") == digest:
                return file_key, original["state"]

            # Keep the first receipt at its original key. Include the full name in the hash
            # because long names can share the same visible prefix.
            version = hashlib.sha256(f"{file_key}\0{digest}".encode()).hexdigest()
            suffix = f" [{version}]"
            key = file_key[:_LABEL_LIMIT - len(suffix)] + suffix
            entry = self._files.get(key, {}).get(service)
            if entry is not None:
                if entry.get("sha256") != digest:
                    return key, "conflict"
                return key, entry["state"]
            return key, "changed" if "sha256" in original else "unknown"

    def outcomes(self, sha256: str) -> dict[str, dict]:
        """What each service answered for the file with exactly these bytes, as ``state``,
        ``detail``, ``ref`` and ``time`` per service. Empty when no such file was queued. Where
        the same bytes were queued under two names, the later answer is given."""
        digest = digest_of(sha256)
        latest: dict[str, dict] = {}
        if not digest:
            return latest
        with self._lock:
            for services in self._files.values():
                for service, entry in services.items():
                    if entry.get("sha256") == digest and entry["time"] >= latest.get(service, entry)["time"]:
                        latest[service] = entry
            return {
                service: {name: entry[name] for name in ("state", "detail", "ref", "time")}
                for service, entry in latest.items()
            }

    def set(self, file_key: str, service: str, state: str, detail: str, ref: str, *,
            sent: int | None = None, sha256: str | None = None, tried: bool = True) -> dict:
        """Record where the file stands at a service and save. ``sha256`` is the digest of the
        file's bytes; left out, the one already recorded stays. Use ``tried=False`` when a job's
        answer belongs to an attempt already counted. Raises ``OSError`` when the
        ledger could not be saved; nothing is changed then."""
        if state not in STATES:
            raise ValueError("unknown upload state")
        if sha256 is not None and not digest_of(sha256):
            raise ValueError("expected a SHA-256 digest")
        file_key, service = _label(file_key), _label(service)
        with self._lock:
            before = self._files.get(file_key, {}).get(service, {})
            entry = {
                "state": state,
                "detail": _short(detail, DETAIL_LIMIT),
                "ref": _short(ref, REF_LIMIT),
                "time": int(time.time()),
                "tries": before.get("tries", 0) + (tried and state != PENDING),
            }
            confirmed = before.get("sent") if sent is None else sent
            if confirmed is not None:
                entry["sent"] = _whole(confirmed)
            digest = digest_of(sha256) or before.get("sha256")
            if digest:
                entry["sha256"] = digest
            updated = {**self._files, file_key: {**self._files.get(file_key, {}), service: entry}}
            self._save(updated)
            self._files = updated
            return dict(entry)

    def _save(self, rows: dict) -> None:
        if isinstance(self._aside, Path):
            files.move_new(self._path, self._aside)
        elif self._aside is not None:
            digest = hashlib.sha256(self._aside).hexdigest()[:12]
            name = f"{self._path.stem}.unreadable-{digest}{self._path.suffix}"
            files.atomic_write(self._path.with_name(name), self._aside)
        self._aside = None
        text = json.dumps({"version": 1, "files": rows}, ensure_ascii=False, indent=1, sort_keys=True)
        files.atomic_write(self._path, text.encode("utf-8"))
