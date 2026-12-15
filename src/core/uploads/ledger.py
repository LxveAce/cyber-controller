"""The record of what was sent where, and what each service answered."""
from __future__ import annotations

import json
import threading
import time
from hashlib import sha256
from pathlib import Path

from src.core.field import files
from src.core.wardrive_upload import AUTH, DONE, DUPLICATE, NOTHING, REJECTED, RETRY

PENDING = "pending"
SETTLED = (DONE, DUPLICATE, REJECTED, NOTHING)
WAITING = (PENDING, RETRY, AUTH)
STATES = SETTLED + WAITING

DETAIL_LIMIT = 160
REF_LIMIT = 64
_LABEL_LIMIT = 200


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

    Rows are only ever added or brought up to date. A stored ledger that cannot be read in full is
    copied beside the new one before anything is written over it."""

    def __init__(self, path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._files: dict[str, dict[str, dict]] = {}
        self._aside = b""
        try:
            stored = self._path.read_bytes()
        except OSError:
            return
        try:
            self._files, complete = _read(json.loads(stored.decode("utf-8")))
        except ValueError:
            complete = False
        if not complete:
            self._aside = stored

    def get(self, file_key: str) -> dict[str, dict]:
        """The file's entry per service: ``state``, ``detail``, ``ref``, ``time``, ``tries`` and,
        for a batch a service confirmed in part, ``sent``."""
        with self._lock:
            return {service: dict(entry) for service, entry in self._files.get(file_key, {}).items()}

    def entries(self) -> dict[str, dict[str, dict]]:
        with self._lock:
            return {
                file_key: {service: dict(entry) for service, entry in services.items()}
                for file_key, services in self._files.items()
            }

    def set(self, file_key: str, service: str, state: str, detail: str, ref: str, *,
            sent: int | None = None) -> dict:
        """Record where the file stands at a service and save. Raises ``OSError`` when the ledger
        could not be saved; nothing is changed then."""
        if state not in STATES:
            raise ValueError("unknown upload state")
        file_key, service = _label(file_key), _label(service)
        with self._lock:
            before = self._files.get(file_key, {}).get(service, {})
            entry = {
                "state": state,
                "detail": _short(detail, DETAIL_LIMIT),
                "ref": _short(ref, REF_LIMIT),
                "time": int(time.time()),
                "tries": before.get("tries", 0) + (state != PENDING),
            }
            confirmed = before.get("sent") if sent is None else sent
            if confirmed is not None:
                entry["sent"] = _whole(confirmed)
            updated = {**self._files, file_key: {**self._files.get(file_key, {}), service: entry}}
            self._save(updated)
            self._files = updated
            return dict(entry)

    def _save(self, rows: dict) -> None:
        if self._aside:
            name = f"{self._path.stem}.unreadable-{sha256(self._aside).hexdigest()[:12]}{self._path.suffix}"
            files.atomic_write(self._path.with_name(name), self._aside)
            self._aside = b""
        text = json.dumps({"version": 1, "files": rows}, ensure_ascii=False, indent=1, sort_keys=True)
        files.atomic_write(self._path, text.encode("utf-8"))
