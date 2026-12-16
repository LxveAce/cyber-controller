"""Gate-keyed encrypted vault — sensitive data stays AES-256-GCM encrypted at rest and is
inaccessible until an access-gate factor (admin password and/or physical USB key) is provided.

Design (LUKS-style keyslots, defense-in-depth behind the launch gate):
  * A random 32-byte Data Encryption Key (DEK) encrypts the vault data file (AES-256-GCM).
  * The DEK is *key-wrapped* under each configured factor: KEK = scrypt(factor_secret, salt);
    slot = AES-256-GCM(KEK).encrypt(DEK). Unlocking ANY configured factor unwraps the DEK.
  * Under the gate policy ``both`` the password and the key have no slot each. They share one,
    ``both``, wrapped by the two together (:func:`joint_secret`), so neither opens it alone.
  * Neither the factor secrets nor the DEK are ever written to disk in the clear. Without a factor
    the DEK is unrecoverable, so `vault.enc` stays opaque ciphertext (the access requirement).
  * Adding a new factor (keyslot) requires an EXISTING factor to first unwrap the DEK — so you can
    never silently clobber/relock a vault you cannot currently open.

This is the at-rest counterpart to the startup access gate: even if the launch gate is bypassed or
its config is deleted, the data in the vault remains encrypted and unreadable without the password/key.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.security.encrypted_storage import (
    editor_directory,
    fixed_hex,
    parse_bounded_json,
    read_bounded_file,
)
from src.security.macro_storage_owner import StorageUnavailable, storage_fence
from src.security.win_acl import restrict_to_current_user, secure_dir

_DEFAULT_DIR = Path.home() / ".cyber-controller"
_HDR_NAME = "vault.hdr.json"   # keyslots + salt + check token (no secrets, no DEK in the clear)
_DATA_NAME = "vault.enc"       # AES-256-GCM(DEK) over the JSON payload
_CHECK_TOKEN = b"cyber-controller-vault-v1"

_N, _R, _P, _DKLEN = 2 ** 15, 8, 1, 32
_MAXMEM = 128 * 1024 * 1024

#: What a factor's second slot is called while its secret is being changed. See Vault.stage.
STAGED = "-next"

#: The slot that the password and the key open together, for a gate whose policy is ``both``.
JOINT = "both"
_JOINT_TAG = b"cyber-controller vault: the password and the key together, v1\x00"
_KEY_BYTES = 32
RECOVERY = "recovery"
#: Every slot this version writes. A header that holds another is not changed over to the joint
#: slot by this version: that slot may be a later version's factor.
_KNOWN = frozenset(name + end for name in ("password", "key", RECOVERY, "open", JOINT)
                   for end in ("", STAGED))
#: The header's record that its recovery slot was seen to open this vault. See
#: Vault.prove_recovery.
_PROOF = "recovery_proof"
_PROOF_TAG = b"cyber-controller vault: this recovery slot opened this vault, v2\x00"
#: How a header that is being changed over is named while it is written beside the header.
_CANDIDATE = ".candidate"
_ONE_FACTOR = frozenset(name + end for name in ("password", "key") for end in ("", STAGED))
_BESIDE_JOINT = ("the vault holds the joint slot of the policy both, and a slot of the password "
                 "or the key alone is put beside it only by a change of policy")

# What a header may hold. A slot's name is a factor's, and a version that knows more factors
# than this one may have written one this version never asks for, so a name is admitted by its
# form and not from a list. Everything else is exactly what every released writer produced.
_SLOT_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
_SALT_BYTES, _NONCE_BYTES, _TAG_BYTES, _DEK_BYTES = 16, 12, 16, 32
_MAX_HEADER_BYTES = 64 * 1024
_MAX_VAULT_BYTES = 16 * 1024 * 1024


class NeedExistingFactor(Exception):
    """Raised when adding a keyslot but no currently-available factor can unwrap the DEK."""


class NotJoined(Exception):
    """The vault was not changed over to the joint slot. The header in place is the one from
    before, byte for byte."""


class JoinInDoubt(Exception):
    """Putting the changed-over header in place failed, and the header there afterwards could
    not be read. Whether it is the one from before or the changed-over one is not known."""


def _dir() -> Path:
    return Path(os.environ.get("CC_VAULT_DIR") or _DEFAULT_DIR)


_MAX_EDITOR_HEADER_BYTES = 64 * 1024
_MAX_EDITOR_VAULT_BYTES = 1024 * 1024


def _hdr_path() -> Path:
    return _dir() / _HDR_NAME


def _data_path() -> Path:
    return _dir() / _DATA_NAME


def _scrypt(secret: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(secret, salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN, maxmem=_MAXMEM)


def _atomic_write(path: Path, data: bytes) -> None:
    """Write *data* to *path* durably and atomically: a unique temp file in the SAME directory,
    fsync'd, then ``os.replace``d into place.

    The header (wrapped DEK + salt) and the data blob are each a single all-or-nothing object, so a
    plain ``O_TRUNC`` rewrite that is interrupted by power loss / an OS kill between the truncate and
    the completed write leaves a 0-length or partial file — and because there is no second copy, that
    permanently destroys every node key and the secure-container key. os.replace is atomic within a
    filesystem, so a crash leaves EITHER the old file or the complete new one, never a torn hybrid;
    the fsync flushes the data blocks before the rename commits. Mirrors flock.checkpoint /
    settings.save_settings, which already write this way. The temp file is created 0600.

    Two limits: the folder itself is not synced, and the header and the data are two writes, not
    one transaction.
    """
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _wrap(dek: bytes, kek: bytes) -> dict:
    nonce = os.urandom(12)
    return {"nonce": nonce.hex(), "ct": AESGCM(kek).encrypt(nonce, dek, None).hex()}


def joint_secret(password: bytes, key: bytes) -> bytes:
    """What the joint slot is wrapped by. The length of the password is written before it, so no
    other pair, and neither factor alone, makes the same bytes.

    Raises:
        ValueError: the password is empty, or the key is not a key's 32 bytes.
    """
    if type(password) is not bytes or not password:
        raise ValueError("the joint slot needs a password")
    if type(key) is not bytes or len(key) != _KEY_BYTES:
        raise ValueError(f"the joint slot needs a key of {_KEY_BYTES} bytes")
    return _JOINT_TAG + len(password).to_bytes(4, "big") + password + key


def _offered(available: dict):
    """``(slot name, secret)`` for each secret in *available*, and for the joint slot when the
    password and the key are both there."""
    try:
        yield JOINT, joint_secret(available["password"], available["key"])
    except (KeyError, ValueError):
        pass
    yield from available.items()


def _unwrap(slot: dict, kek: bytes) -> Optional[bytes]:
    try:
        return AESGCM(kek).decrypt(bytes.fromhex(slot["nonce"]), bytes.fromhex(slot["ct"]), None)
    except Exception:
        return None


# ── header / status ──────────────────────────────────────────────────

def exists() -> bool:
    """True if a vault (header or data) is present — used by the gate's tamper fail-closed check."""
    return _hdr_path().exists() or _data_path().exists()


def is_provisioned() -> bool:
    return _hdr_path().exists()


def factors() -> list[str]:
    """The factors that have a slot in use. A slot that is only staged is not one yet."""
    if not is_provisioned():
        return []
    return [name for name in _load_hdr().get("slots", {}) if not name.endswith(STAGED)]


def staged() -> list[str]:
    """The factors with a change in progress: each has a second slot waiting to take the place
    of the first."""
    if not is_provisioned():
        return []
    return [name[:-len(STAGED)] for name in _load_hdr().get("slots", {}) if name.endswith(STAGED)]


def _is_wrapped(slot, plain_bytes: int) -> bool:
    """True for ``{"nonce", "ct"}`` holding a nonce and *plain_bytes* of data with its tag."""
    return (type(slot) is dict and set(slot) == {"nonce", "ct"}
            and fixed_hex(slot["nonce"], _NONCE_BYTES) is not None
            and fixed_hex(slot["ct"], plain_bytes + _TAG_BYTES) is not None)


def _admit_header(raw) -> dict:
    """*raw* if it is a header as this app writes one. A top-level field this version does not
    know is kept: a newer version may have written it.

    Raises:
        ValueError: it is not.
    """
    if type(raw) is not dict or type(raw.get("version")) is not int or raw["version"] != 1:
        raise ValueError("not a vault header of a version this app reads")
    if fixed_hex(raw.get("salt"), _SALT_BYTES) is None:
        raise ValueError("the header's salt is not what this app writes")
    slots = raw.get("slots")
    if type(slots) is not dict or not slots:
        raise ValueError("the header has no slots")
    for name, slot in slots.items():
        if not _SLOT_NAME.fullmatch(name) or not _is_wrapped(slot, _DEK_BYTES):
            raise ValueError("the header has a slot that is not what this app writes")
    if not _is_wrapped(raw.get("check"), len(_CHECK_TOKEN)):
        raise ValueError("the header's check is not what this app writes")
    return raw


def _read_hdr() -> tuple[str, dict]:
    """The header as ``(state, header)``. The state is ``absent``, ``ok`` or ``corrupt``, and a
    header that is not ``ok`` comes back empty: it opens nothing and nothing is written over it."""
    p = _hdr_path()
    try:
        if not p.exists():
            return "absent", {}
        if p.stat().st_size > _MAX_HEADER_BYTES:
            raise ValueError("the header is too large to be one")
        return "ok", _admit_header(parse_bounded_json(p.read_bytes()))
    except (OSError, ValueError):
        return "corrupt", {}


def _load_hdr() -> dict:
    return _read_hdr()[1]


def header_state() -> str:
    """``absent``, ``ok`` or ``corrupt``."""
    return _read_hdr()[0]


def generation() -> Optional[str]:
    """What tells this vault from another one made in the same place: its check, which no
    change of its slots alters. None when there is no header that can be read."""
    hdr = _load_hdr()
    return hdr["check"]["ct"] if hdr else None


def _save_hdr(hdr: dict) -> None:
    p = _hdr_path()
    secure_dir(p.parent)
    # vault.hdr.json is the ONLY wrapped copy of the DEK + salt; a torn write makes the whole vault
    # permanently unopenable by every factor, so it must be written atomically (temp + fsync + replace).
    _atomic_write(p, json.dumps(hdr, indent=2).encode("utf-8"))
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    restrict_to_current_user(p)


def _dek_from(hdr: dict, available: dict) -> Optional[bytes]:
    # A valid-JSON-but-incomplete header (missing 'salt') must not raise a raw KeyError out of
    # set_factor; treat it as unusable so the caller gets NeedExistingFactor / an empty factor list.
    salt_hex = hdr.get("salt")
    if not salt_hex:
        return None
    for name, secret in _offered(available):
        found = _slot_opened_by(hdr, name, secret)
        if found is not None:
            return found[1]
    return None


def _slot_opened_by(hdr: dict, name: str, secret: Optional[bytes]) -> Optional[tuple[str, bytes]]:
    """Which slot of *name* the secret opens, the one in use or the staged one, with the key it
    yields. None when it opens neither."""
    salt_hex = hdr.get("salt")
    if not salt_hex or secret is None:
        return None
    slots, chk, kek = hdr.get("slots", {}), hdr.get("check"), None
    for slot_name in (name, name + STAGED):
        slot = slots.get(slot_name)
        if not slot:
            continue
        kek = kek or _scrypt(secret, bytes.fromhex(salt_hex))
        dek = _unwrap(slot, kek)
        if dek is not None and (not chk or _check_ok(dek, chk)):
            return slot_name, dek
    return None


def _check_ok(dek: bytes, chk: dict) -> bool:
    try:
        pt = AESGCM(dek).decrypt(bytes.fromhex(chk["nonce"]), bytes.fromhex(chk["ct"]), None)
        return pt == _CHECK_TOKEN
    except Exception:
        return False


def _proof_of(dek: bytes, slot: dict, gate_code: bytes) -> str:
    """A check of *slot*'s bytes and of *gate_code*, which names the code the gate accepts,
    made with the vault's key: only whoever has the key can make it, and another slot or
    another code of the gate does not match it."""
    said = json.dumps({"slot": slot, "gate_code": gate_code.hex()}, sort_keys=True)
    return hmac.new(dek, _PROOF_TAG + said.encode("utf-8"), hashlib.sha256).hexdigest()


def _read_data_with(dek: bytes) -> None:
    """Read the vault's data with *dek*, as a reader would.

    Raises:
        ValueError: it is not data this key reads.
    """
    p = _data_path()
    if not p.exists():
        return
    if p.stat().st_size > _MAX_VAULT_BYTES:
        raise ValueError("larger than any vault")
    blob = p.read_bytes()
    try:
        data = json.loads(AESGCM(dek).decrypt(blob[:12], blob[12:], None).decode("utf-8"))
    except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
        raise ValueError("vault data corrupt or tampered") from exc
    if type(data) is not dict:
        raise ValueError("not a vault's contents")


def _drop_candidate(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


def _verify_candidate(path: Path, dek: bytes, joint: bytes) -> None:
    """Read the written candidate back as the header would be read, open its joint slot with
    *joint*, and read the data with what it yields.

    Raises:
        ValueError: any of that failed.
    """
    hdr = _admit_header(parse_bounded_json(path.read_bytes()))
    found = _slot_opened_by(hdr, JOINT, joint)
    if found != (JOINT, dek) or not _check_ok(dek, hdr["check"]):
        raise ValueError("the joint slot of the new header does not open the vault")
    _read_data_with(dek)


def _replace_header(candidate: dict, dek: bytes, joint: bytes) -> None:
    """Put *candidate* in the header's place, once it is on disk beside it and reads back.

    A candidate is never opened as a header: only the header's own name is. One that an ended
    process left is inert, and is removed here under the store's lock.

    Raises:
        NotJoined: the header in place is the one from before, byte for byte.
        JoinInDoubt: the replace failed and the header could not be read afterwards.
    """
    path = _hdr_path()
    for left in path.parent.glob(path.name + ".*" + _CANDIDATE):
        _drop_candidate(left)
    made = None
    try:
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".",
                                    suffix=_CANDIDATE)
        made = Path(name)
        with os.fdopen(fd, "wb") as fh:
            fh.write(json.dumps(candidate, indent=2).encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        restrict_to_current_user(made)
        _verify_candidate(made, dek, joint)
    except Exception as failed:
        if made is not None:
            _drop_candidate(made)
        raise NotJoined("the changed-over header could not be written and read back") \
            from failed
    except BaseException:
        if made is not None:
            _drop_candidate(made)
        raise
    try:
        os.replace(made, path)
    except OSError as failed:
        _drop_candidate(made)
        state, now = _read_hdr()
        if state == "ok" and now["slots"] == candidate["slots"]:
            return
        if state == "ok":
            raise NotJoined("the changed-over header could not be put in place") from failed
        raise JoinInDoubt("the header could not be read after its replace failed") from failed


# ── provisioning ─────────────────────────────────────────────────────

def set_factor(name: str, secret: bytes, unlock_with: Optional[dict] = None) -> None:
    """Create the vault (first factor) or add/replace a keyslot for *name*.

    Adding to an existing vault requires the DEK, obtained by unwrapping with *unlock_with* (a dict
    of currently-available factor secrets) or with *name* itself if it was already a slot. Raises
    :class:`NeedExistingFactor` if the vault exists and cannot be unlocked.
    """
    if type(name) is not str or not _SLOT_NAME.fullmatch(name) or name.endswith(STAGED):
        raise ValueError(f"{name!r} is not a factor's name")
    if type(secret) is not bytes or not secret:
        raise ValueError("a factor's secret is bytes, and not empty")
    with storage_fence():
        _set_factor_locked(name, secret, unlock_with)


def _set_factor_locked(name: str, secret: bytes, unlock_with: Optional[dict]) -> None:
    hdr = _load_hdr()
    if not hdr:
        # _load_hdr() returns {} for BOTH "no vault yet" AND "vault present but its header could not be
        # read" (truncated/corrupt JSON, or a transient AV/indexer file lock). Re-provisioning in the
        # latter case would mint a fresh random DEK and _save_hdr() over the header, orphaning vault.enc
        # — every wrapped node key + the secure-container key becomes permanently undecryptable, with no
        # error and no prompt. Fail closed: only create a brand-new vault when NOTHING is on disk.
        if exists():
            raise NeedExistingFactor(
                f"cannot set the '{name}' keyslot: a vault is present but its header could not be read "
                "(corrupt, truncated, or temporarily locked by another process). Refusing to "
                "re-provision, which would permanently destroy the existing encrypted keys. Close "
                "whatever is locking the file, restore the header, or remove the vault files to start over."
            )
        dek = os.urandom(32)
        salt = os.urandom(16)
        nonce = os.urandom(12)
        hdr = {
            "version": 1,
            "salt": salt.hex(),
            "slots": {name: _wrap(dek, _scrypt(secret, salt))},
            "check": {"nonce": nonce.hex(), "ct": AESGCM(dek).encrypt(nonce, _CHECK_TOKEN, None).hex()},
        }
        _save_hdr(hdr)
        return
    if name in _ONE_FACTOR and JOINT in hdr.get("slots", {}):
        raise ValueError(_BESIDE_JOINT)
    avail = dict(unlock_with or {})
    # A re-set of the SAME factor can unlock itself with the new secret — but only if the caller did
    # not supply that factor's CURRENT secret in unlock_with. When CHANGING a slot's secret (e.g. a
    # password change), unlock_with[name] is the OLD secret that still unwraps the DEK; overwriting it
    # with the new secret here would leave no way to unwrap and desync the slot (SEC).
    avail.setdefault(name, secret)
    dek = _dek_from(hdr, avail)
    if dek is None:
        raise NeedExistingFactor(
            f"cannot add the '{name}' keyslot: provide an existing factor (password or present key) "
            "that already unlocks the vault."
        )
    salt = bytes.fromhex(hdr["salt"])
    hdr.setdefault("slots", {})[name] = _wrap(dek, _scrypt(secret, salt))
    _save_hdr(hdr)


def remove_factor(name: str) -> None:
    with storage_fence():
        hdr = _load_hdr()
        slots = hdr.get("slots", {})
        if name in slots and len(slots) > 1:
            del slots[name]
            _save_hdr(hdr)


# ── open / use ───────────────────────────────────────────────────────

class Vault:
    """Decrypted handle over the vault data (AES-256-GCM under the DEK). Data on disk is ciphertext."""

    def __init__(self, dek: bytes) -> None:
        self._dek = dek
        self._opened_dir: Path | None = None
        self._header_check: dict | None = None
        self._data_seen = False

    def _require_current(self, *, bounded: bool = False) -> None:
        if self._opened_dir is None:
            if bounded:
                raise StorageUnavailable("gate vault unavailable")
            return
        if self._opened_dir != Path(os.path.abspath(_dir())):
            raise StorageUnavailable("gate vault changed")
        if bounded:
            editor_directory(self._opened_dir)
            header = parse_bounded_json(read_bounded_file(_hdr_path(), _MAX_EDITOR_HEADER_BYTES))
            if (type(header) is not dict or header.get("version") != 1
                    or self._header_check is None):
                raise StorageUnavailable("gate vault generation unavailable")
        else:
            header = _load_hdr()
        if (self._header_check is None or header.get("check") != self._header_check
                or not _check_ok(self._dek, self._header_check)):
            raise StorageUnavailable("gate vault generation changed")
        if self._data_seen and not _data_path().exists():
            raise StorageUnavailable("gate vault data no longer present")

    def is_current(self) -> bool:
        """True while this handle still matches the vault on disk: same folder, same header.

        A handle goes stale when the vault is replaced or removed under it, for example by a
        gate command run in another process. Saving through a stale handle would write data
        the header on disk cannot open, so :meth:`save` refuses, and callers ask here first.
        """
        try:
            self._require_current()
        except StorageUnavailable:
            return False
        return True

    def _decrypt_data(self, blob: bytes) -> bytes:
        if len(blob) < 12 + 16:
            raise ValueError("vault data corrupt or tampered")
        nonce, ct = blob[:12], blob[12:]
        return AESGCM(self._dek).decrypt(nonce, ct, None)

    def load(self) -> dict:
        p = _data_path()
        if not p.exists():
            return {}
        try:
            if p.stat().st_size > _MAX_VAULT_BYTES:
                raise ValueError("larger than any vault")
            data = json.loads(self._decrypt_data(p.read_bytes()).decode("utf-8"))
            if type(data) is not dict:
                raise ValueError("not a vault's contents")
        except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
            raise ValueError("vault data corrupt or tampered") from exc
        self._data_seen = True
        return data

    def get_bounded(self, key: str, default=None):
        """Read an entry of the current gate generation without provisioning it."""
        with storage_fence():
            self._require_current(bounded=True)
            path = _data_path()
            try:
                info = path.lstat()
            except FileNotFoundError:
                if self._data_seen:
                    raise StorageUnavailable("gate vault data no longer present") from None
                return default
            blob = read_bounded_file(path, _MAX_EDITOR_VAULT_BYTES, initial=info)
            data = parse_bounded_json(self._decrypt_data(blob))
            if type(data) is not dict:
                raise StorageUnavailable("gate vault payload unavailable")
            self._data_seen = True
            return data.get(key, default)

    def save(self, data: dict) -> None:
        if type(data) is not dict:
            raise ValueError("a vault holds one object")
        with storage_fence():
            self._require_current()
            p = _data_path()
            secure_dir(p.parent)
            nonce = os.urandom(12)
            ct = AESGCM(self._dek).encrypt(nonce, json.dumps(data).encode("utf-8"), None)
            _atomic_write(p, nonce + ct)
            self._data_seen = True
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
            restrict_to_current_user(p)

    # ── changing a factor's secret ────────────────────────────────────
    # The gate's verifier, a key file on a stick and this vault's slot all have to agree on a
    # factor's secret, and they cannot be written together. So a change is made in two steps.
    # The new secret gets a second slot (stage). When the rest of the change is done, that slot
    # takes the place of the first (promote). In between both secrets open the vault, and a
    # crash at any moment leaves one of them that still does.

    def _edit_slots(self, edit, *, beside_joint: bool = False) -> bool:
        """Apply *edit(slots, wrap)* to the header on disk. True when it changed something.

        Raises:
            ValueError: the edit wraps a new slot for the password or the key alone beside the
                joint slot, and *beside_joint* does not say that a change of policy does that.
        """
        with storage_fence():
            self._require_current()
            hdr = _load_hdr()
            salt_hex = hdr.get("salt")
            if not salt_hex:
                raise StorageUnavailable("gate vault header unavailable")
            salt = bytes.fromhex(salt_hex)
            was = dict(hdr.get("slots", {}))
            before = json.dumps(was, sort_keys=True)
            edit(hdr.setdefault("slots", {}),
                 lambda secret: _wrap(self._dek, _scrypt(secret, salt)))
            if json.dumps(hdr["slots"], sort_keys=True) == before:
                return False
            # A slot moved from one name to another, as a promotion moves one, is not new.
            if JOINT in was and not beside_joint and any(
                    slot not in was.values() for name, slot in hdr["slots"].items()
                    if name in _ONE_FACTOR):
                raise ValueError(_BESIDE_JOINT)
            try:
                _save_hdr(hdr)
            except OSError:
                if _load_hdr() != hdr:
                    raise
            return True

    def beside_joint(self, name: str, secret: bytes) -> bool:
        """Give *name* a slot wrapped by *secret* beside the joint slot, for a change of policy
        away from ``both``: the one writer that may. True when a slot was written."""
        return self._edit_slots(lambda slots, wrap: slots.__setitem__(name, wrap(secret)),
                                beside_joint=True)

    def slot_opened_by(self, name: str, secret: bytes) -> Optional[str]:
        """The slot of *name* that *secret* opens: ``name``, the staged ``name-next``, or None."""
        with storage_fence():
            found = _slot_opened_by(_load_hdr(), name, secret)
        return found[0] if found is not None and found[1] == self._dek else None

    def stage(self, name: str, secret: bytes) -> None:
        """Give *name* a second slot wrapped by *secret*. The slot in use stays as it is."""
        self._edit_slots(lambda slots, wrap: slots.__setitem__(name + STAGED, wrap(secret)))

    def promote(self, name: str) -> bool:
        """Replace the active slot. A standalone password supersedes any pair that could
        still open the vault with the previous password. False when nothing was staged."""
        def swap(slots, _wrap_with):
            if name + STAGED in slots:
                slots[name] = slots.pop(name + STAGED)
                if name == "password":
                    slots.pop(JOINT, None)
                    slots.pop(JOINT + STAGED, None)
        return self._edit_slots(swap)

    def discard(self, name: str) -> bool:
        """Drop the staged slot of *name*. False when none is staged."""
        return self._edit_slots(lambda slots, _wrap_with: slots.pop(name + STAGED, None))

    def drop(self, name: str) -> bool:
        """Remove both slots of *name*, for a factor the gate no longer has. A vault keeps at
        least one slot: nothing is removed when these are all it has. True when something was."""
        def remove(slots, _wrap_with):
            if set(slots) - {name, name + STAGED}:
                slots.pop(name, None)
                slots.pop(name + STAGED, None)
        return self._edit_slots(remove)

    def ensure(self, name: str, secret: bytes) -> bool:
        """Give *name* a slot wrapped by *secret*, unless that secret already opens one of its
        slots. True when a slot was written."""
        if self.slot_opened_by(name, secret) is not None:
            return False
        return self._edit_slots(lambda slots, wrap: slots.__setitem__(name, wrap(secret)))

    # ── the recovery code's proof ─────────────────────────────────────
    # A code is the way out of a vault that needs the password and the key together only when
    # it opens this vault. A verifier in the gate file and a slot with the right name prove
    # nothing: the slot can wrap another key, and the gate can have taken another code since.
    # So when the code is in hand and opens the slot, the header gets a check made with the
    # vault's key of that slot's bytes and of what names the code the gate accepts then (its
    # verifier). Later, with the vault open and no code, the check says whether this very slot
    # was seen to open it for the code the gate accepts now. A slot edited or swapped since, or
    # a gate that takes another code, does not match, and nobody without the vault's key can
    # make a check that does. Nothing of the code is kept.

    def prove_recovery(self, secret: bytes, gate_code: bytes) -> bool:
        """Open the recovery slot with *secret* and, when it yields this vault's key, record so
        for the gate's code named by *gate_code*. True when it does."""
        with storage_fence():
            self._require_current()
            hdr = _load_hdr()
            slot = hdr.get("slots", {}).get(RECOVERY)
            if slot is None or _unwrap(slot, _scrypt(secret, bytes.fromhex(hdr["salt"]))) \
                    != self._dek:
                return False
            proof = _proof_of(self._dek, slot, gate_code)
            if hdr.get(_PROOF) != proof:
                hdr[_PROOF] = proof
                _save_hdr(hdr)
            return True

    def recovery_proven(self, gate_code: bytes) -> bool:
        """True when the recovery slot on disk is the one that was seen to open this vault for
        the gate's code named by *gate_code*."""
        with storage_fence():
            if not self.is_current():
                return False
            hdr = _load_hdr()
            slot, proof = hdr.get("slots", {}).get(RECOVERY), hdr.get(_PROOF)
            return (slot is not None and type(proof) is str
                    and hmac.compare_digest(proof.encode("utf-8"),
                                            _proof_of(self._dek, slot, gate_code)
                                            .encode("utf-8")))

    def join(self, joint: bytes) -> None:
        """Change the header over to the joint slot, wrapped by *joint*: it then holds that slot
        and the recovery code's slots, and nothing else. The data, the salt and the check stay.

        One replace of the whole header, once the new one has been written beside it and read
        back: a header with some of its old slots gone is never in place. The joint slot is
        kept as it is when *joint* opens it already.

        Raises:
            NotJoined: nothing was changed, and the message says why.
            JoinInDoubt: see the class.
        """
        with storage_fence():
            self._require_current()
            hdr = _load_hdr()
            unknown = sorted(set(hdr["slots"]) - _KNOWN)
            if unknown:
                raise NotJoined(f"the header has a slot this version does not know, "
                                f"{unknown[0]!r}, and it is not dropped")
            kek = _scrypt(joint, bytes.fromhex(hdr["salt"]))
            slot = hdr["slots"].get(JOINT)
            if slot is None or _unwrap(slot, kek) != self._dek:
                slot = _wrap(self._dek, kek)
            kept = {name: hdr["slots"][name] for name in (RECOVERY, RECOVERY + STAGED)
                    if name in hdr["slots"]}
            candidate = {**hdr, "slots": {JOINT: slot, **kept}}
            if candidate != hdr:
                _replace_header(candidate, self._dek, joint)

    def get(self, key: str, default=None):
        return self.load().get(key, default)

    def set(self, key: str, value) -> None:
        # Read, change and save as one step under the store's lock. Without it two writers of
        # different keys (the container key and the node table, say) can each save their own
        # copy and one change is lost.
        with storage_fence():
            data = self.load()
            data[key] = value
            self.save(data)


def open_vault(available: dict) -> Optional[Vault]:
    """Return a :class:`Vault` if any of *available* {factor: secret} unwraps the DEK, else None."""
    with storage_fence():
        hdr = _load_hdr()
        if not hdr:
            return None
        dek = _dek_from(hdr, available)
        if dek is None:
            return None
        handle = Vault(dek)
        handle._opened_dir = Path(os.path.abspath(_dir()))
        handle._header_check = hdr["check"]
        handle._data_seen = _data_path().exists()
        return handle
