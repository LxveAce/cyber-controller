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

Recovery code, old R0 to new R1. The user is shown R1 between the two halves, and the second half
runs when they confirm that they have it, or use it::

    1. gate    add a second verifier for R1                           (R0's verifier stays)
    2. vault   add a second slot for the code, wrapped by R1          <- R1 works, and so does R0
    3. gate    R1's verifier takes the place of R0's                  <- R0 stops working
    4. vault   R1's slot takes the place of R0's

Removing the gate while keeping the vault::

    1. vault   add a slot ``open``, wrapped by a fresh secret          (the factors' slots stay)
    2. gate    one write: that secret in, every factor out            <- the gate asks nothing
    3. vault   drop the factors' slots

From step 2 the app starts without asking and opens the vault with the secret in the gate file.
Whoever can read that file can open the vault: the data is protected by the file permissions and
nothing else. Any later write of a factor takes the secret out of the gate file in that same
write, and the vault drops the ``open`` slot.

Under the policy ``both``, with a password and a key, the vault has no slot for either alone but
one for the pair, ``both`` (see vault.joint_secret). A new password or key is a new pair, made
the way above: the second slot is ``both-next``, wrapped by the new password and the key that is
in, or by the password typed and the new key. A vault made before that slot existed is changed
over at an unlock with the pair, or by choosing ``both`` again, in one replace of its header
(vault.Vault.join), once a confirmed recovery code was seen to open it. No answer stands in for
that code: if the password or the key were lost, the code is the one way left in.

A change of policy::

    1. vault   the slots the new policy needs, written and opened    (the old slots stay)
    2. gate    the policy                                            <- the change takes effect
    3. vault   the old slots go: the joint slot is left alone in one replace, or the slots the
               policy does not name are dropped

Every reader accepts both forms: the gate takes a key or a code that matches either verifier, and
the vault is opened by trying a factor's slot and its second slot. :func:`settle` runs at every
unlock and finishes a change whose new secret was presented, or removes what an abandoned one
left behind. For the recovery code it can tell without any secret: a second slot with no second
verifier is only ever left by step 3, and a second verifier with no second slot only by step 1.
The writes that drop a code keep to that too (the slot goes before the verifier).

A change holds the store's lock from its first write to its last, and so does :func:`settle`, so
an unlock in another process never settles a state that a change is passing through.

Each change is put into the activity log here, at the write that makes it take effect, so the
command line, the dialogs and the workspace all leave the same record. Never a secret, never a
verifier.

Nothing here asks the user anything or prints. The command line and the dialogs call these.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import secrets
from pathlib import Path
from typing import Optional

from src.security import audit_trail, recovery_code, vault
from src.security import physical_key as pk
from src.security.macro_storage_owner import StorageBusy, StorageUnavailable, storage_fence

log = logging.getLogger(__name__)

#: The vault's slots that belong to a factor of the gate, and the gate's fields for that factor.
_GATE_FIELDS = {"password": ("password",), "key": ("key", "key_next"),
                "recovery": ("recovery", "recovery_next"), "open": ("open",)}

#: The vault (by :func:`vault.generation`) whose last change-over to the joint slot in this
#: process failed, or None.
_change_over_failed_for: Optional[str] = None


def _factor_slots(cfg: dict) -> set[str]:
    """The slots the gate's password and key have in the vault under its policy. With one of
    the two set the policy has nothing to join, and that one has its own slot."""
    password, key = bool(cfg.get("password")), bool(cfg.get("key"))
    if not (password and key):
        return {"password"} if password else {"key"} if key else set()
    policy = cfg.get("policy", pk.DEFAULT_POLICY)
    return {"both": {vault.JOINT}, "either": {"password", "key"}}.get(policy, {policy})


def _gate_code() -> Optional[bytes]:
    """What names the recovery code the gate accepts as confirmed: its verifier, as stored.
    None when it has none."""
    ver = pk.load_config().get("recovery")
    return None if ver is None else json.dumps(ver, sort_keys=True).encode("utf-8")


def way_out(authority: Optional["vault.Vault"]) -> bool:
    """True when the code the gate accepts as confirmed is the one whose slot was seen to open
    this vault: the one way in that is left when the password or the key is lost. *authority*
    is the open vault, which that is checked with. A slot's name proves nothing, and neither
    does a proof made for a code the gate no longer takes (vault.Vault.prove_recovery)."""
    code = _gate_code()
    return code is not None and authority is not None and authority.recovery_proven(code)


def prove_code(authority: "vault.Vault", secret: bytes) -> bool:
    """Record that *secret* opens the recovery slot, for the code the gate accepts now. Only
    when that is the same code: a code that waits to be confirmed proves nothing yet. True
    when it was recorded."""
    code = _gate_code()
    return (code is not None and pk.is_confirmed_recovery(secret)
            and authority.prove_recovery(secret, code))


def opens_beyond_policy() -> list[str]:
    """The factors that still open the vault alone though the policy does not let either in
    alone: a vault that waits for its change-over to both, or a slot that a one-factor policy
    keeps until the owner answers."""
    wanted = _factor_slots(pk.load_config())
    if wanted not in ({vault.JOINT}, {"password"}, {"key"}) or vault.header_state() != "ok":
        return []
    have = vault.factors()
    return [name for name in ("password", "key") if name in have and name not in wanted]


def what_still_opens() -> str:
    """In words, what still opens the vault alone though the policy does not let it in alone
    (:func:`opens_beyond_policy`). Empty when nothing does."""
    alone = opens_beyond_policy()
    if not alone:
        return ""
    wanted = _factor_slots(pk.load_config())
    if wanted == {vault.JOINT}:
        return ("The encrypted vault still opens with "
                + " or ".join(f"the {name} alone" for name in alone)
                + ", until it is changed over to need both.")
    return (f"The encrypted vault still opens with the {alone[0]} alone too, though a start "
            f"asks only for the {next(iter(wanted))}.")


def vault_both() -> Optional[str]:
    """Where the vault is in its change-over to the joint slot, for a gate that asks for its
    password and its key together: ``done``, ``waiting`` (it still opens with one factor) or
    ``failed`` (the last try in this process did not finish, and it still opens with one).
    None for any other gate."""
    if _factor_slots(pk.load_config()) != {vault.JOINT} or vault.header_state() != "ok":
        return None
    slots = set(vault.factors())
    if vault.JOINT in slots and not slots & {"password", "key"}:
        return "done"
    failed = _change_over_failed_for is not None \
        and _change_over_failed_for == vault.generation()
    return "failed" if failed else "waiting"


class Refused(Exception):
    """The change was not made, and nothing was changed. The message is for the user."""


class NeedsAnswer(Refused):
    """The change would take a way into the vault away, the user has not been told so, and no
    recovery code was seen to open the vault. It is made when they answer yes
    (``without_code``), or once a code proves itself. Nothing was changed. The message says
    the price (:func:`price`)."""


class NeedsOpenVault(Refused):
    """The code is still in the current vault, and removing it there needs an open handle."""


class Unfinished(Exception):
    """The gate took the change and the vault is not yet in line with it. The message is for
    the user and says what is still true."""


class UnreadableVaultData(Exception):
    """A vault header opened, but the protected data did not."""


#: Under each policy that takes a way into the vault away: what then opens it, and what losing
#: costs everything.
_LEFT = {
    "both": ("the encrypted vault opens only with the admin password and the key together",
             "either the password or the key"),
    "password": ("only the admin password opens the encrypted vault, and the key no longer does",
                 "the password"),
    "key": ("only the key opens the encrypted vault, and the admin password no longer does",
            "the key"),
}


#: Where a person makes the recovery code that lets the vault need both, and how they go on.
WAY_TO_BOTH = ("In Settings, Access Gate, make a recovery code, type its last four characters "
               "back to confirm it and choose 'both' again, or run cyber-controller "
               "--gate-policy both and type CODE.")


def price(policy: str) -> str:
    """What is said before *policy* takes a way into the vault away and no recovery code was
    seen to open it. For ``password`` and ``key`` the one question, which a yes answers: every
    surface asks it in these words. For ``both`` the refusal, which no answer changes."""
    opens, lost = _LEFT[policy]
    if policy == "both":
        return (f"With 'both' {opens}. No recovery code has been seen to open this vault, so if "
                f"{lost} were lost, everything in it would be lost for good. The vault is made "
                "to need both only once a recovery code has been made, typed back and seen to "
                f"open it. Make one first. {WAY_TO_BOTH} Nothing was changed.")
    return (f"With '{policy}' {opens}. There is no recovery code that was seen to open this "
            f"vault, so if {lost} is ever lost, everything in the vault is lost for good. Make "
            "a recovery code first, or answer yes to go on without one. Nothing was changed.")


#: Why the vault is not made to need the password and the key together yet.
BOTH_WITHOUT_CODE = price("both")

#: What is said before the recovery code of a vault that needs both is removed.
LAST_WAY_OUT = (
    "The encrypted vault opens only with the admin password and the key together, and the "
    "recovery code is the one other way in. Without it, if either the password or the key is "
    "ever lost, everything in the vault is lost for good. Answer yes to remove it all the same. "
    "Nothing was changed.")


#: What a change is refused with on a copy whose duress wipe ran.
WIPED = ("This copy of Cyber Controller was wiped after failed unlocks, and its gate cannot be "
         "changed. Nothing was changed. Run cyber-controller --reset-after-wipe to start it "
         "fresh.")


def _not_on_a_wiped_copy() -> None:
    if pk.wiped() is not None:
        raise Refused(WIPED)


def _alone(change):
    """Run *change* with the store's lock held from its first write to its last."""
    in_use = ("The encrypted vault is in use, or was changed, by another Cyber Controller. "
              "Nothing was changed. Close the other one and try again.")

    @functools.wraps(change)
    def fenced(*args, **kwargs):
        _not_on_a_wiped_copy()
        with contextlib.ExitStack() as held:
            try:
                held.enter_context(storage_fence())
            except StorageBusy as busy:
                raise Refused(in_use) from busy
            except StorageUnavailable:
                # This system gives the store no lock at all (macro_storage_owner says when), so
                # it keeps no vault either: each vault write asks for the lock and is refused.
                # The gate is still a gate there, and is set up without the lock.
                log.warning("The store's lock cannot be had here. The gate is changed without it.")
            try:
                return change(*args, **kwargs)
            except StorageUnavailable as unavailable:
                raise Refused(in_use) from unavailable
    return fenced


def _needs_the_vault_open(authority: Optional["vault.Vault"]) -> None:
    if authority is None and vault.exists():
        raise Refused(
            "The encrypted vault could not be opened with what was presented, so this change "
            "would lock it for good. Nothing was changed. Unlock with a password or key that "
            "opens the vault, then try again.")


def _joint(authority: Optional["vault.Vault"]) -> bool:
    """True when the open vault holds a joint slot, including an unfinished conversion."""
    return authority is not None and vault.JOINT in vault.factors()


@_alone
def change_password(new: str, authority: Optional["vault.Vault"], *,
                    drives: Optional[list[Path]] = None, alone: bool = False) -> None:
    """Set or replace the admin password. *authority* is the open vault, or None when there is
    no vault yet. When the gate and vault require both factors, the new password is paired
    with the key on *drives* or the system's key drives.

    *alone* makes the new password the one thing the gate asks for (the policy ``password``)
    in the same write: the way back in for a session opened by the recovery code, when the
    password is forgotten and the key lost. The vault drops the joint slot when the gate has
    taken the change.

    Raises:
        Refused: a vault exists and is not open, the password is empty, or the vault needs the
            key for the new pair and it is not in.
        Unfinished: the gate write could not be verified or the vault still needs to catch up.
    """
    try:
        secret = pk.password_bytes(new)
    except ValueError as unusable:
        raise Refused(f"That cannot be the password: {unusable}. Nothing was changed.") \
            from unusable
    _needs_the_vault_open(authority)
    cfg = pk.load_config()
    # A conversion writes the joint slot before the gate adopts the new policy.
    wanted = _factor_slots(cfg)
    joint = _joint(authority)
    name = "password"
    if joint and not alone and "password" not in wanted:
        key = pk.present_key_secret(drives)
        if key is None:
            raise Refused(
                "The encrypted vault opens only with the password and the key together, so a "
                "new password is paired with the key. Put the key in its drive and try again. "
                "Nothing was changed.")
        name, secret = vault.JOINT, vault.joint_secret(secret, key)
    if joint and name == "password":
        authority.beside_joint(name + vault.STAGED, secret)
    elif authority is not None:
        authority.stage(name, secret)
    try:
        if alone:
            pk.set_admin_password(new, policy="password")
        else:
            pk.set_admin_password(new)
    except Exception as failed:
        # A failure after the atomic replace must not undo the slot the gate now needs.
        state, current = pk._read_config()
        if state != "corrupt" and current.get("password") == cfg.get("password"):
            if authority is not None:
                with contextlib.suppress(Exception):
                    authority.discard(name)
            raise
        if (state != "ok" or (alone and current["policy"] != "password")
                or not pk._check_verifier(pk.password_bytes(new), current.get("password"))):
            raise Unfinished("The password change could not be verified. Unlock with the "
                             "password the gate accepts to finish the change.") from failed
    audit_trail.note("access_gate_password_set")
    if alone:
        audit_trail.note("access_gate_policy_set", {"policy": "password"})
    try:
        if (name == vault.JOINT and wanted == {vault.JOINT}
                and {"password", "key"}.intersection(vault.factors())):
            authority.join(secret)
        else:
            _finish(name, secret, authority, ordered=alone)
    except Exception as failed:
        raise Unfinished("The gate has the new password. The vault may still open with the "
                         "old one. Unlock with the new password to finish the change.") from failed


def _is_scanned(target: Path, drives: Optional[list[Path]]) -> bool:
    try:
        return any(os.path.samefile(target, folder) for folder in pk.key_folders(drives))
    except OSError:
        return False


@_alone
def enroll_key(target: str | Path, authority: Optional["vault.Vault"], *,
               drives: Optional[list[Path]] = None, password: Optional[str] = None) -> str:
    """Make a new physical key in *target* this gate's key, in place of any it has. Returns the
    key id. *authority* is the open vault, or None when there is no vault yet. *drives* is where
    the app looks for a key, for a caller that does not want the system's removable drives.
    *password* is the admin password, which a vault that holds the joint slot pairs the new key
    with.

    Raises:
        Refused: the change was not made, and the message says why. Nothing is left changed.
        OSError: the stick could not be written. What was written is removed again.
    """
    target = Path(target)
    place = pk.place_name(target)
    if not target.is_dir():
        raise Refused(f"{place} is not a folder. Nothing was changed.")
    if not _is_scanned(target, drives):
        looked = (", ".join(pk.place_name(folder) for folder in pk.key_folders(drives))
                  or "none found now")
        raise Refused(
            f"A key in {place} would never be found. The app looks for a key in the top folder "
            "of a removable drive, and on Windows of any other drive that neither Windows nor "
            f"the app's own data is on ({looked}). Nothing was changed.")
    if pk.foreign_key_on(target):
        raise Refused(
            f"The {pk.KEY_FILENAME} in {place} is a key file that does not belong to this gate. "
            "It is not written over. Move it away or use another stick. Nothing was changed.")
    _needs_the_vault_open(authority)
    joint = _joint(authority)
    if joint and not (password and pk.verify_admin_password(password)):
        raise Refused(
            "The encrypted vault opens only with the password and the key together, so a new "
            "key is paired with the admin password. Type the current admin password and try "
            "again. Nothing was changed.")

    kid, secret = pk.new_key()
    name, slot_secret = ((vault.JOINT, vault.joint_secret(pk.password_bytes(password), secret))
                         if joint else ("key", secret))
    pk.stage_key_file(target, kid, secret)
    try:
        if authority is not None:
            authority.stage(name, slot_secret)
        pk.stage_key_verifier(kid, secret)
        pk.commit_key_file(target)
    except BaseException:
        with contextlib.suppress(Exception):
            pk.discard_key_verifier()
        if authority is not None:
            with contextlib.suppress(Exception):
                authority.discard(name)
        pk.discard_key_file(target)
        raise
    audit_trail.note("access_gate_key_made", {"key_id": kid})
    try:
        pk.promote_key_verifier()
    except Exception:  # noqa: BLE001 (the key is in place and accepted: settle finishes this)
        log.warning("The new key works. Its verifier will be tidied at the next unlock.",
                    exc_info=True)
    try:
        _finish(name, slot_secret, authority)
    except Exception:  # noqa: BLE001
        log.warning("The key is changed. The vault will be tidied at the next unlock.",
                    exc_info=True)
    log.info("Physical key %s is this gate's key, on %s", kid, place)
    return kid


def _finish(name: str, secret: bytes, authority: Optional["vault.Vault"], *,
            ordered: bool = False) -> None:
    """The last step of a change that has taken effect: the vault's side. A failure here leaves
    both slots, which every reader accepts, and :func:`settle` tidies it at the next unlock.
    *ordered* is :func:`_follow_the_gate`'s."""
    if authority is not None:
        authority.promote(name)
        _follow_the_gate(authority, ordered=ordered)
    elif not vault.exists():
        try:
            vault.set_factor(name, secret)
        except StorageBusy:
            raise
        except StorageUnavailable:
            if vault.exists():
                raise
            log.warning("The gate was set without a vault because the store cannot be locked.")


@_alone
def remove_gate(authority: Optional["vault.Vault"]) -> bool:
    """Take the gate away and keep what the vault holds. True when there is a vault, which the
    app opens by itself from now on. *authority* is the open vault, or None when there is none.

    Raises:
        Refused: a vault exists and is not open. Nothing is changed.
    """
    _needs_the_vault_open(authority)
    if authority is None:
        there = pk.is_configured()
        pk.remove_factors()
        if there:
            audit_trail.note("access_gate_removed", {"vault_kept": False})
        return False
    if pk.config_state() == "unconfigured" and pk.open_secret() is not None:
        return True
    opening = secrets.token_bytes(32)
    authority.ensure("open", opening)
    if authority.slot_opened_by("open", opening) != "open":
        with contextlib.suppress(Exception):
            authority.drop("open")
        raise Refused("The encrypted vault could not be given a slot that the app opens by "
                      "itself, so the gate is kept. Nothing was changed.")
    try:
        pk.remove_factors(opening)
    except BaseException:
        with contextlib.suppress(Exception):
            authority.drop("open")
        raise
    audit_trail.note("access_gate_removed", {"vault_kept": True})
    try:
        _follow_the_gate(authority)
    except Exception:  # noqa: BLE001 (the gate is removed and the vault opens: settle finishes this)
        log.warning("The gate is removed. The vault will be tidied at the next start.",
                    exc_info=True)
    return True


# ── the recovery code ────────────────────────────────────────────────

def _in_hand(authority: Optional["vault.Vault"]) -> "vault.Vault":
    if authority is None:
        raise Refused(
            "The encrypted vault is not open, and a recovery code has to be able to open it. "
            "Nothing was changed. Unlock with a password or key that opens the vault, then try "
            "again.")
    return authority


def _drop_unconfirmed(authority: "vault.Vault") -> None:
    """Forget a code that waits to be confirmed: its slot, and then its verifier. The verifier
    stays when the slot could not be removed. A slot with no verifier would read as step 3."""
    try:
        authority.discard("recovery")
    finally:
        if "recovery" not in vault.staged():
            pk.discard_recovery()


@_alone
def make_recovery_code(authority: Optional["vault.Vault"]) -> str:
    """Make a new recovery code and return it, to be shown once. It is kept nowhere: the gate
    keeps a verifier of it and the vault a slot.

    The code works from now on, whatever the policy. A code the gate already had keeps working
    beside it until the new one is confirmed (:func:`confirm_recovery_code`) or used at the
    gate. A code that was made earlier and never confirmed is replaced.

    Raises:
        Refused: there is no gate, or its vault is not open. Nothing is changed.
    """
    if not pk.is_configured():
        raise Refused("There is no access gate yet, so there is nothing a recovery code would "
                      "open. Set a password or make a key first. Nothing was changed.")
    opened = _in_hand(authority)
    code = recovery_code.new_code()
    secret = recovery_code.secret(code)
    try:
        _drop_unconfirmed(opened)
        pk.stage_recovery(secret)
        opened.stage("recovery", secret)
    except BaseException:
        with contextlib.suppress(Exception):
            _drop_unconfirmed(opened)
        raise
    audit_trail.note("access_gate_recovery_code_made")
    return code


@_alone
def confirm_recovery_code(code, authority: Optional["vault.Vault"] = None) -> None:
    """The user has the new code in hand: it becomes the gate's only recovery code, and a code
    from before it stops working. Confirming a code that is already the gate's changes nothing.

    Raises:
        Refused: *code* is not the code that waits to be confirmed.
    """
    match = pk.recovery_match(code)
    if match is None or (match[0] == "recovery" and pk.recovery_pending()):
        raise Refused("That is not the recovery code that is waiting to be confirmed. Nothing "
                      "was changed.")
    try:
        promoted = pk.promote_recovery()
    except Exception as failed:
        try:
            state, current = pk._read_config()
        except Exception:
            state, current = "corrupt", {}
        if state != "ok":
            raise Unfinished("The new recovery code's confirmation outcome is not known. "
                             "The gate may take the new code or the previous one. Open the "
                             "vault with a password or key and look at the gate's state "
                             "again.") from failed
        now = pk.recovery_match(code)
        if now is None or now[0] != "recovery" or "recovery_next" in current:
            raise Refused("The new recovery code is still waiting to be confirmed. The "
                          "previous confirmed code, if there is one, is still kept. Nothing "
                          "was changed. Try again "
                          "after the store can be written.") from failed
        promoted = True
    if promoted:
        audit_trail.note("access_gate_recovery_code_confirmed")
    if authority is not None:
        try:
            authority.promote("recovery")
            prove_code(authority, match[1])
        except Exception:  # noqa: BLE001 (the code is confirmed: settle finishes this)
            log.warning("The recovery code is confirmed. The vault will be tidied at the next "
                        "unlock.", exc_info=True)


@_alone
def drop_unconfirmed_recovery_code(authority: Optional["vault.Vault"]) -> bool:
    """Forget a code that was made and never confirmed. A confirmed code is not touched. False
    when no code was waiting."""
    opened = _in_hand(authority)
    waiting = pk.recovery_pending()
    _drop_unconfirmed(opened)
    if waiting:
        audit_trail.note("access_gate_recovery_code_dropped")
    return waiting


@_alone
def remove_recovery_code(authority: Optional["vault.Vault"] = None, *,
                         without_code: bool = False, gate_only: bool = False) -> bool:
    """Remove the code from the gate and the current vault. False when the gate had none.

    Raises:
        NeedsAnswer: the vault needs the password and the key together and the code is its one
            other way in, and *without_code* does not say yes to losing that.
        NeedsOpenVault: the vault exists but is not open. *gate_only* is the explicit choice to
            clear just the gate, leaving the current vault's recovery slot until a later unlock.
    """
    has_code = pk.has_recovery()
    if not has_code and authority is None:
        return False
    if has_code and vault.JOINT in vault.factors() and not without_code:
        raise NeedsAnswer(LAST_WAY_OUT)
    if authority is None and vault.exists() and not gate_only:
        raise NeedsOpenVault(
            "The encrypted vault is not open, so the recovery code was not removed. Open the "
            "vault with a password or key if it is only closed, then try again. If its "
            "protected data cannot be read, opening it again will not repair it. The app "
            "keeps no repair copy. Use your own matching backup of the vault header and data "
            "if you have one. "
            "You can choose to remove it from the gate anyway, but it may still open "
            "the vault's file as it stands until the vault is next opened and settled. "
            "Nothing was changed.")
    if authority is not None and vault.exists():
        try:
            if not authority.is_current():
                raise StorageUnavailable("gate vault generation changed")
            authority.load()
        except Exception as failed:
            raise Refused("The encrypted vault could not be read with this open handle. If "
                          "its protected data cannot be read, opening it again will not "
                          "repair it. The app keeps no repair copy. Use your own matching "
                          "backup of the vault header and data if you have one. Nothing "
                          "was changed.") from failed
    try:
        had = pk.clear_recovery()
    except Exception as failed:
        try:
            state, current = pk._read_config()
        except Exception:
            state = "corrupt"
            current = {}
        if state != "ok":
            raise Unfinished(
                "The recovery-code removal outcome is not known. The gate may still take "
                "the code, and the vault's file may still open with it. Open the vault with "
                "a password or key and look at the gate's state again.") from failed
        if "recovery" in current or "recovery_next" in current:
            raise Refused("The gate still accepts the recovery code. Nothing was changed. "
                          "Try again after the store can be written.") from failed
        had = has_code
    if authority is not None:
        try:
            authority.drop("recovery")
            if "recovery" in vault.factors() or "recovery" in vault.staged():
                raise StorageUnavailable("gate vault recovery slot still present")
        except Exception as failed:
            raise Unfinished(
                "The gate no longer accepts the recovery code, but its slot may still open the "
                "vault's file as it stands. The removal did not finish. Open the vault with a "
                "password or key to settle it, then check again.") from failed
    if had:
        audit_trail.note("access_gate_recovery_code_removed",
                         {"vault_slot_kept": True} if authority is None and vault.exists() else {})
    return had


# ── what the gate asks for ───────────────────────────────────────────

@_alone
def set_policy(policy: str, authority: Optional["vault.Vault"] = None, *,
               password: Optional[str] = None, drives: Optional[list[Path]] = None,
               without_code: bool = False) -> None:
    """Which of the factors the gate asks for, and the vault's slots to match.

    With a password and a key set, the vault ends with the slots of the new policy: the joint
    slot for ``both``, one for each factor for ``either``, and the named factor's alone for
    ``password`` and ``key``. The slots the new policy needs are written and opened first,
    while the old ones stay, then the gate takes the policy, then the old slots go. So the old
    policy starts the app until the gate's write and the new one from then on. A slot that has
    to be written needs its secret: *password* is the admin password as typed, and the key is
    read from *drives* or the system's key drives. *authority* is the open vault.

    A change that takes a way into the vault away is refused before anything else is asked,
    unless a recovery code was seen to open the vault (:func:`way_out`). ``both`` from one slot
    for each factor is refused with :func:`price` whatever *without_code* says. ``password`` or
    ``key`` from a slot of the other factor is asked about (:class:`NeedsAnswer`), and goes on
    when *without_code* is the user's yes. Choosing the policy again finishes such a change of a
    vault that waits for it.

    Raises:
        ValueError: no such policy, or one that asks for a factor the gate does not have.
        Refused: this copy was wiped, the vault is not open, a secret it needs is missing, or
            ``both`` has no recovery code seen to open the vault. Nothing was changed.
        NeedsAnswer: see above. Nothing was changed.
        Unfinished: the gate has the new policy and the vault could not yet drop its old slots.
    """
    cfg = pk.load_config()
    pk.check_policy(policy, cfg)
    wanted = _factor_slots({**cfg, "policy": policy})
    have = set(vault.factors())
    if not vault.exists() or not (cfg.get("password") and cfg.get("key")):
        _write_policy(policy)
        return
    question = asks(policy, authority)
    if question and wanted == {vault.JOINT}:
        raise Refused(question)
    if question and not without_code:
        raise NeedsAnswer(question)
    if wanted == {vault.JOINT}:
        if not _to_write(wanted, have):
            _write_policy(policy)
            return
        _needs_the_vault_open(authority)
        joint = vault.joint_secret(_secret("password", password, drives),
                                   _secret("key", password, drives))
        _staged_and_opened(authority, vault.JOINT, joint, beside_joint=False)
        _write_policy(policy)
        try:
            authority.join(joint)
        except Exception as failed:  # noqa: BLE001 (the gate has the policy: say what is true)
            raise Unfinished(_UNFINISHED.format(policy=policy)) from failed
        return
    missing, dropped = _to_write(wanted, have), (have & {"password", "key", vault.JOINT}) - wanted
    if missing or dropped:
        _needs_the_vault_open(authority)
    # Before anything is dropped, every slot the new policy relies on is opened with its
    # factor and the stored data read with it, also a slot that already has the right name.
    relied = wanted if dropped else missing
    made = {name: _secret(name, password, drives) for name in sorted(relied)}
    for name, secret in made.items():
        if name in missing:
            _staged_and_opened(authority, name, secret, beside_joint=vault.JOINT in have)
        elif not _opens(authority, name, secret):
            raise Refused(
                f"{_TYPED[name]} does not open the encrypted vault's slot for the {name}. The "
                f"policy '{policy}' would take away the way in that "
                f"{' and '.join(_GIVES[gone] for gone in sorted(dropped))} gives, and the "
                f"{name} would then not open the vault. Nothing was changed.")
    _write_policy(policy)
    if authority is not None:
        try:
            _follow_the_gate(authority, ordered=True)
        except Exception as failed:  # noqa: BLE001 (the gate has the policy: say what is true)
            raise Unfinished(_UNFINISHED.format(policy=policy)) from failed


def asks(policy: str, authority: Optional["vault.Vault"]) -> Optional[str]:
    """The price question a change to *policy* asks before anything else, in its words, or
    None when it asks none: it takes no way into the vault away, or a recovery code proven to
    open the vault makes the question needless. For a caller that asks it before any secret."""
    cfg = pk.load_config()
    if policy not in pk.POLICIES or not vault.exists() \
            or not (cfg.get("password") and cfg.get("key")):
        return None
    wanted, have = _factor_slots({**cfg, "policy": policy}), set(vault.factors())
    if wanted == {vault.JOINT}:
        takes = bool(_to_write(wanted, have)) and vault.JOINT not in have
    else:
        takes = bool((have & {"password", "key"}) - wanted)
    return price(policy) if takes and not way_out(authority) else None


def _to_write(wanted: set[str], have: set[str]) -> set[str]:
    """The slots a change to a policy that wants the slots *wanted* writes into a vault that
    has *have*. The joint slot is written again while a slot of one factor alone is beside it:
    the change-over that removes those checks the joint slot first."""
    if wanted == {vault.JOINT}:
        return set() if vault.JOINT in have and not have & {"password", "key"} else {vault.JOINT}
    return wanted - have


def secrets_for_policy(policy: str) -> set[str]:
    """What a change to *policy* needs typed or put in now: ``password``, ``key``, both, or
    nothing. For a caller that asks the user only for what is needed."""
    cfg = pk.load_config()
    if policy not in pk.POLICIES or not vault.exists() \
            or not (cfg.get("password") and cfg.get("key")):
        return set()
    wanted, have = _factor_slots({**cfg, "policy": policy}), set(vault.factors())
    written = _to_write(wanted, have)
    if vault.JOINT in written:
        return {"password", "key"}
    return wanted if (have & {"password", "key", vault.JOINT}) - wanted else written


_UNFINISHED = ("The gate now asks for what the policy '{policy}' says. The encrypted vault is not "
               "yet in line with it: until the next unlock with the password and the key it "
               "still opens as it did before the change, and may still open a copy of its files "
               "that way. Nothing that it holds is lost.")


def _write_policy(policy: str) -> None:
    try:
        pk.set_policy(policy)
    except Exception as failed:
        try:
            state, current = pk._read_config()
        except Exception:
            state, current = "corrupt", {}
        if state != "ok":
            raise Unfinished("The policy change outcome is not known. The gate may have the "
                             "new policy, and the vault may still open as before. Open the "
                             "vault with a password or key and look at the gate's state "
                             "again.") from failed
        if current.get("policy") != policy:
            raise Refused("The gate still has its prior policy. A vault slot may have been "
                          "staged for the change. Try again after the store can be written.") \
                from failed
    audit_trail.note("access_gate_policy_set", {"policy": policy})


def _secret(name: str, password: Optional[str], drives: Optional[list[Path]]) -> bytes:
    """The secret of the password or the key, which a slot about to be written needs.

    Raises:
        Refused: it is not in hand. Nothing was changed.
    """
    if name == "key":
        key = pk.present_key_secret(drives)
        if key is None:
            raise Refused("This change gives the encrypted vault a slot for the key, and the key "
                          "is not in. Put the key in its drive and try again. Nothing was "
                          "changed.")
        return key
    if not password or not pk.verify_admin_password(password):
        raise Refused("This change gives the encrypted vault a slot for the admin password. Type "
                      "the current admin password and try again. Nothing was changed.")
    return pk.password_bytes(password)


#: Who a factor's secret came from, and the way into the vault each slot gives.
_TYPED = {"password": "The admin password that was typed", "key": "The key that is in"}
_GIVES = {"password": "the password", "key": "the key",
          vault.JOINT: "the password and the key together"}


def _opens(authority: "vault.Vault", name: str, secret: bytes) -> bool:
    """True when *secret* opens the slot *name* itself, and the stored data reads with what
    it yields."""
    if authority.slot_opened_by(name, secret) != name:
        return False
    try:
        authority.load()
    except ValueError:
        return False
    return True


def _staged_and_opened(authority: "vault.Vault", name: str, secret: bytes, *,
                       beside_joint: bool) -> None:
    """Write the slot *name* for *secret*, and read it back opening the vault, before the gate
    is changed. A slot that does not open is taken out again and nothing is changed."""
    if beside_joint:
        authority.beside_joint(name, secret)
    else:
        authority.ensure(name, secret)
    if not _opens(authority, name, secret):
        with contextlib.suppress(Exception):
            authority.drop(name)
        raise Refused("The new slot of the encrypted vault did not open it, so the policy is "
                      "not changed. Nothing was changed.")


def set_duress_wipe(threshold: int) -> None:
    """After how many wrong secrets in a row the app's keys are destroyed. 0 turns it off.

    Raises:
        ValueError: not a number the gate takes. 1 and 2 are refused.
        Refused: this copy was wiped, or it has no gate for a wrong secret to be given to.
    """
    _not_on_a_wiped_copy()
    if threshold and not pk.is_configured():
        raise Refused("There is no access gate, so nothing would ever set the wipe off. Set a "
                      "password or make a key first. Nothing was changed.")
    pk.set_wipe_on_failures(threshold)
    audit_trail.note("access_gate_duress_wipe_set", {"after_failures": threshold})


# ── at every unlock ──────────────────────────────────────────────────

def settle(password: Optional[str] = None,
           drives: Optional[list[Path]] = None) -> Optional["vault.Vault"]:
    """After the gate has let someone in: finish or undo a change that was cut short, open the
    vault with what was presented, and return it. None when the vault cannot be opened.

    Every presented factor that the gate's verifier accepts ends with the slot its policy gives
    it in the vault: its own, or under ``both`` the joint slot of the pair, which an old vault is
    changed over to here (:func:`_change_over`). A gate with no vault gets one. A password the
    gate does not accept is ignored: under
    the ``either`` policy a key lets someone in whatever was typed. What was typed may be a
    recovery code instead, and a new code that is used is confirmed by that. A gate that was
    removed presents the secret it kept for the vault.
    """
    with storage_fence():
        presented: dict[str, bytes] = {}
        opening = pk.open_secret()  # read first: finishing a key change below may take it away
        if opening is not None:
            presented["open"] = opening
        if password and pk.verify_admin_password(password):
            presented["password"] = password.encode("utf-8")
        key = pk.settle_key(drives)
        if key is not None:
            presented["key"] = key
        code = pk.recovery_match(password) if password else None
        if code is not None:
            presented["recovery"] = code[1]
        if not vault.exists():
            # A vault is made for a password or a key. A recovery code alone never makes one:
            # nothing else the owner holds would open it. Nor does a gate that was removed.
            name = next((name for name in presented if name not in ("recovery", "open")), None)
            if name is None:
                return None
            vault.set_factor(name, presented[name])
        handle = vault.open_vault(presented) if presented else None
        if handle is None:
            return None
        try:
            handle.load()
        except (OSError, ValueError) as failed:
            raise UnreadableVaultData("protected vault data cannot be read") from failed
        if code is not None and code[0] == "recovery_next" and pk.promote_recovery():
            audit_trail.note("access_gate_recovery_code_confirmed", {"by": "use"})
        cfg = pk.load_config()
        kept, offered, joint = _slots_now(cfg), dict(presented), None
        if _factor_slots(cfg) == {vault.JOINT} and {"password", "key"} <= set(presented):
            joint = offered[vault.JOINT] = vault.joint_secret(presented["password"],
                                                              presented["key"])
        for name, secret in offered.items():
            if name in ("password", "key", vault.JOINT) and name not in kept:
                continue
            opened = handle.slot_opened_by(name, secret)
            if opened == name + vault.STAGED:
                handle.promote(name)
            elif opened is not None:
                if name != "recovery":
                    handle.discard(name)
            elif name in ("password", "key") and vault.JOINT in vault.factors():
                # A policy other than both that finds the joint slot: a change away from both
                # that was cut short.
                handle.beside_joint(name, secret)
            elif name != vault.JOINT:
                # A joint slot is made only by the change-over below, which asks first.
                handle.ensure(name, secret)
        if code is not None:
            prove_code(handle, code[1])
        if joint is not None:
            _change_over(handle, joint)
        # A slot kept beside the policy stays at an unlock: it goes only on the owner's answer
        # to the question asked once he is in (access_gate._ask_about_what_still_opens).
        _follow_the_gate(handle)
        return handle


def _slots_now(cfg: dict) -> set[str]:
    """The slots of the password and the key that the vault keeps now: the policy's, or one
    for each, as before, while the vault waits to be changed over to the joint slot."""
    wanted = _factor_slots(cfg)
    if wanted == {vault.JOINT} and vault.JOINT not in vault.factors():
        return {"password", "key"}
    return wanted


def _change_over(handle: "vault.Vault", joint: bytes) -> None:
    """Change the vault over to the joint slot, after an unlock with the password and the key.

    Only when a confirmed recovery code opens the vault, or a joint slot is there already, put
    there by a change of policy that was cut short. Otherwise the
    vault waits, and still opens with one factor. A failure leaves it as it was, and it is
    tried again at the next such unlock.
    """
    global _change_over_failed_for
    _change_over_failed_for = None
    slots = set(vault.factors())
    if vault.JOINT in slots and not slots & {"password", "key"}:
        return
    if vault.JOINT not in slots and not way_out(handle):
        return
    try:
        handle.join(joint)
    except Exception:  # noqa: BLE001 (the vault opened as it was: the change-over waits)
        _change_over_failed_for = vault.generation()
        log.warning("The encrypted vault was not changed over to need the password and the "
                    "key together. It still opens with either one alone.", exc_info=True)
        return


def _follow_the_gate(handle: "vault.Vault", *, ordered: bool = False) -> None:
    """Bring the vault's slots in line with the gate where no secret is needed to tell how.

    A factor the gate does not have keeps no slot: a password or a key that was not presented
    when the gate was rebuilt, a recovery code that was removed. A slot left there would still
    open the vault's file for whoever holds that secret. And a change of the recovery code that
    was cut short is finished or undone, by the rule at the top of this module.

    A slot of a factor the gate still has goes only when the owner *ordered* this change
    himself: a change of policy, past its price question or with a proven recovery code that
    made the question needless, or a password he asked to be the only thing asked. A proven
    code is not the owner having been told. At an unlock the slot stays, and the state says
    that it still opens the vault (:func:`opens_beyond_policy`).
    """
    cfg = pk.load_config()
    for name, fields in _GATE_FIELDS.items():
        if not any(cfg.get(field) for field in fields):
            handle.drop(name)
    wanted, have = _factor_slots(cfg), set(vault.factors())
    if wanted == {vault.JOINT}:
        # The slots of one factor alone go in one checked write, at an unlock with the pair.
        # A second slot of one is what a change away from both left before the gate took it.
        if vault.JOINT in have:
            handle.discard("password")
            handle.discard("key")
    elif wanted <= have:
        for name in sorted({"password", "key", vault.JOINT} - wanted):
            if name == vault.JOINT or ordered:
                handle.drop(name)
    waiting, staged = "recovery_next" in cfg, "recovery" in vault.staged()
    if staged and not waiting:
        handle.promote("recovery")
    elif waiting and not staged:
        pk.discard_recovery()
