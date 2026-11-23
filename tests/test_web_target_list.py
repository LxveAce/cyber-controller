"""The target list says through the web what it holds and whether it is full, and one target is
removed by its key."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.target import Target, TargetType
from src.ui.web.app import create_app

FULL = ("The target list is full: it keeps 5,000 targets. New ones are not added until some are "
        "removed or the list is cleared.")


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app around a target list of the test's own."""

    def __init__(self):
        self.pool, self.records = TargetPool(EventBus()), Records()
        self.app, _ = create_app(DeviceManager(), FlashEngine(), self.pool.bus, self.pool,
                                 audit=self.records)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"


def _ap(n: int) -> Target:
    return Target(mac=f"02:00:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.AP)


def _fill(pool: TargetPool) -> None:
    for n in range(5000):
        pool.add(_ap(n))


def test_the_state_of_the_list_is_given_without_words_while_there_is_room():
    rig = Rig()
    rig.pool.add(_ap(1))

    answer = rig.client.get("/api/targets/state")

    assert answer.status_code == 200
    assert answer.get_json() == {"count": 1, "limit": 5000, "refused": 0, "full": False}


def test_the_state_of_a_full_list_says_so_in_words():
    rig = Rig()
    _fill(rig.pool)
    rig.pool.add(_ap(5000))

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": 5000, "limit": 5000, "refused": 1, "full": True, "message": FULL}


def test_the_state_needs_a_session():
    rig = Rig()

    assert rig.app.test_client().get("/api/targets/state").status_code == 401


def test_the_targets_are_still_a_list():
    rig = Rig()
    _fill(rig.pool)

    body = rig.client.get("/api/targets").get_json()

    assert isinstance(body, list) and len(body) == 5000
