"""Wrong web passwords lock out the address they came from, and only that address. The owner
signing in from another address is never refused because someone else guessed."""
from __future__ import annotations

import base64

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import physical_key as pk
from src.security import web_lockout
from src.ui.web.app import create_app

GUESSER = "192.168.4.66"
OWNER = "192.168.4.10"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    return tmp_path


def server():
    bus = EventBus()
    app, _sio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
    app.config.update(TESTING=True)
    return app


def sign_in(app, address: str, password: str):
    client = app.test_client()
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    return client.get("/", headers={"Authorization": "Basic " + token},
                      environ_base={"REMOTE_ADDR": address})


def test_a_guesser_locked_out_does_not_lock_out_the_owner(state):
    app = server()
    for _ in range(pk._LOCKOUT_AFTER):
        assert sign_in(app, GUESSER, "wrong").status_code == 401

    assert sign_in(app, OWNER, "test-pass-123").status_code == 302
    refused = sign_in(app, GUESSER, "test-pass-123")
    assert refused.status_code == 429 and b"Locked" in refused.data
    assert web_lockout.status(GUESSER)["locked"] is True
    assert web_lockout.status(OWNER) == {"failed_attempts": 0, "locked": False,
                                         "remaining_secs": 0}


def test_the_owner_signing_in_does_not_clear_the_guessers_count(state):
    app = server()
    for _ in range(pk._LOCKOUT_AFTER):
        sign_in(app, GUESSER, "wrong")

    sign_in(app, OWNER, "test-pass-123")

    assert web_lockout.status(GUESSER)["failed_attempts"] == pk._LOCKOUT_AFTER


def test_an_address_lock_survives_a_restart(state):
    for _ in range(pk._LOCKOUT_AFTER):
        sign_in(server(), GUESSER, "wrong")

    assert sign_in(server(), GUESSER, "test-pass-123").status_code == 429
    assert sign_in(server(), OWNER, "test-pass-123").status_code == 302


def test_ipv6_addresses_of_one_network_share_a_count(state):
    for host in range(pk._LOCKOUT_AFTER):
        web_lockout.record_failure(f"2001:db8:1:2::{host + 1}")

    assert web_lockout.status("2001:db8:1:2::ffff")["locked"] is True
    assert web_lockout.status("2001:db8:1:3::1")["locked"] is False


def test_addresses_past_the_table_share_one_count(state, monkeypatch):
    monkeypatch.setattr(web_lockout, "_MAX_CLIENTS", 4)
    for n in range(4):
        for _ in range(pk._LOCKOUT_AFTER):
            web_lockout.record_failure(f"10.0.0.{n + 1}")

    for n in range(pk._LOCKOUT_AFTER):
        web_lockout.record_failure(f"10.0.1.{n + 1}")

    # Every address beyond the table is charged to the one shared count, so a guesser with
    # many addresses is held to the table's size times one address's allowance.
    assert web_lockout.status("10.0.2.1")["locked"] is True
    assert web_lockout.status("10.0.0.1")["locked"] is True


def test_counts_past_their_keeping_time_are_forgotten_and_make_room(state, monkeypatch):
    monkeypatch.setattr(web_lockout, "_MAX_CLIENTS", 2)
    now = 1_700_000_000.0
    monkeypatch.setattr(pk, "_now", lambda: now)
    web_lockout.record_failure("10.0.0.1")
    for _ in range(pk._LOCKOUT_AFTER):
        web_lockout.record_failure("10.0.0.2")

    monkeypatch.setattr(pk, "_now", lambda: now + web_lockout._RETAIN_SECS - 1)
    web_lockout.record_failure("10.0.0.3")
    assert web_lockout.status("10.0.0.4")["failed_attempts"] == 1, "the table was not full"

    monkeypatch.setattr(pk, "_now", lambda: now + web_lockout._RETAIN_SECS + 1)
    web_lockout.record_failure("10.0.0.5")

    assert web_lockout.status("10.0.0.5")["failed_attempts"] == 1
    assert web_lockout.status("10.0.0.2")["failed_attempts"] == 0
    assert web_lockout.status("10.0.0.1")["failed_attempts"] == 0
