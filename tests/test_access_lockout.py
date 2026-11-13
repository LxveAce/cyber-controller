"""Brute-force lockout + opt-in duress-wipe for the access gate (security re-harden).

All isolated via the CC_GATE_CONFIG env override (temp file), and the real wipe is spied so the
suite never touches real data.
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
    # cross-attempt + cross-restart: even the CORRECT password is refused during cooldown
    ok, reason = pk.check_access(password="secret")
    assert not ok and "locked" in reason.lower()


def test_counter_persists_across_reload(temp_gate):
    pk.set_admin_password("secret")
    pk.set_policy("password")
    pk.check_access(password="wrong")
    pk.check_access(password="wrong")
    # a fresh load_config (simulating a restart) still sees the counter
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
    pk.set_policy("password")  # wipe_on_failures defaults to 0 (off)
    for _ in range(pk._LOCKOUT_AFTER + 2):
        pk.check_access(password="wrong")
    assert temp_gate.exists()  # config NOT wiped


def test_concurrent_failed_attempts_are_not_lost(temp_gate):
    """SEC-A2: the failure counter must be a lost-update-safe read-modify-write. Many attempts
    firing at once (threads here; separate relaunch-and-guess processes in the wild) previously
    raced load→increment→save and dropped increments, so the counter never reached the lockout
    threshold. Under the atomic update every increment must land."""
    import threading

    pk.set_admin_password("secret")
    pk.set_policy("password")
    n = 25
    start = threading.Barrier(n)

    def worker():
        start.wait()  # release all threads at once to maximise interleaving
        pk.record_failed_attempt()

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert pk.lockout_status()["failed_attempts"] == n


def test_save_config_is_atomic_a_failed_commit_keeps_the_gate_openable(temp_gate, monkeypatch):
    """A crash while rewriting access_gate.json (the hot failed-attempt path) must NOT brick the gate.
    save_config now writes a temp file + fsync + os.replace, so a failure at the atomic rename leaves
    the previous COMPLETE config on disk — the gate still reads clean and does not fail closed. The old
    in-place O_TRUNC rewrite left a 0-length/partial file, which load_config flags corrupt and the gate
    refuses to start (owner locked out with only manual recovery)."""
    import os

    pk.set_admin_password("secret")
    pk.set_policy("password")
    pk.check_access(password="wrong")   # one legit failure recorded to disk

    real_replace = os.replace

    def boom(*_a, **_k):
        raise OSError("simulated power loss at commit")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        pk.record_failed_attempt()      # the next counter write crashes at commit

    # load_config/check_access only READ, so the still-patched os.replace does not matter here — but
    # check_access records a fresh (successful) unlock, which needs a working os.replace, so restore it.
    monkeypatch.setattr(os, "replace", real_replace)
    assert pk.config_is_corrupt() is False          # config not truncated/corrupted
    ok, _ = pk.check_access(password="secret")
    assert ok is True                               # gate still opens with the correct password


def test_factor_write_does_not_roll_back_a_concurrent_counter_increment(temp_gate, monkeypatch):
    """SEC lost-update: set_admin_password rebuilds and rewrites the WHOLE gate config. It must take the
    same lock the counter mutators use, or a concurrent record_failed_attempt increment is clobbered by
    the factor writer's stale snapshot — rolling the brute-force counter back mid-attack. With the fix,
    both serialize under _locked_config_update and the increment survives while the new password lands."""
    import threading
    import time

    pk.set_admin_password("orig")
    pk.set_policy("password")
    pk.record_successful_unlock()   # counter -> 0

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

    # load_config / verify_admin_password only READ, so the slow_save patch is irrelevant here.
    assert int(pk.load_config().get("failed_attempts", 0)) == 1   # the increment was NOT rolled back
    assert pk.verify_admin_password("new") is True                # and the new factor still landed


def test_corrupt_gate_config_fails_closed(temp_gate):
    """SEC-C2: a present-but-unreadable gate config must NOT be treated as 'no gate configured'
    (which grants access). It must fail closed — otherwise corrupting the file bypasses the gate."""
    pk.set_admin_password("secret")
    pk.set_policy("password")
    temp_gate.write_text("}{ this is not json", encoding="utf-8")  # corrupt the configured gate

    assert pk.config_is_corrupt() is True
    ok, reason = pk.check_access(password="secret")
    assert ok is False and "corrupt" in reason.lower()
    ok, _ = pk.check_access(password="")          # no blank-grant either
    assert ok is False


def test_a_gate_config_that_is_not_utf8_fails_closed_without_raising(temp_gate):
    """Bytes that are not text are one more way for the file to be unreadable. Reading it used
    to raise, which took the unlock, the status commands and every web request down with it."""
    pk.set_admin_password("secret")
    pk.set_policy("password")
    temp_gate.write_bytes(b'{"version": 1, "policy": "\xff\xfe"}')

    assert pk.load_config().get("__corrupt__") is True
    assert pk.config_is_corrupt() is True
    ok, reason = pk.check_access(password="secret")
    assert ok is False and "corrupt" in reason.lower()


def test_absent_gate_config_is_still_a_noop(temp_gate):
    """A truly-absent config (fresh install) must remain a no-op that grants — only a CORRUPT
    (present-but-unreadable) config fails closed, so a new user is never locked out."""
    assert not temp_gate.exists()
    assert pk.config_is_corrupt() is False
    ok, reason = pk.check_access()
    assert ok is True and "no gate" in reason.lower()


def test_secure_delete_overwrites_and_removes(tmp_path):
    f = tmp_path / "secret.bin"
    f.write_bytes(b"sensitive-data" * 64)
    assert pk._secure_delete(f) is True   # verifiably gone
    assert not f.exists()


def test_secure_delete_reports_false_when_file_cannot_be_removed(tmp_path, monkeypatch):
    """SEC wrong-success-on-error: a best-effort secure delete that cannot actually remove the file
    (held open / read-only / ACL) must return False — it must NOT swallow the error and imply success.
    An anti-forensic control has to be able to tell the caller the secret is still on disk."""
    import pathlib

    f = tmp_path / "secret.bin"
    f.write_bytes(b"sensitive-data" * 64)

    def _boom(*_a, **_k):
        raise PermissionError("held open")

    # Both the primary os.remove and the fallback path.unlink fail -> file survives.
    monkeypatch.setattr(pk.os, "remove", _boom)
    monkeypatch.setattr(pathlib.Path, "unlink", _boom)

    assert pk._secure_delete(f) is False   # was None (falsely swallowed) before the fix
    assert f.exists()                      # the file genuinely remains on disk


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
    """Between looking at the file and opening it, the name is made to reach other content.
    What gets opened is then not what was looked at, and it must not be overwritten."""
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
    """The wipe used to build the container path on its own. It has to be the store's."""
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
    """SEC wrong-success-on-error: if a targeted secret cannot actually be destroyed (held open /
    read-only / ACL), trigger_duress_wipe must return False and check_access must NOT announce a
    'secure wipe'. Previously it flagged wiped=True unconditionally, so the owner was told their
    secrets were destroyed while recoverable ciphertext was still on disk."""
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

    # Direct: the wipe of the still-locked vault must be reported as a failure, not a success.
    assert pk.trigger_duress_wipe() is False
    assert data.exists(), "the vault ciphertext could not be deleted (as set up)"


def test_check_access_does_not_report_wipe_that_did_not_happen(temp_gate, tmp_path, monkeypatch):
    """End-to-end repro of the finding: drive the failed-attempt threshold with a secret that cannot
    be deleted. check_access must not return 'secure wipe triggered' (nor set wipe_triggered) while the
    ciphertext is still on disk."""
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
    """Regression: a key-only gate left at the DEFAULT 'both' policy (i.e. --create-physical-key
    with no admin password) must PAUSE for the operator to insert the USB — it must not burn all
    _MAX_TRIES instantly (which trips the persistent lockout and any opt-in duress self-wipe on a
    perfectly normal boot where the key just isn't plugged in yet)."""
    import builtins
    from src.security import access_gate as ag

    pk.create_physical_key(tmp_path)  # key-only gate; policy stays the default 'both'
    assert pk.get_policy() == "both" and not pk.has_admin_password() and pk.has_physical_key()

    monkeypatch.setattr(pk, "key_present", lambda drives=None: False)  # USB not inserted
    calls = {"input": 0, "check": 0}
    real_check = pk.check_access
    monkeypatch.setattr(pk, "check_access",
                        lambda *a, **k: (calls.__setitem__("check", calls["check"] + 1), real_check(*a, **k))[1])

    def fake_input(*_a):
        calls["input"] += 1
        raise EOFError  # operator cancels instead of inserting

    monkeypatch.setattr(builtins, "input", fake_input)

    ok, pw = ag._unlock_console()
    assert ok is False and pw is None
    assert calls["input"] == 1, "must block for key insertion, not auto-fire attempts"
    assert calls["check"] == 0, "no unlock attempt should be recorded before the operator acts"
    assert int(pk.load_config().get("failed_attempts", 0)) == 0, "no spurious lockout/duress on a normal boot"
