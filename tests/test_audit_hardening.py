"""Tests for the security-audit fixes: serial callback removal (M-1 enabler), admin_ip
validation (M-4), vault API SSRF allowlist (M-2), and Windows ACL hardening (L-1)."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from src.core.serial_handler import SerialConnection
from src.core.backends import adb_backend
from src.core import firmware_vault
from src.security import win_acl
from src.security.audit_trail import AuditTrail



def test_remove_line_callback_is_idempotent():
    conn = SerialConnection("COM_TEST")  # Only callbacks are needed. The port stays closed.
    seen = []
    def cb(line):
        seen.append(line)
    conn.on_line(cb)
    assert cb in conn._line_callbacks
    conn.remove_line_callback(cb)
    assert cb not in conn._line_callbacks
    conn.remove_line_callback(cb)


def test_install_rayhunter_rejects_non_ip_admin_ip():
    lines = []
    rc = adb_backend.install_rayhunter(lines.append, admin_ip="evil.example.com")
    assert rc == 1
    assert any("invalid admin_ip" in l for l in lines)


def test_install_rayhunter_rejects_url_admin_ip():
    lines = []
    rc = adb_backend.install_rayhunter(lines.append, admin_ip="http://169.254.169.254/")
    assert rc == 1


# ── M-2: vault GitHub-API GETs go through the SSRF allowlist ──────────

def test_safe_api_get_json_rejects_off_allowlist_host():
    # Must raise BEFORE any network I/O — _require_allowed_url rejects the host.
    with pytest.raises(ValueError):
        firmware_vault._safe_api_get_json("https://evil.example.com/repos/x/y/releases/latest")


def test_safe_api_get_json_rejects_non_https():
    with pytest.raises(ValueError):
        firmware_vault._safe_api_get_json("http://api.github.com/repos/x/y/releases/latest")


def test_restrict_to_current_user_is_noop_off_windows():
    if sys.platform == "win32":
        pytest.skip("Windows-specific no-op assertion")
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
        assert f.read_bytes() == b"x" * 32
        acl = subprocess.run(["icacls", str(f)], capture_output=True, text=True).stdout
        # Keep SYSTEM access while removing broad inherited grants.
        assert "BUILTIN\\Users" not in acl
        assert "Authenticated Users" not in acl
        assert "SYSTEM" in acl


@pytest.mark.skipif(sys.platform != "win32", reason="token SIDs are Windows-only")
def test_current_user_sid_is_env_spoof_proof(monkeypatch):
    """Use the process token SID so environment variables cannot redirect the grant."""
    sid = win_acl._current_user_sid()
    assert sid and sid.startswith("S-1-")
    for var in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(var, "attacker")
    assert win_acl._current_user_sid() == sid


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_icacls_grants_by_sid_not_env_name(tmp_path, monkeypatch):
    """icacls needs the literal SID with a leading asterisk. A spoofed name must never
    become a principal.
    """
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
    assert "*S-1-" in joined
    assert "attacker:" not in joined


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


def test_audit_trail_persists_and_reloads_verified():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("app_start", {})
        a.record("web_auth_ok", {"user": "lxve"})
        a.record("flash", {"port": "COM9", "profile": "ghostesp"})
        assert path.exists()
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
        # Change a persisted detail without recomputing its hash.
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[0] = lines[0].replace("mallory", "nobody")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        b = AuditTrail(persist_path=path)
        ok, bad = b.verify_integrity()
        assert not ok
        assert bad == 0


def test_audit_trail_record_is_thread_safe_under_concurrency():
    """The UI, web requests and flash worker share a trail. Two writers using the same
    predecessor would break the chain without any tampering. Memory and disk must agree
    on order.
    """
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        n_threads = 16
        per_thread = 25
        total = n_threads * per_thread
        start = threading.Barrier(n_threads)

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
        ok, bad = a.verify_integrity()
        assert ok and bad == -1

        b = AuditTrail(persist_path=path)
        assert b.length == total
        ok2, bad2 = b.verify_integrity()
        assert ok2 and bad2 == -1


# On POSIX a typical umask of 022 would leave authentication and device records readable by
# other accounts. Only the file mode protects them here.

def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_persisted_audit_file_is_owner_only_0600():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        assert path.exists()
        assert _mode(path) == 0o600, oct(_mode(path))
        a.record("web_auth_fail", {"user": "mallory"})
        a.record("flash", {"port": "COM9"})
        assert _mode(path) == 0o600, oct(_mode(path))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_append_recreates_file_owner_only_0600():
    # Recreating a missing log during append must preserve owner-only access.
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
    # Tighten permissions on existing logs too.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("web_auth_fail", {"user": "mallory"})
        os.chmod(path, 0o644)
        assert _mode(path) == 0o644
        AuditTrail(persist_path=path)
        assert _mode(path) == 0o600, oct(_mode(path))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits are ignored on Windows (ACL path)")
def test_torn_line_rewrite_stays_owner_only_0600():
    # Recovering a torn tail must preserve owner-only access.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "audit-trail.jsonl"
        a = AuditTrail(persist_path=path)
        a.record("app_start", {})
        a.record("web_auth_fail", {"user": "mallory"})
        os.chmod(path, 0o644)
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"timestamp":"2026-01-01T00:00:00+00:00","action":"fla')
        AuditTrail(persist_path=path)
        assert _mode(path) == 0o600, oct(_mode(path))


def test_audit_trail_survives_torn_trailing_line():
    """A crash mid-append must leave the torn line available for inspection without
    disabling persistence for later records.
    """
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
        assert b._persist_path is not None
        ok, bad = b.verify_integrity()
        assert ok and bad == -1
        # New events still persist durably after the torn-line recovery (file was re-normalized).
        b.record("flash", {"port": "COM9"})
        c = AuditTrail(persist_path=path)
        assert c.length == 3
        assert [e.action for e in c.entries] == ["app_start", "web_auth_fail", "flash"]
