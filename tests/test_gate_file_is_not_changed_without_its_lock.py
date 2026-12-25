"""A change of the gate file that cannot take the lock separate processes share is not made as
if it had. The gate tries again for a while and then fails with the reason, and the file is
as it was."""
from __future__ import annotations

import pytest

from src.security import file_lock, win_acl
from src.security import physical_key as pk


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    monkeypatch.setattr(pk, "_N", 2 ** 4)
    monkeypatch.setattr(file_lock, "_REQUIRED_WAIT_SECS", 0.3)
    return tmp_path / "access_gate.json"


def lock_cannot_be_made(gate):
    lock = gate.with_suffix(".lock")
    lock.unlink(missing_ok=True)
    lock.mkdir()   # a folder where the lock file should be


def test_a_gate_change_without_the_lock_is_not_written(gate):
    pk.set_admin_password("the first password")
    before = gate.read_bytes()
    lock_cannot_be_made(gate)

    with pytest.raises(file_lock.LockNotHeld) as refused:
        pk.set_admin_password("a second password")

    assert gate.read_bytes() == before
    assert refused.value.path == gate.with_suffix(".lock")
    assert str(gate.parent) not in str(refused.value)


def test_clearing_a_wipe_mark_without_the_lock_does_not_happen(gate):
    pk.save_config({"version": 1, "wiped": {"at": 1.0, "after_failures": 10}})
    lock_cannot_be_made(gate)

    with pytest.raises(file_lock.LockNotHeld):
        pk.clear_wiped()

    assert gate.exists()


def test_an_answer_that_cannot_be_counted_is_refused_with_the_reason(gate):
    pk.set_admin_password("the password")
    lock_cannot_be_made(gate)

    granted, why = pk.check_access(password="the password", drives=[])

    assert granted is False
    assert why == ("access denied: the gate's settings are in use by another program; "
                   "try again in a moment")
    assert str(gate.parent) not in why and "lock" not in why


def test_a_lock_that_comes_free_while_waiting_is_taken(gate, monkeypatch):
    monkeypatch.setattr(file_lock, "_REQUIRED_WAIT_SECS", 5)
    tries = []
    real = file_lock._take

    def busy_twice(path):
        tries.append(path)
        if len(tries) < 3:
            raise OSError(36, "Resource deadlock avoided")
        return real(path)
    monkeypatch.setattr(file_lock, "_take", busy_twice)

    pk.set_admin_password("a password")

    assert len(tries) == 3 and pk.is_configured()


def test_other_users_of_the_lock_still_run_without_it(tmp_path):
    lock = tmp_path / "trail.lock"
    lock.mkdir()

    with file_lock.advisory_lock(lock) as held:
        assert held is False
