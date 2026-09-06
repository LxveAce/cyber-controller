r"""Storage for bundled tool packs.

CC ships the crack tools (aircrack-ng, ...) as AES-encrypted ``.pack`` files in ``src/config/tools/``
because Windows Defender flags the raw binaries as PUA and DELETES them on sight (see
``scripts/build_tool_packs.py`` for the why + provenance). An encrypted archive can't be scanned
inside, so the pack survives at rest in the repo / clone / built app.

This module only LISTS the packs and EXTRACTS one into a destination directory the caller has already
prepared. It never touches antivirus and never extracts on its own — the opt-in, disclaimer, and the
one-time Defender exclusion (so the extracted binaries aren't re-quarantined) live in the UI + a
platform helper. Extraction verifies every file against the manifest's SHA-256, fail-closed.

The pack password is intentionally NOT secret (it lives here in the open): its only purpose is to stop
AV from false-positive-deleting a legitimate, standard FOSS tool before the user has consented — not
to hide anything. Anyone can regenerate the packs with ``scripts/build_tool_packs.py``.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from .resources import resource_path

Line = Callable[[str], None]
ShouldCancel = Callable[[], bool]
#: Called once after verification, before the first change to the destination. A pending
#: cancellation can still abort here and leave the prior install intact.
BeginCommit = Callable[[], None]

#: Public by design. See scripts/build_tool_packs.py.
PACK_PASSWORD = b"cyber-controller-tools"


class ToolCancelled(RuntimeError):
    """Raised when an enable/extract was cancelled cooperatively BEFORE the atomic publish."""


# Serialize staging and publication by the destination's real path.
_dest_locks: dict[str, threading.Lock] = {}
_dest_locks_guard = threading.Lock()


def canonical_dest(dest_dir: str) -> str:
    """Jobs and transactions share a canonical destination key within this process only. Windows
    normcase folds case even for missing trailing components that realpath leaves unchanged.
    POSIX paths remain case-sensitive.
    """
    return os.path.normcase(os.path.realpath(dest_dir))


def _lock_for_dest(dest_dir: str) -> threading.Lock:
    key = canonical_dest(dest_dir)
    with _dest_locks_guard:
        lock = _dest_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _dest_locks[key] = lock
        return lock


def packs_dir() -> str:
    """Where the shipped ``.pack`` / ``.manifest.json`` files live (dev + frozen, via resource_path)."""
    return str(resource_path("src", "config", "tools"))


@dataclass(frozen=True)
class ToolPack:
    """One bundled tool pack + its manifest (provenance + per-file hashes)."""

    name: str
    tool: str
    version: str
    platform: str
    primary_exe: str
    pack_path: str
    manifest: dict


def list_packs() -> list[ToolPack]:
    """Every bundled pack that has both a ``.manifest.json`` and its ``.pack`` on disk."""
    directory = packs_dir()
    out: list[ToolPack] = []
    if not os.path.isdir(directory):
        return out
    for fn in sorted(os.listdir(directory)):
        if not fn.endswith(".manifest.json"):
            continue
        try:
            with open(os.path.join(directory, fn), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        pack_path = os.path.join(directory, str(m.get("name", "")) + ".pack")
        if os.path.isfile(pack_path):
            out.append(ToolPack(
                name=str(m.get("name", "")), tool=str(m.get("tool", "")),
                version=str(m.get("version", "")), platform=str(m.get("platform", "")),
                primary_exe=str(m.get("primary_exe", "")), pack_path=pack_path, manifest=m))
    return out


def pack_for_tool(tool: str, platform_key: str) -> Optional[ToolPack]:
    """The bundled pack for *tool* on *platform_key* (e.g. ``"aircrack-ng"``, ``"windows"``), or None."""
    return next((p for p in list_packs() if p.tool == tool and p.platform == platform_key), None)


def _extract_verified(pack: ToolPack, into_dir: str, log: Line,
                      should_cancel: Optional[ShouldCancel]) -> None:
    """Decrypt + verify EVERY member of *pack* into *into_dir* (a fresh, owned staging dir).
    Fail-closed: raises on an unlisted or SHA-mismatched member (the public pack password makes the
    manifest SHA-256 the ONLY integrity control), a zip-slip path, an INCOMPLETE archive (a manifest
    member missing), or cancellation. Each member is written to a ``.part`` sibling then renamed, so
    staging leaves no partial final-named file. Requires ``pyzipper`` (a CC dep)."""
    import pyzipper

    want = {f["name"]: f["sha256"] for f in pack.manifest.get("files", []) if "sha256" in f}
    seen: set[str] = set()
    root = os.path.realpath(into_dir)
    with pyzipper.AESZipFile(pack.pack_path) as z:
        z.setpassword(PACK_PASSWORD)
        for name in z.namelist():
            if name.endswith("/"):
                continue
            if should_cancel and should_cancel():
                raise ToolCancelled("cancelled before install completed")
            blob = z.read(name)
            exp = want.get(name)
            if exp is None:
                raise RuntimeError(f"{name}: not listed in the manifest — refusing to install")
            if hashlib.sha256(blob).hexdigest() != exp:
                raise RuntimeError(f"{name}: SHA-256 mismatch on extract — refusing to install")
            out_path = os.path.join(into_dir, name)
            if not os.path.realpath(out_path).startswith(root + os.sep):
                raise RuntimeError(f"unsafe pack member path: {name!r}")
            os.makedirs(os.path.dirname(out_path) or into_dir, exist_ok=True)  # hashcat: kernels/
            tmp = out_path + ".part"
            with open(tmp, "wb") as out:
                out.write(blob)
            os.replace(tmp, out_path)   # atomic in staging: no partial final-named file on a tear
            seen.add(name)
            log(f"[tools] extracted {name}")
    missing = sorted(set(want) - seen)
    if missing:
        raise RuntimeError(f"pack incomplete — manifest member(s) missing: {missing[:3]}")


def extract_pack(pack: ToolPack, dest_dir: str, on_line: Optional[Line] = None, *,
                 should_cancel: Optional[ShouldCancel] = None,
                 begin_commit: Optional[BeginCommit] = None) -> str:
    """Transactionally publish *pack* at *dest_dir* and return the primary-exe path.

    Decrypt + verify EVERY manifest member and confirm the primary exe into a UNIQUE staging dir — a
    sibling of *dest_dir* (same filesystem, for an atomic rename) that is NOT a resolver search path, so
    a partial/failed extraction is never discoverable by ``installed_tools``/``detect_tools`` — then
    ATOMICALLY swap it in. A prior install at *dest_dir* is preserved until the swap commits and RESTORED
    if promotion fails; only this call's own staging is cleaned up. Concurrent calls to the same
    *dest_dir* are serialized (one writer per destination).

    Fail-closed (leaving *dest_dir*'s prior contents intact) on any bad/unlisted member, an incomplete
    archive, a zip-slip path, an I/O error, or cancellation before the swap. The caller MUST have already
    Defender-excluded the tools tree (else the PUA binaries return). Needs pyzipper."""
    log: Line = on_line or (lambda *_a: None)
    dest_dir = os.path.abspath(dest_dir)
    parent = os.path.dirname(dest_dir) or "."
    os.makedirs(parent, exist_ok=True)
    with _lock_for_dest(dest_dir):
        # Keep the backup outside staging so cleanup cannot remove the only working copy. Nest
        # both trees below the install scanner's search depth.
        staging_root = os.path.join(parent, ".cc-stage-" + uuid.uuid4().hex)
        backup_root = os.path.join(parent, ".cc-backup-" + uuid.uuid4().hex)
        pkg = os.path.join(staging_root, "pkg")
        backup = os.path.join(backup_root, "old")
        # A control interruption can bypass the OSError handler. Keep the backup until
        # publication or restoration is confirmed.
        had_prev = False
        published = False
        restored = False
        try:
            os.makedirs(pkg, exist_ok=True)
            _extract_verified(pack, pkg, log, should_cancel)
            if not os.path.isfile(os.path.join(pkg, pack.primary_exe)):
                raise RuntimeError(f"pack primary exe {pack.primary_exe!r} missing after extract")
            if should_cancel and should_cancel():
                raise ToolCancelled("cancelled before install completed")
            # This is the last safe cancellation point. The registry must reject cancellation
            # once publication starts.
            if begin_commit is not None:
                begin_commit()
            # Two renames leave a crash window with the old install at backup_root/old. A
            # sharing violation can prevent both publication and rollback, so report both
            # failures.
            had_prev = os.path.exists(dest_dir)
            if had_prev:
                os.makedirs(backup_root, exist_ok=True)
                os.replace(dest_dir, backup)
            try:
                os.replace(pkg, dest_dir)
                published = True
            except OSError as promote_err:
                if had_prev:
                    try:
                        os.replace(backup, dest_dir)
                        restored = True
                    except OSError as restore_err:
                        raise RuntimeError(
                            f"install failed and the previous {pack.tool} install could not be restored "
                            f"automatically; a recovered copy is preserved at {backup} "
                            f"(promote: {promote_err}; restore: {restore_err})") from restore_err
                raise
            # A failed progress notification cannot undo publication. Reporting an install
            # failure here could trigger a duplicate retry. Let control exceptions propagate.
            try:
                log(f"[tools] {pack.tool} {pack.version} published to {dest_dir}")
            except Exception:  # noqa: BLE001 — a post-publish notification failure can't undo the publish
                pass
            return os.path.join(dest_dir, pack.primary_exe)
        finally:
            shutil.rmtree(staging_root, ignore_errors=True)   # clean ONLY this job's owned staging
            # Keep the backup on any uncertain outcome, including interrupted or failed
            # rollback.
            if had_prev and (published or restored):
                shutil.rmtree(backup_root, ignore_errors=True)


def enable_dir() -> str:
    """The folder bundled tools are extracted into — the one the user Defender-excludes. Parallel to the
    resolver's tools dir so :func:`crack_pipeline.detect_tools` finds the enabled tools afterward."""
    from .tool_installer import default_tools_dir
    return default_tools_dir()


@dataclass(frozen=True)
class EnableOutcome:
    """Distinguish succeeded, cancelled and failed for job callers. The legacy (ok, message)
    cannot distinguish cancellation from failure. Only success sets exe and
    verification_method, which records the actual check (sha256 for every bundled member).
    """
    status: str
    message: str
    exe: Optional[str] = None
    verification_method: Optional[str] = None


def enable_bundled_result(pack: ToolPack, on_line: Optional[Line] = None, *,
                          should_cancel: Optional[ShouldCancel] = None,
                          begin_commit: Optional[BeginCommit] = None) -> EnableOutcome:
    """Transactionally publish *pack* into ``enable_dir()/<tool>/`` and return a typed :class:`EnableOutcome`.

    Same transaction as :func:`extract_pack` (staged + atomically promoted; a failed/cancelled enable leaves
    any prior install intact and exposes no partial tree). ``begin_commit`` is threaded to the publish
    boundary. A pre-commit cancellation is reported as ``cancelled``; any extraction error or a Defender
    block is ``failed`` — never a fake success. The caller MUST have already Defender-excluded
    :func:`enable_dir`."""
    from . import defender
    log: Line = on_line or (lambda *_a: None)
    dest = os.path.join(enable_dir(), pack.tool)
    try:
        exe = extract_pack(pack, dest, log, should_cancel=should_cancel, begin_commit=begin_commit)
    except ToolCancelled as exc:
        return EnableOutcome("cancelled", str(exc))
    except Exception as exc:  # noqa: BLE001
        return EnableOutcome("failed", f"extract failed: {exc}")
    if not os.path.isfile(exe):
        return EnableOutcome("failed", "extracted, but the tool binary is missing — Windows Defender likely "
                             "quarantined it. Add the exclusion (see the notice) for this folder and try again.")
    if defender.is_windows() and not defender.exe_runs(exe):
        return EnableOutcome("failed", "extracted, but the tool won't launch — Defender is still blocking it. "
                             "Make sure the exclusion covers this folder, then try again.")
    return EnableOutcome("succeeded", f"{pack.tool} enabled: {exe}", exe=exe, verification_method="sha256")


def enable_bundled(pack: ToolPack, on_line: Optional[Line] = None, *,
                   should_cancel: Optional[ShouldCancel] = None) -> tuple[bool, str]:
    """Back-compat ``(ok, message)`` wrapper over :func:`enable_bundled_result` for the synchronous callers.

    Extraction is staged + atomically promoted (see :func:`extract_pack`): a failed or cancelled
    enable leaves any prior install untouched and no partial tree becomes discoverable. The caller
    MUST have already Defender-excluded :func:`enable_dir` (else the extracted PUA binary returns).
    Returns (ok, message) — a cancel or Defender block is reported honestly, never a fake success."""
    outcome = enable_bundled_result(pack, on_line, should_cancel=should_cancel)
    return (outcome.status == "succeeded", outcome.message)
