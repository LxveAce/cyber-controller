"""Lockout and opt-in duress wipe use a temporary gate config and a fake wipe to protect
real data.
"""

from __future__ import annotations

import os

import pytest

pk = pytest.importorskip("src.security.physical_key")


@pytest.fixture
def temp_gate(tmp_path, monkeypatch):
    cfg = tmp_path / "access_gate.json"
    monkeypatch.setenv("CC_GATE_CONFIG", str(cfg))
    return cfg


def test_correct_password_resets_counter(temp_gate):
    pk.set_admin_password("secret")
    pk.set_policy("password")
    ok, _ = pk.check_access(password="nope")
    assert not ok and pk.lockout_status()["failed_attempts"] == 1
    ok, _ = pk.check_access(password="secret")
    assert ok and pk.lockout_status()["failed_attempts"] == 0


def test_lockout_after_threshold_blocks_even_correct_password(temp_gate):
    pk.set_admin_password("secret")
    pk.set_policy("password")
    for _ in range(pk._LOCKOUT_AFTER):
        pk.check_access(password="wrong")
    st = pk.lockout_status()
    assert st["failed_attempts"] >= pk._LOCKOUT_AFTER
    assert st["locked"] and st["remaining_secs"] > 0
    # Cooldown survives restarts and applies even to the correct password.
    ok, reason = pk.check_access(password="secret")
    assert not ok and "locked" in reason.lower()


def test_counter_persists_across_reload(temp_gate):
    pk.set_admin_password("secret")
    pk.set_policy("password")
    pk.check_access(password="wrong")
    pk.check_access(password="wrong")
    assert int(pk.load_config().get("failed_attempts", 0)) == 2


def test_duress_wipe_triggers_at_threshold(temp_gate, monkeypatch):
    pk.set_admin_password("secret")
    pk.set_policy("password")
    pk.set_wipe_on_failures(3)
    spy = {}
    monkeypatch.setattr(pk, "trigger_duress_wipe", lambda: spy.setdefault("called", True) or True)
    results = [pk.check_access(password="wrong") for _ in range(3)]
    assert spy.get("called") is True
    assert "wipe" in results[-1][1].lower()


def test_no_wipe_when_disabled(temp_gate):
    pk.set_admin_password("secret")
    pk.set_policy("password")
    for _ in range(pk._LOCKOUT_AFTER + 2):
        pk.check_access(password="wrong")
    assert temp_gate.exists()


def test_concurrent_failed_attempts_are_not_lost(temp_gate):
    """Concurrent failures must all count toward lockout. Threads stand in for separate
    processes racing to update the counter.
    """
    import threading

    pk.set_admin_password("secret")
    pk.set_policy("password")
    n = 25
    start = threading.Barrier(n)

    def worker():
        start.wait()
        pk.record_failed_attempt()

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert pk.lockout_status()["failed_attempts"] == n


def test_save_config_is_atomic_a_failed_commit_keeps_the_gate_openable(temp_gate, monkeypatch):
    """A failed atomic rename must leave the complete config readable. A partial file
    would lock the owner out.
    """
    import os

    pk.set_admin_password("secret")
    pk.set_policy("password")
    pk.check_access(password="wrong")

    real_replace = os.replace

    def boom(*_a, **_k):
        raise OSError("simulated power loss at commit")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        pk.record_failed_attempt()

    # A successful unlock records the result, so restore os.replace before checking access.
    monkeypatch.setattr(os, "replace", real_replace)
    assert pk.config_is_corrupt() is False
    ok, _ = pk.check_access(password="secret")
    assert ok is True


def test_factor_write_does_not_roll_back_a_concurrent_counter_increment(temp_gate, monkeypatch):
    """Password changes rewrite the whole config. Without the counter lock, a stale
    snapshot could undo a concurrent failed attempt.
    """
    import threading
    import time

    pk.set_admin_password("orig")
    pk.set_policy("password")
    pk.record_successful_unlock()

    real_save = pk.save_config

    def slow_save(cfg):
        time.sleep(0.3)             # widen the load->save window so an unlocked writer interleaves
        return real_save(cfg)

    monkeypatch.setattr(pk, "save_config", slow_save)

    start = threading.Barrier(2)

    def do_increment():
        start.wait()
        pk.record_failed_attempt()

    def do_set_password():
        start.wait()
        pk.set_admin_password("new")

    ta = threading.Thread(target=do_increment)
    tb = threading.Thread(target=do_set_password)
    ta.start(); tb.start()
    ta.join(); tb.join()

    assert int(pk.load_config().get("failed_attempts", 0)) == 1
    assert pk.verify_admin_password("new") is True


def test_corrupt_gate_config_fails_closed(temp_gate):
    """Treating an unreadable config as absent would grant access."""
    pk.set_admin_password("secret")
    pk.set_policy("password")
    temp_gate.write_text("}{ this is not json", encoding="utf-8")

    assert pk.config_is_corrupt() is True
    ok, reason = pk.check_access(password="secret")
    assert ok is False and "corrupt" in reason.lower()
    ok, _ = pk.check_access(password="")
    assert ok is False


def test_a_gate_config_that_is_not_utf8_fails_closed_without_raising(temp_gate):
    """Invalid text must leave unlock, status commands and web requests able to report
    the unreadable config.
    """
    pk.set_admin_password("secret")
    pk.set_policy("password")
    temp_gate.write_bytes(b'{"version": 1, "policy": "\xff\xfe"}')

    assert pk.load_config().get("__corrupt__") is True
    assert pk.config_is_corrupt() is True
    ok, reason = pk.check_access(password="secret")
    assert ok is False and "corrupt" in reason.lower()


def test_absent_gate_config_is_still_a_noop(temp_gate):
    """Fresh installs have no config and must allow access. Only an existing unreadable
    file fails closed.
    """
    assert not temp_gate.exists()
    assert pk.config_is_corrupt() is False
    ok, reason = pk.check_access()
    assert ok is True and "no gate" in reason.lower()


def test_secure_delete_overwrites_and_removes(tmp_path):
    f = tmp_path / "secret.bin"
    f.write_bytes(b"sensitive-data" * 64)
    assert pk._secure_delete(f) is True
    assert not f.exists()


def test_secure_delete_reports_false_when_file_cannot_be_removed(tmp_path, monkeypatch):
    """A file that survives both removal attempts may still contain the secret. Report
    failure.
    """
    import pathlib

    f = tmp_path / "secret.bin"
    f.write_bytes(b"sensitive-data" * 64)

    def _boom(*_a, **_k):
        raise PermissionError("held open")

    # Both the primary os.remove and the fallback path.unlink fail -> file survives.
    monkeypatch.setattr(pk.os, "remove", _boom)
    monkeypatch.setattr(pathlib.Path, "unlink", _boom)

    assert pk._secure_delete(f) is False
    assert f.exists()


def test_secure_delete_leaves_a_file_that_has_a_second_name(tmp_path):
    """Overwriting a hard-linked file destroys the content under its other name too."""
    elsewhere = tmp_path / "elsewhere.bin"
    elsewhere.write_bytes(b"other-content" * 64)
    linked = tmp_path / "secret.bin"
    os.link(elsewhere, linked)

    assert pk._secure_delete(linked) is False
    assert linked.exists()
    assert elsewhere.read_bytes() == b"other-content" * 64


def test_secure_delete_leaves_a_symbolic_link_and_its_target(tmp_path):
    target = tmp_path / "real.bin"
    target.write_bytes(b"real" * 64)
    link = tmp_path / "secret.bin"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("this account may not create symbolic links")

    assert pk._secure_delete(link) is False
    assert os.path.lexists(link)
    assert target.read_bytes() == b"real" * 64


@pytest.mark.skipif(os.name != "nt", reason="a junction is a Windows link")
def test_secure_delete_leaves_a_junction_and_what_is_behind_it(tmp_path):
    import _winapi

    folder = tmp_path / "real"
    folder.mkdir()
    (folder / "kept.bin").write_bytes(b"kept" * 64)
    junction = tmp_path / "secret"
    _winapi.CreateJunction(str(folder), str(junction))

    assert pk._secure_delete(junction) is False
    assert (folder / "kept.bin").read_bytes() == b"kept" * 64


def test_secure_delete_writes_nothing_when_the_name_is_swapped_under_it(tmp_path, monkeypatch):
    """A name can refer to different content by the time the file opens. Never overwrite
    the replacement.
    """
    other = tmp_path / "other.bin"
    other.write_bytes(b"other" * 64)
    victim = tmp_path / "secret.bin"
    victim.write_bytes(b"secret" * 64)
    real_open = os.open

    def swap_then_open(path, flags, *args, **kwargs):
        if os.fspath(path) == os.fspath(victim):
            os.remove(victim)
            os.link(other, victim)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(pk.os, "open", swap_then_open)

    assert pk._secure_delete(victim) is False
    assert other.read_bytes() == b"other" * 64


@pytest.fixture
def wipe_target(temp_gate, tmp_path, monkeypatch):
    """A gate, a vault location and a secure container in a scratch folder."""
    from src.security import secure_store, vault

    monkeypatch.setattr(vault, "_data_path", lambda: tmp_path / "vault.enc")
    monkeypatch.setattr(vault, "_hdr_path", lambda: tmp_path / "vault.hdr.json")
    container = tmp_path / "secure"
    monkeypatch.setattr(secure_store, "_DIR", container)
    (container / "macros").mkdir(parents=True)
    (container / "macros" / "a.enc").write_bytes(b"ciphertext" * 32)
    pk.set_admin_password("secret")
    return container


def test_duress_wipe_removes_the_container_the_store_uses(wipe_target):
    """The wipe and the store must agree on the container path."""
    assert pk.trigger_duress_wipe() is True
    assert not wipe_target.exists()


@pytest.mark.skipif(os.name != "nt", reason="a junction is a Windows link")
def test_duress_wipe_does_not_pass_through_a_junction(wipe_target, tmp_path):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "not-ours.bin"
    kept.write_bytes(b"not-ours" * 64)
    _winapi.CreateJunction(str(outside), str(wipe_target / "macros" / "link"))

    pk.trigger_duress_wipe()

    assert kept.read_bytes() == b"not-ours" * 64
    assert not wipe_target.exists()


def test_duress_wipe_does_not_overwrite_a_file_that_has_a_name_outside(wipe_target, tmp_path):
    kept = tmp_path / "not-ours.bin"
    kept.write_bytes(b"not-ours" * 64)
    os.link(kept, wipe_target / "macros" / "b.enc")

    wiped = pk.trigger_duress_wipe()

    assert kept.read_bytes() == b"not-ours" * 64
    assert not wipe_target.exists(), "the name inside the container goes with the folder"
    assert wiped is False, "content that still exists elsewhere was not destroyed"


def test_duress_wipe_reports_false_when_a_secret_survives(temp_gate, tmp_path, monkeypatch):
    """A locked or read-only file can leave recoverable ciphertext on disk. Both the
    wipe and the gate must report failure.
    """
    import pathlib
    from src.security import vault

    data = tmp_path / "vault.enc"
    data.write_bytes(b"ciphertext-that-must-not-survive" * 64)
    hdr = tmp_path / "vault.hdr.json"  # absent -> skipped by the wipe
    monkeypatch.setattr(vault, "_data_path", lambda: data)
    monkeypatch.setattr(vault, "_hdr_path", lambda: hdr)

    pk.set_admin_password("secret")   # gives _config_path() a real (removable) secret to target
    pk.set_policy("password")

    real_remove = pk.os.remove
    real_unlink = pathlib.Path.unlink

    def _blocked_remove(p, *a, **k):
        if pathlib.Path(p) == data:
            raise PermissionError("vault held open")
        return real_remove(p, *a, **k)

    def _blocked_unlink(self, *a, **k):
        if pathlib.Path(self) == data:
            raise PermissionError("vault held open")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(pk.os, "remove", _blocked_remove)
    monkeypatch.setattr(pathlib.Path, "unlink", _blocked_unlink)

    assert pk.trigger_duress_wipe() is False
    assert data.exists(), "the vault ciphertext could not be deleted (as set up)"


def test_check_access_does_not_report_wipe_that_did_not_happen(temp_gate, tmp_path, monkeypatch):
    """Reaching the threshold alone cannot justify reporting a successful wipe."""
    import pathlib
    from src.security import vault

    data = tmp_path / "vault.enc"
    data.write_bytes(b"ciphertext" * 128)
    hdr = tmp_path / "vault.hdr.json"
    monkeypatch.setattr(vault, "_data_path", lambda: data)
    monkeypatch.setattr(vault, "_hdr_path", lambda: hdr)

    pk.set_admin_password("secret")
    pk.set_policy("password")
    pk.set_wipe_on_failures(3)

    real_remove = pk.os.remove
    real_unlink = pathlib.Path.unlink

    def _blocked_remove(p, *a, **k):
        if pathlib.Path(p) == data:
            raise PermissionError("vault held open")
        return real_remove(p, *a, **k)

    def _blocked_unlink(self, *a, **k):
        if pathlib.Path(self) == data:
            raise PermissionError("vault held open")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(pk.os, "remove", _blocked_remove)
    monkeypatch.setattr(pathlib.Path, "unlink", _blocked_unlink)

    results = [pk.check_access(password="wrong") for _ in range(3)]
    last_ok, last_reason = results[-1]

    assert last_ok is False
    assert data.exists(), "the vault ciphertext survived the blocked delete"
    assert "secure wipe triggered" not in last_reason, "a wipe that did not happen was announced"
    assert "could not destroy everything" in last_reason


def test_console_waits_for_key_under_default_both_policy(temp_gate, tmp_path, monkeypatch):
    """A key-only gate under the default policy must wait for USB insertion. Spending
    all attempts at boot could trigger lockout or an opt-in wipe.
    """
    import builtins
    from src.security import access_gate as ag

    pk.create_physical_key(tmp_path)  # Key only, with the default policy.
    assert pk.get_policy() == "both" and not pk.has_admin_password() and pk.has_physical_key()

    monkeypatch.setattr(pk, "key_present", lambda drives=None: False)
    calls = {"input": 0, "check": 0}
    real_check = pk.check_access
    monkeypatch.setattr(pk, "check_access",
                        lambda *a, **k: (calls.__setitem__("check", calls["check"] + 1), real_check(*a, **k))[1])

    def fake_input(*_a):
        calls["input"] += 1
        raise EOFError

    monkeypatch.setattr(builtins, "input", fake_input)

    ok, pw = ag._unlock_console()
    assert ok is False and pw is None
    assert calls["input"] == 1, "must block for key insertion, not auto-fire attempts"
    assert calls["check"] == 0, "no unlock attempt should be recorded before the operator acts"
    assert int(pk.load_config().get("failed_attempts", 0)) == 0, "no spurious lockout/duress on a normal boot"
