"""Backups of a board's flash: where they are kept, and what is known of each.

A backup is the whole flash of a board in one file, with a sidecar beside it that says what it
is: the chip, the port it was read from, the size of the flash and whether that size was read
from the board or guessed, the SHA-256 of the file, and when it was taken. It holds everything
that was on the board, Wi-Fi passwords and keys among it, so the folder and both files can be
read by the person's own account and by no other.

Reading a board into a backup and writing one back are the flash engine's
(``FlashEngine.backup_outcome`` and ``restore_outcome``). This module is the store.
"""

from __future__ import annotations

import os
import time
from typing import Optional

from src.core.flash_core import _sha256_file


def folder() -> str:
    """The folder backups are kept in: ``backups`` in the app's own folder. It is made on first
    use, for the person's account only."""
    d = os.path.join(os.path.expanduser("~"), ".cyber-controller", "backups")
    os.makedirs(d, exist_ok=True)
    _secure_dir(d)
    return d


def _safe_filename(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in text)


def _secure_dir(path: str) -> None:
    """Make the backups dir owner-only — 0o700 on POSIX, an owner-only NTFS ACL on Windows.

    A full flash dump includes the NVS partition (Wi-Fi SSIDs/PSKs and other device secrets), so the
    folder must not stay world-readable: under the usual umask 022 os.makedirs yields 0755, and any
    second local account on a shared *nix host could read the dumps. Mirrors the sibling secret
    stores (audit_trail/vault). Best-effort: a perms failure never blocks a backup."""
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass  # no POSIX perms (Windows) — the ACL below is the enforcement there
    try:
        from src.security.win_acl import secure_dir
        secure_dir(path)
    except Exception:
        pass


def _secure_file(path: str) -> None:
    """Restrict a backup artifact (the .bin dump or .meta sidecar) to the current user — 0o600 on
    POSIX, an owner-only NTFS ACL on Windows. The dump carries NVS secrets and the sidecar discloses
    port/chip; without this both land 0644 (world-readable) under the usual umask. Best-effort."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        from src.security.win_acl import restrict_to_current_user
        restrict_to_current_user(path)
    except Exception:
        pass


def new_path(chip: str, label: str = "", *, now: Optional[float] = None) -> str:
    """The path of a backup that is about to be taken: the chip, the time to the second, and the
    label when one is given. A label is kept to letters, digits, dash, underscore and dot. A
    name that is taken gets a number after it."""
    parts = [_safe_filename(chip) or "board", time.strftime("%Y%m%d_%H%M%S", time.localtime(now))]
    if label.strip():
        parts.append(_safe_filename(label.strip())[:40])
    stem, count = "_".join(parts), 1
    path = os.path.join(folder(), stem + ".bin")
    while os.path.exists(path):
        count += 1
        path = os.path.join(folder(), f"{stem}_{count}.bin")
    return path


def write_meta(path: str, *, chip: str, port: str, flash_size: str, size_detected: bool,
               label: str = "") -> str:
    """Write the sidecar of the backup at *path*, for the person's account only, and give the
    SHA-256 it records.

    The sidecar is lines of ``key=value``. ``size_detected=False`` says that the size of the
    flash was a guess of 4 MB, so the backup of a larger board is cut short.
    """
    sha = _sha256_file(path)
    lines = [f"chip={chip}", f"port={port}", f"flash_size={flash_size}",
             f"size_detected={size_detected}", f"sha256={sha}",
             f"timestamp={time.strftime('%Y%m%d_%H%M%S')}"]
    if label.strip():
        lines.append("label=" + " ".join(label.split()))
    with open(path + ".meta", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    _secure_file(path + ".meta")
    return sha


def path_of(name: str) -> Optional[str]:
    """The path of the backup called *name* in the store, or None when the store has none.

    A name is the name of a file in the store and nothing else. One with a folder or a drive in
    it, one that does not end in ``.bin``, and one that is a link name no backup.
    """
    name = str(name)
    if not name.endswith(".bin") or name != os.path.basename(name):
        return None
    path = os.path.join(folder(), name)
    return path if os.path.isfile(path) and not os.path.islink(path) else None


def delete(name: str) -> bool:
    """Remove the backup called *name* from the store, and its sidecar. False when the store has
    no such backup."""
    path = path_of(name)
    if path is None:
        return False
    os.remove(path)
    try:
        os.remove(path + ".meta")
    except OSError:
        pass
    return True


def list_backups(backup_dir: Optional[str] = None):
    """Return list of available backup files with metadata."""
    d = backup_dir or folder()
    if not os.path.isdir(d):
        return []

    backups = []
    for f in sorted(os.listdir(d)):
        if not f.endswith(".bin"):
            continue
        path = os.path.join(d, f)
        meta = {"file": f, "path": path, "size": os.path.getsize(path)}
        meta.update(_read_meta(path))
        backups.append(meta)
    return backups


def known() -> list:
    """Every backup in the store as a page or a script is told of it, the newest first: its name,
    its size and what its sidecar says. No path is given. A backup is asked for by its name."""
    rows = []
    for row in list_backups():
        rows.append({
            "name": row["file"], "size": row["size"], "chip": row.get("chip", ""),
            "port": row.get("port", ""), "flash_size": row.get("flash_size", ""),
            "size_detected": {"True": True, "False": False}.get(row.get("size_detected")),
            "sha256": row.get("sha256", ""), "taken": row.get("timestamp", ""),
            "label": row.get("label", ""),
        })
    return sorted(rows, key=lambda row: (row["taken"], row["name"]), reverse=True)


def _read_meta(backup_path: str) -> dict:
    """Parse a backup's sidecar ``<backup>.meta`` (``key=value`` lines) into a dict; empty if it's
    absent or unreadable. Shared by :func:`list_backups` and :func:`verify_backup_integrity`."""
    meta: dict = {}
    meta_path = backup_path + ".meta"
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as mf:
                for line in mf:
                    if "=" in line:
                        k, v = line.strip().split("=", 1)
                        meta[k] = v
        except OSError:
            pass
    return meta


def verify_backup_integrity(backup_path: str) -> dict:
    """Re-hash a backup ``.bin`` and compare it to the SHA-256 recorded in its ``.meta`` sidecar, so on-disk
    corruption or truncation is caught BEFORE the backup is relied on to restore a board.

    Returns a dict whose ``status`` is one of:
      * ``ok`` — the file hashes to the recorded sha256 (safe to restore);
      * ``mismatch`` — the file has CHANGED since backup (corrupt/truncated/tampered — do NOT restore);
      * ``no_meta`` — no sidecar, so there is nothing to check against;
      * ``no_sha`` — the sidecar carries no ``sha256`` line;
      * ``unreadable`` — the ``.bin`` could not be read;
      * ``missing`` — no such backup file.
    Never raises. Echoes ``size`` and the recorded ``size_detected`` so a truncated-backup caveat carries through.
    """
    result: dict = {"path": backup_path, "status": "missing", "recorded": None, "actual": None}
    if not os.path.isfile(backup_path):
        return result
    result["size"] = os.path.getsize(backup_path)
    meta = _read_meta(backup_path)
    if not meta:
        result["status"] = "no_meta"
        return result
    result["size_detected"] = meta.get("size_detected")
    recorded = meta.get("sha256")
    if not recorded:
        result["status"] = "no_sha"
        return result
    result["recorded"] = recorded
    try:
        actual = _sha256_file(backup_path)
    except OSError:
        result["status"] = "unreadable"
        return result
    result["actual"] = actual
    result["status"] = "ok" if actual == recorded else "mismatch"
    return result


_INTEGRITY_MESSAGES = {
    "ok": "intact - the file matches its recorded SHA-256; safe to restore.",
    "mismatch": "CORRUPT - the file no longer matches its recorded SHA-256. Do NOT restore from it; re-take the backup.",
    "no_meta": "no .meta sidecar - cannot check integrity (an older backup, or the sidecar was removed).",
    "no_sha": "the .meta sidecar records no SHA-256 - cannot check integrity.",
    "unreadable": "the backup file could not be read.",
    "missing": "no such backup file.",
}


def verify_backup_cli(backup_path: str) -> int:
    """CLI for ``--verify-backup``: print a backup's integrity against its ``.meta`` SHA-256. Returns 0 when
    the file is intact, 1 otherwise (mismatch / missing / uncheckable) so it's usable in a script."""
    r = verify_backup_integrity(backup_path)
    print(f"[verify-backup] {backup_path}")
    if r.get("size") is not None:
        caveat = ("  (flash size was ASSUMED, not detected — may be truncated)"
                  if r.get("size_detected") == "False" else "")
        print(f"  size: {r['size']} bytes{caveat}")
    if r.get("recorded"):
        print(f"  recorded sha256: {r['recorded']}")
    if r.get("actual"):
        print(f"  actual   sha256: {r['actual']}")
    print(f"  => {_INTEGRITY_MESSAGES.get(r['status'], r['status'])}")
    return 0 if r["status"] == "ok" else 1


def list_backups_cli(backup_dir: Optional[str] = None) -> int:
    """CLI for ``--list-backups``: print the saved firmware backups in *backup_dir* (or the default backups
    folder) with their ``.meta`` metadata, then exit 0. Integrity is NOT re-checked here (that re-hashes each
    file) — run ``--verify-backup <path>`` for that. ASCII-only output for console safety."""
    d = backup_dir or folder()
    rows = list_backups(backup_dir)
    if not rows:
        print(f"[backups] none found in {d}")
        return 0
    print(f"[backups] {len(rows)} backup(s) in {d}:")
    for r in rows:
        mb = r.get("size", 0) / (1024 * 1024)
        caveat = "  (size ASSUMED - may be truncated)" if r.get("size_detected") == "False" else ""
        sha = r.get("sha256", "")
        sha_disp = (sha[:16] + "...") if sha else "(no sha256 recorded)"
        print(f"  {r['file']}")
        print(f"    chip={r.get('chip', '?')}  size={mb:.2f} MB{caveat}  "
              f"taken={r.get('timestamp', '?')}  sha256={sha_disp}")
    print("  (run  cyber-controller --verify-backup <path>  to check a backup's integrity)")
    return 0
