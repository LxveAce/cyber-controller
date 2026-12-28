"""A field that could never have been taken is refused before the gate is asked, so a mistake in
it beside an old password is no attempt at the gate."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.security import physical_key as pk
from src.ui.web.app import _MAX_LABEL_LEN
from tests.test_web_gate_api import counters, unlocked
from tests.test_web_gate_api import home as home
from tests.test_web_gate_api import rig as rig

FAILED = "access_gate_attempt_failed"
UNUSABLE = {
    "an unknown policy": ("/api/gate/policy", {"policy": "nonsense"}, 400),
    "no policy": ("/api/gate/policy", {}, 400),
    "one wrong secret": ("/api/gate/duress", {"threshold": "1", "again": "1"}, 400),
    "two wrong secrets": ("/api/gate/duress", {"threshold": "2", "again": "2"}, 400),
    "more wrong secrets than the wipe takes": (
        "/api/gate/duress", {"threshold": "101", "again": "101"}, 400),
    "a password that is too long": (
        "/api/gate/password", {"new": "x" * (pk._MAX_PASSWORD_CHARS + 1)}, 409),
    "a password that cannot be stored": ("/api/gate/password", {"new": "\ud800"}, 409),
    "a label that is too long": (
        "/api/nodes/provision", {"node_id": 5, "label": "x" * (_MAX_LABEL_LEN + 1)}, 400),
    "a pairing label that is no text": ("/api/nodes/pair", {"node_id": 5, "label": 7}, 400),
    "a rotate that is no boolean": ("/api/nodes/pair", {"node_id": 5, "rotate": "yes"}, 400),
    "no gateway port": ("/api/nodes/attach", {"node_id": 5}, 400),
}
USABLE = {
    "policy": ("/api/gate/policy", {"policy": "password"}),
    "a policy that needs a key the gate lacks": ("/api/gate/policy", {"policy": "key"}),
    "duress": ("/api/gate/duress", {"threshold": "5", "again": "5"}),
    "password": ("/api/gate/password", {"new": "p-new"}),
    "provision": ("/api/nodes/provision", {"node_id": 5, "role": "host", "label": "relay"}),
    "a role that does not exist": ("/api/nodes/provision", {"node_id": 5, "role": "nobody"}),
    "pair": ("/api/nodes/pair", {"node_id": 5, "label": "relay", "rotate": True}),
    "attach": ("/api/nodes/attach", {"node_id": 5, "gateway_port": "USB-A"}),
    "status": ("/api/nodes/status", {"node_id": 5}),
    "rotate": ("/api/nodes/rotate", {"node_id": 5}),
    "deprovision": ("/api/nodes/deprovision", {"node_id": 5}),
    "detach": ("/api/nodes/detach", {"node_id": 5}),
}


@pytest.fixture
def gated(home, rig):
    unlocked(home, home.with_password("p0"))
    return rig


@pytest.mark.parametrize("path, body, status", UNUSABLE.values(), ids=UNUSABLE)
def test_an_unusable_field_is_refused_in_the_same_words_and_counts_nothing(
        home, gated, path, body, status):
    wrong = gated.post(path, {**body, "current": "not the password"})

    assert counters(home) == (0, 0) and FAILED not in gated.audited()
    right = gated.post(path, {**body, "current": "p0"})
    assert (wrong.status_code, wrong.get_json()) == (right.status_code, right.get_json())
    assert right.status_code == status


@pytest.mark.parametrize("path, body, status", UNUSABLE.values(), ids=UNUSABLE)
def test_five_field_mistakes_do_not_lock_the_gate(gated, monkeypatch, path, body, status):
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 5)
    for _ in range(5):
        gated.post(path, {**body, "current": "not the password"})

    answer = gated.post("/api/gate/policy", {"policy": "password", "current": "p0"})

    assert answer.status_code == 200, answer.get_json()
    assert pk.get_policy() == "password"


@pytest.mark.parametrize("path, body", USABLE.values(), ids=USABLE)
def test_a_wrong_answer_beside_fields_that_could_be_taken_is_one_attempt(home, gated, path, body):
    answer = gated.post(path, {**body, "current": "not the password"})

    assert answer.status_code == 403 and answer.get_json()["error"] == "not_proved"
    assert counters(home) == (1, 0) and gated.audited() == [FAILED]
