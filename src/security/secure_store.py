"""Secure container for app-saved macros (gate-keyed, encrypted at rest).

When ``security.secure_container`` is on or uncertain, new macros are encrypted at rest in a container
under ``~/.cyber-controller/secure/`` and are unreadable while the access gate is locked. The container is
a general category-keyed store, but ``macros`` is currently its only writer (see macro_recorder) — logs are
in-memory/session-only and shared exports (e.g. the WiGLE CSV) are plaintext by design, so this does NOT
encrypt logs/sessions/captures despite earlier wording that implied it.

Key source: a random per-install **container key** stored inside the gate-keyed AES-GCM vault
(:mod:`src.security.vault`, opened at unlock via :func:`access_gate.get_current_vault`).
Removing the gate can leave the vault set to open automatically. In that case only the
account's file permissions protect the macros.

Hardening: encryption happens in-process and :class:`SecureStorage.save` writes the ciphertext blob
directly (AES-256-GCM, authenticated → tamper fails closed; 0600 + owner-only ACL). NO plaintext copy
is ever written to disk, which closes the interception/recovery window for the saved data.

NOTE: explicit *exports* meant to be shared (e.g. a WiGLE wardrive CSV) deliberately do NOT go through
the container — only app-internal saves do.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import stat
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, Callable, Literal, Optional

from src.config import settings
from src.core.storage import paths
from src.security.macro_storage_owner import StorageUnavailable, storage_fence

if TYPE_CHECKING:
    from src.security.encrypted_storage import SecureStorage

log = logging.getLogger(__name__)

_KEY_ENTRY = "secure_container_key"
_MAX_MACRO_CIPHERTEXT_BYTES = 256 * 1024 + 50
_MAX_MACRO_SCAN = 512
_MAX_MACRO_ENTRIES = 64
_MISSING_KEY = object()


class ContainerLocked(StorageUnavailable):
    """An editor operation requires an unlocked gate session."""


class ContainerKeyUnavailable(StorageUnavailable):
    """An editor operation requires an existing authenticated container key."""


def macro_files() -> int | None:
    """Count encrypted files without consulting the vault. None means the count is unknown."""
    try:
        with os.scandir(_macro_dir()) as entries:
            return sum(1 for entry in entries if os.path.normcase(entry.name).endswith(".enc")
                       and entry.is_file())
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def policy(reading: settings.Reading | None = None) -> Literal["on", "off", "unsure"]:
    """Where new macros belong. Only a clean first use or an explicit off allows plain files."""
    with settings._WRITE_LOCK:
        if reading is None:
            reading = settings.read_settings()
        name = "security.secure_container"
        if not reading.rejected.isdisjoint(("security", name)):
            return "unsure"
        if name in reading.saved:
            return "on" if reading.values["security"]["secure_container"] is True else "off"
        if (settings.recovery_outcome() or {}).get("state") == "run_only":
            return "unsure"
        if macro_files() != 0:
            return "unsure"
        # Recovery state is per process. The set-aside file survives unrelated saves and restarts.
        try:
            with os.scandir(paths.file("settings").parent) as entries:
                if any(e.name.startswith("settings.unreadable-") and e.name.endswith(".json")
                       for e in entries):
                    return "unsure"
        except FileNotFoundError:
            return "off"
        except OSError:
            return "unsure"
        return "off"


def enabled() -> bool:
    """Require encryption on uncertainty. Unexpected settings read failures propagate."""
    return policy() != "off"


def container_dir() -> Path:
    return paths.dir("secure")


def _macro_dir() -> Path:
    return container_dir() / "macros"


def entry_path(category: str, name: str) -> Path:
    """Public path of a container entry (the ``.enc`` file). Does not require an unlocked vault."""
    return _path(category, name)


def _container_key(create: bool = False) -> Optional[str]:
    """The container key from the open vault, or None when the vault is locked or stale.

    With *create*, a missing key is made and stored. Only a save does that: a read or a status
    check never writes to the vault.
    """
    from src.security import access_gate

    with access_gate.vault_session() as vault:
        if vault is None or not vault.is_current():
            return None
        key = vault.get(_KEY_ENTRY)
        if not key and create:
            key = secrets.token_hex(32)
            vault.set(_KEY_ENTRY, key)
        return key or None


def _storage_for_key(key: str) -> SecureStorage:
    from src.security.encrypted_storage import SecureStorage

    return SecureStorage(key)


def opened() -> bool:
    """An open vault gives access to existing entries regardless of the new-save policy."""
    from src.security import access_gate

    vault = access_gate.get_current_vault()
    return vault is not None and vault.is_current()


def available() -> bool:
    """Whether new macros belong here and the gate is open. Only a save creates a key."""
    return enabled() and opened()


def _safe_cat(category: str) -> str:
    return "".join(c for c in (category or "misc") if c.isalnum() or c in "-_") or "misc"


def _path(category: str, name: str) -> Path:
    return container_dir() / _safe_cat(category) / (os.path.basename(name) + ".enc")


def is_container_path(path: Any) -> bool:
    """True if *path* points inside the secure container (a ``.enc`` file under the container dir)."""
    try:
        p = Path(path).resolve()
    except Exception:
        return False
    if p.suffix != ".enc":
        return False
    try:
        p.relative_to(container_dir().resolve())
        return True
    except ValueError:
        return False


def _resolve_legacy_path(path: Path) -> Path:
    """Resolve the existing ancestor and append only genuinely missing components."""
    missing: list[str] = []
    while True:
        try:
            return path.resolve(strict=True).joinpath(*reversed(missing))
        except FileNotFoundError:
            if path.name in ("", ".."):
                raise
            try:
                path.lstat()
            except FileNotFoundError:
                missing.append(path.name)
                path = path.parent
                continue
            # An existing dangling entry is ambiguous.
            raise


def _classify_legacy_mutation(path: Path) -> tuple[Path, bool, bool]:
    try:
        if path.name in ("", ".."):
            raise ValueError("missing legacy file name")
        if os.name == "nt":
            names = path.parts[1:] if path.anchor else path.parts
            if len(path.drive) > 2 or any(
                ":" in part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                for part in names if part != ".."
            ):
                raise ValueError("ambiguous Windows legacy path")

        root = _resolve_legacy_path(container_dir())
        entry = _resolve_legacy_path(path.parent) / path.name
        try:
            info = entry.lstat()
        except FileNotFoundError:
            target = entry
        else:
            if (not stat.S_ISREG(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not info.st_ino or info.st_nlink != 1):
                raise ValueError("ambiguous legacy file")
            target = entry.resolve(strict=True)
            if not os.path.samestat(info, target.stat()):
                raise ValueError("legacy file identity differs")

        if os.name == "nt" and any(len(p.drive) != 2 for p in (root, entry, target)):
            raise ValueError("unsupported Windows legacy path namespace")
    except (OSError, RuntimeError, ValueError):
        raise StorageUnavailable("legacy mutation path unavailable") from None

    target_inside = target.is_relative_to(root)
    protected = entry.is_relative_to(root) or target_inside
    return entry, protected, target_inside and target.suffix == ".enc"


@contextmanager
def legacy_file_mutation(path: Path, *, plaintext_export: bool = False):
    """Yield the classified entry under its owner; refuse protected plaintext exports."""
    entry, protected, secured = _classify_legacy_mutation(path)
    lease = storage_fence() if protected else nullcontext()
    with lease:
        if protected:
            entry, _, secured = _classify_legacy_mutation(path)
        if plaintext_export and protected:
            raise StorageUnavailable("plaintext export to protected storage unavailable")
        yield entry, secured


def save(category: str, name: str, data: dict[str, Any]) -> Path:
    """Save only ciphertext. A locked or unavailable container raises without a plain fallback."""
    with storage_fence():
        key = _container_key(create=True)
        if key is None:
            raise RuntimeError("secure container is locked — unlock the access gate first")
        p = _path(category, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        _storage_for_key(key).save(data, p)   # AES-256-GCM ciphertext written directly; 0600 + ACL
        return p


def save_text(category: str, name: str, text: str) -> Path:
    return save(category, name, {"name": name, "text": text})


def load(category: str, name: str) -> Optional[dict[str, Any]]:
    """Decrypt a container entry, or None if locked/missing. Raises on tamper (auth failure)."""
    key = _container_key()
    if key is None:
        return None
    p = _path(category, name)
    if not p.exists():
        return None
    return _storage_for_key(key).load(p)


def decrypt(blob: bytes) -> Optional[dict[str, Any]]:
    """What the bytes of a container entry hold, or None while the container is locked. For a
    caller that read the entry itself, to hash the same bytes it decrypts. Raises on tamper."""
    key = _container_key()
    return None if key is None else _storage_for_key(key).decrypt(blob)


def load_text(category: str, name: str) -> Optional[str]:
    d = load(category, name)
    return None if d is None else d.get("text")


def load_file(path: Any) -> Optional[dict[str, Any]]:
    """Decrypt a specific container ``.enc`` file by path, or None if locked/missing. Raises on tamper."""
    key = _container_key()
    if key is None:
        return None
    p = Path(path)
    if not p.exists():
        return None
    return _storage_for_key(key).load(p)


def list_names(category: str) -> list[str]:
    """Base names of the entries stored in *category* (empty if the container is sealed/absent)."""
    if _container_key() is None:
        return []
    d = container_dir() / _safe_cat(category)
    if not d.is_dir():
        return []
    return sorted(p.name[: -len(".enc")] for p in d.glob("*.enc"))


class _MacroDefinitionStore:
    """The macro editor's view of the container: list, read and compare-and-save entries.

    It lives for one ``with macro_definition_store(...)`` block, on the thread that opened it,
    and holds the container key only for that long. It never creates the key.
    """

    def __init__(self, storage: SecureStorage | None, check_mode: Callable[[], None]) -> None:
        self._storage = storage
        self._check_mode = check_mode
        self._owner: int | None = threading.get_ident()

    def _close(self) -> None:
        self._owner = None
        self._storage = None

    def _require_scope(self) -> None:
        if self._owner != threading.get_ident():
            raise StorageUnavailable("editor storage scope expired")

    def _require_key(self) -> SecureStorage:
        self._require_scope()
        if self._storage is None:
            raise ContainerKeyUnavailable("editor container key unavailable")
        return self._storage

    def entry_id(self, filename: str) -> str:
        root = os.fsencode(os.path.normcase(os.path.abspath(_macro_dir())))
        return hashlib.sha256(
            b"macro-definition-secure-v1\0" + root + b"\0" + os.fsencode(filename)).hexdigest()

    def _path(self, filename: str) -> Path:
        from src.security.encrypted_storage import editor_directory

        if (not filename or filename.startswith(".") or Path(filename).name != filename
                or not os.path.normcase(filename).endswith(".enc")
                or os.name == "nt" and (
                    ":" in filename or PureWindowsPath(filename).is_reserved())):
            raise StorageUnavailable("editor entry name unavailable")
        folder = _macro_dir()
        editor_directory(folder, missing_ok=True)
        return folder / filename

    def entries(self, *, creating: bool = False) -> list[tuple[str, str]]:
        from src.security.encrypted_storage import editor_directory

        self._require_scope()
        folder = _macro_dir()
        if not editor_directory(folder, missing_ok=True):
            return []
        names = []
        with os.scandir(folder) as entries:
            for number, entry in enumerate(entries, 1):
                if number > _MAX_MACRO_SCAN or (creating and number == _MAX_MACRO_SCAN):
                    raise StorageUnavailable("editor directory scan limit exceeded")
                if entry.name.startswith(".") or not os.path.normcase(entry.name).endswith(".enc"):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise StorageUnavailable("editor entry unavailable")
                names.append(entry.name)
                if (len(names) > _MAX_MACRO_ENTRIES
                        or (creating and len(names) == _MAX_MACRO_ENTRIES)):
                    raise StorageUnavailable("editor entry limit exceeded")
        if names:
            self._require_key()
        return [(self.entry_id(name), name) for name in sorted(names)]

    def read(self, filename: str, limit: int) -> tuple[bytes, str, int]:
        return self._require_key().load_bounded(
            self._path(filename), min(limit, _MAX_MACRO_CIPHERTEXT_BYTES),
            self.entry_id(filename).encode("ascii"),
        )

    def save(self, filename: str, data: dict[str, Any], expected: str | None,
             check_catalog: Callable[[int], None]) -> str:
        return self._require_key()._publish_bounded(
            data, self._path(filename), _MAX_MACRO_CIPHERTEXT_BYTES,
            self.entry_id(filename).encode("ascii"), expected, self._check_mode, check_catalog,
        )


@contextmanager
def macro_definition_store(check_mode: Callable[[], None]):
    """Yield the editor's store for the body, under the storage lock.

    *check_mode* is called before anything is read and again before each save. It raises when
    the caller may not use the container any more, for example because the setting was turned
    off. A locked gate raises :class:`ContainerLocked`. The lock is not waited for: when
    another operation holds it this raises ``StorageBusy`` at once.
    """
    from src.security import access_gate

    with access_gate.vault_session(wait=False) as vault:
        check_mode()
        if vault is None:
            raise ContainerLocked("editor container locked")
        key = vault.get_bounded(_KEY_ENTRY, _MISSING_KEY)
        storage = None
        if key is not _MISSING_KEY:
            if (type(key) is not str or len(key) != 64
                    or any(c not in "0123456789abcdef" for c in key)):
                raise ContainerKeyUnavailable("editor container key unavailable")
            storage = _storage_for_key(key)
        store = _MacroDefinitionStore(storage, check_mode)
        try:
            yield store
        finally:
            store._close()
