"""Encrypted storage — passphrase-protected session data with authenticated AES-256-GCM.

Security policy (hardened):
    * AES-256-GCM (AEAD) is the ONLY cipher. There is NO unauthenticated fallback.
      If the `cryptography` package is unavailable, construction fails closed
      (raises) rather than silently degrading to a malleable XOR keystream.
    * Keys are derived with scrypt (memory-hard) when available, falling back to
      PBKDF2-HMAC-SHA256 (600k iterations) — both via `cryptography`/stdlib, never
      a hand-rolled primitive.
    * The 96-bit nonce is random per message; the 16-byte GCM tag authenticates
      both confidentiality and integrity, so any tampering is detected on decrypt.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import re
import stat
import struct
import tempfile
from pathlib import Path
from typing import Any, Callable

from src.security.macro_storage_owner import StorageUnavailable, require_storage_owner
from src.security.win_acl import restrict_to_current_user, secure_dir

log = logging.getLogger(__name__)

# AES-256-GCM is mandatory. Import at module load; SecureStorage fails closed if absent.
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    _HAS_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover - exercised only on a broken install
    AESGCM = None  # type: ignore[assignment]
    Scrypt = None  # type: ignore[assignment]
    _HAS_CRYPTOGRAPHY = False

_SALT_LEN = 16
_NONCE_LEN = 12  # 96-bit nonce for AES-GCM
_KEY_LEN = 32  # 256-bit key
_TAG_LEN = 16
_PBKDF2_ITERATIONS = 600_000
# scrypt work factors (N must be a power of two). N=2**15 r=8 p=1 ≈ 32 MiB — strong and
# fast enough for an interactive unlock; bump N if the threat model warrants it.
_SCRYPT_N = 2 ** 15
_SCRYPT_R = 8
_SCRYPT_P = 1
_MAGIC = b"CYBC"  # File magic bytes
# Version 2 == scrypt KDF; version 1 (PBKDF2) is still accepted on decrypt for back-compat.
_VERSION = 2
_KDF_PBKDF2 = 1
_KDF_SCRYPT = 2


class CryptoUnavailableError(RuntimeError):
    """Raised when authenticated encryption cannot be provided (fail closed)."""


class StorageConflict(RuntimeError):
    """The expected entry state no longer holds."""


class StorageCommitRejected(RuntimeError):
    """Publication was rejected and the observed entry is still the before-image."""


class StoragePublicationRevoked(StorageCommitRejected):
    """The admitted credential generation changed before replacement."""


class MacroPublicationCheck:
    def __init__(self, check_catalog: Callable[[int], None],
                 publication_guard: Callable[[], contextlib.AbstractContextManager[bool]]) -> None:
        self._check_catalog = check_catalog
        self.publication_guard = publication_guard

    def __call__(self, ciphertext_size: int) -> None:
        self._check_catalog(ciphertext_size)


class StorageCommitUnknown(RuntimeError):
    """Publication was attempted and its result cannot be established."""


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _require_local_ntfs(path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    if len(path.drive) != 2 or not path.drive.endswith(":"):
        raise StorageUnavailable("editor storage volume unavailable")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel.GetDriveTypeW.restype = wintypes.UINT
    kernel.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPDWORD,
        wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD,
    ]
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    filesystem = ctypes.create_unicode_buffer(32)
    if (kernel.GetDriveTypeW(path.anchor) != 3 or not kernel.GetVolumeInformationW(
            path.anchor, None, 0, None, None, None, filesystem, len(filesystem))
            or filesystem.value != "NTFS"):
        raise StorageUnavailable("editor storage volume unavailable")


def editor_directory(path: Path, *, missing_ok: bool = False) -> bool:
    """Admit a directory chain for bounded editor storage without creating it."""
    path = Path(os.path.abspath(path))
    if os.name == "nt":
        _require_local_ntfs(path)
    owner = None if os.name == "nt" else os.geteuid()
    parent_info = None
    for folder in reversed((path, *path.parents)):
        try:
            info = folder.lstat()
        except FileNotFoundError:
            if (missing_ok and parent_info is not None
                    and (owner is None or parent_info.st_uid == owner)):
                return False
            raise
        if (not stat.S_ISDIR(info.st_mode) or _reparse(info)
                or owner is not None and (info.st_uid not in (0, owner) or info.st_mode & 0o022)):
            raise StorageUnavailable("editor storage directory unavailable")
        parent_info = info
    if owner is not None and parent_info.st_uid != owner:
        raise StorageUnavailable("editor storage directory owner unavailable")
    return True


def file_stamp(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_file_attributes", 0))


def _open_regular_blob(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def read_bounded_file(path: Path, limit: int, *, initial: os.stat_result | None = None) -> bytes:
    """Read one stable regular file within a hard byte limit, before any decoding."""
    before = path.lstat() if initial is None else initial
    if (not stat.S_ISREG(before.st_mode) or _reparse(before) or not before.st_ino
            or before.st_nlink != 1 or not 0 <= before.st_size <= limit):
        raise StorageUnavailable("bounded storage file unavailable")
    with open(path, "rb", opener=_open_regular_blob) as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or not os.path.samestat(before, opened) or opened.st_size != before.st_size
                or opened.st_mtime_ns != before.st_mtime_ns):
            raise StorageUnavailable("bounded storage file changed")
        blob = stream.read(limit + 1)
        if (len(blob) != before.st_size
                or file_stamp(os.fstat(stream.fileno())) != file_stamp(opened)):
            raise StorageUnavailable("bounded storage file changed")
    if file_stamp(path.lstat()) != file_stamp(before):
        raise StorageUnavailable("bounded storage file changed")
    return blob


_LOWER_HEX = re.compile(r"[0-9a-f]*")


def fixed_hex(value, nbytes: int) -> bytes | None:
    """*value* as bytes when it is exactly *nbytes* written in lowercase hex, which is how every
    writer here writes a salt, a hash, a nonce and a key. None for anything else."""
    if type(value) is not str or len(value) != 2 * nbytes or not _LOWER_HEX.fullmatch(value):
        return None
    return bytes.fromhex(value)


def parse_bounded_json(blob: bytes) -> Any:
    """Decode bounded trusted-format bytes without ambiguous fields or large integers."""
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate JSON field")
            obj[key] = value
        return obj

    def bounded_integer(token):
        if len(token) > 17:
            raise ValueError("JSON integer out of range")
        value = int(token)
        if abs(value) > (1 << 53) - 1:
            raise ValueError("JSON integer out of range")
        return value

    def bounded_float(token):
        if len(token) > 128:
            raise ValueError("JSON number out of range")
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("JSON number out of range")
        return value

    def invalid_constant(_):
        raise ValueError("non-finite JSON constant")

    return json.loads(blob.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_int=bounded_integer, parse_float=bounded_float,
                      parse_constant=invalid_constant)


def _require_crypto() -> None:
    if not _HAS_CRYPTOGRAPHY:
        raise CryptoUnavailableError(
            "SecureStorage requires the `cryptography` package for authenticated "
            "AES-256-GCM encryption. Install it (`pip install cryptography`) — there "
            "is intentionally NO unauthenticated fallback."
        )


def _derive_key(passphrase: str, salt: bytes, kdf: int = _KDF_SCRYPT) -> bytes:
    """Derive a 256-bit key from *passphrase* and *salt*.

    Uses scrypt (memory-hard) for new vaults; PBKDF2-HMAC-SHA256 is supported so
    that version-1 vaults written before the scrypt upgrade still decrypt.
    """
    pw = passphrase.encode("utf-8")
    if kdf == _KDF_SCRYPT:
        _require_crypto()
        return Scrypt(salt=salt, length=_KEY_LEN, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P).derive(pw)
    # PBKDF2 path (stdlib) — only for reading legacy v1 blobs.
    return hashlib.pbkdf2_hmac("sha256", pw, salt, _PBKDF2_ITERATIONS, dklen=_KEY_LEN)


class SecureStorage:
    """Encrypt/decrypt arbitrary session data with a master passphrase.

    Storage format (binary):
        MAGIC (4 B) | VERSION (1 B) | KDF (1 B) | SALT (16 B) | NONCE (12 B) | CIPHERTEXT+TAG

    AES-256-GCM is the only cipher; the ciphertext includes a 16-byte authentication
    tag, so tampering is always detected on :meth:`decrypt` (it raises ``ValueError``).
    """

    def __init__(self, passphrase: str) -> None:
        _require_crypto()  # fail closed before any data is touched
        if not passphrase:
            raise ValueError("SecureStorage passphrase must not be empty")
        self._passphrase = passphrase
        log.info("SecureStorage: AES-256-GCM (scrypt KDF) initialised")

    # ── Encrypt / Decrypt ────────────────────────────────────────────

    def encrypt(self, data: dict[str, Any]) -> bytes:
        """Serialize *data* to JSON and encrypt it with AES-256-GCM.

        Returns:
            Raw ciphertext blob including header, KDF id, salt, and nonce.
        """
        _require_crypto()
        plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return self._encrypt_payload(plaintext)

    def _encrypt_payload(self, plaintext: bytes) -> bytes:
        salt = os.urandom(_SALT_LEN)
        nonce = os.urandom(_NONCE_LEN)
        key = _derive_key(self._passphrase, salt, kdf=_KDF_SCRYPT)
        ct = AESGCM(key).encrypt(nonce, plaintext, None)
        header = _MAGIC + struct.pack("BB", _VERSION, _KDF_SCRYPT)
        return header + salt + nonce + ct

    def decrypt(self, blob: bytes) -> dict[str, Any]:
        """Decrypt a blob produced by :meth:`encrypt`.

        Returns:
            The original dict.

        Raises:
            ValueError: On bad magic, wrong passphrase, or tampered/corrupted data
                (the GCM tag check fails closed).
        """
        plaintext = self._decrypt_payload(blob)
        try:
            return json.loads(plaintext.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Decrypted data is not valid JSON") from exc

    def _decrypt_payload(self, blob: bytes) -> bytes:
        _require_crypto()
        # v2 layout adds a KDF byte after VERSION; v1 had only VERSION then SALT.
        if len(blob) < len(_MAGIC) + 1 + _SALT_LEN + _NONCE_LEN:
            raise ValueError("Blob too short to be valid")
        if blob[:4] != _MAGIC:
            raise ValueError("Invalid file magic — not a CyberController vault")
        version = blob[4]
        if version == 1:
            kdf = _KDF_PBKDF2
            offset = 5
        elif version == 2:
            if len(blob) < len(_MAGIC) + 2 + _SALT_LEN + _NONCE_LEN:
                raise ValueError("Blob too short to be valid")
            kdf = blob[5]
            offset = 6
        else:
            raise ValueError(f"Unsupported vault version: {version}")

        salt = blob[offset:offset + _SALT_LEN]
        offset += _SALT_LEN
        nonce = blob[offset:offset + _NONCE_LEN]
        offset += _NONCE_LEN
        ct = blob[offset:]

        key = _derive_key(self._passphrase, salt, kdf=kdf)
        try:
            return AESGCM(key).decrypt(nonce, ct, None)
        except Exception as exc:  # InvalidTag etc. — never leak which
            raise ValueError("Decryption failed — wrong passphrase or tampered data") from exc

    # ── File operations ──────────────────────────────────────────────

    def save(self, data: dict[str, Any], path: str | Path) -> None:
        """Encrypt and write *data* to *path* with owner-only (0600) permissions."""
        path = Path(path)
        # L-1: owner-only NTFS ACL on Windows (the 0600 below is a no-op there) so the
        # encrypted vault isn't left readable by other local accounts.
        secure_dir(path.parent)
        blob = self.encrypt(data)
        with self._stage(path, blob) as temp:
            os.replace(temp, path)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
        restrict_to_current_user(path)
        log.info("Secure storage saved: %s", path)

    @staticmethod
    @contextlib.contextmanager
    def _stage(path: Path, blob: bytes, *, private: bool = False):
        prefix = ".macro-" if private else path.name + "."
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as stream:
                with contextlib.suppress(OSError):
                    os.chmod(temp, 0o600)
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            if private and os.name == "nt" and not restrict_to_current_user(temp):
                raise StorageUnavailable("editor ciphertext ACL unavailable")
            yield temp
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temp)

    @staticmethod
    def _revision(scope: bytes, blob: bytes) -> str:
        return hashlib.sha256(scope + blob).hexdigest()

    def load_bounded(self, path: Path, limit: int, scope: bytes) -> tuple[bytes, str, int]:
        """Return authenticated payload bytes, a scoped ciphertext revision and bytes charged."""
        blob = read_bounded_file(path, limit)
        return self._decrypt_payload(blob), self._revision(scope, blob), len(blob)

    def _entry_revision(self, path: Path, limit: int, scope: bytes) -> str | None:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        return self._revision(scope, read_bounded_file(path, limit, initial=info))

    def _publish_bounded(self, data: dict[str, Any], path: Path, limit: int, scope: bytes,
                         expected: str | None, check_mode: Callable[[], None],
                         check_catalog: Callable[[int], None]) -> str:
        """Compare and publish once inside an authenticated storage scope."""
        require_storage_owner()
        if expected is None:
            # Even an unreadable or nonregular object at the create target is occupied.
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            else:
                raise StorageConflict("entry already exists")
        else:
            try:
                _, observed, _ = self.load_bounded(path, limit, scope)
            except FileNotFoundError:
                raise StorageConflict("entry revision changed") from None
            if observed != expected:
                raise StorageConflict("entry revision changed")

        plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
        if len(plaintext) + len(_MAGIC) + 2 + _SALT_LEN + _NONCE_LEN + _TAG_LEN > limit:
            raise StorageUnavailable("editor ciphertext limit exceeded")
        blob = self._encrypt_payload(plaintext)
        revision = self._revision(scope, blob)
        if revision == expected:
            raise StorageUnavailable("entry revision did not advance")
        check_catalog(len(blob))
        editor_directory(path.parent, missing_ok=True)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        editor_directory(path.parent)
        windows = os.name == "nt"
        if windows and not secure_dir(path.parent):
            raise StorageUnavailable("editor storage directory ACL unavailable")
        with self._stage(path, blob, private=True) as temp:
            if self._entry_revision(path, limit, scope) != expected:
                raise StorageConflict("entry revision changed")
            check_mode()
            publication = (
                check_catalog.publication_guard()
                if isinstance(check_catalog, MacroPublicationCheck)
                else contextlib.nullcontext(True)
            )
            attempted = False
            body_error: BaseException | None = None
            try:
                with publication as current:
                    try:
                        if not current:
                            raise StoragePublicationRevoked("credential generation changed")
                        attempted = True
                        os.replace(temp, path)
                    except BaseException as error:
                        body_error = error
                        raise
                if body_error is not None:
                    raise body_error
            except Exception:
                if not attempted:
                    raise
                try:
                    observed = self._entry_revision(path, limit, scope)
                except Exception:
                    raise StorageCommitUnknown("entry publication unconfirmed") from None
                if observed == expected:
                    raise StorageCommitRejected("entry publication rejected") from None
                if observed != revision:
                    raise StorageCommitUnknown("entry publication unconfirmed") from None
        return revision

    def load(self, path: str | Path) -> dict[str, Any]:
        """Read and decrypt the vault at *path*."""
        path = Path(path)
        blob = path.read_bytes()
        data = self.decrypt(blob)
        log.info("Secure storage loaded: %s", path)
        return data


# Backwards-compatible constant-time comparison helper for callers that previously
# leaned on this module for secret comparison (e.g. web auth). Kept here so security
# primitives live in one place.
def constant_time_equals(a: str, b: str) -> bool:
    """Constant-time string comparison (UTF-8) to resist timing side-channels."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
