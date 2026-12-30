"""The ``/api/ruview`` routes against a stand-in RuView server."""
from __future__ import annotations

import copy
import http.client
import json
import random
import re
import socket
import threading
from collections import Counter
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.integrations.ruview import client
from src.ui.web import app as webapp
from src.ui.web import ruview_api
from tests.ruview_fake import FakeRuView

HDR = {"X-CSRF-Token": "tok"}
ROUTES = ["/api/ruview/config", "/api/ruview/state", "/api/ruview/recordings"]
POSTS = ["/api/ruview/config", "/api/ruview/recording/start", "/api/ruview/recording/stop"]
#: The most a test waits for another thread to get somewhere. It ends a test that would hang, and
#: no test is paced by it.
HAND_OVER_LIMIT = 60.0


class Audit:
    def __init__(self):
        self.records = []

    def record(self, action, details):
        self.records.append((action, dict(details)))


class Rig:
    def __init__(self, app, client_, saved, audit):
        self.app, self.client, self.saved, self.audit = app, client_, saved, audit

    def get(self, path):
        return self.client.get(path)

    def post(self, path, body=None):
        return self.client.post(path, json=body or {}, headers=HDR)

    def point_at(self, fake, token=""):
        assert self.post("/api/ruview/config", {"url": fake.url, "token": token}).status_code == 200

    def state(self):
        return self.get("/api/ruview/state").get_json()


@pytest.fixture
def rig(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    saved = copy.deepcopy(app_settings.DEFAULTS)

    def patch(changes):
        for section, values in changes.items():
            saved.setdefault(section, {}).update(values)
        return copy.deepcopy(saved)

    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(saved))
    monkeypatch.setattr(app_settings, "patch_settings", patch)
    audit = Audit()
    bus = EventBus()
    app, _sio = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), audit=audit)
    client_ = app.test_client()
    with client_.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    yield Rig(app, client_, saved, audit)
    app.extensions["cc_begin_close"]()


@pytest.fixture
def fake():
    with FakeRuView() as running:
        yield running


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch):
    # Windows reports a refused connection to this computer after about two seconds. The fake
    # answers at once, so half a second is plenty and a stopped fake costs that much.
    monkeypatch.setattr(client, "TIMEOUT_SECONDS", 0.5)


@pytest.mark.parametrize("path", ROUTES)
def test_a_read_needs_a_signed_in_session(rig, path):
    assert rig.app.test_client().get(path).status_code == 401


@pytest.mark.parametrize("path", POSTS)
def test_a_write_needs_a_signed_in_session_and_its_token(rig, path):
    assert rig.app.test_client().post(path, json={}, headers=HDR).status_code == 401
    assert rig.client.post(path, json={}).status_code == 403


def test_nothing_is_set_up_at_first(rig):
    assert rig.get("/api/ruview/config").get_json() == {"url": "", "token_set": False}
    assert rig.state() == {
        "configured": False, "reachable": False, "problem": None, "status": None, "info": None,
        "latest": None, "nodes": None, "vitals": None, "recording": None, "read_at": None}
    assert rig.get("/api/ruview/recordings").get_json() == {"recordings": None, "problem": None}


def test_the_address_is_saved_normalised_and_the_token_never_comes_back(rig):
    reply = rig.post("/api/ruview/config", {"url": " http://127.0.0.1:8080/ ", "token": " s3cret "})

    assert reply.get_json() == {"url": "http://127.0.0.1:8080", "token_set": True}
    assert rig.saved["ruview"] == {"url": "http://127.0.0.1:8080", "token": "s3cret"}
    for path in ("/api/ruview/config", "/api/ruview/state", "/api/settings"):
        assert "s3cret" not in rig.get(path).get_data(as_text=True), path
    assert "s3cret" not in str(rig.audit.records)
    assert ("ruview_config", "http://127.0.0.1:8080", True) in [
        (action, details.get("url"), details.get("token_set"))
        for action, details in rig.audit.records]


@pytest.mark.parametrize("url, said", [
    ("http://8.8.8.8:8080", "this computer or your local network"),
    ("ftp://127.0.0.1", "http:// or https://"),
    ("http://user:pw@127.0.0.1", "user name and password"),
    ("http://127.0.0.1/path", "nothing after the port"),
])
def test_an_address_that_is_refused_changes_nothing(rig, url, said):
    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8080", "token": "keep"})

    reply = rig.post("/api/ruview/config", {"url": url, "token": "other"})

    assert reply.status_code == 400 and said in reply.get_json()["error"]
    assert rig.saved["ruview"] == {"url": "http://127.0.0.1:8080", "token": "keep"}


@pytest.mark.parametrize("body", [{"url": 5}, {"url": "http://127.0.0.1:8080", "token": ["x"]},
                                  {"url": "http://127.0.0.1:8080", "token": "a\nb"},
                                  {"url": "http://127.0.0.1:8080", "token": "x" * 513}])
def test_a_value_that_is_not_an_address_or_a_token_is_refused(rig, body):
    assert rig.post("/api/ruview/config", body).status_code == 400
    assert rig.saved["ruview"] == {"url": "", "token": ""}


def test_the_masked_placeholder_keeps_the_token_for_the_same_address_only(rig):
    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8080", "token": "s3cret"})

    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8080", "token": "••••••••"})
    assert rig.saved["ruview"]["token"] == "s3cret"

    # Another server must not be sent the first one's token.
    moved = rig.post("/api/ruview/config", {"url": "http://192.168.1.20:8080", "token": "••••••••"})
    assert moved.get_json() == {"url": "http://192.168.1.20:8080", "token_set": False}
    assert rig.saved["ruview"]["token"] == ""


def test_an_empty_token_field_removes_the_token_and_an_empty_address_clears_both(rig):
    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8080", "token": "s3cret"})

    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8080", "token": ""})
    assert rig.saved["ruview"] == {"url": "http://127.0.0.1:8080", "token": ""}

    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8080", "token": "again"})
    assert rig.post("/api/ruview/config", {"url": "  ", "token": "again"}).get_json() == {
        "url": "", "token_set": False}
    assert rig.saved["ruview"] == {"url": "", "token": ""}


def test_state_with_the_server_running(rig, fake):
    rig.point_at(fake)

    state = rig.state()

    assert state["configured"] is True and state["reachable"] is True and state["problem"] is None
    assert state["status"]["source_state"] == "synthetic"
    assert state["info"] == {"version": "0.3.5", "source": "simulated"}
    assert state["latest"]["state"] == "fresh"
    assert state["latest"]["motion_level"] == "present_still"
    assert state["nodes"] == [] and state["vitals"]["authority"] == "abstained"
    assert isinstance(state["read_at"], float) and state["recording"] is None
    assert fake.count("/api/v1/recording/list") == 0, "the costly list is not part of a poll"


def test_state_with_the_server_stopped_costs_one_failed_connection(rig, fake, monkeypatch):
    rig.point_at(fake)
    fake.stop()
    calls = []
    real = client._request
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: (calls.append(args[2]),
                                                                     real(*args, **kwargs))[1])

    state = rig.state()

    assert state["configured"] is True and state["reachable"] is False
    assert state["problem"]["kind"] == "unreachable" and "running" in state["problem"]["message"]
    assert state["status"] is None and state["latest"] is None and state["read_at"] is not None
    assert calls == ["/health/ready"]


def test_a_part_that_fails_does_not_blank_the_parts_that_answered(rig, fake):
    rig.point_at(fake)
    fake.broken = {"/api/v1/nodes", "/api/v1/vital-signs"}

    state = rig.state()

    assert state["reachable"] is True and state["problem"]["kind"] == "bad_reply"
    assert state["status"] is not None and state["info"] is not None
    assert state["latest"]["state"] == "fresh"
    assert state["nodes"] is None and state["vitals"] is None


def test_a_wrong_token_still_shows_the_source_and_names_the_token(rig):
    with FakeRuView(token="s3cret") as fake:
        rig.point_at(fake, token="wrong")

        state = rig.state()

        assert state["reachable"] is True and state["problem"]["kind"] == "unauthorized"
        assert state["status"]["source_state"] == "synthetic", "that route needs no token"
        assert state["info"] is None and state["latest"] is None

        rig.point_at(fake, token="s3cret")
        assert rig.state()["problem"] is None


def test_a_server_that_goes_away_in_the_middle_is_not_asked_for_the_rest(rig, fake, monkeypatch):
    rig.point_at(fake)
    asked = []
    real = client._request

    def request(server, method, path, body=None):
        asked.append(path)
        if path == "/api/v1/sensing/latest":
            raise client.RuViewError("timeout", "The RuView server took the connection and did "
                                     "not answer in time.")
        return real(server, method, path, body)

    monkeypatch.setattr(client, "_request", request)

    state = rig.state()

    assert asked == ["/health/ready", "/api/v1/info", "/api/v1/sensing/latest"]
    assert state["problem"]["kind"] == "timeout" and state["info"] is not None
    assert state["nodes"] is None and state["vitals"] is None


def test_two_state_requests_at_once_make_one_round(rig, fake, monkeypatch):
    """The round asks the server only once the two other callers wait for it, so all three are
    in it however late a thread starts. The server answers at once."""
    rig.point_at(fake)
    waiting, joined = threading.Condition(), []

    class RoundEnd(threading.Event):
        """The end of a round, which a caller that came while it ran waits on."""

        def wait(self, timeout=None):
            with waiting:
                joined.append(threading.current_thread().name)
                waiting.notify_all()
            return super().wait(timeout)

    read_status = client.read_status

    def once_both_wait(target):
        with waiting:
            assert waiting.wait_for(lambda: len(joined) == 2, HAND_OVER_LIMIT), joined
        return read_status(target)

    monkeypatch.setattr(ruview_api, "threading", SimpleNamespace(Event=RoundEnd))
    monkeypatch.setattr(client, "read_status", once_both_wait)
    monkeypatch.setattr(client, "TIMEOUT_SECONDS", HAND_OVER_LIMIT)
    replies = []

    def ask():
        with rig.app.test_client() as other:
            with other.session_transaction() as sess:
                sess["authenticated"] = True
                sess["cred_gen"] = rig.app.extensions["cc_web_credentials"].generation
            replies.append(other.get("/api/ruview/state").get_json())

    threads = [threading.Thread(target=ask) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(HAND_OVER_LIMIT)

    assert len(replies) == 3 and all(reply["reachable"] for reply in replies)
    assert replies[0] == replies[1] == replies[2]
    assert fake.count("/health/ready") == 1


def test_the_recordings_are_their_own_request(rig, fake):
    rig.point_at(fake)
    listing = {"size_bytes": 52011, "frames": 120, "modified_epoch": 1794445212}
    fake.recordings = {"walk-01": dict(listing)}

    assert rig.get("/api/ruview/recordings").get_json() == {
        "problem": None, "left_out": 0, "recordings": [{"id": "walk-01", **listing}]}

    fake.stop()
    gone = rig.get("/api/ruview/recordings").get_json()
    assert gone["recordings"] is None and gone["problem"]["kind"] == "unreachable"


def test_recordings_count_unreadable_rows(rig, fake):
    rig.point_at(fake)
    fake.instead["/api/v1/recording/list"] = listing({"id": "walk"}, {"id": None}, {})
    result = rig.get("/api/ruview/recordings").get_json()
    assert result["left_out"] == 2
    assert [row["id"] for row in result["recordings"]] == ["walk"]


def made_from(typed):
    """The pattern of the name the app sends for *typed* when the exact name was not asked for."""
    return re.escape(typed) + r"_[0-9a-f]{6}"


def test_start_and_stop_a_recording(rig, fake):
    rig.point_at(fake)

    started = rig.post("/api/ruview/recording/start", {"id": "walk-01"}).get_json()

    sent = started["recording_id"]
    assert started["success"] is True and re.fullmatch(made_from("walk-01"), sent)
    assert started["recording"] == {"id": sent, "started_here": True, "watermark": "SYNTHETIC"}
    assert rig.state()["recording"]["id"] == sent

    stopped = rig.post("/api/ruview/recording/stop").get_json()

    assert stopped["success"] is True and stopped["recording_id"] == sent
    assert stopped["recording"] is None and rig.state()["recording"] is None
    assert [(action, details["id"], details["success"]) for action, details in rig.audit.records
            if action.startswith("ruview_recording")] == [
        ("ruview_recording_start", sent, True), ("ruview_recording_stop", sent, True)]


def test_a_start_keeps_a_recording_another_program_made_under_the_typed_name_after_the_list(
        rig, fake):
    rig.point_at(fake)
    fake.between = lambda wanted: fake.recordings.update(
        {"walk-01": {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}})

    started = rig.post("/api/ruview/recording/start", {"id": "walk-01"}).get_json()

    assert fake.recordings["walk-01"]["frames"] == 120
    sent = started["recording_id"]
    assert started["success"] is True and re.fullmatch(made_from("walk-01"), sent)
    assert fake.recording_current_id == sent
    assert started["recording"]["id"] == sent
    assert [details["id"] for action, details in rig.audit.records
            if action == "ruview_recording_start"] == [sent]
    assert fake.count("/api/v1/recording/list") == 1, "the list was read and could not see the gap"


def test_two_starts_of_one_typed_name_are_sent_under_two_names(rig, fake):
    rig.point_at(fake)

    first = rig.post("/api/ruview/recording/start", {"id": "walk-01"}).get_json()
    rig.post("/api/ruview/recording/stop")
    second = rig.post("/api/ruview/recording/start", {"id": "walk-01"}).get_json()

    assert "success" in first and "success" in second, f"a start was not sent: {first} {second}"
    assert first["success"] is True and second["success"] is True
    assert first["recording_id"] != second["recording_id"]
    assert sorted(fake.recordings) == sorted([first["recording_id"], second["recording_id"]])


def endings(monkeypatch, *drawn):
    """The endings the app draws, in this order. A draw past them fails the test."""
    left = list(drawn)

    def token_hex(size):
        assert size == 3
        assert left, "the app drew more endings than it may"
        return left.pop(0)

    monkeypatch.setattr(ruview_api, "secrets", SimpleNamespace(token_hex=token_hex))
    return left


LIST = ("GET", "/api/v1/recording/list")
START = ("POST", "/api/v1/recording/start")
NOT_CHECKED = ("The app could not read the server's list of recordings, so the name was not "
               "checked against it.")


def test_a_default_start_reads_the_list_once_and_then_starts(rig, fake, monkeypatch):
    rig.point_at(fake)
    endings(monkeypatch, "3f9a2c")

    started = rig.post("/api/ruview/recording/start", {"id": "walk-01"}).get_json()

    assert started["success"] is True and started["recording_id"] == "walk-01_3f9a2c"
    assert "note" not in started
    assert fake.requests == [LIST, START]


def test_a_made_name_already_on_the_list_is_drawn_again(rig, fake, monkeypatch):
    rig.point_at(fake)
    fake.recordings["walk_abcdef"] = {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}
    endings(monkeypatch, "abcdef", "123456")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["recording_id"] == "walk_123456"
    assert fake.recordings["walk_abcdef"]["frames"] == 120
    assert fake.requests == [LIST, START]


def test_an_ending_drawn_twice_does_not_write_over_the_first_start(rig, fake, monkeypatch):
    rig.point_at(fake)
    endings(monkeypatch, "abcdef", "abcdef", "123456")
    first = rig.post("/api/ruview/recording/start", {"id": "walk"}).get_json()
    rig.post("/api/ruview/recording/stop")
    fake.recordings["walk_abcdef"]["frames"] = 120

    second = rig.post("/api/ruview/recording/start", {"id": "walk"}).get_json()

    assert first["recording_id"] == "walk_abcdef" and second["recording_id"] == "walk_123456"
    assert second["success"] is True and fake.recordings["walk_abcdef"]["frames"] == 120


def test_when_every_ending_drawn_is_taken_nothing_is_started(rig, fake, monkeypatch):
    rig.point_at(fake)
    fake.recordings["walk_abcdef"] = {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}
    left = endings(monkeypatch, "abcdef", "abcdef", "abcdef", "abcdef", "abcdef", "abcdef",
                   "abcdef", "abcdef", "123456")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 409, "a ninth draw, whose ending is free, is never made"
    assert reply.get_json()["error"] == (
        "Every ending the app drew for \"walk\" made a name already on the server's list, so "
        "nothing was started. Start again to draw new endings.")
    assert left == ["123456"] and fake.requests == [LIST]
    assert fake.recordings["walk_abcdef"]["frames"] == 120 and starts(rig) == []


def test_an_ending_free_on_the_eighth_draw_is_started(rig, fake, monkeypatch):
    rig.point_at(fake)
    fake.recordings["walk_abcdef"] = {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}
    endings(monkeypatch, *["abcdef"] * 7, "123456")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["recording_id"] == "walk_123456"
    assert fake.recordings["walk_abcdef"]["frames"] == 120 and fake.requests == [LIST, START]


@pytest.mark.parametrize("unreadable", ["lost", "broken"])
def test_a_default_start_whose_list_could_not_be_read_still_goes_and_says_so(
        rig, fake, monkeypatch, unreadable):
    rig.point_at(fake)
    setattr(fake, unreadable, {"/api/v1/recording/list"})
    endings(monkeypatch, "3f9a2c")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["success"] is True
    assert reply.get_json()["recording_id"] == "walk_3f9a2c" == fake.recording_current_id
    assert "note" in reply.get_json(), "the answer does not say the name was not checked"
    assert reply.get_json()["note"] == NOT_CHECKED
    assert fake.requests == [LIST, START]
    assert start_records(rig) == [
        {"id": "walk_3f9a2c", "exact": False, "success": True, "checked": False}]


def start_records(rig):
    """Every record of a start, without the address it came from."""
    return [{key: value for key, value in details.items() if key != "ip"}
            for action, details in rig.audit.records if action == "ruview_recording_start"]


def listing(*rows):
    """A list reply of the server's, with *rows* as it sent them."""
    return 200, json.dumps({"recordings": list(rows)}).encode("utf-8")


#: A list of a server with many recordings, every row as the server writes it.
READABLE = tuple({"id": f"run_{n:03d}", "name": f"run_{n:03d}", "path": f"data/run_{n:03d}.jsonl",
                  "status": "completed", "size_bytes": 4330, "frames": 10, "modified_epoch": n}
                 for n in range(120))


def test_a_row_without_a_text_id_hides_a_name_so_the_start_says_it_was_not_checked(
        rig, fake, monkeypatch):
    rig.point_at(fake)
    fake.recordings["walk_abcdef"] = {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}
    fake.instead["/api/v1/recording/list"] = listing(
        {"id": None, "name": "walk_abcdef", "frames": 120})
    endings(monkeypatch, "abcdef")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["recording_id"] == "walk_abcdef"
    assert reply.get_json().get("note") == NOT_CHECKED, "the hidden name was not checked"
    assert [record.get("checked") for record in start_records(rig)] == [False]


@pytest.mark.parametrize("unread", [
    {"id": None, "name": "walk_3f9a2c"}, {"id": 7}, {"name": "walk_3f9a2c"}, "walk_3f9a2c", None,
    ["walk_3f9a2c"]])
def test_a_list_with_one_row_the_app_cannot_read_is_not_checked(rig, fake, monkeypatch, unread):
    rig.point_at(fake)
    fake.instead["/api/v1/recording/list"] = listing(*READABLE, unread)
    endings(monkeypatch, "3f9a2c")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["recording_id"] == "walk_3f9a2c"
    assert reply.get_json().get("note") == NOT_CHECKED
    assert fake.requests == [LIST, START]
    assert start_records(rig) == [
        {"id": "walk_3f9a2c", "exact": False, "success": True, "checked": False}]


def test_the_same_list_with_every_row_read_is_checked(rig, fake, monkeypatch):
    rig.point_at(fake)
    fake.instead["/api/v1/recording/list"] = listing(*READABLE)
    endings(monkeypatch, "3f9a2c")

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["recording_id"] == "walk_3f9a2c"
    assert "note" not in reply.get_json()
    assert fake.requests == [LIST, START]
    assert start_records(rig) == [
        {"id": "walk_3f9a2c", "exact": False, "success": True, "checked": True}]


def test_ordinary_starts_and_stops_answer_and_are_recorded_as_checked(rig, fake, monkeypatch):
    rig.point_at(fake)
    endings(monkeypatch, "a19c2e")

    first = rig.post("/api/ruview/recording/start", {"id": "walk"})
    first_stop = rig.post("/api/ruview/recording/stop")
    second = rig.post("/api/ruview/recording/start", {"id": "run", "exact": True})
    second_stop = rig.post("/api/ruview/recording/stop")

    assert [reply.status_code for reply in (first, first_stop, second, second_stop)] == [200] * 4
    assert first.get_json() == {"success": True, "recording_id": "walk_a19c2e", "error": None,
                                "watermark": "SYNTHETIC", "duration_secs": None,
                                "recording": {"id": "walk_a19c2e", "started_here": True,
                                              "watermark": "SYNTHETIC"}}
    assert second.get_json()["recording_id"] == "run" and "note" not in second.get_json()
    assert [stop.get_json()["recording_id"] for stop in (first_stop, second_stop)] == [
        "walk_a19c2e", "run"]
    assert fake.requests == [LIST, START, ("POST", "/api/v1/recording/stop"), LIST, START,
                             ("POST", "/api/v1/recording/stop")]
    assert start_records(rig) == [
        {"id": "walk_a19c2e", "exact": False, "success": True, "checked": True},
        {"id": "run", "exact": True, "success": True, "checked": True}]
    assert [{key: value for key, value in details.items() if key != "ip"}
            for action, details in rig.audit.records if action == "ruview_recording_stop"] == [
        {"id": "walk_a19c2e", "success": True}, {"id": "run", "success": True}]


LEFT_OUT = ("The server's list of recordings held a row the app could not read, so the name "
            "could not be checked and nothing was started.")


def test_an_exact_start_whose_list_has_a_row_the_app_cannot_read_is_not_sent(rig, fake):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    fake.instead["/api/v1/recording/list"] = listing(*READABLE, {"id": None, "name": "walk"})

    reply = rig.post("/api/ruview/recording/start", {"id": "walk", "exact": True})

    assert reply.status_code == 502 and reply.get_json() == {"error": LEFT_OUT}
    assert fake.requests == [LIST] and starts(rig) == []
    assert rig.state()["recording"]["id"] == "theirs"


def test_a_typed_name_too_long_for_the_made_ending_is_refused_before_the_server_is_asked(rig, fake):
    rig.point_at(fake)

    reply = rig.post("/api/ruview/recording/start", {"id": "x" * 58})

    assert reply.status_code == 400
    assert reply.get_json()["error"] == ("With the seven characters the app adds, a name can have "
                                         "up to 57 characters. Shorten it, or tick Use this "
                                         "exact name.")
    assert fake.requests == []

    longest = rig.post("/api/ruview/recording/start", {"id": "x" * 57}).get_json()
    assert "success" in longest, f"a typed name of 57 characters was not sent: {longest}"
    assert longest["success"] is True and re.fullmatch(made_from("x" * 57), longest["recording_id"])
    assert len(longest["recording_id"]) == 64


def test_the_exact_name_is_sent_only_on_a_yes(rig, fake):
    rig.point_at(fake)

    exact = rig.post("/api/ruview/recording/start", {"id": "walk-01", "exact": True}).get_json()

    assert exact["success"] is True and exact["recording_id"] == "walk-01"
    assert fake.recording_current_id == "walk-01"
    assert rig.post("/api/ruview/recording/stop").get_json()["success"] is True
    for almost in ("yes", 1, "true", False, None):
        started = rig.post("/api/ruview/recording/start",
                           {"id": "walk-02", "exact": almost}).get_json()
        assert re.fullmatch(made_from("walk-02"), started["recording_id"]), almost
        rig.post("/api/ruview/recording/stop")


def test_the_exact_name_on_a_yes_is_sent_as_typed_and_its_risk_is_kept(rig, fake):
    """What the page posts when its box is ticked reaches the server as typed. A recording
    another program makes under that name after the list is written over, as the page says."""
    rig.point_at(fake)
    fake.between = lambda wanted: fake.recordings.update(
        {"walk-01": {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}})

    started = rig.post("/api/ruview/recording/start", {"id": "walk-01", "exact": True})

    assert started.status_code == 200 and started.get_json()["success"] is True
    assert started.get_json()["recording_id"] == "walk-01"
    assert fake.recording_current_id == "walk-01"
    assert fake.recordings["walk-01"]["frames"] == 0, "the server wrote over it"
    rig.post("/api/ruview/recording/stop")
    fake.between = None
    rig.post("/api/ruview/recording/start", {"id": "walk-02", "exact": "yes"})
    assert all("exact" in details for action, details in rig.audit.records
               if action == "ruview_recording_start"), "a start is recorded without its exact word"
    assert [(details["id"], details["exact"]) for action, details in rig.audit.records
            if action == "ruview_recording_start"] == [
        ("walk-01", True), (fake.recording_current_id, False)]


def test_blanks_at_the_ends_are_removed_and_the_answer_names_the_name_sent(rig, fake, monkeypatch):
    rig.point_at(fake)
    endings(monkeypatch, "3f9a2c")

    made = rig.post("/api/ruview/recording/start", {"id": " walk\t"}).get_json()
    rig.post("/api/ruview/recording/stop")
    exact = rig.post("/api/ruview/recording/start", {"id": " walk ", "exact": True}).get_json()

    assert made["recording_id"] == "walk_3f9a2c" and exact["recording_id"] == "walk"
    assert sorted(fake.recordings) == ["walk", "walk_3f9a2c"]


def test_the_exact_name_takes_its_full_length(rig, fake):
    rig.point_at(fake)

    started = rig.post("/api/ruview/recording/start", {"id": "x" * 64, "exact": True}).get_json()

    assert "success" in started, f"an exact name of 64 characters was not sent: {started}"
    assert started["success"] is True and started["recording_id"] == "x" * 64


def test_a_name_that_is_already_on_the_server_is_not_started_again(rig, fake):
    rig.point_at(fake)
    fake.recordings = {"walk-01": {"size_bytes": 52011, "frames": 120, "modified_epoch": 1}}

    reply = rig.post("/api/ruview/recording/start", {"id": "walk-01", "exact": True})

    assert reply.status_code == 409 and "overwrite" in reply.get_json()["error"]
    assert fake.count("/api/v1/recording/start") == 0
    assert fake.recordings["walk-01"]["frames"] == 120


@pytest.mark.parametrize("name", ["", "a/b", "..", "list", "x" * 65, 7])
def test_a_name_the_app_will_not_send_is_refused_before_the_server_is_asked(rig, fake, name):
    rig.point_at(fake)

    assert rig.post("/api/ruview/recording/start", {"id": name}).status_code == 400
    assert fake.requests == []


def test_a_recording_someone_else_started_is_reported_and_remembered(rig, fake):
    rig.point_at(fake)
    fake.recording_current_id = "theirs"

    reply = rig.post("/api/ruview/recording/start", {"id": "mine"}).get_json()

    assert reply["success"] is False and reply["error"] == "recording already in progress"
    assert reply["recording"] == {"id": "theirs", "started_here": False, "watermark": None}
    assert rig.state()["recording"]["id"] == "theirs"


def test_stop_with_nothing_recording_shows_the_servers_text(rig, fake):
    rig.point_at(fake)

    reply = rig.post("/api/ruview/recording/stop").get_json()

    assert reply["success"] is False and reply["error"] == "no recording in progress"
    assert reply["recording"] is None


def test_the_recorder_with_no_server_set_up_or_none_answering(rig, fake):
    assert rig.post("/api/ruview/recording/start", {"id": "walk-01"}).status_code == 409
    assert rig.post("/api/ruview/recording/stop").status_code == 409

    rig.point_at(fake)
    fake.stop()
    for path, body in (("/api/ruview/recording/start", {"id": "walk-01"}),
                       ("/api/ruview/recording/stop", None)):
        reply = rig.post(path, body)
        assert reply.status_code == 502 and reply.get_json()["problem"]["kind"] == "unreachable"


BROKE = "The connection to the RuView server broke before it answered."
TIMED_OUT = "The RuView server took the connection and did not answer in time."


def maybe_began(name, cause=BROKE):
    return (f"{cause} The app cannot tell whether the server began recording \"{name}\". "
            "Refresh the list of recordings before you start again.")


def maybe_stopped(cause=BROKE):
    return (f"{cause} The app cannot tell whether the recording stopped. Press Stop again to "
            "stop whatever the server is recording then.")


def starts(rig):
    return [{key: details[key] for key in ("id", "exact", "success")}
            for action, details in rig.audit.records if action == "ruview_recording_start"]


def remember_theirs(rig, fake):
    fake.recording_current_id = "theirs"
    rig.post("/api/ruview/recording/start", {"id": "mine"})
    assert rig.state()["recording"]["id"] == "theirs"
    fake.recording_current_id = None
    rig.audit.records.clear()
    fake.requests.clear()


def test_a_start_the_server_did_not_answer_may_have_begun(rig, fake):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    fake.lost = {"/api/v1/recording/start"}

    reply = rig.post("/api/ruview/recording/start", {"id": "walk-01"})

    assert reply.status_code == 502
    assert "problem" in reply.get_json(), "the answer does not say what the app saw"
    assert reply.get_json()["problem"]["kind"] == "no_answer"
    sent = fake.recording_current_id
    assert re.fullmatch(made_from("walk-01"), sent), "it did begin"
    assert reply.get_json()["error"] == maybe_began(sent)
    assert rig.state()["recording"] is None
    assert starts(rig) == [{"id": sent, "exact": False, "success": None}]


def test_a_start_that_timed_out_after_the_server_began_may_have_begun(rig, fake, monkeypatch):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    real = client.start_recording

    def started_then_timed_out(target, name):
        real(target, name)
        raise client.RuViewError("timeout", TIMED_OUT, maybe_done=True)

    monkeypatch.setattr(client, "start_recording", started_then_timed_out)

    reply = rig.post("/api/ruview/recording/start", {"id": "walk-01", "exact": True})

    assert reply.status_code == 502 and reply.get_json()["problem"]["kind"] == "timeout"
    assert reply.get_json()["error"] == maybe_began("walk-01", TIMED_OUT)
    assert fake.recording_current_id == "walk-01"
    assert rig.state()["recording"] is None
    assert starts(rig) == [{"id": "walk-01", "exact": True, "success": None}]


def test_a_list_before_an_exact_start_that_got_no_answer_says_so_and_nothing_began(rig, fake):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    fake.lost = {"/api/v1/recording/list"}

    reply = rig.post("/api/ruview/recording/start", {"id": "walk-01", "exact": True})

    assert reply.status_code == 502 and reply.get_json()["problem"]["kind"] == "no_answer"
    assert reply.get_json()["error"] == ("The connection to the RuView server broke before it "
                                         "answered.")
    assert fake.count("/api/v1/recording/start") == 0
    assert rig.state()["recording"]["id"] == "theirs" and starts(rig) == []


def test_a_start_that_never_reached_a_server_keeps_what_was_known(rig, fake):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    fake.stop()

    reply = rig.post("/api/ruview/recording/start", {"id": "walk-01"})

    assert reply.status_code == 502 and reply.get_json()["problem"]["kind"] == "unreachable"
    assert "No RuView server answers at that address" in reply.get_json()["error"]
    assert starts(rig) == [] and rig.state()["recording"]["id"] == "theirs"


HTTP = "The server answered with HTTP {}, which a RuView server does not do for this request."
UNREADABLE = "The server's reply was not what a RuView server sends."
UNSAID = "The server's reply did not say whether it did it."
LARGE = "The server's reply was larger than a RuView reply is."

#: The ends of a command once its request went, with the kind and the words the client gives.
#: The stand-in did the work in each, except the last, where it answered 500 before the work.
WENT = [
    pytest.param("lost", None, "no_answer", BROKE, id="the connection broke"),
    pytest.param("late", None, "timeout", TIMED_OUT, id="no answer in time"),
    pytest.param("after", (500, b"broken"), "bad_reply", HTTP.format(500), id="500"),
    pytest.param("after", (503, b""), "bad_reply", HTTP.format(503), id="503"),
    pytest.param("after", (403, b""), "bad_reply", HTTP.format(403), id="403, not grounded"),
    pytest.param("after", (200, b"not json"), "bad_reply", UNREADABLE, id="200 not json"),
    pytest.param("after", (200, b"[]"), "bad_reply", UNREADABLE, id="200 a list"),
    pytest.param("after", (200, b"{}"), "bad_reply", UNSAID, id="200 an empty object"),
    pytest.param("after", (200, b'{"success": "yes"}'), "bad_reply", UNSAID,
                 id="200 success in a word"),
    pytest.param("after", (200, b"{}" + b" " * (1024 * 1024)), "bad_reply", LARGE,
                 id="200 larger than a reply"),
    pytest.param("instead", (500, b"broken"), "bad_reply", HTTP.format(500),
                 id="500 before the work"),
]
#: The ends at which nothing was done: no server, or a refusal before the server's handler runs.
TURNED_AWAY = [
    pytest.param("stopped", None, "unreachable", "No RuView server answers", id="no server"),
    pytest.param("instead", (401, b"missing or invalid bearer token\n"), "unauthorized",
                 "refused the token", id="401"),
    pytest.param("instead", (421, b"Host header not in allowlist\n"), "host_refused",
                 "--allowed-host", id="421"),
    *[pytest.param("instead", (status, b""), "bad_reply", HTTP.format(status), id=str(status))
      for status in (400, 404, 405, 415, 422)],
]


def hold(fake, hook, path, value):
    """Set the stand-in to end the request on *path* as the row says."""
    if hook == "stopped":
        fake.stop()
    elif hook in ("lost", "late"):
        getattr(fake, hook).add(path)
    else:
        getattr(fake, hook)[path] = value


def stops(rig):
    return [{key: details[key] for key in ("id", "success")}
            for action, details in rig.audit.records if action == "ruview_recording_stop"]


@pytest.mark.parametrize("hook, value, kind, cause", WENT)
def test_a_start_whose_answer_was_lost_or_unclear_may_have_begun(
        rig, fake, monkeypatch, hook, value, kind, cause):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    endings(monkeypatch, "3f9a2c")
    hold(fake, hook, "/api/v1/recording/start", value)

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 502
    assert reply.get_json() == {"error": maybe_began("walk_3f9a2c", cause),
                                "problem": {"kind": kind, "message": cause}, "recording": None}
    assert rig.state()["recording"] is None
    assert starts(rig) == [{"id": "walk_3f9a2c", "exact": False, "success": None}]
    assert [record.get("checked") for record in start_records(rig)] == [True]
    assert fake.count("/api/v1/recording/start") == 1
    assert fake.recording_current_id == (None if hook == "instead" else "walk_3f9a2c")


def test_a_start_whose_list_and_answer_were_both_lost_says_both(rig, fake, monkeypatch):
    rig.point_at(fake)
    endings(monkeypatch, "3f9a2c")
    fake.lost = {"/api/v1/recording/list", "/api/v1/recording/start"}

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 502
    assert reply.get_json()["error"] == maybe_began("walk_3f9a2c")
    assert "note" in reply.get_json(), "the answer does not say the name was not checked"
    assert reply.get_json()["note"] == NOT_CHECKED
    assert fake.recording_current_id == "walk_3f9a2c"
    assert start_records(rig) == [
        {"id": "walk_3f9a2c", "exact": False, "success": None, "checked": False}]


@pytest.mark.parametrize("hook, value, kind, words", TURNED_AWAY)
def test_a_start_the_server_turned_away_keeps_what_was_known(
        rig, fake, monkeypatch, hook, value, kind, words):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    endings(monkeypatch, "3f9a2c")
    hold(fake, hook, "/api/v1/recording/start", value)

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 502 and reply.get_json()["problem"]["kind"] == kind
    assert words in reply.get_json()["error"] and "cannot tell" not in reply.get_json()["error"]
    assert "recording" not in reply.get_json()
    assert starts(rig) == [] and fake.recording_current_id is None
    assert rig.state()["recording"]["id"] == "theirs"


def test_a_start_the_server_answered_it_could_not_do_keeps_what_was_known(rig, fake, monkeypatch):
    rig.point_at(fake)
    remember_theirs(rig, fake)
    endings(monkeypatch, "3f9a2c")
    fake.internal_error = True

    reply = rig.post("/api/ruview/recording/start", {"id": "walk"})

    assert reply.status_code == 200 and reply.get_json()["success"] is False
    assert reply.get_json()["error"] == "internal_error"
    assert reply.get_json()["recording"]["id"] == "theirs"
    assert starts(rig) == [{"id": "walk_3f9a2c", "exact": False, "success": False}]
    assert fake.recording_current_id is None


@pytest.mark.parametrize("hook, value, kind, cause", WENT)
def test_a_stop_whose_answer_was_lost_or_unclear_may_have_stopped(
        rig, fake, hook, value, kind, cause):
    rig.point_at(fake)
    started = rig.post("/api/ruview/recording/start", {"id": "walk"}).get_json()["recording_id"]
    rig.audit.records.clear()
    hold(fake, hook, "/api/v1/recording/stop", value)

    reply = rig.post("/api/ruview/recording/stop")

    assert reply.status_code == 502
    assert reply.get_json() == {"error": maybe_stopped(cause),
                                "problem": {"kind": kind, "message": cause}, "recording": None}
    assert rig.state()["recording"] is None
    assert stops(rig) == [{"id": None, "success": None}]
    assert fake.count("/api/v1/recording/stop") == 1
    assert fake.recording_current_id == (started if hook == "instead" else None)


@pytest.mark.parametrize("hook, value, kind, words", TURNED_AWAY)
def test_a_stop_the_server_turned_away_keeps_what_was_known(rig, fake, hook, value, kind, words):
    rig.point_at(fake)
    started = rig.post("/api/ruview/recording/start", {"id": "walk"}).get_json()["recording_id"]
    rig.audit.records.clear()
    hold(fake, hook, "/api/v1/recording/stop", value)

    reply = rig.post("/api/ruview/recording/stop")

    assert reply.status_code == 502 and reply.get_json()["problem"]["kind"] == kind
    assert words in reply.get_json()["error"] and "cannot tell" not in reply.get_json()["error"]
    assert "recording" not in reply.get_json()
    assert stops(rig) == [] and fake.recording_current_id == started
    assert rig.state()["recording"]["id"] == started


def test_a_second_stop_after_a_lost_one_says_nothing_was_recording(rig, fake):
    rig.point_at(fake)
    rig.post("/api/ruview/recording/start", {"id": "walk"})
    fake.lost = {"/api/v1/recording/stop"}
    assert rig.post("/api/ruview/recording/stop").status_code == 502
    fake.lost = set()

    again = rig.post("/api/ruview/recording/stop")

    assert again.status_code == 200
    assert again.get_json()["success"] is False
    assert again.get_json()["error"] == "no recording in progress"
    assert again.get_json()["recording"] is None and rig.state()["recording"] is None
    assert fake.count("/api/v1/recording/stop") == 2


def test_a_server_whose_answer_is_lost_in_the_middle_is_not_asked_for_the_rest(rig, fake):
    rig.point_at(fake)
    fake.lost = {"/api/v1/info"}

    state = rig.state()

    assert [path for _method, path in fake.requests] == ["/health/ready", "/api/v1/info"]
    assert state["problem"]["kind"] == "no_answer" and state["reachable"] is True


def test_what_is_known_about_the_recorder_is_forgotten_with_the_address(rig, fake):
    rig.point_at(fake)
    rig.post("/api/ruview/recording/start", {"id": "walk-01"})
    assert rig.state()["recording"] is not None

    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:1", "token": ""})

    assert rig.get("/api/ruview/state").get_json()["recording"] is None


COMMAND_ENDS = ["answer"] * 10 + ["broke", "timeout", "500", "500 before", "not json", "a list",
                                  "{}"]
LIST_ENDS = ["answer"] * 6 + ["broke", "timeout", "500"]
GARBLED = {"500": b"broken", "not json": b"not json", "a list": b"[]", "{}": b"{}"}


class Wire:
    """A connection to the stand-in that opens no socket. Each request runs the stand-in's own
    handling, and *draw* picks how it ends: refused before it went, answered, or with the
    answer lost or garbled after the stand-in did the work."""

    fake: FakeRuView
    draw = None

    def __init__(self, host, port, timeout=None):
        self.sent = None

    def connect(self):
        if self.draw("connect") == "refused":
            raise ConnectionRefusedError

    def request(self, method, path, body=None, headers=None):
        self.sent = (method, path, body or b"", headers or {})

    def getresponse(self):
        method, path, body, headers = self.sent
        end = self.draw(path)
        if end == "500 before":
            return SimpleNamespace(status=500, read=lambda size: b"")
        handler = SimpleNamespace(headers={"Host": "127.0.0.1", **headers})
        status, _type, reply = self.fake._answer(handler, method, path, body)
        if end == "broke":
            raise ConnectionResetError
        if end == "timeout":
            raise socket.timeout
        reply = GARBLED.get(end, reply)
        return SimpleNamespace(status=500 if end == "500" else status,
                               read=lambda size: reply[:size])

    def close(self):
        pass


def test_in_drawn_orders_no_start_writes_over_a_listed_recording_and_nothing_done_is_refused(
        rig, monkeypatch):
    """Some thousands of steps: the app's starts and stops, each request ended as drawn, and
    another program that starts, stops, deletes and records in the gap. The judge: no start of
    the app's writes over a recording that was on the list it read, a default start that could
    not read the list says so, and nothing the stand-in did is told as refused or not done."""
    draws = random.Random(7)
    fake = FakeRuView()
    endings = [f"{n:06x}" for n in range(12)]
    listed, overwritten, seen = [], [], Counter()

    def draw(kind):
        if kind == "connect":
            return "refused" if draws.random() < 0.03 else "answer"
        if kind == "/api/v1/recording/list":
            end = draws.choice(LIST_ENDS)
            if end == "answer":
                listed.append(set(fake.recordings))
            return end
        return draws.choice(COMMAND_ENDS) if kind in ("/api/v1/recording/start",
                                                       "/api/v1/recording/stop") else "answer"

    start = fake._start

    def watched_start(sent):
        there = sent.get("id") in fake.recordings and fake.recording_current_id is None
        reply = start(sent)
        if there:
            overwritten.append(sent["id"])
        return reply

    def gap(name):
        def made(_wanted):
            fake.recordings[name] = {"size_bytes": 433, "frames": 1, "modified_epoch": 1}
            fake.between = None
        return made

    monkeypatch.setattr(Wire, "fake", fake, raising=False)
    monkeypatch.setattr(Wire, "draw", staticmethod(draw))
    monkeypatch.setattr(http.client, "HTTPConnection", Wire)
    monkeypatch.setattr(fake, "_start", watched_start)
    monkeypatch.setattr(ruview_api, "secrets",
                        SimpleNamespace(token_hex=lambda size: draws.choice(endings)))
    rig.post("/api/ruview/config", {"url": "http://127.0.0.1:9", "token": ""})
    theirs = [f"walk_{ending}" for ending in endings[:4]] + ["theirs"]

    for step in range(3000):
        action = draws.choices(["start", "exact", "stop", "their start", "their stop",
                                "their delete", "gap", "state"],
                               weights=[30, 5, 25, 12, 8, 8, 6, 6])[0]
        before = fake.recording_current_id
        listed.clear()
        overwritten.clear()
        if action in ("start", "exact"):
            typed = draws.choice(["walk", "sit"])
            sent = {"id": typed, "exact": True} if action == "exact" else {"id": typed}
            reply = rig.post("/api/ruview/recording/start", sent)
            body, now = reply.get_json(), fake.recording_current_id
            unsure = reply.status_code == 502 and "cannot tell" in body["error"]
            if before is None and now is not None:
                said_began = reply.status_code == 200 and body["success"] is True
                assert said_began or unsure, (step, reply.status_code, body)
                seen["began, told not known" if unsure else "began"] += 1
            if reply.status_code == 200 and body["success"] is True:
                assert now == body["recording_id"] and before is None, (step, body)
            if reply.status_code == 200 and body["success"] is False and body["recording_id"]:
                assert now == body["recording_id"] == before, (step, body)
            for name in overwritten:
                assert not listed or name not in listed[0], (step, name, "was on the list")
                seen["written over in the gap" if listed else "written over, unchecked"] += 1
            if action == "start" and not listed and (reply.status_code == 200 or unsure):
                assert body["note"] == NOT_CHECKED, (step, body)
            if reply.status_code == 409 and action == "start":
                seen["every ending taken"] += 1
        elif action == "stop":
            reply = rig.post("/api/ruview/recording/stop")
            body, now = reply.get_json(), fake.recording_current_id
            unsure = reply.status_code == 502 and "cannot tell" in body["error"]
            if before is not None and now is None:
                said_stopped = reply.status_code == 200 and body["success"] is True
                assert said_stopped or unsure, (step, reply.status_code, body)
                seen["stopped, told not known" if unsure else "stopped"] += 1
            if reply.status_code == 200 and body["success"] is True:
                assert before is not None and now is None, (step, body)
            if reply.status_code == 200 and body["error"] == "no recording in progress":
                assert before is None, (step, body)
        elif action == "their start":
            start({"id": draws.choice(theirs)})
            continue
        elif action == "their stop":
            fake._stop()
            continue
        elif action == "their delete":
            if fake.recordings:
                del fake.recordings[draws.choice(sorted(fake.recordings))]
            continue
        elif action == "gap":
            fake.between = gap(draws.choice(theirs + [f"sit_{ending}" for ending in endings]))
            continue
        else:
            rig.state()
            continue
        if unsure:
            assert rig.state()["recording"] is None, step

    for what in ("began", "began, told not known", "stopped", "stopped, told not known",
                 "written over, unchecked", "every ending taken"):
        assert seen[what], (what, seen)
