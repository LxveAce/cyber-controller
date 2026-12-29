"""Access-gate runtime + setup UX (console + Qt) on top of :mod:`src.security.physical_key` and the
gate-keyed encrypted :mod:`src.security.vault`.

Responsibilities:
  * :func:`enforce` — called once at startup before any UI/device bootstrap. FAIL-CLOSED:
      - if a gate is configured it must be satisfied or the process exits;
      - if an encrypted vault exists but NO gate is configured, refuse to start (tamper / the gate
        config was removed) — so the launch sequence cannot be bypassed to reach protected data;
      - on success, the vault is opened with the factor(s) actually supplied and exposed via
        :func:`get_current_vault` for the session (data stays encrypted at rest until then).
  * the ``*_cli`` helpers back the management flags and provision the vault keyslots.
"""

from __future__ import annotations

import getpass
import logging
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple

from src.core.display import can_show_windows
from src.security import audit_trail, duress_wipe, gate_admin, recovery_code, vault
from src.security import physical_key as pk
from src.security.file_lock import LockNotHeld
from src.security.macro_storage_owner import storage_fence

log = logging.getLogger(__name__)

_MAX_TRIES = 5
_CURRENT_VAULT: Optional["vault.Vault"] = None
_VAULT_SESSION_LOCK = threading.RLock()
#: True when the unlock that started this session was made with a recovery code.
_UNLOCKED_WITH_RECOVERY = False
_REFUSED = ""

UNREADABLE_VAULT_DATA = (
    "The access gate is passed, but the encrypted vault's protected data cannot be read. "
    "Encrypted macros and node keys stay locked. The app keeps no repair copy of the data. "
    "Use your own matching backup of the vault header and data if you have one.")


def why_refused() -> str:
    """Why the last :func:`enforce` did not let the app start, with the way out that exists.
    Empty when it was let through, and when the person at the prompt gave up."""
    return _REFUSED


def _refuse(reason: str, why: str) -> bool:
    """Refuse the start. *reason* is for the activity log, in a few words. *why* is for the
    person, with the way out."""
    global _REFUSED
    _REFUSED = why
    log.error("The app is not starting: %s", why)
    print(why, file=sys.stderr)
    audit_trail.note("access_gate_refused", {"why": reason})
    return False


def _opened_by(typed: Optional[str]) -> str:
    """What the gate was passed with, in words for the activity log: what the policy asks for,
    of what was presented. Never the thing itself."""
    if _UNLOCKED_WITH_RECOVERY:
        return "recovery code"
    cfg, policy = pk.load_config(), pk.get_policy()
    password = typed is not None and cfg.get("password") is not None and policy != "key"
    if password and policy == "either" and pk.key_present():
        # Either was enough and the key is in, so what was typed may have been wrong.
        password = pk.verify_admin_password(typed)
    key = cfg.get("key") is not None and (policy in ("key", "both") or not password)
    return " and ".join(name for name, used in (("password", password), ("key", key)) if used)


def get_current_vault() -> Optional["vault.Vault"]:
    """The vault opened at unlock for this session, or None (locked / not provisioned)."""
    return _CURRENT_VAULT


@contextmanager
def vault_session(*, wait: bool = True):
    """Yield the open vault, or None, while holding the store's lock.

    For an operation that reads the vault and then writes through it. No other process changes
    the vault in between, and no other thread here can drop the handle.
    """
    with storage_fence(wait=wait), _VAULT_SESSION_LOCK:
        yield get_current_vault()


def revoke_current_vault() -> None:
    """Forget the open vault. Protected data is locked again for this process."""
    global _CURRENT_VAULT, _UNLOCKED_WITH_RECOVERY
    with _VAULT_SESSION_LOCK:
        _CURRENT_VAULT = None
        _UNLOCKED_WITH_RECOVERY = False


def prove(current: Optional[str] = None) -> Tuple[bool, str]:
    """Ask the gate again, from inside the running app, before a change of the gate.

    ``(True, "")`` when the gate is satisfied by *current* (the admin password or the recovery
    code) or by the key that is in, and when there is no gate to satisfy. Otherwise false and
    the reason. Nothing is counted when nothing was presented. A wrong answer is a failed
    attempt for the cooldown and not for the duress wipe.
    """
    if pk.wiped() is not None:
        return False, WIPED_NO_CHANGE
    if not pk.is_configured():
        return True, ""
    if not current and not pk.key_alone_suffices():
        cfg = pk.load_config()
        ways = ["the current admin password"] if cfg.get("password") else []
        if pk.has_recovery():
            ways.append("the recovery code")
        return False, ("Type " + " or ".join(ways) if ways else "Put the key in its drive") + (
            ", or put the key in its drive." if ways and cfg.get("key") else ".")
    granted, why = pk.check_access(password=current or None, allow_wipe=False)
    return granted, "" if granted else why


def adopt_vault(password: Optional[str] = None) -> bool:
    """Open the vault for the running session after the gate was changed from inside the app.

    A first password or key makes the vault, and a session that started with no gate holds no
    open vault. Encrypted macros and node keys then work without a restart. True when the
    session holds the open vault.
    """
    global _CURRENT_VAULT
    with vault_session():
        if _CURRENT_VAULT is None or not _CURRENT_VAULT.is_current():
            _CURRENT_VAULT = gate_admin.settle(password)
        return _CURRENT_VAULT is not None


#: What a change of the gate is answered with on a copy that was wiped.
WIPED_NO_CHANGE = gate_admin.WIPED


def _files(number: int) -> str:
    return f"{number} protected file{'' if number == 1 else 's'}"


def after_a_wipe() -> str:
    """What a wiped copy says in place of starting: what happened, what is left, and the way
    on. Empty for a copy that was not wiped."""
    mark = pk.wiped()
    if mark is None:
        return ""
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(mark["at"]))
    after = f"after {mark['after_failures']} failed unlocks, on {when}"
    left = duress_wipe.left()
    if not left:
        return (f"Locked: this copy of Cyber Controller destroyed its keys {after}. Nothing "
                "that was protected can be recovered. Run cyber-controller --reset-after-wipe "
                "to start it fresh.")
    return (f"Locked: this copy of Cyber Controller began to destroy its keys {after}, and "
            f"did not finish: {_files(len(left))} {'is' if len(left) == 1 else 'are'} still "
            "there. cyber-controller --reset-after-wipe destroys them and starts fresh. If you "
            "hold a password, a key or a recovery code that opens the encrypted vault, "
            "cyber-controller --recover-gate puts a gate back.")


def fresh_start_question() -> str:
    """What a wiped copy asks in a box, where there is no terminal to run --reset-after-wipe
    in. Empty for a copy that was not wiped."""
    said = after_a_wipe()
    if not said:
        return ""
    left = len(duress_wipe.left())
    if not left:
        return said + ("\n\nStart it fresh now? It will have no access gate and no encrypted "
                       "vault.")
    return said + (f"\n\nDestroy the {_files(left)} that {'is' if left == 1 else 'are'} still "
                   "there, and start fresh now? This cannot be undone.")


def start_fresh() -> list:
    """Destroy what a wipe left behind and take its mark away. Returns what could not be
    destroyed, and the copy stays shut then."""
    left = duress_wipe.left()
    remaining = duress_wipe.reset()
    if not remaining:
        audit_trail.note("access_gate_reset_after_wipe", {"destroyed": len(left)})
    return remaining


def reset_after_wipe_cli() -> int:
    """Start a wiped copy fresh. With nothing protected left it asks nothing: there is nothing
    to protect, and the mark was there so that the app did not open by itself. With something
    left it names it and destroys it only when told."""
    if pk.wiped() is None:
        print("This copy was not wiped, so there is nothing to reset. Nothing was changed.",
              file=sys.stderr)
        return 2
    left = duress_wipe.left()
    if left:
        print(f"The wipe did not finish: {_files(len(left))} "
              f"{'is' if len(left) == 1 else 'are'} still there.")
        for file in left:
            print(f"    {file}")
        print("They will be overwritten and deleted. If you hold a password, a key or a "
              "recovery code that opens the vault, --recover-gate puts a gate back instead.")
        try:
            typed = input("  Type RESET to destroy them and start fresh: ")
        except (EOFError, KeyboardInterrupt):
            typed = ""
        if typed.strip() != "RESET":
            print("Nothing was changed.", file=sys.stderr)
            return 2
    remaining = start_fresh()
    if remaining:
        print(f"{_files(len(remaining))} could not be destroyed, so this copy stays shut:",
              file=sys.stderr)
        for file in remaining:
            print(f"    {file}", file=sys.stderr)
        return 1
    print("The mark of the wipe is removed. Cyber Controller starts fresh, with no access gate "
          "and no encrypted vault.")
    return 0


def _uses_gui_unlock(ui: str | None) -> bool:
    """Whether a dialog is the unlock prompt.

    Anyone who can see a window gets the dialog, whichever interface was chosen: a windowed
    build has no console to prompt on. The console prompt is for a host with no display, and
    for the gate commands typed into a terminal, which pass ``console``.
    """
    return ui != "console" and can_show_windows()


def enforce(ui: str | None) -> bool:
    """Return True if access is granted (or no gate is configured); False if denied/cancelled."""
    global _CURRENT_VAULT, _UNLOCKED_WITH_RECOVERY, _REFUSED
    revoke_current_vault()
    _REFUSED = ""
    if pk.config_is_corrupt():
        # A gate file that is there and cannot be read is a gate that is set and cannot be
        # passed. It is never taken for no gate: that would open the app to whoever damages it.
        return _refuse(
            "settings unreadable",
            "Locked: the access gate's settings cannot be read. Run cyber-controller "
            "--recover-gate to rebuild them from a password, a key or a recovery code that "
            "opens the encrypted vault.")
    if pk.wiped() is not None:
        # The wipe took the gate's settings, and no gate is not an open door: whoever was
        # guessing at the prompt must not be let in by the wipe they set off.
        return _refuse("wiped", after_a_wipe())
    if not pk.is_configured():
        if not vault.exists():
            return True
        # A vault and a gate that asks for nothing. That is the state of a gate that was
        # removed while its vault was kept, and then the gate file holds what opens the vault.
        # Without that it is a gate file that was deleted or replaced to walk round the gate,
        # and the app does not start. Only someone who had the vault open can have written a
        # secret that opens it.
        if pk.open_secret() is None:
            return _refuse(
                "vault with no gate",
                "Locked: there is an encrypted vault and no access gate in front of it. Run "
                "cyber-controller --recover-gate to put a gate back, with a password, a key or "
                "a recovery code that opens the vault.")
        try:
            with vault_session():
                _CURRENT_VAULT = gate_admin.settle()
        except gate_admin.UnreadableVaultData:
            revoke_current_vault()
            return _refuse("vault data unreadable", UNREADABLE_VAULT_DATA)
        except Exception:  # noqa: BLE001 (whatever went wrong, nothing proved the owner)
            log.warning("The encrypted vault could not be opened", exc_info=True)
            revoke_current_vault()
        if _CURRENT_VAULT is None:
            return _refuse(
                "vault not opened by the gate's settings",
                "Locked: the access gate is off, and what its settings hold for the encrypted "
                "vault does not open it. If another Cyber Controller is running, close it and "
                "start again. Otherwise run cyber-controller --recover-gate.")
        audit_trail.note("access_gate_unlocked", {"by": "gate off"})
        return True

    log.info("Access gate active (policy=%s) — authentication required.", pk.get_policy())
    gui = _uses_gui_unlock(ui)
    ok, pw = (False, None)
    if pk.key_alone_suffices() and pk.check_access()[0]:
        # The key is in and it is all the policy asks for: nobody has to be there to press
        # Enter or click Unlock. A start with the key out is not an attempt and is not counted.
        ok = True
    elif gui:
        try:
            from src.ui.dialogs import unlock_gui
            ok, pw = unlock_gui()
        except Exception:  # noqa: BLE001 (a dialog that cannot be made opens nothing)
            log.warning("The unlock dialog could not be shown.", exc_info=True)
            if not _has_console():
                # A windowed build has no console. A prompt there would wait for ever for
                # keys that cannot be typed.
                return _refuse(
                    "no prompt",
                    "Locked: the unlock prompt could not be shown, and there is no console to "
                    "ask on. The log file has the reason.")
            ok, pw = _unlock_console()
    else:
        ok, pw = _unlock_console()
    if not ok:
        if pk.wiped() is not None:
            # The last wrong secret set the wipe off. The start says so, not just "denied".
            return _refuse("wiped", after_a_wipe())
        locked = pk.lockout_status()
        if locked["locked"]:
            _REFUSED = ("Locked after too many failed attempts. Try again in "
                        f"{_as_time(locked['remaining_secs'])}."
                        + (" A recovery code is taken then too." if pk.has_recovery() else ""))
        audit_trail.note("access_gate_refused",
                         {"why": "locked" if locked["locked"] else "not unlocked"})
        return False
    if pw is not None and pk.recovery_match(pw) is not None:
        _UNLOCKED_WITH_RECOVERY = True
        print("Unlocked with the recovery code. Set a new admin password or make a new key "
              "now: the code keeps working until you make another.", file=sys.stderr)

    # Open the gate-keyed vault with the factor(s) actually provided. Until this point the data is
    # ciphertext on disk and the key material does not exist in memory. A factor change that was
    # cut short is finished or undone here first (src/security/gate_admin.py).
    unreadable_data = False
    try:
        with vault_session():
            _CURRENT_VAULT = gate_admin.settle(pw)
    except gate_admin.UnreadableVaultData:
        unreadable_data = True
        print(UNREADABLE_VAULT_DATA, file=sys.stderr)
        revoke_current_vault()
    except Exception:  # noqa: BLE001 (the gate is passed: a vault fault must not undo that)
        log.warning("The encrypted vault could not be opened", exc_info=True)
        revoke_current_vault()
    if _CURRENT_VAULT is None and vault.exists() and not unreadable_data:
        log.warning("Gate satisfied but the encrypted vault could not be opened with the "
                    "supplied factor(s); protected data stays locked this session.")
        print("The access gate is passed, but the encrypted vault could not be opened with "
              "what was presented. Encrypted macros and node keys stay locked in this session.",
              file=sys.stderr)
    _ask_about_what_still_opens(gui, pw)
    audit_trail.note("access_gate_unlocked", {
        "by": _opened_by(pw),
        **({"vault_locked": True} if _CURRENT_VAULT is None and vault.exists() else {})})
    return True


#: What the console asks once the owner is in, while the vault still opens with a factor the
#: policy does not ask for alone and no recovery code is proven. With one proven, the question
#: is only whether to take the way in away now (PROVEN_QUESTION). Under ``both`` no yes is
#: offered: only a code proven to open the vault makes it need the two together.
STILL_OPENS_QUESTION = ("  Type YES to go on without a recovery code, CODE to make one now, the "
                        "recovery code you have to prove it, or press Enter to leave it for now: ")
BOTH_QUESTION = ("  Type CODE to make a recovery code now, the recovery code you have to prove "
                 "it, or press Enter to leave it for now: ")
PROVEN_QUESTION = "  Type YES to take that way in away now, or press Enter to leave it for now: "
#: Said, with what still opens the vault, when a recovery code is proven to open it.
_PROVEN = "The recovery code that was seen to open this vault stays the other way in."


def _ask_about_what_still_opens(gui: bool, typed: Optional[str]) -> None:
    """Once the owner is in: say that the vault still opens with a factor the policy does not
    ask for alone, tell what taking it away costs, and offer the choices. Asked at every
    unlock until it is done. This is the one place an unlock takes such a way in away, and only
    on the answer given here. A recovery code proven to open the vault makes the price needless,
    and the owner is still asked. Under ``both`` there is no yes: only a code changes it over,
    so a window asks nothing and the console asks for the code."""
    still = gate_admin.what_still_opens()
    if not still or _CURRENT_VAULT is None:
        return
    policy = pk.get_policy()
    if gate_admin.way_out(_CURRENT_VAULT):
        _ask_with_a_proven_code(gui, f"{still} {_PROVEN}", policy, typed)
        return
    price = gate_admin.price(policy)
    yes_answers = policy != "both"
    if gui:
        if not yes_answers:
            # The window has a yes and nothing else to offer; the unlock prompt said what to do.
            return
        try:
            from src.ui.dialogs import ask_after_unlock
            yes = ask_after_unlock(
                f"{still}\n\n{price}\n\nTo make a recovery code first, choose Not now and make "
                "one in Settings, Access Gate: once it is confirmed, the next unlock finishes "
                "this.")
        except Exception:  # noqa: BLE001 (a question that cannot be shown asks nothing)
            log.warning("The question about the vault could not be shown.", exc_info=True)
            return
        if yes:
            _finish_the_policy(policy, typed, without_code=True)
        return
    print(still, file=sys.stderr)
    if not _has_console():
        print(f"Choose '{policy}' again (cyber-controller --gate-policy {policy}, or Settings) "
              "to finish it." if yes_answers else
              f"A recovery code has to be confirmed first. {gate_admin.WAY_TO_BOTH}",
              file=sys.stderr)
        return
    print(price, file=sys.stderr)
    answer = _answer(STILL_OPENS_QUESTION if yes_answers else BOTH_QUESTION)
    code = pk.recovery_match(answer)
    if answer == "YES" and yes_answers:
        _finish_the_policy(policy, typed, without_code=True)
    elif answer == "CODE":
        if _new_recovery_code(_CURRENT_VAULT):
            _finish_the_policy(policy, typed)
    elif code is not None and gate_admin.prove_code(_CURRENT_VAULT, code[1]):
        _finish_the_policy(policy, typed)
    elif code is not None:
        print("That recovery code does not open this vault, so it proves nothing. Left as it "
              "is. You are asked again at the next unlock.", file=sys.stderr)
    else:
        print("Left as it is. You are asked again at the next unlock.", file=sys.stderr)


def _ask_with_a_proven_code(gui: bool, said: str, policy: str, typed: Optional[str]) -> None:
    if gui:
        try:
            from src.ui.dialogs import ask_after_unlock
            yes = ask_after_unlock(said, yes="Yes, take it away now")
        except Exception:  # noqa: BLE001 (a question that cannot be shown asks nothing)
            log.warning("The question about the vault could not be shown.", exc_info=True)
            return
    else:
        print(said, file=sys.stderr)
        if not _has_console():
            print(f"Choose '{policy}' again (cyber-controller --gate-policy {policy}, or "
                  "Settings) to finish it.", file=sys.stderr)
            return
        yes = _answer(PROVEN_QUESTION) == "YES"
        if not yes:
            print("Left as it is. You are asked again at the next unlock.", file=sys.stderr)
    if yes:
        _finish_the_policy(policy, typed)


def _finish_the_policy(policy: str, typed: Optional[str], *, without_code: bool = False) -> None:
    try:
        gate_admin.set_policy(policy, _CURRENT_VAULT, password=typed, without_code=without_code)
    except (gate_admin.Refused, gate_admin.Unfinished, ValueError) as said:
        print(f"Not finished. {said}", file=sys.stderr)
        return
    print("Done. " + (gate_admin.what_still_opens() or "Nothing but what the policy asks for "
                      "opens the encrypted vault now."), file=sys.stderr)


def _as_time(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} seconds"
    return f"{round(seconds / 60)} minutes"


def _has_console() -> bool:
    """Whether someone can be asked on the console: there is one, and a person is at it."""
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _unlock_console() -> Tuple[bool, Optional[str]]:
    cfg = pk.load_config()
    need_pw = cfg.get("password") is not None and pk.get_policy() in ("both", "either", "password")
    # Pause for the operator to insert the USB key whenever a key is configured and we are NOT
    # collecting a password this round. Guarding this on policy=='key' alone meant a key-only gate
    # under the DEFAULT 'both' (or 'either') policy — the state left by `--create-physical-key` with
    # no admin password — never blocked: it burned all _MAX_TRIES against an absent key in
    # milliseconds, tripping the persistent lockout and any opt-in duress self-wipe on a normal boot.
    wait_for_key = (not need_pw) and cfg.get("key") is not None
    # A recovery code is typed where the password is, or at the key's prompt, and is not shown.
    has_code = pk.has_recovery()
    if wait_for_key:
        print("Insert the physical key USB, then press Enter"
              + (", or type the recovery code" if has_code else "")
              + " (Ctrl+C to cancel)...", file=sys.stderr)
    for attempt in range(1, _MAX_TRIES + 1):
        pw = None
        try:
            if need_pw:
                pw = getpass.getpass("Admin password, or the recovery code: " if has_code
                                     else "Admin password: ") or None
            elif wait_for_key and has_code:
                pw = getpass.getpass("") or None
            elif wait_for_key:
                input()
        except (EOFError, KeyboardInterrupt):
            return False, None
        granted, reason = pk.check_access(password=pw)
        if granted:
            return True, pw
        print(f"Access denied: {reason}  (attempt {attempt}/{_MAX_TRIES})", file=sys.stderr)
        if pk.wiped() is not None:
            break   # nothing is left to check another answer against
    return False, None


def gate_state() -> dict:
    """The gate as every surface shows it: the command line, the workspace and the dialogs.

    It holds no secret and no verifier. ``state`` is ``unconfigured``, ``configured`` or
    ``corrupt``. ``vault`` is ``absent``, ``ok`` or ``corrupt``, and vault data without a
    header that can be read is ``corrupt``. ``vault_both`` is ``gate_admin.vault_both()``: for a
    gate that asks for its password and key together, whether the vault needs the two together
    yet. ``both_needs_answer`` says that its change-over waits for a recovery code to be
    confirmed and seen to open the vault.
    """
    both = gate_admin.vault_both()
    state, cfg = pk.config_state(), pk.load_config()
    locked = (pk.lockout_status() if state == "configured"
              else {"locked": False, "remaining_secs": 0})
    header = vault.header_state()
    key = cfg.get("key") or {}
    staged = vault.staged()
    # A recovery code that waits to be confirmed has a second slot and a second verifier, and
    # that is not a change cut short. One without the other is.
    code_waits = "recovery_next" in cfg
    mark = cfg.get("wiped")
    return {
        "wiped_after": mark["after_failures"] if mark else None,
        "wiped_at": mark["at"] if mark else None,
        "left_after_wipe": len(duress_wipe.left()) if mark else 0,
        "state": "unconfigured" if state == "absent" else state,
        "policy": cfg.get("policy", pk.DEFAULT_POLICY),
        "has_password": cfg.get("password") is not None,
        "has_key": cfg.get("key") is not None,
        "key_id": key.get("key_id"),
        "has_recovery": "recovery" in cfg or code_waits,
        "recovery_confirmed": "recovery" in cfg,
        "recovery_unconfirmed": code_waits,
        "unlocked_with_recovery": _UNLOCKED_WITH_RECOVERY,
        "vault_kept_open": state == "unconfigured" and "open" in cfg,
        "change_pending": ("key_next" in cfg or any(name != "recovery" for name in staged)
                           or ("recovery" in staged) != code_waits),
        "vault": "corrupt" if header == "absent" and vault.exists() else header,
        "vault_factors": vault.factors(),
        "vault_both": both,
        "vault_opens_alone": gate_admin.opens_beyond_policy(),
        "both_needs_answer": both in ("waiting", "failed")
                             and not gate_admin.way_out(get_current_vault())
                             and vault.JOINT not in vault.factors(),
        "locked": bool(locked["locked"]),
        "remaining_secs": int(locked["remaining_secs"]),
        "duress_threshold": pk.wipe_threshold(cfg),
    }


def _recovery_words(state: dict) -> str:
    if not state["has_recovery"]:
        return "not set"
    if not state["recovery_unconfirmed"]:
        return "set"
    return ("set, and a new one waits to be confirmed" if state["recovery_confirmed"]
            else "made, and waits to be confirmed")


def _slot_words(factors: list) -> str:
    return ", ".join("the password and the key together" if name == vault.JOINT else name
                     for name in factors)


def _alone_words(factors: list) -> str:
    """Which factor alone still opens the vault, as in "the password alone or the key alone"."""
    return " or ".join(f"the {name} alone" for name in ("password", "key") if name in factors)


def _both_lines(state: dict) -> list[str]:
    """What the status says of a gate that asks for its password and key together: whether the
    vault needs the two together yet. Nothing for any other gate."""
    both, factors = state["vault_both"], state["vault_factors"]
    if both is None:
        return []
    if both == "done":
        return ["  both       : the password and the key together open the encrypted vault, "
                + ("and so does the recovery code" if "recovery" in factors else
                   "and nothing else does: if either one is lost, everything in it is lost "
                   "for good")]
    if both == "failed":
        said = [f"  both       : NOT YET. The last change-over did not finish. The encrypted "
                f"vault still opens with {_alone_words(factors)}",
                "               it is tried again at the next unlock with the password and the "
                "key"]
    else:
        said = [f"  both       : NOT YET. The encrypted vault still opens with "
                f"{_alone_words(factors)}, until it is changed over to need both",
                "               choose 'both' again (--gate-policy both) to change it over, after "
                "a recovery code is confirmed"
                if state["both_needs_answer"] else
                "               it is changed over at the next unlock with the password and the "
                "key"]
    return said + ["               a copy of its files made before then opens that way too, and "
                   "nothing can make that copy secret again"]


def state_line() -> str:
    """The gate's state on one line, for a label."""
    state = gate_state()
    if state["state"] == "corrupt":
        return "CORRUPT (fail-closed): the app will not start. See --recover-gate"
    if state["state"] == "wiped":
        return "WIPED after failed unlocks: the app will not start. See --reset-after-wipe"
    held = {"absent": "none", "corrupt": "present but unreadable",
            "ok": "provisioned: " + _slot_words(state["vault_factors"])}
    if state["vault_kept_open"]:
        held["ok"] = "kept, and opened by the app itself (file permissions only)"
    wipe = state["duress_threshold"]
    both = {"done": ["vault needs both: yes"], "waiting": ["vault needs both: not yet, one "
            "factor still opens it"], "failed": ["vault needs both: not yet, one factor still "
                                                 "opens it"]}.get(state["vault_both"], [])
    return "   ·   ".join([
        "configured" if state["state"] == "configured" else "not set up",
        f"policy: {state['policy']}",
        f"password: {'set' if state['has_password'] else 'not set'}",
        f"key: {'set (' + state['key_id'] + ')' if state['has_key'] else 'not set'}",
        f"recovery code: {_recovery_words(state)}",
        f"encrypted vault: {held[state['vault']]}",
        *both,
        f"duress wipe: {'after ' + str(wipe) + ' fails' if wipe else 'off'}",
    ])


def status_cli() -> int:
    state = gate_state()
    gate = {"configured": "configured", "unconfigured": "not set up",
            "corrupt": "CORRUPT (fail-closed): the app will not start. See --recover-gate"}
    held = {"absent": "none", "corrupt": "present but unreadable",
            "ok": "provisioned (" + _slot_words(state["vault_factors"]) + ")"}
    if state["vault_kept_open"]:
        held["ok"] = ("kept, and opened by the app itself. Nothing but the file permissions "
                      "protects it. Set a password or make a key to protect it again")
    print("=== Cyber Controller: access gate status ===")
    if state["state"] == "wiped":
        print("  gate       : WIPED. The app will not start")
        print("  " + after_a_wipe())
        return 0
    print(f"  gate       : {gate[state['state']]}")
    print(f"  policy     : {state['policy']}")
    print(f"  password   : {'set' if state['has_password'] else 'not set'}")
    print(f"  physical   : {'set (' + state['key_id'] + ')' if state['has_key'] else 'not set'}")
    if state["has_key"]:
        found = pk.present_key_drive()
        print(f"  key present now: {found is not None}" + ("" if found is None else
              f", on {found.top}" + ("" if found.removable else f" ({pk.FIXED_MARK})")))
        if found is not None and not found.removable:
            print(f"               {pk.FIXED_NOTE}")
    print(f"  recovery   : {_recovery_words(state)}")
    if state["has_recovery"] and state["vault"] == "ok" \
            and "recovery" not in state["vault_factors"] + vault.staged():
        print("               it does not open the encrypted vault. Make a new one "
              "(--new-recovery-code)")
    if state["change_pending"]:
        print("  change     : one was cut short. It is finished or dropped at the next unlock")
    if state["locked"]:
        print(f"  locked     : for {state['remaining_secs']} more seconds, after failed attempts")
    for line in _both_lines(state):
        print(line)
    if state["vault_opens_alone"] and state["vault_both"] is None:
        print(f"  vault      : {gate_admin.what_still_opens()} Choose '{state['policy']}' again "
              f"(--gate-policy {state['policy']}) to take that away: after a recovery code is "
              "proven, or with your yes to going on without one")
    print(f"  encrypted vault: {held[state['vault']]}")
    return 0


_BACKUP = ("Recovery stopped. Use a matching backup of the vault header and encrypted data. "
           "Nothing was changed.")


@dataclass(frozen=True, repr=False)
class _Recovery:
    opened: vault.Vault = field(compare=False)
    password: str | None = None
    key: tuple[str, bytes] | None = None
    code: bytes | None = None
    opening: bytes | None = None

    @property
    def needs_password(self) -> bool:
        return self.code is not None and self.key is None

    def factors(self) -> str:
        return " and ".join(name for name, used in (
            ("password", self.password), ("key", self.key), ("recovery code", self.code)) if used)


def _prove_recovery(slots: set[str], typed: str) -> _Recovery:
    """Only a slot that actually opens the vault can supply a new gate verifier."""
    if not slots.intersection({"password", "key", "recovery", vault.JOINT}):
        opening = pk.open_secret_in_a_damaged_file()
        opened = vault.open_vault({"open": opening}) if opening else None
        if opened is None:
            raise gate_admin.Refused(
                "Only the original gate settings could open this vault. The saved secret "
                "is missing or damaged and nothing else opens it. " + _BACKUP)
        return _Recovery(opened, opening=opening)

    joint = vault.JOINT in slots
    keys = pk.present_key_files() if joint or "key" in slots else []
    key = None
    for candidate in keys:
        by_key = vault.open_vault({"key": candidate[1]})
        if by_key is not None:
            if not typed:
                return _Recovery(by_key, key=candidate)
            key = candidate
            break
    if typed:
        try:
            secret = pk.password_bytes(typed)
        except ValueError:
            secret = None
        if secret:
            opened = vault.open_vault({"password": secret})
            if opened is not None:
                return _Recovery(opened, password=typed, key=key)
            if joint:
                for candidate in keys:
                    pair = vault.joint_secret(secret, candidate[1])
                    opened = vault.open_vault({vault.JOINT: pair})
                    if opened is not None:
                        return _Recovery(opened, password=typed, key=candidate)
        code = recovery_code.secret(typed)
        if code is not None:
            opened = vault.open_vault({"recovery": code})
            if opened is not None:
                return _Recovery(opened, key=key, code=code)

    why = "The password, code or key you supplied did not open this vault. "
    if joint:
        why = "This encrypted vault opens only with the admin password and the key together"
        why += " or with a recovery code. " if "recovery" in slots else ". "
    if recovery_code.looks_like_one(typed) and recovery_code.secret(typed) is None:
        why += "What was typed looks like a recovery code with a character mistyped. "
    raise gate_admin.Refused(why + "Nothing was changed.")


def _check_data(opened: vault.Vault) -> None:
    try:
        opened.load()
    except (OSError, ValueError, RecursionError) as failed:
        raise gate_admin.Refused("The protected data cannot be read. " + _BACKUP) from failed


def _recover_gate(state: str, ask: Callable[[str], str | None],
                  confirm: Callable[[str], bool] | None = None) -> _Recovery | None:
    """Wait for answers outside the storage lock, then recheck proof before writing."""
    if vault.header_state() != "ok":
        raise gate_admin.Refused("There is no encrypted vault that can be read. " + _BACKUP)
    slots = set(vault.factors() + vault.staged())
    joint = vault.JOINT in slots
    typed = ""
    if slots.intersection({"password", "recovery", vault.JOINT}):
        prompt = "The access gate settings are missing or damaged."
        if joint:
            prompt += "\nInsert the physical key and enter the admin password."
        elif "password" in slots:
            prompt += "\nEnter the admin password."
        if "recovery" in slots:
            prompt += "\nEnter a recovery code if you cannot unlock the vault another way."
        if "key" in slots:
            prompt += "\nInsert your key to keep it. Leave the field empty to use the key alone."
        typed = ask(prompt + "\n")
        if typed is None:
            return None
    elif "key" in slots and confirm is not None:
        if not confirm("The access gate settings are missing or damaged. "
                       "Insert your physical key. Check it against the vault now?"):
            return None

    with storage_fence():
        proof = _prove_recovery(slots, typed)
        _check_data(proof.opened)
    password, key, code = proof.password, proof.key, proof.code
    new_password = None
    if proof.needs_password:
        new_password = ask("The recovery code opens the vault. Enter a new admin password: ")
        if new_password is None:
            return None
        repeated = ask("Confirm the new admin password: ")
        if repeated is None:
            return None
        if new_password != repeated:
            raise gate_admin.Refused("The passwords do not match. Nothing was changed.")
        try:
            pk.password_bytes(new_password)
        except ValueError as unusable:
            raise gate_admin.Refused(
                f"The {unusable}. Nothing was changed.") from unusable
    if confirm is not None:
        if proof.opening is not None:
            question = ("The saved settings still open this vault. Restore access without a "
                        "password or key, as before?")
        else:
            keep = proof.factors() + (" and a new password" if new_password else "")
            question = (f"Rebuild the access gate with the {keep}?\n\n"
                        "Other keys, passwords and recovery codes will stop working. "
                        "If you keep both a password and a key, you will need both. "
                        "The failed attempt count will start at zero and duress wipe will be off. "
                        "You will need to unlock the rebuilt gate to continue.")
        if not confirm(question):
            return None

    with storage_fence():
        if (pk.config_state() != state or not proof.opened.is_current()
                or set(vault.factors() + vault.staged()) != slots
                or _prove_recovery(slots, typed) != proof):
            raise gate_admin.Refused("The gate or vault changed. Restart to try again. "
                                     "Nothing was changed.")
        opened = proof.opened
        _check_data(opened)
        if proof.opening is not None:
            pk.remove_factors(proof.opening)
            audit_trail.note("access_gate_recovered", {"by": "gate off"})
            return proof
        if code is not None:
            # Keep the code usable if the new password write is interrupted.
            if opened.slot_opened_by("recovery", code) == "recovery" + vault.STAGED:
                opened.promote("recovery")
            else:
                opened.discard("recovery")
            if new_password is not None and joint:
                opened.beside_joint("password", pk.password_bytes(new_password))
            elif new_password is not None:
                opened.ensure("password", pk.password_bytes(new_password))
            if new_password is not None:
                opened.discard("password")
        pk.rebuild_config(password=new_password or password, key=key, recovery=code)
        if state == "wiped":
            duress_wipe.forget_old_settings()
    audit_trail.note("access_gate_recovered", {
        "by": proof.factors(), **({"new_password": True} if new_password else {})})
    return proof


def recover_gui(confirm: Callable[[str], bool]) -> bool | None:
    """After a refused start, offer repair only for missing or damaged gate settings."""
    from src.ui.dialogs import recovery_input

    state = pk.config_state()
    if state != "corrupt" and not (state in ("absent", "unconfigured") and vault.exists()):
        return None
    return _recover_gate(state, recovery_input, confirm) is not None


def recover_cli() -> int:
    """Put a working gate in front of the vault again, from a factor that opens the vault.

    For the two states in which the app refuses to start and no unlock is possible: a gate file
    that cannot be read, and a vault with no gate at all (the gate file was deleted, or cleared
    while it was damaged). The vault is still there and still closed, so whoever opens it is
    the owner: their factor is made the gate's factor again.
    """
    print("=== Recover the Cyber Controller access gate ===")
    state = pk.config_state()
    if state == "configured":
        print("The access gate is set and can be read, so there is nothing to recover. "
              "Nothing was changed.", file=sys.stderr)
        return 2
    if state == "wiped" and not vault.exists():
        print("This copy was wiped and no encrypted vault is left, so there is nothing to "
              "recover. Nothing was changed. --reset-after-wipe starts it fresh.",
              file=sys.stderr)
        return 2
    if state != "corrupt" and not vault.exists():
        print("There is no access gate and no encrypted vault, so there is nothing to recover. "
              "Nothing was changed.", file=sys.stderr)
        return 2
    try:
        proof = _recover_gate(state, getpass.getpass)
    except (gate_admin.Refused, LockNotHeld) as refused:
        print(refused, file=sys.stderr)
        return 2
    if proof is None:
        return 2
    if proof.opening is not None:
        print("The gate's settings were damaged, and what they held for the encrypted vault "
              "could still be read. They are rebuilt as they were: no access gate, and the "
              "vault kept and opened by the app itself.")
        return 0
    password, key, code = proof.password, proof.key, proof.code
    print("The access gate is rebuilt from what opened the vault: " + " and ".join(filter(None, [
        "the admin password" if password else "",
        f"the physical key {key[0]}" if key else "",
        "the recovery code" if code else ""]))
          + (", with the new admin password." if proof.needs_password else "."))
    print("A factor that was not presented is no longer part of the gate"
          + ("" if code else ", and neither is a recovery code: make a new one with "
                             "--new-recovery-code")
          + ". The policy is 'both', the failed-attempt count is zero and the duress wipe is "
            "off.")
    _print_policy_hint()
    return 0


def recovery_code_cli() -> int:
    print("=== Make a Cyber Controller recovery code ===")
    made = _new_recovery_code(open_vault_for_change(_ask_current_password))
    return 2 if made is None else 0


def _new_recovery_code(authority: Optional["vault.Vault"]) -> Optional[bool]:
    """Make a code, show it once and ask for its ending back. True when it was confirmed, False
    when it was made and not confirmed, None when none was made."""
    earlier = "recovery" in pk.load_config()
    try:
        code = gate_admin.make_recovery_code(authority)
    except (gate_admin.Refused, LockNotHeld) as refused:
        print(f"No recovery code was made. {refused}", file=sys.stderr)
        return None
    print(f"\n    {code}\n")
    print("Write it down and keep it away from this computer. It is shown this once and is "
          "stored nowhere.")
    print("Typed where the password is asked for, it opens the access gate in place of the "
          "password and the key, and it opens the encrypted vault.")
    try:
        typed = input("  Type its last four characters to confirm that you have it: ")
    except (EOFError, KeyboardInterrupt):
        typed = ""
    try:
        if recovery_code.as_read(typed) != code[-recovery_code.GROUP:]:
            raise gate_admin.Refused("What was typed is not how the code ends.")
        gate_admin.confirm_recovery_code(code, authority)
    except gate_admin.Refused as refused:
        print(f"Not confirmed. {refused} The code above works all the same"
              + (", and so does the one from before," if earlier else "")
              + " until it is confirmed, used at the gate, or replaced by running this again.")
        return False
    print("Confirmed. This is the gate's recovery code now"
          + (", and the one from before no longer works." if earlier else "."))
    return True


def _answer(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def remove_recovery_code_cli() -> int:
    authority = get_current_vault()
    without_code = gate_only = False
    while True:
        try:
            removed = gate_admin.remove_recovery_code(
                authority, without_code=without_code, gate_only=gate_only)
            break
        except gate_admin.NeedsAnswer as asked:
            print(str(asked))
            if _answer("  Type YES to remove it all the same, or anything else to stop: ") != "YES":
                print("The recovery code is NOT removed. Nothing was changed.", file=sys.stderr)
                return 2
            without_code = True
        except gate_admin.NeedsOpenVault as closed:
            print(str(closed))
            if _answer("  Type YES to remove it from the gate anyway, or anything else to "
                       "stop: ") != "YES":
                print("The recovery code is NOT removed. Nothing was changed.", file=sys.stderr)
                return 2
            gate_only = True
        except gate_admin.Refused as refused:
            print(f"The recovery code is NOT removed. {refused}", file=sys.stderr)
            return 2
        except gate_admin.Unfinished as unfinished:
            print(str(unfinished), file=sys.stderr)
            return 2
    if removed:
        print("The access gate accepts no recovery code any more.")
        if gate_only and vault.exists():
            print("The code may still open the vault's file as it stands until the vault is "
                  "next opened and settled.")
    else:
        print("The access gate has no recovery code. Nothing was changed.")
    return 0


def open_vault_for_change(ask_password=None) -> Optional["vault.Vault"]:
    """The open vault, which a change of the gate's factors needs in hand.

    It is the vault this session unlocked. Failing that it is opened with the key that is
    present, and failing that with a password from *ask_password*, a callable that returns what
    the user typed or None. None when there is no vault or it cannot be opened: the caller must
    then leave an existing vault alone, and :mod:`gate_admin` refuses for it.
    """
    current = get_current_vault()
    if current is not None and current.is_current():
        return current
    if not vault.is_provisioned():
        return None
    opening, key = pk.open_secret(), pk.present_key_secret()
    handle = vault.open_vault({"open": opening}) if opening is not None else None
    if handle is None and key is not None:
        handle = vault.open_vault({"key": key})
    if handle is None and ask_password is not None \
            and {"password", vault.JOINT} & set(vault.factors()):
        try:
            # With the key in, the two are tried together too: a joint vault opens no other way.
            handle = vault.open_vault({"password": pk.password_bytes(ask_password()),
                                       **({"key": key} if key is not None else {})})
        except ValueError:
            handle = None
    return handle


def _ask_current_password() -> Optional[str]:
    return getpass.getpass("  Current admin password (to open the encrypted vault): ") or None


def _asked_once(ask):
    """*ask*, asked at most once: a later call gives the first answer again."""
    answers: list = []

    def asked():
        if not answers:
            answers.append(ask())
        return answers[0]
    return asked


def _joint(authority: Optional["vault.Vault"]) -> bool:
    return authority is not None and vault.JOINT in vault.factors()


#: What a session opened by the recovery code is told of a new password that alone opens the
#: app. The Settings card says it in the same words.
ALONE_WORDS = ("Or make the new password the one thing the app asks for: the policy becomes "
               "'password', and the encrypted vault then opens with that password alone, or with "
               "the recovery code. The key no longer opens it.")


def set_password_cli() -> int:
    print("=== Set Cyber Controller admin password ===")
    # Everything is asked for before anything is written.
    authority = open_vault_for_change(_ask_current_password)
    alone = False
    if _joint(authority) and pk.present_key_secret() is None:
        print("The encrypted vault opens only with the admin password and the key together, and "
              "the key is not in. Put the key in and run this again. " + ALONE_WORDS)
        alone = _answer("  Type ALONE to do that, or anything else to stop: ") == "ALONE"
        if not alone:
            print("Admin password NOT changed. Nothing was changed.", file=sys.stderr)
            return 2
    pw = getpass.getpass("  New admin password: ")
    pw2 = getpass.getpass("  Confirm: ")
    if not pw or pw != pw2:
        print("Passwords empty or do not match. Aborted.", file=sys.stderr)
        return 2
    try:
        gate_admin.change_password(pw, authority, alone=alone)
    except (gate_admin.Refused, LockNotHeld) as refused:
        print(f"Admin password NOT changed. {refused}", file=sys.stderr)
        return 2
    print("Admin password set; encrypted vault keyslot provisioned (salted scrypt; no plaintext).")
    _print_policy_hint()
    return 0


def set_policy_cli(policy: str) -> int:
    asked = _asked_once(_ask_current_password)
    authority = open_vault_for_change(asked)
    without_code = False
    # The price is asked before any secret, as the workspace does. Under both only a code
    # proven to open the vault answers it.
    yes_answers = policy != "both"
    while not without_code and (question := gate_admin.asks(policy, authority)):
        print(question)
        answer = _answer("  Type YES to go on without a recovery code, CODE to make one "
                         "first, or anything else to stop: " if yes_answers else
                         "  Type CODE to make one first, or anything else to stop: ")
        if answer == "YES" and yes_answers:
            without_code = True
        elif answer != "CODE" or not _new_recovery_code(authority):
            print("The policy is NOT changed. Nothing was changed.", file=sys.stderr)
            return 2
    password = asked() if "password" in gate_admin.secrets_for_policy(policy) else None
    try:
        gate_admin.set_policy(policy, authority, password=password, without_code=without_code)
    except gate_admin.Refused as refused:
        print(f"The policy is NOT changed. {refused}", file=sys.stderr)
        return 2
    except gate_admin.Unfinished as unfinished:
        print(str(unfinished), file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Cannot set policy: {exc}", file=sys.stderr)
        return 2
    print(f"Access-gate policy set to: {policy}")
    _print_policy_hint()
    return 0


def clear_cli() -> int:
    """Remove the gate and keep what the vault holds."""
    try:
        kept = gate_admin.remove_gate(open_vault_for_change(_ask_current_password))
    except LockNotHeld as held:
        print(f"The access gate was NOT removed. {held}", file=sys.stderr)
        return 2
    except gate_admin.Refused as refused:
        print(f"The access gate was NOT removed. {refused}", file=sys.stderr)
        print("If the password is forgotten or the key is lost, --recover-gate takes a recovery "
              "code too.", file=sys.stderr)
        return 2
    print("The access gate is removed: the admin password, the physical key, the recovery code "
          "and the duress threshold. The app starts without asking.")
    if kept:
        print("The encrypted vault is kept and the app opens it by itself. Its data is now "
              "protected by nothing but the file permissions of this account.")
        print("Set a password (--set-admin-password) or make a key (--create-physical-key) to "
              "protect it again.")
    return 0


def create_key_cli(key_drive: str | None = None) -> int:
    print("=== Create Cyber Controller physical key ===")
    print("Provisions a USB stick as an unlock key. Owner-only defensive use on hardware you own.\n")
    target = key_drive
    if not target:
        drives = pk.key_drives()
        if not drives:
            print("No drive that can hold a key was found. Insert a USB stick and retry, or "
                  "pass --key-drive <path>.", file=sys.stderr)
            return 1
        print("  Drives that can hold a key:")
        for i, d in enumerate(drives, 1):
            print(f"    {i}) {d.top}" + ("" if d.removable else f"  ({pk.FIXED_MARK})"))
        if not all(d.removable for d in drives):
            print(f"  {pk.FIXED_NOTE}")
        raw = input("  Pick a drive number (or type a path): ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(drives):
            target = str(drives[int(raw) - 1].top)
        elif raw:
            target = raw
        else:
            print("No drive chosen. Aborted.", file=sys.stderr)
            return 2
    # The vault is opened before anything is written: a new key has to be given a slot in it,
    # and a key that replaces the only factor would otherwise leave nothing that opens it.
    asked = _asked_once(_ask_current_password)
    authority = open_vault_for_change(asked)
    try:
        kid = gate_admin.enroll_key(target, authority,
                                    password=asked() if _joint(authority) else None)
    except (gate_admin.Refused, LockNotHeld) as refused:
        print(f"Physical key NOT created. {refused}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Physical key NOT created: {target} could not be written ({exc}). "
              "Nothing was changed.", file=sys.stderr)
        return 1
    print(f"\nPhysical key {kid} written to {target} (as {pk.KEY_FILENAME}).")
    print("It opens the encrypted vault." if vault.is_provisioned() else "")
    print("Keep this USB safe. Anyone with this file (or a copy) holds the key. This deters casual")
    print("access. It is not proof against an adversary who can copy the USB.")
    _print_policy_hint()
    return 0


#: What the policy both means, wherever it is chosen.
BOTH_MEANS = ("'both': the admin password and the key together open the app and the encrypted "
              "vault. A recovery code, if one is set, is the one other way in.")


def _print_policy_hint() -> None:
    print(f"\nCurrent policy: {pk.get_policy()}")
    print(BOTH_MEANS)
    print("Change with:  cyber-controller --gate-policy {both|either|password|key}")
