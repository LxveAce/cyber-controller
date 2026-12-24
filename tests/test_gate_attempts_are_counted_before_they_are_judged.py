"""An answer to the gate takes its attempt before its secret is checked. Answers sent together
cannot all pass the cooldown test while the first of them is still being judged."""
from __future__ import annotations

import threading
import time

import pytest

from src.security import physical_key as pk
from tests.support.gate_home import GateHome

ANSWERS = 20


@pytest.fixture
def home(tmp_path, monkeypatch):
    made = GateHome.make(tmp_path, monkeypatch)
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 5)
    made.with_password("the owner's password")
    return made


def test_parallel_wrong_answers_are_held_to_the_limit(home, monkeypatch):
    judged = []
    real = pk._evaluate_policy

    def slow(*args, **kwargs):
        judged.append(1)
        time.sleep(0.3)     # as long as a real derivation of the secret takes, and more
        return real(*args, **kwargs)
    monkeypatch.setattr(pk, "_evaluate_policy", slow)

    start = threading.Barrier(ANSWERS)
    answers = []

    def answer():
        start.wait()
        answers.append(pk.check_access(password="a wrong guess", drives=home.drives,
                                       allow_wipe=False))
    threads = [threading.Thread(target=answer) for _ in range(ANSWERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert len(answers) == ANSWERS and not any(granted for granted, _why in answers)
    assert len(judged) == pk._LOCKOUT_AFTER, "more answers were judged than the limit allows"
    refused = [why for _granted, why in answers if why.startswith("locked:")]
    assert len(refused) == ANSWERS - pk._LOCKOUT_AFTER
    status = pk.lockout_status()
    assert status["failed_attempts"] == pk._LOCKOUT_AFTER and status["locked"] is True


def test_a_right_answer_still_opens_and_starts_the_count_again(home):
    pk.check_access(password="a wrong guess", drives=home.drives)

    assert pk.check_access(password="the owner's password", drives=home.drives)[0] is True
    assert pk.lockout_status()["failed_attempts"] == 0


def test_an_answer_that_fails_on_the_way_keeps_its_attempt(home, monkeypatch):
    def breaks(*_args, **_kwargs):
        raise RuntimeError("the drive went away")
    monkeypatch.setattr(pk, "_evaluate_policy", breaks)

    with pytest.raises(RuntimeError):
        pk.check_access(password="a wrong guess", drives=home.drives)

    assert pk.lockout_status()["failed_attempts"] == 1


def test_a_wrong_answer_counts_once(home):
    pk.check_access(password="a wrong guess", drives=home.drives)

    assert pk.lockout_status()["failed_attempts"] == 1
