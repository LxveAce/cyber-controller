"""The BLE reports say through the web whether their list is full, and a person removes one report
or all of them."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core import target_ingest
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.protocols.marauder import MarauderProtocol
from src.ui.web.app import create_app

LIMIT = 3


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(target_ingest, "BLE_REPORTS_KEPT", LIMIT)


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class ScanInput:
    port = "SYNTHETIC_BLE"

    def on_line(self, callback):
        self.feed = callback


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app and hub, fed BLE reports by the test."""

    def __init__(self, ble_history=None):
        self.hub, self.records = CrossCommHub(DeviceManager()), Records()
        self.app, _ = create_app(self.hub.dm, FlashEngine(), self.hub.bus, self.hub.pool,
                                 audit=self.records, ble_history=ble_history)
        self.app.config["cc_hub"] = self.hub
        self.board = ScanInput()
        self.hub.ingestor.attach(self.board, MarauderProtocol())
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"

    def feed(self, count, start=0):
        for index in range(start, start + count):
            self.board.feed(f"-60 Device: Label {index}")


def test_the_reports_say_their_list_has_room():
    rig = Rig()
    rig.feed(2)

    body = rig.client.get("/api/ble-observations").get_json()

    assert [row["label"] for row in body.pop("observations")] == ["Label 0", "Label 1"]
    assert body == {"available": True, "kept": 2, "limit": 200, "dropped": 0, "full": False,
                    "removed_since_cleared": False}


def test_a_full_list_of_reports_gives_no_words_until_one_went(small):
    rig = Rig()
    rig.feed(LIMIT)

    body = rig.client.get("/api/ble-observations").get_json()

    assert len(body.pop("observations")) == LIMIT
    assert body == {"available": True, "kept": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
                    "removed_since_cleared": False}


def test_the_reports_say_in_words_how_many_went(small):
    rig = Rig()
    rig.feed(LIMIT + 2)

    body = rig.client.get("/api/ble-observations").get_json()

    assert [row["label"] for row in body.pop("observations")] == ["Label 2", "Label 3", "Label 4"]
    assert body == {"available": True, "kept": LIMIT, "limit": LIMIT, "dropped": 2, "full": True,
                    "removed_since_cleared": False,
                    "message": f"The list shows the {LIMIT} newest scan reports. 2 older ones "
                               "have gone from the list since it was last cleared."}


def _state(rig) -> dict:
    body = rig.client.get("/api/ble-observations").get_json()
    del body["observations"]
    return body


def _went_then_removed(rig, went: int, removed: int) -> None:
    rig.feed(LIMIT + went)
    for report in _ids(rig)[:removed]:
        assert rig.client.delete(f"/api/ble-observations/{report}",
                                 headers=TOKEN).status_code == 200


def test_a_full_list_of_reports_says_one_has_gone_when_one_went(small):
    rig = Rig()
    _went_then_removed(rig, went=1, removed=0)

    assert _state(rig)["message"] == (
        f"The list shows the {LIMIT} newest scan reports. 1 older one has gone from the list "
        "since it was last cleared.")


def test_after_a_remove_the_reports_say_how_many_went_while_the_list_was_full(small):
    rig = Rig()
    _went_then_removed(rig, went=2, removed=1)

    assert _state(rig) == {
        "available": True, "kept": LIMIT - 1, "limit": LIMIT, "dropped": 2, "full": False,
        "removed_since_cleared": True,
        "message": "Since the list was last cleared, 2 older scan reports went from it while it "
                   "was full."}


def test_after_a_remove_the_reports_say_one_went_when_one_went(small):
    rig = Rig()
    _went_then_removed(rig, went=1, removed=2)

    assert _state(rig) == {
        "available": True, "kept": LIMIT - 2, "limit": LIMIT, "dropped": 1, "full": False,
        "removed_since_cleared": True,
        "message": "Since the list was last cleared, 1 older scan report went from it while it "
                   "was full."}


@pytest.mark.parametrize("which", [0, LIMIT // 2, -1], ids=["oldest", "middle", "newest"])
def test_a_list_of_reports_full_again_after_a_remove_says_only_how_many_went(small, which):
    rig = Rig()
    rig.feed(LIMIT + 1)
    removed = _ids(rig)[which]
    assert rig.client.delete(f"/api/ble-observations/{removed}", headers=TOKEN).status_code == 200
    rig.feed(1, start=50)

    assert _state(rig) == {
        "available": True, "kept": LIMIT, "limit": LIMIT, "dropped": 1, "full": True,
        "removed_since_cleared": True,
        "message": "Since the list was last cleared, 1 older scan report went from it while it "
                   "was full."}


def test_a_remove_of_an_id_the_list_does_not_hold_leaves_its_words(small):
    rig = Rig()
    rig.feed(LIMIT + 1)

    assert rig.client.delete("/api/ble-observations/999", headers=TOKEN).status_code == 404

    assert _state(rig) == {
        "available": True, "kept": LIMIT, "limit": LIMIT, "dropped": 1, "full": True,
        "removed_since_cleared": False,
        "message": f"The list shows the {LIMIT} newest scan reports. 1 older one has gone from "
                   "the list since it was last cleared."}


@pytest.mark.parametrize("removed", [0, 1])
def test_after_a_clear_the_reports_have_no_words(small, removed):
    rig = Rig()
    _went_then_removed(rig, went=1, removed=removed)

    rig.client.post("/api/ble-observations/clear", headers=TOKEN)
    rig.feed(1, start=50)

    assert _state(rig) == {"available": True, "kept": 1, "limit": LIMIT, "dropped": 0,
                           "full": False, "removed_since_cleared": False}


class LandsBetween:
    """The ingestor's lock, with one report landing the first time it is let go after arming."""

    def __init__(self, rig):
        self.lock, self.rig, self.armed = threading.Lock(), rig, False

    def __enter__(self):
        return self.lock.__enter__()

    def __exit__(self, *exc):
        self.lock.__exit__(*exc)
        if self.armed:
            self.armed = False
            self.rig.feed(1, start=99)


def test_the_count_kept_is_the_number_of_reports_given_when_one_lands_between():
    rig = Rig()
    rig.feed(2)
    lock = rig.hub.ingestor._ble_lock = LandsBetween(rig)
    lock.armed = True

    body = rig.client.get("/api/ble-observations").get_json()

    assert body["kept"] == len(body["observations"]) == 2
    assert len(rig.hub.ingestor.ble_observations()) == 3


TOKEN = {"X-CSRF-Token": "tok"}


def _ids(rig):
    return [row["observation_id"]
            for row in rig.client.get("/api/ble-observations").get_json()["observations"]]


def test_one_report_is_removed_by_its_id_and_recorded():
    rig = Rig()
    rig.feed(3)
    first, second, third = _ids(rig)

    answer = rig.client.delete(f"/api/ble-observations/{second}", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"removed": second})
    assert _ids(rig) == [first, third]
    assert rig.records.made == [("ble_report_removed", {"user": "admin",
                                                        "observation_id": second})]


def test_a_removal_takes_only_the_report_of_that_id():
    rig = Rig()
    rig.feed(12)
    before = _ids(rig)

    answer = rig.client.delete("/api/ble-observations/1", headers=TOKEN)

    again = rig.client.delete("/api/ble-observations/1", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"removed": "1"})
    assert again.status_code == 404
    assert _ids(rig) == [report for report in before if report != "1"]
    assert {"10", "11", "12"} <= set(_ids(rig))


def test_a_report_the_list_does_not_hold_is_404_with_words():
    rig = Rig()
    rig.feed(1)

    answer = rig.client.delete("/api/ble-observations/77", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (
        404, {"error": "There is no BLE report 77."})
    assert len(_ids(rig)) == 1
    assert rig.records.made == []


def test_with_no_hub_a_report_is_404_with_words():
    rig = Rig()
    del rig.app.config["cc_hub"]

    answer = rig.client.delete("/api/ble-observations/1", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (404, {"error": "There is no BLE report 1."})


def test_the_list_of_reports_is_cleared_and_recorded(small):
    rig = Rig()
    rig.feed(LIMIT + 3)

    answer = rig.client.post("/api/ble-observations/clear", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"status": "cleared", "count": LIMIT})
    body = rig.client.get("/api/ble-observations").get_json()
    assert body == {"available": True, "observations": [], "kept": 0, "limit": LIMIT,
                    "dropped": 0, "full": False, "removed_since_cleared": False}
    assert rig.records.made == [("ble_reports_cleared", {"user": "admin", "count": LIMIT})]


def test_with_no_hub_a_clear_removes_none():
    rig = Rig()
    del rig.app.config["cc_hub"]

    answer = rig.client.post("/api/ble-observations/clear", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"status": "cleared", "count": 0})
    assert rig.records.made == [("ble_reports_cleared", {"user": "admin", "count": 0})]


@pytest.mark.parametrize("method, path", [("DELETE", "/api/ble-observations/1"),
                                          ("POST", "/api/ble-observations/clear")])
def test_a_removal_needs_the_request_token_and_a_session(method, path):
    rig = Rig()
    rig.feed(1)

    without_token = rig.client.open(path, method=method)
    without_session = rig.app.test_client().open(path, method=method, headers=TOKEN)

    assert (without_token.status_code, without_session.status_code) == (403, 401)
    assert len(_ids(rig)) == 1
    assert rig.records.made == []


def test_the_card_says_that_the_list_shows_the_latest_reports():
    page = (Path(__file__).resolve().parents[1] / "src/ui/web/templates/reform.html").read_text(
        "utf-8")
    start = page.index("Recent scan output from connected devices.")
    footnote = page[start:page.index("</p>", start)]

    assert footnote.endswith("The latest 200 reports stay here until CC closes.")
    assert "not kept" not in footnote


def test_with_no_hub_there_are_no_reports():
    rig = Rig()
    del rig.app.config["cc_hub"]

    assert rig.client.get("/api/ble-observations").get_json() == {
        "available": False, "observations": []}
