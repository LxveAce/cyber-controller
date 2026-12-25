"""Wrong web passwords lock out the addresses that have not signed in before, together, and only
those. The owner signing in from an address that signed in before, or at this computer, is never
refused because someone else guessed. Each sign-in takes its attempt before the password is
checked, so sign-ins sent together cannot all pass the cooldown test."""
from __future__ import annotations

import base64
import threading
import time

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import physical_key as pk
from src.security import web_lockout
from src.ui.web.app import create_app

GUESSER = "192.168.4.66"
OWNER = "192.168.4.10"
PASS = "test-pass-123"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASS)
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


def test_a_guesser_locked_out_does_not_lock_out_a_known_owner(state):
    app = server()
    assert sign_in(app, OWNER, PASS).status_code == 302
    for _ in range(pk._LOCKOUT_AFTER):
        assert sign_in(app, GUESSER, "wrong").status_code == 401

    assert sign_in(app, OWNER, PASS).status_code == 302
    refused = sign_in(app, GUESSER, PASS)
    assert refused.status_code == 429 and b"Locked" in refused.data


def test_the_owner_at_this_computer_is_not_refused(state):
    app = server()
    for _ in range(pk._LOCKOUT_AFTER):
        sign_in(app, GUESSER, "wrong")

    assert sign_in(app, "127.0.0.1", PASS).status_code == 302


def test_a_new_address_refused_is_told_where_it_can_sign_in(state):
    app = server()
    for _ in range(pk._LOCKOUT_AFTER):
        sign_in(app, GUESSER, "wrong")

    refused = sign_in(app, "192.168.4.77", PASS)

    words = refused.get_data(as_text=True)
    assert refused.status_code == 429
    assert "a device that has signed in here before" in words
    assert "at this computer" in words


def test_the_owner_signing_in_does_not_clear_the_guessers_count(state):
    app = server()
    sign_in(app, OWNER, PASS)
    for _ in range(pk._LOCKOUT_AFTER):
        sign_in(app, GUESSER, "wrong")

    sign_in(app, OWNER, PASS)

    assert web_lockout.status(GUESSER)["failed_attempts"] == pk._LOCKOUT_AFTER


def test_a_lock_survives_a_restart(state):
    sign_in(server(), OWNER, PASS)
    for _ in range(pk._LOCKOUT_AFTER):
        sign_in(server(), GUESSER, "wrong")

    assert sign_in(server(), GUESSER, PASS).status_code == 429
    assert sign_in(server(), OWNER, PASS).status_code == 302


def test_parallel_wrong_sign_ins_are_held_to_the_limit(state):
    app = server()
    creds = app.extensions["cc_web_credentials"]
    checked = []
    real = creds.verify_generation

    def slow(*args, **kwargs):
        checked.append(1)
        time.sleep(0.3)     # as long as a real check of the password takes, and more
        return real(*args, **kwargs)
    creds.verify_generation = slow

    answers = []
    start = threading.Barrier(20)

    def answer():
        start.wait()
        answers.append(sign_in(app, GUESSER, "wrong").status_code)
    threads = [threading.Thread(target=answer) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert len(answers) == 20
    assert len(checked) == pk._LOCKOUT_AFTER, "more sign-ins were checked than the limit allows"
    assert web_lockout.status(GUESSER)["failed_attempts"] == pk._LOCKOUT_AFTER
