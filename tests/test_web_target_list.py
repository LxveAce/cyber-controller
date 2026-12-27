"""The target list says through the web what it holds and whether it is full, and one target is
removed by its key."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import cross_comm
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.target import Target, TargetType
from src.ui.web.app import create_app

LIMIT = 3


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


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", LIMIT)


def _fill(pool: TargetPool) -> None:
    for n in range(LIMIT):
        pool.add(_ap(n))


def test_the_state_of_the_list_is_given():
    rig = Rig()
    rig.pool.add(_ap(1))

    answer = rig.client.get("/api/targets/state")

    assert answer.status_code == 200
    assert answer.get_json() == {"count": 1, "limit": 5000, "dropped": 0, "full": False,
                                 "removed_since_cleared": False}


def test_a_full_list_gives_no_words_until_a_target_went(small):
    rig = Rig()
    _fill(rig.pool)

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
        "removed_since_cleared": False}


def test_the_state_says_in_words_how_many_went(small):
    rig = Rig()
    _fill(rig.pool)
    rig.pool.add(_ap(LIMIT))
    rig.pool.add(_ap(LIMIT + 1))

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT, "limit": LIMIT, "dropped": 2, "full": True,
        "removed_since_cleared": False,
        "message": f"The list holds the {LIMIT} targets seen most recently. 2 seen longer ago "
                   "have gone from the list since it was last cleared."}


TOKEN = {"X-CSRF-Token": "tok"}


def test_a_full_list_says_one_has_gone_when_one_went(small):
    rig = Rig()
    _fill(rig.pool)
    rig.pool.add(_ap(LIMIT))

    assert rig.client.get("/api/targets/state").get_json()["message"] == (
        f"The list holds the {LIMIT} targets seen most recently. 1 seen longer ago has gone from "
        "the list since it was last cleared.")


def _went_then_removed(rig, went: int, removed: int) -> None:
    _fill(rig.pool)
    for n in range(went):
        rig.pool.add(_ap(LIMIT + n))
    for target in rig.pool.all()[:removed]:
        assert rig.client.delete(f"/api/targets/{target.key}", headers=TOKEN).status_code == 200


def test_after_a_remove_the_list_says_how_many_went_while_it_was_full(small):
    rig = Rig()
    _went_then_removed(rig, went=2, removed=1)

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT - 1, "limit": LIMIT, "dropped": 2, "full": False,
        "removed_since_cleared": True,
        "message": "Since the list was last cleared, 2 targets seen longer ago went from it "
                   "while it was full."}


def test_after_a_remove_the_list_says_one_target_went_when_one_went(small):
    rig = Rig()
    _went_then_removed(rig, went=1, removed=2)

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT - 2, "limit": LIMIT, "dropped": 1, "full": False,
        "removed_since_cleared": True,
        "message": "Since the list was last cleared, 1 target seen longer ago went from it while "
                   "it was full."}


@pytest.mark.parametrize("which", [0, LIMIT // 2, -1], ids=["oldest", "middle", "newest"])
def test_a_list_full_again_after_a_remove_says_only_how_many_went(small, which):
    rig = Rig()
    _fill(rig.pool)
    rig.pool.add(_ap(LIMIT))
    removed = rig.pool.all()[which]
    assert rig.client.delete(f"/api/targets/{removed.key}", headers=TOKEN).status_code == 200
    rig.pool.add(_ap(100))

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT, "limit": LIMIT, "dropped": 1, "full": True,
        "removed_since_cleared": True,
        "message": "Since the list was last cleared, 1 target seen longer ago went from it while "
                   "it was full."}


def test_a_remove_of_a_key_the_list_does_not_hold_leaves_its_words(small):
    rig = Rig()
    _fill(rig.pool)
    rig.pool.add(_ap(LIMIT))

    assert rig.client.delete(f"/api/targets/{_ap(500).key}", headers=TOKEN).status_code == 404

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT, "limit": LIMIT, "dropped": 1, "full": True,
        "removed_since_cleared": False,
        "message": f"The list holds the {LIMIT} targets seen most recently. 1 seen longer ago "
                   "has gone from the list since it was last cleared."}


def test_the_state_needs_a_session():
    rig = Rig()

    assert rig.app.test_client().get("/api/targets/state").status_code == 401


def test_one_target_is_removed_by_its_key_and_recorded():
    rig = Rig()
    for n in range(3):
        rig.pool.add(_ap(n))

    answer = rig.client.delete(f"/api/targets/{_ap(1).key}", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"removed": _ap(1).key})
    assert [t.key for t in rig.pool.all()] == [_ap(0).key, _ap(2).key]
    assert rig.records.made == [("target_removed", {"user": "admin", "key": _ap(1).key})]


def test_a_key_the_list_does_not_hold_is_404_with_words():
    rig = Rig()
    rig.pool.add(_ap(0))

    answer = rig.client.delete(f"/api/targets/{_ap(5).key}", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (
        404, {"error": f"There is no target {_ap(5).key}."})
    assert rig.pool.count == 1
    assert rig.records.made == []


def test_a_removal_needs_the_request_token():
    rig = Rig()
    rig.pool.add(_ap(0))

    answer = rig.client.delete(f"/api/targets/{_ap(0).key}")

    assert answer.status_code == 403
    assert rig.pool.count == 1
    assert rig.records.made == []


def test_a_removal_needs_a_session():
    rig = Rig()
    rig.pool.add(_ap(0))

    answer = rig.app.test_client().delete(f"/api/targets/{_ap(0).key}", headers=TOKEN)

    assert answer.status_code == 401
    assert rig.pool.count == 1


def test_a_key_in_another_case_removes_the_target_the_list_holds():
    rig = Rig()
    rig.pool.add(Target(mac="02:aa:bb:cc:dd:ee", target_type=TargetType.BLE))

    answer = rig.client.delete("/api/targets/ble:02:AA:BB:CC:DD:EE", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"removed": "ble:02:aa:bb:cc:dd:ee"})
    assert rig.pool.count == 0
    assert rig.records.made == [("target_removed", {"user": "admin",
                                                    "key": "ble:02:aa:bb:cc:dd:ee"})]


def test_a_key_with_a_slash_in_it_is_removed():
    rig = Rig()
    rig.pool.add(Target(mac="idx:/dev/ttyUSB0:3", target_type=TargetType.AP))

    answer = rig.client.delete("/api/targets/ap:idx:/dev/ttyUSB0:3", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"removed": "ap:idx:/dev/ttyUSB0:3"})
    assert rig.pool.count == 0


@pytest.mark.parametrize("removed", [0, 1])
def test_after_a_clear_the_state_has_no_words(small, removed):
    rig = Rig()
    _went_then_removed(rig, went=1, removed=removed)

    rig.client.post("/api/targets/clear", headers=TOKEN)
    rig.pool.add(_ap(0))

    assert rig.client.get("/api/targets/state").get_json() == {
        "count": 1, "limit": LIMIT, "dropped": 0, "full": False,
        "removed_since_cleared": False}


def test_a_removal_from_a_full_list_makes_room_for_the_next_target(small):
    rig = Rig()
    _fill(rig.pool)

    rig.client.delete(f"/api/targets/{_ap(1).key}", headers=TOKEN)
    rig.pool.add(_ap(LIMIT))

    assert [t.key for t in rig.pool.all()] == [_ap(0).key, _ap(2).key, _ap(LIMIT).key]
    assert rig.client.get("/api/targets/state").get_json() == {
        "count": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
        "removed_since_cleared": True}


def test_the_targets_are_still_a_list(small):
    rig = Rig()
    _fill(rig.pool)

    body = rig.client.get("/api/targets").get_json()

    assert isinstance(body, list) and len(body) == LIMIT


def test_hunt_snapshot_carries_the_open_decision():
    rig = Rig()
    for index, label in enumerate(("OPEN", "None", "[ESS]", "[WPS][ESS]", "[WEP][ESS]", "?")):
        rig.pool.add(Target(f"10:20:30:40:50:{index:02x}", TargetType.AP, encryption=label))
    rows = rig.client.get("/api/targets").get_json()
    assert {r["encryption"]: r["is_open"] for r in rows} == {
        "OPEN": True, "None": True, "[ESS]": True, "[WPS][ESS]": True,
        "[WEP][ESS]": False, "?": False,
    }
