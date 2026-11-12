"""Changes to the access gate's factors, each made so that it cannot lose the vault.

A factor's secret is known in three places: the gate's verifier, the vault's slot and, for a
physical key, the file on the stick. They cannot be written together. If they are written one
after another with nothing between, there is a moment at which no secret the owner holds opens
both the gate and the vault, and a crash, a full stick or a pulled cable in that moment loses the
vault: the node keys, the container key and every encrypted macro.

So a change goes through a state in which the old secret and the new one are both accepted.

Password, old P0 to new P1::

    1. vault   add a second slot for the password, wrapped by P1      (P0's slot stays)
    2. gate    the password verifier becomes P1's                     <- the change takes effect
    3. vault   P1's slot takes the place of P0's

Key, old K0 to new K1::

    1. stick   write K1 beside the key file, under a second name      (the key file stays)
    2. vault   add a second slot for the key, wrapped by K1
    3. gate    add a second verifier for K1                           (K0's verifier stays)
    4. stick   the new file takes the key file's place, one rename    <- the change takes effect
    5. gate    K1's verifier takes the place of K0's
       vault   K1's slot takes the place of K0's

Every reader accepts both forms: the gate takes a key that matches either verifier, read from
either file, and the vault is opened by trying a factor's slot and its second slot. :func:`settle`
runs at every unlock and finishes a change whose new secret was presented, or removes what an
abandoned one left behind.

Nothing here asks the user anything or prints. The command line and the dialogs call these.
"""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
from typing import Optional

from src.security import physical_key as pk
from src.security import vault
from src.security.macro_storage_owner import StorageUnavailable

log = logging.getLogger(__name__)


class Refused(Exception):
    """The change was not made, and nothing was changed. The message is for the user."""


def _needs_the_vault_open(authority: Optional["vault.Vault"]) -> None:
    if authority is None and vault.exists():
        raise Refused(
            "The encrypted vault could not be opened with what was presented, so this change "
            "would lock it for good. Nothing was changed. Unlock with a password or key that "
            "opens the vault, then try again.")


def _stage(authority: "vault.Vault", name: str, secret: bytes) -> None:
    try:
        authority.stage(name, secret)
    except StorageUnavailable as unavailable:
        raise Refused(
            "The encrypted vault is in use, or was changed, by another Cyber Controller. "
            "Nothing was changed. Close the other one and try again.") from unavailable


def change_password(new: str, authority: Optional["vault.Vault"]) -> None:
    """Set or replace the admin password. *authority* is the open vault, or None when there is
    no vault yet.

    Raises:
        Refused: a vault exists and is not open, or the password is empty.
    """
    try:
        secret = pk.password_bytes(new)
    except ValueError as unusable:
        raise Refused(f"That cannot be the password: {unusable}. Nothing was changed.") \
            from unusable
    _needs_the_vault_open(authority)
    if authority is not None:
        _stage(authority, "password", secret)
    try:
        pk.set_admin_password(new)
    except BaseException:
        if authority is not None:
            with contextlib.suppress(Exception):
                authority.discard("password")
        raise
    _finish("password", secret, authority)


def scanned_folders(drives: Optional[list[Path]] = None) -> list[Path]:
    """Where the app looks for a key."""
    return list(drives) if drives is not None else pk.list_removable_drives()


def _is_scanned(target: Path, drives: Optional[list[Path]]) -> bool:
    try:
        return any(os.path.samefile(target, folder) for folder in scanned_folders(drives))
    except OSError:
        return False


def enroll_key(target: str | Path, authority: Optional["vault.Vault"], *,
               drives: Optional[list[Path]] = None) -> str:
    """Make a new physical key in *target* this gate's key, in place of any it has. Returns the
    key id. *authority* is the open vault, or None when there is no vault yet. *drives* is where
    the app looks for a key, for a caller that does not want the system's removable drives.

    Raises:
        Refused: the change was not made, and the message says why. Nothing is left changed.
        OSError: the stick could not be written. What was written is removed again.
    """
    target = Path(target)
    if not target.is_dir():
        raise Refused(f"{target} is not a folder. Nothing was changed.")
    if not _is_scanned(target, drives):
        looked = ", ".join(str(folder) for folder in scanned_folders(drives)) or "none found now"
        raise Refused(
            f"A key in {target} would never be found: the app looks for a key only on removable "
            f"drives ({looked}). Nothing was changed.")
    if pk.foreign_key_on(target):
        raise Refused(
            f"{target / pk.KEY_FILENAME} is a key file that does not belong to this gate. It is "
            "not written over. Move it away or use another stick. Nothing was changed.")
    _needs_the_vault_open(authority)

    kid, secret = pk.new_key()
    pk.stage_key_file(target, kid, secret)
    try:
        if authority is not None:
            _stage(authority, "key", secret)
        pk.stage_key_verifier(kid, secret)
        pk.commit_key_file(target)
    except BaseException:
        with contextlib.suppress(Exception):
            pk.discard_key_verifier()
        if authority is not None:
            with contextlib.suppress(Exception):
                authority.discard("key")
        pk.discard_key_file(target)
        raise
    try:
        pk.promote_key_verifier()
    except Exception:  # noqa: BLE001 (the key is in place and accepted: settle finishes this)
        log.warning("The new key works. Its verifier will be tidied at the next unlock.",
                    exc_info=True)
    _finish("key", secret, authority)
    log.info("Physical key %s is this gate's key, on %s", kid, target)
    return kid


def _finish(name: str, secret: bytes, authority: Optional["vault.Vault"]) -> None:
    """The last step of a change that has taken effect: the vault's side. A failure here leaves
    both slots, which every reader accepts, and :func:`settle` tidies it at the next unlock."""
    try:
        if authority is not None:
            authority.promote(name)
        elif not vault.exists():
            vault.set_factor(name, secret)
    except Exception:  # noqa: BLE001
        log.warning("The %s is changed. The vault will be tidied at the next unlock.", name,
                    exc_info=True)


def settle(password: Optional[str] = None,
           drives: Optional[list[Path]] = None) -> Optional["vault.Vault"]:
    """After the gate has let someone in: finish or undo a change that was cut short, open the
    vault with what was presented, and return it. None when the vault cannot be opened.

    Every presented factor that the gate's verifier accepts ends with a slot of its own in the
    vault. A gate with no vault gets one. A password the gate does not accept is ignored: under
    the ``either`` policy a key lets someone in whatever was typed.
    """
    presented: dict[str, bytes] = {}
    if password and pk.verify_admin_password(password):
        presented["password"] = password.encode("utf-8")
    key = pk.settle_key(drives)
    if key is not None:
        presented["key"] = key
    if not presented:
        return None
    if not vault.exists():
        name = next(iter(presented))
        vault.set_factor(name, presented[name])
    handle = vault.open_vault(presented)
    if handle is None:
        return None
    for name, secret in presented.items():
        opened = handle.slot_opened_by(name, secret)
        if opened == name + vault.STAGED:
            handle.promote(name)
        elif opened == name:
            handle.discard(name)
        else:
            handle.ensure(name, secret)
    return handle
