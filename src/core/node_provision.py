"""Provision per-node AES-256 keys and monotonic nonce state for NodeLink. Keep both only in
``~/.cyber-controller/vault.enc`` under the access gate, encrypted with AES-256-GCM and
restricted to the owner (0600 or owner ACL). The vault stays outside the repository and is
gitignored. Never commit keys or return them from list_nodes. Enrollment delivers a wrapped
key through a trusted local adapter. NodeLink receives key bytes at connect time.

GCM requires a unique nonce per key. A random sender epoch alone can collide. Each open
reserves tx_epoch for counters starting at zero and persists tx_epoch + 1 before returning
the link. Even after a crash the next session gets a fresh epoch without syncing every frame.
Serialize reservation with an in-process lock and an advisory lockfile so concurrent opens
cannot reserve the same epoch.

Persist rx_epoch and rx_highest on teardown to preserve replay protection. Key rotation
resets cursors because a fresh key has its own nonce space. After 2^64 frames in one session,
rotate the key instead of entering the next reserved epoch.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Optional

from src.core.node_crypto import _MAX_U16, _MAX_U32, KEY_LEN, NonceExhaustedError
from src.core.node_enrollment import EnrollmentAdapter, deliver_key
from src.core.node_link import NodeLink

log = logging.getLogger(__name__)

# Two opens that reserve the same epoch can reuse an AES-GCM nonce. Protect all vault table
# changes against other threads and other app instances.
_RES_LOCK = threading.RLock()
_LOCK_NAME = "node_provision.lock"
_OPEN_LINKS: weakref.WeakKeyDictionary[NodeLink, bytes] = weakref.WeakKeyDictionary()


def _lock_dir() -> Path:
    return Path(os.environ.get("CC_VAULT_DIR") or (Path.home() / ".cyber-controller"))


def _stat_if_stale(path: Path, stale: float) -> Optional[tuple]:
    """Return (st_dev, st_ino) for a path older than *stale* seconds, else None. After atomic
    rename, check the inode in case a competing process replaced the stale lock between check
    and rename.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    if time.time() - st.st_mtime <= stale:
        return None
    return (st.st_dev, st.st_ino)


def _same_inode(path: str, ident: tuple) -> bool:
    """True iff *path* currently resolves to the pinned ``(st_dev, st_ino)`` in *ident*."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == ident


def _acquire_file_lock(timeout: float = 10.0, stale: float = 30.0) -> Optional[tuple]:
    """Try O_CREAT|O_EXCL on Windows or POSIX. Return (fd, path, (st_dev, st_ino)) for the new
    lock. An unusable directory returns None, leaving only the in-process lock for
    single-process use.
    """
    try:
        d = _lock_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / _LOCK_NAME
    except OSError:
        return None
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            # Another process can replace a stale lock between stat and rename. Check the
            # moved file against the original device and inode. If they differ, restore the
            # live lock and back off or two opens could reserve the same epoch.
            pinned = _stat_if_stale(path, stale)
            if pinned is not None:
                stolen = f"{path}.stale.{os.getpid()}.{time.monotonic_ns()}"
                try:
                    os.rename(path, stolen)
                except OSError:
                    pass  # Another process moved it first.
                else:
                    if _same_inode(stolen, pinned):
                        with contextlib.suppress(OSError):
                            os.unlink(stolen)
                        continue
                    # Restore the new holder's file so it can release the lock by identity.
                    with contextlib.suppress(OSError):
                        os.rename(stolen, path)
            if time.monotonic() > deadline:
                raise NodeProvisionError("could not acquire node-provision lock (another op holds it)")
            time.sleep(0.02)
        else:
            # Remember which file we created. Another process may replace it before release.
            try:
                st = os.fstat(fd)
                ident = (st.st_dev, st.st_ino)
            except OSError:
                ident = None
            return (fd, str(path), ident)


def _release_file_lock(handle: Optional[tuple]) -> None:
    if handle is None:
        return
    fd, path, ident = handle
    with contextlib.suppress(OSError):
        os.close(fd)
    # Removing a successor's lock would allow two opens to reserve the same epoch.
    try:
        cur = os.stat(path)
        if ident is None or (cur.st_dev, cur.st_ino) == ident:
            os.unlink(path)
    except OSError:
        pass


@contextlib.contextmanager
def _reservation_lock():
    """Serialize a read-modify-write against the vault table (in-process + cross-process)."""
    with _RES_LOCK:
        fd = _acquire_file_lock()
        try:
            yield
        finally:
            _release_file_lock(fd)

# Vault namespace. Value is {"<node_id>": {key, role, label, tx_epoch, tx_counter, rx_epoch, rx_highest}}.
_VAULT_NS = "node_keys"
_ROLES = ("host", "node")

__all__ = [
    "NodeProvisionError",
    "VaultLockedError",
    "NodeExistsError",
    "NodeNotFoundError",
    "enroll_node",
    "provision_node",
    "rotate_key",
    "deprovision_node",
    "list_nodes",
    "is_provisioned",
    "open_node_link",
    "persist_rx_state",
    "current_vault",
]


class NodeProvisionError(Exception):
    """Base class for provisioning failures."""


class VaultLockedError(NodeProvisionError):
    """The gate-keyed vault is locked or not set up — no key material is reachable (fail closed)."""


class NodeExistsError(NodeProvisionError):
    """Refusing to overwrite an existing node key (would orphan its nonce state / break the peer)."""


class NodeNotFoundError(NodeProvisionError):
    """No provisioned key for this node id."""


def current_vault() -> Any:
    """Return the currently-unlocked gate vault, or raise :class:`VaultLockedError`.

    Imported lazily so this module (and its tests) don't drag in the whole access-gate/Qt stack.
    """
    from src.security import access_gate

    v = access_gate.get_current_vault()
    if v is None:
        raise VaultLockedError("access gate is locked or not provisioned; unlock it before node ops")
    return v


def _table(vault: Any) -> dict:
    if vault is None:
        raise VaultLockedError("no vault provided (gate locked?)")
    return dict(vault.get(_VAULT_NS, {}) or {})


def _write_table(vault: Any, table: dict) -> None:
    vault.set(_VAULT_NS, table)


def _nid(node_id: int) -> str:
    if isinstance(node_id, bool) or not isinstance(node_id, int) or not (0 <= node_id <= _MAX_U16):
        raise ValueError(f"node_id must be an int in 0..{_MAX_U16}")
    return str(node_id)


def _redact(node_id: str, rec: dict) -> dict:
    """A key-free summary safe to log / return to the UI."""
    return {
        "node_id": int(node_id),
        "role": rec.get("role"),
        "label": rec.get("label", ""),
        "tx_epoch": rec.get("tx_epoch", 0),
        "rx_epoch": rec.get("rx_epoch"),
    }


def _fresh_record(key: bytes, role: str, label: str) -> dict:
    return {
        "key": key.hex(),
        "role": role,
        "label": str(label),
        "tx_epoch": 0,
        "tx_counter": 0,
        "rx_epoch": None,
        "rx_highest": -1,
    }


def enroll_node(
    node_id: int, adapter: EnrollmentAdapter, *, label: str = "", rotate: bool = False,
) -> dict:
    """Enroll an empty sensor or rotate an existing pair under the current gate session."""
    from src.security import access_gate

    nid = _nid(node_id)
    with _reservation_lock(), access_gate.vault_session() as vault:
        table = _table(vault)
        prior = table.get(nid)
        if rotate:
            if prior is None:
                raise NodeNotFoundError(f"node {nid} is not provisioned")
            if prior["role"] != "host":
                raise NodeProvisionError("Only a host can enroll a sensor.")
            label = prior["label"]
        elif prior is not None:
            raise NodeExistsError(f"node {nid} already provisioned")

        previous = bytes.fromhex(prior["key"]) if prior else None
        key = os.urandom(KEY_LEN)
        record = _fresh_record(key, "host", label)
        record["enrolled"] = True
        writing = False
        try:
            with deliver_key(adapter, node_id, key, previous):
                writing = True
                _write_table(vault, {**table, nid: record})
        except BaseException as exc:
            # A save can fail after replacing the vault, or the adapter can fail on exit.
            try:
                if writing and _table(vault) != table:
                    _write_table(vault, table)
            except Exception:
                raise NodeProvisionError(
                    "Could not verify the prior node key. Check the vault."
                ) from None
            if not isinstance(exc, Exception):
                raise
            raise NodeProvisionError("Enrollment failed. The prior pairing is unchanged.") from None

        if previous is not None:
            fingerprint = hashlib.sha256(previous).digest()
            for link, digest in list(_OPEN_LINKS.items()):
                if link.node_id == node_id and digest == fingerprint:
                    link.retire()
        return _redact(nid, record)


def provision_node(
    vault: Any,
    node_id: int,
    *,
    role: str = "host",
    label: str = "",
    key: Optional[bytes] = None,
    overwrite: bool = False,
) -> dict:
    """Store a 32-byte key supplied by the caller or drawn from os.urandom. Return a key-free
    summary. Only a fresh key can safely start with epoch and counter zero. Require
    overwrite=True for existing nodes because replacement strands the peer and its nonce
    cursors.
    """
    nid = _nid(node_id)
    if role not in _ROLES:
        raise ValueError(f"role must be one of {_ROLES}")
    if key is None:
        key = os.urandom(KEY_LEN)
    elif not isinstance(key, (bytes, bytearray)) or len(key) != KEY_LEN:
        raise ValueError(f"key must be exactly {KEY_LEN} bytes")

    with _reservation_lock():
        table = _table(vault)
        existing = table.get(nid)
        if existing and existing.get("enrolled"):
            raise NodeExistsError("Use the enrollment adapter to rotate this node key.")
        if existing is not None and not overwrite:
            raise NodeExistsError(f"node {nid} already provisioned; pass overwrite=True or rotate_key()")
        # Only a new key gets fresh cursors. Resetting them on a label or role change would
        # reuse AES-GCM nonces.
        if existing is not None and existing.get("key") == key.hex():
            table[nid] = {**existing, "role": role, "label": str(label)}
        else:
            table[nid] = _fresh_record(key, role, label)
        _write_table(vault, table)
    log.info("provisioned node %s (role=%s)", nid, role)
    return _redact(nid, table[nid])


def rotate_key(vault: Any, node_id: int) -> dict:
    """Replace a node's key with a fresh one and reset the nonce cursors (new key = new nonce space)."""
    nid = _nid(node_id)
    with _reservation_lock():
        table = _table(vault)
        rec = table.get(nid)
        if rec is None:
            raise NodeNotFoundError(f"node {nid} is not provisioned")
        if rec.get("enrolled"):
            raise NodeProvisionError("Use the enrollment adapter to rotate this node key.")
        rec = _fresh_record(os.urandom(KEY_LEN), rec["role"], rec["label"])
        table[nid] = rec
        _write_table(vault, table)
    log.info("rotated key for node %s", nid)
    return _redact(nid, rec)


def deprovision_node(vault: Any, node_id: int) -> bool:
    """Remove a node's key + state. Returns True if something was removed."""
    nid = _nid(node_id)
    with _reservation_lock():
        table = _table(vault)
        if nid not in table:
            return False
        del table[nid]
        _write_table(vault, table)
    log.info("deprovisioned node %s", nid)
    return True


def list_nodes(vault: Any) -> list[dict]:
    """Key-FREE summaries of every provisioned node (safe for the UI / logs)."""
    table = _table(vault)
    return [_redact(nid, rec) for nid, rec in sorted(table.items(), key=lambda kv: int(kv[0]))]


def is_provisioned(vault: Any, node_id: int) -> bool:
    return _nid(node_id) in _table(vault)


def open_node_link(vault: Any, node_id: int, gateway: Any, **link_kw: Any) -> NodeLink:
    """Build a :class:`NodeLink` for a provisioned node, RESERVING an epoch so a crash can't reuse a nonce.

    Reserves the record's current ``tx_epoch`` for this session and persists ``tx_epoch + 1`` *before*
    the link is handed back. ``role``/``epoch``/``counter``/``rx_epoch``/``rx_highest`` come from the
    vault; any other keyword (``window_size``, ``line_ending``, ``port`` …) is forwarded to ``NodeLink``.
    """
    nid = _nid(node_id)
    # Reserve and persist the next epoch under one lock so concurrent opens cannot share it.
    with _reservation_lock():
        table = _table(vault)
        rec = table.get(nid)
        if rec is None:
            raise NodeNotFoundError(f"node {nid} is not provisioned")
        reserved_epoch = int(rec.get("tx_epoch", 0))
        if reserved_epoch >= _MAX_U32:
            # Wrapping would reuse an epoch under this key.
            raise NonceExhaustedError(f"node {nid} epoch space exhausted; rotate_key() to reset")
        rec["tx_epoch"] = reserved_epoch + 1  # Reserve before opening in case of a crash.
        rec["tx_counter"] = 0
        _write_table(vault, table)
        key = bytes.fromhex(rec["key"])
        role = rec.get("role", "host")
        rx_epoch = rec.get("rx_epoch")
        rx_highest = int(rec.get("rx_highest", -1))

        link = NodeLink(
            gateway, key, int(nid),
            role=role, epoch=reserved_epoch, counter=0,
            rx_epoch=rx_epoch, rx_highest=rx_highest, **link_kw,
        )
        _OPEN_LINKS[link] = hashlib.sha256(key).digest()
        return link


def persist_rx_state(vault: Any, node_id: int, link: NodeLink) -> None:
    """Save a link's receiver window head (``rx_epoch``/``rx_highest``) so anti-replay survives a restart.

    Call on teardown (or periodically). The sender epoch is already reserved at open, so tx state does not
    need per-frame persistence.
    """
    nid = _nid(node_id)
    with _reservation_lock():
        table = _table(vault)
        rec = table.get(nid)
        if rec is None:
            raise NodeNotFoundError(f"node {nid} is not provisioned")
        # A different process may have rotated the key since this link was opened.
        if link.retired or (
            rec.get("enrolled")
            and _OPEN_LINKS.get(link) != hashlib.sha256(bytes.fromhex(rec["key"])).digest()
        ):
            return
        rec["rx_epoch"] = link.rx_epoch
        rec["rx_highest"] = int(link.rx_highest)
        _write_table(vault, table)
