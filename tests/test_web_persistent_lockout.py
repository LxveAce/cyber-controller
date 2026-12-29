"""The web login counts its own failed sign-ins, in a file that survives a restart, and that
count is not the access gate's: neither locks the other."""
from __future__ import annotations

import base64

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import physical_key as pk
from src.security import web_lockout
from src.ui.web.app import create_app


@pytest.fixture
def state(tmp_path, monkeypatch):
    """The folder the gate's settings and the web login's count are kept in."""
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    return tmp_path


def server():
    """A web server started now. A second call is the server after a restart."""
    bus = EventBus()
    app, _sio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
    app.config.update(TESTING=True)
    return app.test_client()


def signing_in(password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


def test_wrong_web_passwords_lock_the_web_login_and_a_restart_does_not_clear_it(state):
    client = server()
    for _ in range(pk._LOCKOUT_AFTER):
        assert client.get("/", headers=signing_in("wrong")).status_code == 401

    locked = client.get("/", headers=signing_in("test-pass-123"))
    assert locked.status_code == 429 and b"Locked" in locked.data

    after_a_restart = server().get("/", headers=signing_in("test-pass-123"))
    assert after_a_restart.status_code == 429 and b"Locked" in after_a_restart.data
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == pk._LOCKOUT_AFTER


def test_wrong_web_passwords_do_not_lock_the_gate(state):
    pk.set_admin_password("the gate's password")
    client = server()
    for _ in range(pk._LOCKOUT_AFTER + 2):
        client.get("/", headers=signing_in("wrong"))

    assert pk.lockout_status() == {"failed_attempts": 0, "locked": False, "remaining_secs": 0}
    assert pk.check_access(password="the gate's password", drives=[])[0] is True


def test_wrong_passwords_at_the_gate_do_not_lock_the_web_login(state):
    pk.set_admin_password("the gate's password")
    for _ in range(pk._LOCKOUT_AFTER + 2):
        pk.check_access(password="wrong", drives=[])
    assert pk.lockout_status()["locked"] is True

    client = server()
    answer = client.get("/", headers=signing_in("test-pass-123"))

    assert answer.status_code == 423 and b"The access gate is locked" in answer.data
    assert client.get("/api/version").status_code == 200, "the web sign-in was not taken"
    assert pk.lockout_status()["locked"] is True, "a web sign-in reset the gate's count"


def test_a_web_sign_in_starts_the_web_count_again(state):
    client = server()
    for _ in range(2):
        assert client.get("/", headers=signing_in("wrong")).status_code == 401
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == 2

    assert client.get("/", headers=signing_in("test-pass-123")).status_code == 302

    assert web_lockout.status("127.0.0.1")["failed_attempts"] == 0


def test_a_request_that_presents_no_password_is_not_counted(state):
    client = server()
    for _ in range(pk._LOCKOUT_AFTER + 2):
        assert client.get("/").status_code == 401

    assert web_lockout.status("127.0.0.1")["failed_attempts"] == 0
    assert not (state / "web_lockout.json").exists()


def test_a_web_lockout_dated_in_the_future_lasts_one_cooldown(state, monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(pk, "_now", lambda: now + 365 * 86400)
    for _ in range(pk._LOCKOUT_AFTER):
        web_lockout.take_attempt("127.0.0.1")

    monkeypatch.setattr(pk, "_now", lambda: now)        # the clock went back a year
    assert web_lockout.status("127.0.0.1")["remaining_secs"] == pk._LOCKOUT_BASE_SECS

    monkeypatch.setattr(pk, "_now", lambda: now + pk._LOCKOUT_BASE_SECS + 1)
    assert web_lockout.status("127.0.0.1")["locked"] is False


HERE = "127.0.0.1"


def kept(count: str) -> bytes:
    return ('{"counts": {"this computer": %s}}' % count).encode()


@pytest.mark.parametrize("written", [
    b"{", b"[]", b'{"counts": []}',
    b'{"failed_attempts": 9, "last_failure_ts": 0}',
    b'{"clients": {"127.0.0.1": {"failed_attempts": 9, "last_failure_ts": 0}}}',
    b'{"counts": {"10.0.0.9": {"failed_attempts": 9, "last_failure_ts": 0}}}',
    kept('{"failed_attempts": "9", "last_failure_ts": 0}'),
    kept('{"failed_attempts": true, "last_failure_ts": 0}'),
    kept('{"failed_attempts": 1000001, "last_failure_ts": 0}'),
    kept('{"failed_attempts": -1, "last_failure_ts": 0}'),
    kept('{"failed_attempts": 9, "last_failure_ts": -1}'),
    kept('{"failed_attempts": 9, "last_failure_ts": 0}') + b" " * 40000],
    ids=["not JSON", "a list", "a table that is a list", "the one count of an older version",
         "the table by address of an older version", "a count of an address never known",
         "a count that is text", "a count that is true", "a count beyond the limit",
         "a count below zero", "a time before time", "a file too large"])
def test_a_count_file_that_is_not_one_reads_as_no_failures_and_is_replaced(state, written):
    (state / "web_lockout.json").write_bytes(written)

    assert web_lockout.status(HERE) == {"failed_attempts": 0, "locked": False,
                                        "remaining_secs": 0, "shared": False}

    web_lockout.take_attempt(HERE)
    assert web_lockout.status(HERE)["failed_attempts"] == 1


def test_the_web_count_stops_at_its_limit(state):
    (state / "web_lockout.json").write_bytes(
        kept('{"failed_attempts": %d, "last_failure_ts": %d}' % (pk._MAX_COUNTER, pk._now())))

    web_lockout.take_attempt(HERE)

    assert web_lockout.status(HERE)["failed_attempts"] == pk._MAX_COUNTER
