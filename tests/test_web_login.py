from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from flask import session

from src.security import file_lock, web_auth, web_lockout
from tests.test_web_password_asks_for_the_current_one import NEW, PASS, Rig, failures

HERE = "127.0.0.1"


@pytest.fixture
def desk(data_root, tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_PASS", PASS)
    monkeypatch.setenv("CC_WEB_USER", "admin")
    rig = Rig(data_root)
    rig.login = rig.app.extensions["cc_web_login"]
    return rig


def act(desk, password=PASS, *, peer=HERE, generation=None, barrier=None, **changes):
    with desk.app.test_request_context("/", environ_base={"REMOTE_ADDR": peer}):
        session.update(user="admin", authenticated=True, csrf="first",
                       cred_gen=generation or desk.creds.generation)
        if barrier:
            barrier.wait()
        return desk.login.change(password, **changes)


def test_only_live_local_proof_counts(desk):
    assert act(desk, peer="192.0.2.1").state == "not_here"
    assert act(desk, generation="old").state == "stale"
    assert act(desk, "").state == "missing"
    assert failures() == 0
    assert act(desk, "incorrect").state == "wrong"
    assert failures() == 1
    assert act(desk, new="short").state == "short"
    assert failures() == 0
    for _ in range(5):
        web_lockout.take_attempt(HERE)
    refused = act(desk, new=NEW)
    assert refused.state == "locked" and refused.remaining_secs > 0


@pytest.mark.parametrize("saved", [True, False])
def test_clear_rotates_even_without_saved_record(desk, saved):
    if saved:
        web_auth.save_web_password("admin", PASS)
    before = desk.creds.generation
    assert desk.login.facts().saved is saved
    outcome = act(desk, reset=True)
    assert outcome.state == "cleared" and outcome.removed is saved
    assert not desk.login.facts().saved and before != desk.creds.generation
    assert desk.creds.verify("admin", PASS)


def test_two_changes_reviewed_together_only_one_proves(desk):
    barrier = Barrier(2)
    with ThreadPoolExecutor(2) as pool:
        replies = [pool.submit(act, desk, new=NEW, barrier=barrier, reset=reset)
                   for reset in (True, False)]
        states = sorted(f.result().state for f in replies)
    assert states in (["changed", "stale"], ["cleared", "stale"])
    assert failures() == 0


@pytest.mark.parametrize("reset", [True, False])
def test_write_failure_keeps_every_session(desk, monkeypatch, reset):
    before = desk.creds.generation

    def fail(*args):
        raise OSError(NEW)

    monkeypatch.setattr(web_auth, "clear_and_rotate" if reset else "apply_web_password", fail)
    reply = act(desk, new=NEW, reset=reset)
    assert reply.state == "not_saved" and NEW not in repr(reply)
    assert before == desk.creds.generation and desk.unchanged()


@pytest.mark.parametrize("held", ["take_attempt", "_give_back"])
def test_count_unavailable_before_or_after_proof(desk, monkeypatch, tmp_path, held, caplog):
    def fail(*args):
        raise file_lock.NotReplaced(tmp_path / "held", OSError("held"))

    monkeypatch.setattr(web_lockout, held, fail)
    if held == "take_attempt":
        monkeypatch.setattr(desk.creds, "verify", lambda *_: pytest.fail("checked password"))
        assert act(desk, new=NEW).state == "not_counted" and failures() == 0
    else:
        assert act(desk, new=NEW).state == "changed" and failures() == 1
        assert "could not be reset" in caplog.text
