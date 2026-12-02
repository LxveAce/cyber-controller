"""Tests for the security-audit fixes: serial callback removal (M-1 enabler), admin_ip
validation (M-4), and Windows ACL hardening (L-1)."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from src.core.backends import adb_backend
from src.core.serial_handler import SerialConnection
from src.security import win_acl
from src.security.audit_trail import AuditTrail


# ── M-1: serial callback removal ─────────────────────────────────────

def test_remove_line_callback_is_idempotent():
    conn = SerialConnection("COM_TEST")  # not connected; we only touch the callback list
    seen = []
    def cb(line):
        seen.append(line)
    conn.on_line(cb)
    assert cb in conn._line_callbacks
    conn.remove_line_callback(cb)
    assert cb not in conn._line_callbacks
    conn.remove_line_callback(cb)  # removing again must not raise


# ── M-4: admin_ip validation ─────────────────────────────────────────

def test_install_rayhunter_rejects_non_ip_admin_ip():
    # A non-IP admin_ip is rejected up front (returns 1) before any adb/network work.
    lines = []
    rc = adb_backend.install_rayhunter(lines.append, admin_ip="evil.example.com")
    assert rc == 1
    assert any("invalid admin_ip" in l for l in lines)


def test_install_rayhunter_rejects_url_admin_ip():
    lines = []
    rc = adb_backend.install_rayhunter(lines.append, admin_ip="http://169.254.169.254/")
    assert rc == 1


# ── L-1: Windows NTFS ACL hardening ──────────────────────────────────

def test_restrict_to_current_user_is_noop_off_windows():
    if sys.platform == "win32":
        pytest.skip("Windows-specific no-op assertion")
    # Off Windows the helper must not touch anything and simply report False.
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "k"
        f.write_bytes(b"x" * 32)
        assert win_acl.restrict_to_current_user(f) is False


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_restrict_to_current_user_strips_inherited_aces():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "secret.key"
        f.write_bytes(b"x" * 32)
        assert win_acl.restrict_to_current_user(f) is True
        # Still readable by the owner (us) after locking down.
        assert f.read_bytes() == b"x" * 32
        acl = subprocess.run(["icacls", str(f)], capture_output=True, text=True).stdout
        # The broad inherited principals must be gone; SYSTEM must remain.
        assert "BUILTIN\\Users" not in acl
        assert "Authenticated Users" not in acl
        assert "SYSTEM" in acl


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_restrict_to_current_user_removes_explicit_world_grant(tmp_path):
    file = tmp_path / "dummy.key"
    file.write_bytes(b"dummy")
    icacls = win_acl._icacls_program()
    subprocess.run([icacls, str(file), "/grant", "*S-1-1-0:R"], check=True, capture_output=True)

    assert win_acl.restrict_to_current_user(file) is True
    found = subprocess.run(
        [icacls, str(file), "/findsid", "*S-1-1-0"],
        capture_output=True, text=True, check=True,
    )
    assert str(file) not in found.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_secure_dir_removes_explicit_world_grant(tmp_path):
    folder = tmp_path / "private"
    folder.mkdir()
    icacls = win_acl._icacls_program()
    subprocess.run(
        [icacls, str(folder), "/grant", "*S-1-1-0:(OI)(CI)R"],
        check=True, capture_output=True,
    )

    assert win_acl.secure_dir(folder) is True
    found = subprocess.run(
        [icacls, str(folder), "/findsid", "*S-1-1-0"],
        capture_output=True, text=True, check=True,
    )
    assert str(folder) not in found.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="token SIDs are Windows-only")
def test_current_user_sid_is_env_spoof_proof(monkeypatch):
    """SEC-D1: the granted principal comes from the process token SID, not getpass.getuser()'s
    env-var-driven name, so setting USER/USERNAME/LOGNAME can't redirect the grant."""
    sid = win_acl._current_user_sid()
    assert sid and sid.startswith("S-1-")
    for var in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(var, "attacker")
    assert win_acl._current_user_sid() == sid  # token SID unaffected by env spoofing


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_icacls_grants_by_sid_not_env_name(tmp_path, monkeypatch):
    """SEC-D1: the icacls argv grants the user by *<SID>; a spoofed account name never appears."""
    f = tmp_path / "secret.key"
    f.write_bytes(b"x" * 32)

    captured = {}

    class _Proc:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(win_acl.subprocess, "run",
                        lambda cmd, **kw: (captured.__setitem__("cmd", cmd), _Proc())[1])
    for var in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(var, "attacker")

    assert win_acl.restrict_to_current_user(f) is True
    joined = " ".join(captured["cmd"])
    assert "*S-1-" in joined                 # user granted by SID
    assert "attacker:" not in joined         # the spoofed name is never a principal


@pytest.mark.skipif(sys.platform != "win32", reason="icacls is a Windows program")
def test_icacls_is_started_from_the_system_folder(tmp_path, monkeypatch):
    """A program called icacls earlier on the search path, or in the folder the app was started
    from, must not be what is handed the path of a secret file."""
    f = tmp_path / "secret.key"
    f.write_bytes(b"x" * 32)
    captured = {}

    class _Proc:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(win_acl.subprocess, "run",
                        lambda cmd, **kw: (captured.__setitem__("cmd", cmd), _Proc())[1])
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    assert win_acl.restrict_to_current_user(f) is True
    program = Path(captured["cmd"][0])
    assert program.is_absolute() and program.is_file()
    assert program.name.lower() == "icacls.exe"
    assert program.parent.name.lower() in ("system32", "syswow64")


# ── L-2: durable, integrity-chained audit trail ──────────────────────

def test_audit_trail_persists_and_reloads_verified():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("app_start", {})
        a.record("web_auth_ok", {"user": "lxve"})
        a.record("flash", {"port": "COM9", "profile": "ghostesp"})
        assert path.exists()
        # A fresh instance loads the prior chain and it verifies intact.
        b = AuditTrail(persist_path=path)
        assert b.length == 3
        ok, bad = b.verify_integrity()
        assert ok and bad == -1
        assert [e.action for e in b.entries] == ["app_start", "web_auth_ok", "flash"]


def test_audit_trail_detects_on_disk_tampering():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("web_auth_fail", {"user": "mallory"})
        a.record("flash", {"port": "COM9"})
        # Tamper: flip a detail in the first persisted line without fixing the hash chain.
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[0] = lines[0].replace("mallory", "nobody")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # Reload: the chain must no longer verify (construction warns, never raises).
        b = AuditTrail(persist_path=path)
        ok, bad = b.verify_integrity()
        assert not ok
        assert bad == 0


def test_audit_trail_record_is_thread_safe_under_concurrency():
    """The single AuditTrail is shared by the Qt UI and the threaded web remote (SocketIO
    async_mode="threading" + the flash worker thread). Concurrent record() calls must NOT read the
    same predecessor and mint two entries with an identical prev_hash — that silently breaks the very
    hash chain verify_integrity() exists to guarantee, with no actual tampering. Without the lock this
    fails; every record() must land on the true previous entry, in memory AND on disk."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        n_threads = 16
        per_thread = 25
        total = n_threads * per_thread
        start = threading.Barrier(n_threads)  # maximize contention: all threads append at once

        def worker(tid: int) -> None:
            start.wait()
            for i in range(per_thread):
                a.record("evt", {"tid": tid, "i": i})

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert a.length == total
        ok, bad = a.verify_integrity()          # in-memory chain intact (no duplicated prev_hash)
        assert ok and bad == -1

        # And the persisted JSONL reloads + verifies: file line order matches memory order.
        b = AuditTrail(persist_path=path)
        assert b.length == total
        ok2, bad2 = b.verify_integrity()
        assert ok2 and bad2 == -1


# ── L-2 (SEC follow-up): the persisted trail is owner-only 0600 on POSIX ──────
# win_acl.restrict_to_current_user is a no-op off Windows, so on Linux/macOS the ONLY thing
# protecting the auth-fail/device/serial records is the POSIX mode. Without the 0600 fallback the
# file is created 0644 (umask 022) and a second local account can read every audit record.

def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_persisted_audit_file_is_owner_only_0600():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)          # fresh-create path (path.touch + _harden_perms)
        assert path.exists()
        assert _mode(path) == 0o600, oct(_mode(path))
        # Appends must not widen the mode back out.
        a.record("web_auth_fail", {"user": "mallory"})
        a.record("flash", {"port": "COM9"})
        assert _mode(path) == 0o600, oct(_mode(path))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_append_recreates_file_owner_only_0600():
    # If the file is removed mid-session, the next record() re-creates it via _append_jsonl's
    # os.open(...,0o600) — it must come back owner-only, never 0644.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("app_start", {})
        path.unlink()
        a.record("web_auth_ok", {"user": "lxve"})
        assert path.exists()
        assert _mode(path) == 0o600, oct(_mode(path))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_reload_hardens_legacy_world_readable_file():
    # A pre-fix (0644) trail on disk must be tightened to 0600 the next time it's loaded.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("web_auth_fail", {"user": "mallory"})
        os.chmod(path, 0o644)                       # simulate a legacy world-readable file
        assert _mode(path) == 0o644
        AuditTrail(persist_path=path)               # reload -> _init_persistence hardens it
        assert _mode(path) == 0o600, oct(_mode(path))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_torn_line_rewrite_stays_owner_only_0600():
    # The torn-tail recovery rewrites the sensitive chain via write_text; it must re-assert 0600.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("app_start", {})
        a.record("web_auth_fail", {"user": "mallory"})
        os.chmod(path, 0o644)                       # widen, then trigger the rewrite path
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"timestamp":"2026-01-01T00:00:00+00:00","action":"fla')
        AuditTrail(persist_path=path)               # load -> torn line skipped + rewrite + harden
        assert _mode(path) == 0o600, oct(_mode(path))


def test_audit_trail_survives_torn_trailing_line():
    """A torn/partial trailing line (unclean exit mid-append) must be skipped, NOT abort the whole
    load — otherwise persist_path is set to None and ALL further auditing is silently in-memory."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("app_start", {})
        a.record("web_auth_fail", {"user": "mallory"})
        # Simulate a crash mid-append: a torn, newline-less partial JSON line.
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"timestamp":"2026-01-01T00:00:00+00:00","action":"fla')
        # Reload: torn line skipped, prior chain kept, durable persistence stays live.
        b = AuditTrail(persist_path=path)
        assert b.length == 2
        assert b._persist_path is not None            # durability NOT disabled by one bad line
        ok, bad = b.verify_integrity()
        assert ok and bad == -1
        # New events still persist durably after the torn-line recovery (file was re-normalized).
        b.record("flash", {"port": "COM9"})
        c = AuditTrail(persist_path=path)
        assert c.length == 3
        assert [e.action for e in c.entries] == ["app_start", "web_auth_fail", "flash"]
