"""Backups of a board's flash: where they are kept, and what is known of each.

A backup is the whole flash of a board in one file, with a sidecar beside it that says what it
is: the chip, the port it was read from, the size of the flash and whether that size was read
from the board or guessed, the SHA-256 of the file, and when it was taken. It holds everything
that was on the board, Wi-Fi passwords and keys among it, so the folder and both files can be
read by the person's own account and by no other.

Reading a board into a backup and writing one back are the flash engine's
(``FlashEngine.backup_outcome`` and ``restore_outcome``). This module is the store. What it
does as a folder of the app's own is ``kept_files``.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Optional

from src.core import kept_files
from src.core.flash_core import _sha256_file

_STORE = kept_files.Kept("backups")
#: A backup was not deleted, because the system refused. What it says is for the person.
NotDeleted = kept_files.NotDeleted


def folder() -> str:
    """The folder backups are kept in: ``backups`` in the app's own folder. It is made on first
    use, for the person's account only."""
    return _STORE.folder()


def new_path(chip: str, label: str = "", *, now: Optional[float] = None) -> str:
    """The path of a backup that is about to be taken: the chip, the time to the second, and the
    label when one is given. A label is kept to letters, digits, dash, underscore and dot. A
    name that is taken gets a number after it.

    The name is held (``kept_files.Kept.take_name``), so that no other backup is given it while
    the flash is still being read, and nothing is made under it: esptool makes the file when it
    has read the whole flash. ``let_go`` lets go of the name."""
    parts = [kept_files.safe_name(chip) or "board",
             time.strftime("%Y%m%d_%H%M%S", time.localtime(now))]
    if label.strip():
        parts.append(kept_files.safe_name(label.strip())[:40])
    return _STORE.take_name("_".join(parts))


def let_go(path: str, *, made: bool) -> None:
    """Let go of the name ``new_path`` held for the backup at *path*. A backup that was not
    *made* is removed first, its file and its sidecar, whatever there is of them: the name was
    held for it alone, so what lies under it is its own. What the system does not let go of
    stays, and what a person is told is why the backup failed."""
    if not made:
        for leftover in (path, path + ".meta"):
            try:
                os.remove(leftover)
            except OSError:
                pass
    _STORE.let_go(path)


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
    kept_files.secure_file(path + ".meta")
    return sha


def path_of(name: str) -> Optional[str]:
    """The path of the backup called *name* in the store, or None when the store has none.

    A name is the name of a file in the store and nothing else. One with a folder or a drive in
    it, one that does not end in ``.bin``, and one that is a link name no backup.
    """
    return _STORE.path_of(name)


def check(name: str) -> str:
    """Check one store entry without returning paths or digests."""
    try:
        path = path_of(name)
        if path is None:
            return "missing"
        if os.path.islink(path + ".meta"):
            return "unreadable"
        return verify_backup_integrity(path)["status"]
    except (OSError, UnicodeError):
        return "unreadable"


def delete(name: str, *, guard: Callable[[], None] | None = None) -> bool:
    """Remove the backup called *name* from the store, and its sidecar. False when the store has
    no such backup. Raises ``NotDeleted`` when the system does not let the file go, as Windows
    does while it is written back to a board. The sidecar stays with it then."""
    return _STORE.delete(name, ".meta", guard=guard)


def record_of(path: str) -> dict:
    """Read the sidecar of one backup, treating undecodable text as a missing record."""
    try:
        return _read_meta(path)
    except UnicodeError:
        return {}


def list_backups(backup_dir: Optional[str] = None):
    """Return list of available backup files with metadata. A backup that is deleted while the
    list is made is left out of it."""
    d = backup_dir or folder()
    if not os.path.isdir(d):
        return []

    backups = []
    for f in sorted(os.listdir(d)):
        if not f.endswith(".bin") or ":" in f or kept_files.is_device_name(f):
            continue
        path = os.path.join(d, f)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        meta = record_of(path)
        # A sidecar cannot change which file this entry names.
        meta.update(file=f, path=path, size=size)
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
    """Read ``key=value`` lines from ``<backup>.meta`` into a dict. Return an empty dict
    for a missing or unreadable sidecar.
    """
    meta: dict = {}
    meta_path = backup_path + ".meta"
    if not os.path.islink(meta_path) and os.path.isfile(meta_path):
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


def printable_label(label: str) -> bool:
    """Joined emoji have a zero-width joiner between printable characters."""
    return not label or all(part and part.isprintable() for part in label.split("\u200d"))


def list_backups_cli(backup_dir: Optional[str] = None) -> int:
    """``--list-backups`` prints names and sidecar metadata from *backup_dir* or
    the default folder and exits 0. Use ``--verify-backup <path>`` separately to avoid
    rehashing every file.
    """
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
        if label := r.get("label"):
            # Older records may contain terminal controls or text this console cannot encode.
            text = label if printable_label(label) else ascii(label)[1:-1]
            encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            print("    label=" + text.encode(encoding, "backslashreplace").decode(encoding))
        print(f"    chip={r.get('chip', '?')}  size={mb:.2f} MB{caveat}  "
              f"taken={r.get('timestamp', '?')}  sha256={sha_disp}")
    print("  (run  cyber-controller --verify-backup <path>  to check a backup's integrity)")
    return 0
