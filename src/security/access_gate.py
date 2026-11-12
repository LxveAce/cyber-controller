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
from contextlib import contextmanager
from typing import Optional, Tuple

from src.core.display import can_show_windows
from src.security import gate_admin
from src.security import physical_key as pk
from src.security import vault
from src.security.macro_storage_owner import storage_fence

log = logging.getLogger(__name__)

_MAX_TRIES = 5
_CURRENT_VAULT: Optional["vault.Vault"] = None
_VAULT_SESSION_LOCK = threading.RLock()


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
    global _CURRENT_VAULT
    with _VAULT_SESSION_LOCK:
        _CURRENT_VAULT = None


# ── enforcement (startup) ────────────────────────────────────────────

def _uses_gui_unlock(ui: str | None) -> bool:
    """Whether the Qt dialog is the unlock prompt.

    Anyone who can see a window gets the dialog, whichever interface was chosen: a windowed
    build has no console to prompt on. The console prompt is for a host with no display, and
    for the gate commands typed into a terminal, which pass ``console``.
    """
    return ui != "console" and can_show_windows()


def enforce(ui: str | None) -> bool:
    """Return True if access is granted (or no gate is configured); False if denied/cancelled."""
    global _CURRENT_VAULT
    revoke_current_vault()
    if pk.config_is_corrupt():
        # A gate config file exists but can't be parsed. Refuse to start regardless of whether a
        # vault is present — a corrupt config must never silently degrade to the no-gate no-op that
        # would open the app without authentication (SEC-C2).
        log.error("Access-gate config present but unreadable/corrupt — refusing to start "
                  "(fail-closed).")
        print("Locked: the access-gate configuration is unreadable/corrupt. Restore it or reset the "
              "gate to proceed.", file=sys.stderr)
        return False
    if not pk.is_configured():
        if vault.exists():
            # An encrypted vault is present but the gate is gone -> fail closed. This stops a
            # "delete the gate config to skip the opening sequence" bypass: the app will not start,
            # and the vault data stays encrypted regardless.
            log.error("Encrypted vault present but no access gate is configured — refusing to start "
                      "(fail-closed; gate config missing or tampered).")
            print("Locked: the access-gate configuration is missing but an encrypted vault exists. "
                  "Restore the gate config or remove the vault to proceed.", file=sys.stderr)
            return False
        return True

    log.info("Access gate active (policy=%s) — authentication required.", pk.get_policy())
    gui = _uses_gui_unlock(ui)
    ok, pw = (False, None)
    if gui:
        try:
            from src.ui.qt.access_gate_dialog import unlock_gui
            ok, pw = unlock_gui()
        except Exception:  # pragma: no cover - Qt availability
            log.warning("Qt gate dialog unavailable — falling back to console prompt.", exc_info=True)
            ok, pw = _unlock_console()
    else:
        ok, pw = _unlock_console()
    if not ok:
        return False

    # Open the gate-keyed vault with the factor(s) actually provided. Until this point the data is
    # ciphertext on disk and the key material does not exist in memory. A factor change that was
    # cut short is finished or undone here first (src/security/gate_admin.py).
    try:
        with vault_session():
            _CURRENT_VAULT = gate_admin.settle(pw)
    except Exception:  # noqa: BLE001 (the gate is passed: a vault fault must not undo that)
        log.warning("The encrypted vault could not be opened", exc_info=True)
        revoke_current_vault()
    if _CURRENT_VAULT is None and vault.exists():
        log.warning("Gate satisfied but the encrypted vault could not be opened with the "
                    "supplied factor(s); protected data stays locked this session.")
    return True


def _unlock_console() -> Tuple[bool, Optional[str]]:
    cfg = pk.load_config()
    need_pw = cfg.get("password") is not None and pk.get_policy() in ("both", "either", "password")
    # Pause for the operator to insert the USB key whenever a key is configured and we are NOT
    # collecting a password this round. Guarding this on policy=='key' alone meant a key-only gate
    # under the DEFAULT 'both' (or 'either') policy — the state left by `--create-physical-key` with
    # no admin password — never blocked: it burned all _MAX_TRIES against an absent key in
    # milliseconds, tripping the persistent lockout and any opt-in duress self-wipe on a normal boot.
    wait_for_key = (not need_pw) and cfg.get("key") is not None
    if wait_for_key:
        print("Insert the physical key USB, then press Enter (Ctrl+C to cancel)...", file=sys.stderr)
    for attempt in range(1, _MAX_TRIES + 1):
        pw = None
        try:
            if need_pw:
                pw = getpass.getpass("Admin password: ") or None
            elif wait_for_key:
                input()
        except (EOFError, KeyboardInterrupt):
            return False, None
        granted, reason = pk.check_access(password=pw)
        if granted:
            return True, pw
        print(f"Access denied: {reason}  (attempt {attempt}/{_MAX_TRIES})", file=sys.stderr)
    return False, None


# ── setup / management (CLI) ─────────────────────────────────────────

def status_cli() -> int:
    cfg = pk.load_config()
    print("=== Cyber Controller — access gate status ===")
    print(f"  configured : {pk.is_configured()}")
    print(f"  policy     : {cfg.get('policy')}")
    print(f"  password   : {'set' if cfg.get('password') else 'not set'}")
    kid = (cfg.get("key") or {}).get("key_id") if cfg.get("key") else None
    print(f"  physical   : {'set (' + kid + ')' if kid else 'not set'}")
    if cfg.get("key"):
        print(f"  key present now: {pk.key_present()}")
    print(f"  encrypted vault: {'provisioned (' + ', '.join(vault.factors()) + ')' if vault.is_provisioned() else 'none'}")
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
    key = pk.present_key_secret()
    handle = vault.open_vault({"key": key}) if key is not None else None
    if handle is None and ask_password is not None and "password" in vault.factors():
        typed = ask_password()
        if typed:
            handle = vault.open_vault({"password": typed.encode("utf-8")})
    return handle


def _ask_current_password() -> Optional[str]:
    return getpass.getpass("  Current admin password (to open the encrypted vault): ") or None


def set_password_cli() -> int:
    print("=== Set Cyber Controller admin password ===")
    # Everything is asked for before anything is written.
    authority = open_vault_for_change(_ask_current_password)
    pw = getpass.getpass("  New admin password: ")
    pw2 = getpass.getpass("  Confirm: ")
    if not pw or pw != pw2:
        print("Passwords empty or do not match — aborted.", file=sys.stderr)
        return 2
    try:
        gate_admin.change_password(pw, authority)
    except gate_admin.Refused as refused:
        print(f"Admin password NOT changed. {refused}", file=sys.stderr)
        return 2
    print("Admin password set; encrypted vault keyslot provisioned (salted scrypt; no plaintext).")
    _print_policy_hint()
    return 0


def set_policy_cli(policy: str) -> int:
    try:
        pk.set_policy(policy)
    except ValueError as exc:
        print(f"Cannot set policy: {exc}", file=sys.stderr)
        return 2
    print(f"Access-gate policy set to: {policy}")
    return 0


def clear_cli() -> int:
    pk.clear_admin_password()
    pk.remove_physical_key()
    pk.disarm_duress_wipe()  # a gate clear must also remove the opt-in destructive threshold (not just factors)
    if vault.exists():
        # The gate factors are gone, but an encrypted vault still on disk makes the NEXT launch fail
        # closed: enforce() refuses to start when a vault exists with no configured gate (the anti-tamper
        # branch). So we must NOT promise a prompt-free start here — that would be false for every normally
        # provisioned gate (set-admin-password / create-physical-key / the Qt dialog all write the vault
        # first). Tell the owner the truth and exactly what remains to finish the clear.
        print("Access-gate factors cleared (admin password, physical key, and duress threshold removed).")
        print("IMPORTANT: an encrypted vault is still present, so the app will stay LOCKED on the next "
              "launch (fail-closed) until the vault is also removed. To finish clearing the gate, delete:")
        print(f"    {vault._data_path()}")
        print(f"    {vault._hdr_path()}")
        print("The vault stays encrypted until then; once removed, the app starts without prompting.")
        return 0
    print("Access gate cleared — the app will start without prompting.")
    return 0


def create_key_cli(key_drive: str | None = None) -> int:
    print("=== Create Cyber Controller physical key ===")
    print("Provisions a USB stick as an unlock key. Owner-only defensive use on hardware you own.\n")
    target = key_drive
    if not target:
        drives = pk.list_removable_drives()
        if not drives:
            print("No removable drives detected. Insert a USB stick and retry, or pass "
                  "--key-drive <path>.", file=sys.stderr)
            return 1
        print("  Detected removable drives:")
        for i, d in enumerate(drives, 1):
            print(f"    {i}) {d}")
        raw = input("  Pick a drive number (or type a path): ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(drives):
            target = str(drives[int(raw) - 1])
        elif raw:
            target = raw
        else:
            print("No drive chosen — aborted.", file=sys.stderr)
            return 2
    # The vault is opened before anything is written: a new key has to be given a slot in it,
    # and a key that replaces the only factor would otherwise leave nothing that opens it.
    authority = open_vault_for_change(_ask_current_password)
    try:
        kid = gate_admin.enroll_key(target, authority)
    except gate_admin.Refused as refused:
        print(f"Physical key NOT created. {refused}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Physical key NOT created: {target} could not be written ({exc}). "
              "Nothing was changed.", file=sys.stderr)
        return 1
    print(f"\nPhysical key {kid} written to {target} (as {pk.KEY_FILENAME}).")
    print("It opens the encrypted vault." if vault.is_provisioned() else "")
    print("Keep this USB safe. Anyone with this file (or a copy) holds the key — this deters casual")
    print("access; it is not proof against an adversary who can copy the USB.")
    _print_policy_hint()
    return 0


def _print_policy_hint() -> None:
    print(f"\nCurrent policy: {pk.get_policy()}  (default 'both' = admin password AND physical key).")
    print("Change with:  cyber-controller --gate-policy {both|either|password|key}")
