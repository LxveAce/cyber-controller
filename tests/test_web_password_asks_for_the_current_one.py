"""An open session alone mustn't authorize a password change or reset. Reject remote requests
first, then enforce lockout and count wrong passwords as failed sign-ins. Passwords are
fictitious and the counter stays in the test folder."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.security import web_auth, web_lockout  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402

CSRF = "tok"
PASS = "test-pass-123"
NEW = "a-new-pass-456"
NOT_TYPED = "Type the current web login password to change it. Nothing was changed."
WRONG = "That is not the current web login password. Nothing was changed."
NOT_HERE = ("The web login password is changed only at this computer: in the app's own window, "
            "or in a browser on it. Nothing was changed.")
CHANGES = {"set": {"new_password": NEW, "username": "admin"}, "forget": {"reset": True}}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, data_root, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASS)


class Records:
    """An activity log that keeps what it is given."""

    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, details))

    def record_repeat(self, action, details, source=None):
        self.made.append((action, details))


class Rig:
    def __init__(self, tmp_path):
        self.saved = tmp_path / "web_auth.json"
        self.records = Records()
        self.app, _socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                         audit=self.records)
        self.creds = self.app.extensions["cc_web_credentials"]
        self.client = self.sign_in()

    def sign_in(self, address="127.0.0.1"):
        client = self.app.test_client()
        client.environ_base["REMOTE_ADDR"] = address
        with client.session_transaction() as sess:
            sess.update(authenticated=True, user="admin", csrf=CSRF,
                        cred_gen=self.creds.generation)
        return client

    def change(self, body, client=None):
        return (client or self.client).post("/api/web-password", json=body,
                                            headers={"X-CSRF-Token": CSRF})

    def unchanged(self) -> bool:
        return self.creds.verify("admin", PASS) and not self.saved.exists()

    def refusals(self) -> list:
        return [details for action, details in self.records.made
                if action == "web_password_refused"]


@pytest.fixture
def rig(data_root):
    return Rig(data_root)


def failures() -> int:
    return web_lockout.status("127.0.0.1")["failed_attempts"]


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("typed", [{}, {"current_password": ""}, {"current_password": None},
                                   {"current_password": 7}],
                         ids=["absent", "empty", "null", "not text"])
def test_a_change_without_the_current_password_is_refused_and_counts_nothing(rig, change, typed):
    generation = rig.creds.generation

    answer = rig.change({**CHANGES[change], **typed})

    assert (answer.status_code, answer.get_json()) == (403, {"error": NOT_TYPED})
    assert rig.unchanged() and rig.creds.generation == generation
    assert failures() == 0 and rig.refusals() == []


@pytest.mark.parametrize("change", CHANGES)
def test_a_wrong_current_password_is_refused_and_counted_as_a_failed_sign_in(rig, change):
    other, generation = rig.sign_in(), rig.creds.generation

    answer = rig.change({**CHANGES[change], "current_password": "not-the-password"})

    assert (answer.status_code, answer.get_json()) == (403, {"error": WRONG})
    assert rig.unchanged() and rig.creds.generation == generation
    assert other.get("/api/health").status_code == 200, "another session was signed out"
    assert failures() == 1
    (recorded,) = rig.refusals()
    assert (recorded["user"], recorded["why"]) == ("admin", "wrong")
    assert "not-the-password" not in repr(rig.records.made)


def test_the_new_password_is_not_taken_for_the_current_one(rig):
    answer = rig.change({"new_password": NEW, "username": "admin", "current_password": NEW})

    assert answer.status_code == 403 and rig.unchanged()


def test_the_current_password_sets_a_new_one_and_starts_the_count_again(rig):
    web_lockout.take_attempt("127.0.0.1")

    answer = rig.change({**CHANGES["set"], "current_password": PASS})

    assert answer.status_code == 200, answer.get_json()
    assert rig.creds.verify("admin", NEW) and not rig.creds.verify("admin", PASS)
    assert failures() == 0 and rig.refusals() == []
    assert NEW not in repr(rig.records.made) and PASS not in repr(rig.records.made)

    again = rig.change({"new_password": "a-third-pass-789", "current_password": PASS})
    assert (again.status_code, again.get_json()) == (403, {"error": WRONG})
    assert rig.creds.verify("admin", NEW)


def test_the_current_password_forgets_the_saved_one(rig):
    web_auth.save_web_password("admin", PASS)
    assert rig.saved.exists()

    assert rig.change({"reset": True, "current_password": "not-the-password"}).status_code == 403
    assert rig.saved.exists()

    answer = rig.change({"reset": True, "current_password": PASS})

    assert answer.status_code == 200 and answer.get_json()["removed"] is True
    assert not rig.saved.exists()


@pytest.mark.parametrize("change", CHANGES)
def test_a_locked_sign_in_refuses_the_change_even_with_the_current_password(rig, change):
    for _ in range(50):
        if web_lockout.status("127.0.0.1")["locked"]:
            break
        web_lockout.take_attempt("127.0.0.1")
    locked = web_lockout.status("127.0.0.1")
    assert locked["locked"], "the web sign-in did not lock"

    answer = rig.change({**CHANGES[change], "current_password": PASS})

    assert answer.status_code == 429
    words = answer.get_json()["error"]
    assert words.startswith("The web sign-in is locked after too many failed attempts. Try again in ")
    assert words.endswith("s. Nothing was changed.")
    assert rig.unchanged() and failures() == locked["failed_attempts"]
    (recorded,) = rig.refusals()
    assert recorded["why"] == "locked" and isinstance(recorded["remaining"], int)


@pytest.mark.parametrize("typed", ["not-the-password", PASS], ids=["wrong", "right"])
def test_a_request_not_made_here_is_refused_before_the_password_is_looked_at(rig, typed):
    away = rig.sign_in("192.168.1.50")

    answer = rig.change({**CHANGES["set"], "current_password": typed}, client=away)

    assert (answer.status_code, answer.get_json()) == (403, {"error": NOT_HERE})
    assert rig.unchanged() and failures() == 0 and rig.refusals() == []


def test_sign_in_ended_while_waiting_for_the_change_is_not_counted(rig, monkeypatch):
    login = rig.app.extensions["cc_web_login"]
    change = login.change

    def after_rotation(*args, **kwargs):
        rig.creds.rotate_generation()
        return change(*args, **kwargs)

    monkeypatch.setattr(login, "change", after_rotation)
    answer = rig.change({**CHANGES["set"], "current_password": PASS})
    assert answer.status_code == 409
    assert rig.unchanged() and failures() == 0
