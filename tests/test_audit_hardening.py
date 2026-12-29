"""Serial callback removal, admin address validation and audit log integrity and
permissions.
"""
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
from tests.support import win_rights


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


def test_owner_only_is_noop_off_windows():
    if sys.platform == "win32":
        pytest.skip("Windows-specific no-op assertion")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "k"
        f.write_bytes(b"x" * 32)
        assert win_acl.owner_only(f).applied is False


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_owner_only_strips_inherited_aces():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "secret.key"
        f.write_bytes(b"x" * 32)
        assert win_acl.owner_only(f).applied is True
        assert f.read_bytes() == b"x" * 32
        acl = subprocess.run(["icacls", str(f)], capture_output=True, text=True).stdout
        # Keep SYSTEM access while removing broad inherited grants.
        assert "BUILTIN\\Users" not in acl
        assert "Authenticated Users" not in acl
        assert "SYSTEM" in acl


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
def test_owner_only_removes_explicit_world_grant(tmp_path):
    file = tmp_path / "dummy.key"
    file.write_bytes(b"dummy")
    icacls = win_acl._icacls_program()
    subprocess.run([icacls, str(file), "/grant", "*S-1-1-0:R"], check=True, capture_output=True)

    assert win_acl.owner_only(file).applied is True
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

    assert win_acl.secure_dir(folder).applied is True
    found = subprocess.run(
        [icacls, str(folder), "/findsid", "*S-1-1-0"],
        capture_output=True, text=True, check=True,
    )
    assert str(folder) not in found.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS ACLs are Windows-only")
@pytest.mark.parametrize("is_dir", [False, True])
def test_the_built_in_administrator_keeps_a_path_to_that_account(
        tmp_path, monkeypatch, request, is_dir):
    """Windows writes that account's SID as ``LA`` when it lists the rules."""
    administrator = win_rights.full_sid("LA")
    assert administrator.startswith("S-1-5-21-") and administrator.endswith("-500")
    monkeypatch.setattr(win_acl, "_current_user_sid", lambda: administrator)
    monkeypatch.setattr(win_acl, "_token_user_sid_ctypes", lambda: administrator)
    path = tmp_path / "private"
    path.mkdir() if is_dir else path.write_bytes(b"x")
    # A folder kept to another account cannot be emptied, so it would outlive the run.
    request.addfinalizer(lambda: subprocess.run(
        [win_acl._icacls_program(), str(path), "/reset"], check=True, capture_output=True))

    assert win_acl.owner_only(path, is_dir=is_dir).applied is True
    rules = win_rights.access_list(path, tmp_path / "rules.txt")
    assert ";LA)" in rules
    assert win_rights.allowed(rules) == {administrator, "S-1-5-18"}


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

    assert win_acl.owner_only(f).applied is True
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

    assert win_acl.owner_only(f).applied is True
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
        b = AuditTrail(persist_path=path)
        assert b.length == 3
        assert b._persist_path is not None
        assert b.verify_integrity() == (False, 2)
        b.record("flash", {"port": "COM9"})
        c = AuditTrail(persist_path=path)
        assert [e.action for e in c.entries] == [
            "app_start", "web_auth_fail", "log_chain_restarted", "flash"]
