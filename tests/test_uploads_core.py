"""Upload outcomes, the ledger and the queue. Every service answer here is made up in the test;
nothing contacts WiGLE or WDG Wars."""
import base64
import gzip
import hashlib
import hmac
import json
import math
import threading
import time
from contextvars import ContextVar

import pytest

from src.config import settings as app_settings
from src.core import wardrive_upload as W
from src.core.uploads import keys
from src.core.uploads import queue as Q
from src.core.uploads.ledger import Ledger
from tests.test_wardrive_upload import Replies

WIGLE_KEY = "QUlEYWJjZGVmMTIzNDU2Nzg5MDpzZWNyZXQ="
WDG_KEY = "ab12" * 16
CSV = b"WigleWifi-1.6,appRelease=1\nMAC,SSID\n00:11:22:33:44:55,cafe\n"
OTHER_CSV = b"WigleWifi-1.6,appRelease=1\nMAC,SSID\n66:77:88:99:aa:bb,bar\n"


class Service:
    """Stands in for the network: answers each request from a script and keeps what was asked."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.asked = []

    def __call__(self, method, url, headers, body, timeout):
        self.asked.append((method, url, dict(headers), body))
        reply = self.replies[min(len(self.asked), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        status, answer = reply
        return status, answer if isinstance(answer, str) else json.dumps(answer)


@pytest.fixture(autouse=True)
def _own_settings_file(data_root, monkeypatch):
    monkeypatch.setattr(W, "_pause", lambda delay: None, raising=False)


def settings(**uploads):
    """Save the two keys and give the settings a queue is made with."""
    saved = {"wigle_token": WIGLE_KEY, "wdgwars_token": WDG_KEY, "auto_upload": False, **uploads}
    for service in ("wigle", "wdgwars"):
        value = saved[keys.FIELDS[service]]
        keys.save(service, value) if value else keys.forget(service)
    return lambda: {"uploads": saved}


def survey(tmp_path, name="drive1.wigle.csv", data=CSV):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def digest(data=CSV):
    return hashlib.sha256(data).hexdigest()


def queue_for(tmp_path, service, load=None, audit=None):
    load = load or settings()
    providers = {name: Q.ServiceProvider(name, transport=service) for name in ("wigle", "wdgwars")}
    return Q.UploadQueue(Ledger(tmp_path / "ledger.json"), load, audit, providers)


@pytest.mark.parametrize("status, answer, state", [
    (200, {"success": True, "results": {"transids": [{"transId": "20260101-00042"}]}}, W.DONE),
    (200, {"success": False, "message": "File already uploaded"}, W.DUPLICATE),
    (200, {"success": False, "message": "not a WiGLE file"}, W.REJECTED),
    (401, {"message": "bad credentials"}, W.AUTH),
    (503, "", W.RETRY),
    (413, "", W.REJECTED),
])
def test_wigle_answers_become_outcomes(status, answer, state):
    result = W.wigle_outcome(status, answer if isinstance(answer, str) else json.dumps(answer))
    assert result["state"] == state
    if state == W.DONE:
        assert result["ref"] == "20260101-00042"


@pytest.mark.parametrize("status, answer, state", [
    (202, {"ok": True, "job_id": "j-7"}, "unconfirmed"),
    (200, {"error": "invalid file"}, W.REJECTED),
    (200, {"ok": True, "error": "unclear"}, "unconfirmed"),
    (200, {"ok": False, "error": "bad header"}, W.REJECTED),
    (409, {"error": "duplicate file"}, W.DUPLICATE),
    (403, {}, W.AUTH),
    (429, {}, W.RETRY),
])
def test_wdgwars_answers_become_outcomes(status, answer, state):
    result = W.wdgwars_outcome(status, json.dumps(answer))
    assert result["state"] == state
    assert result["ref"] == ""


@pytest.mark.parametrize("missing", [404, 405])
def test_wdgwars_falls_back_to_the_older_route_and_sends_aircraft_as_gzip(tmp_path, missing):
    path = survey(tmp_path, "drive1.aircraft.json.gz", gzip.compress(b'{"now": 1, "aircraft": []}'))
    service = Service((missing, ""), (200, {"ok": True, "captured": 12}))
    result = W.send_file("wdgwars", path, WDG_KEY, kind="aircraft_gz", transport=service,
                         donate=True)
    assert result == {"state": W.DONE, "detail": "WDG Wars took the file", "ref": ""}
    assert [url for _, url, _, _ in service.asked] == [
        "https://wdgwars.pl/api/v2/upload-csv", "https://wdgwars.pl/api/upload-csv"]
    _, _, headers, body = service.asked[1]
    assert headers["X-API-Key"] == WDG_KEY and b"donate" not in body
    assert b'filename="drive1.aircraft.json.gz"' in body and b"Content-Type: application/gzip" in body


def test_wigle_is_never_sent_aircraft_or_mesh(tmp_path):
    service = Service((200, {"success": True}))
    path = survey(tmp_path, "drive1.mesh.json.gz", gzip.compress(b"{}"))
    assert W.send_file("wigle", path, WIGLE_KEY, kind="mesh_gz", transport=service)["state"] == W.NOTHING
    assert service.asked == []


def mesh_file(tmp_path, nodes):
    document = {"format": "quartermaster-mesh-1", "now": 1767225600, "nodes": nodes}
    return survey(tmp_path, "drive1.mesh.json.gz", gzip.compress(json.dumps(document).encode()))


def node(node_id, **more):
    return {"network": "meshtastic", "node_id": node_id, "name": "relay", "role": "ROUTER",
            "first_seen": 1767225600, "best": {"rssi": -90, "hops": 2},
            "reported": {"lat": 52.1234567, "lon": 21.0}, **more}


def test_mesh_upload_sends_only_self_reported_positions_in_a_signed_envelope(tmp_path):
    path = mesh_file(tmp_path, [node("0a1b2c3d"), node("0a1b2c3e", reported=None), node("NOT-AN-ID")])
    service = Service((200, {"ok": True, "meshcore_imported": 1}))
    result = W.send_file("wdgwars", path, WDG_KEY, kind="mesh_gz", transport=service)
    assert result["state"] == W.DONE and "1 new" in result["detail"] and "2 gave no position" in result["detail"]
    method, url, headers, body = service.asked[0]
    assert (method, url) == ("POST", "https://wdgwars.pl/api/upload")
    envelope = json.loads(body)
    signed = hmac.new(WDG_KEY.encode(), (envelope["nonce"] + envelope["data"]).encode(), hashlib.sha256)
    assert envelope["sig"] == signed.hexdigest()
    sent = json.loads(base64.b64decode(envelope["data"]))
    assert sent["meshcore_nodes"] == [{
        "node_id": "0a1b2c3d", "node_type": "REPEATER", "name": "relay", "lat": 52.123457, "lon": 21.0,
        "rssi": -90, "first_seen": "2026-01-01 00:00:00", "type": "MESHCORE", "network": "meshtastic",
        "path_hops": 2,
    }]


@pytest.mark.parametrize("answer, state, words", [
    ({"meshcore_imported": 1, "meshcore_already_seen": 1, "meshcore_rejected": 1,
      "meshcore_reject_reasons": {"too_old": 1}}, W.DONE, "1 new, 1 already seen, 1 refused (too_old 1)"),
    ({"meshcore_already_seen": 3}, W.DUPLICATE, "already had"),
    ({"meshcore_rejected": 3}, W.REJECTED, "refused all 3"),
    ({"message": "Already uploaded recently"}, W.DUPLICATE, "already had"),
    ({}, W.REJECTED, "took none"),
])
def test_mesh_counts_show_partial_and_duplicate_results(tmp_path, answer, state, words):
    path = mesh_file(tmp_path, [node("0a1b2c3d"), node("0a1b2c3e"), node("0a1b2c3f")])
    result = W.send_file("wdgwars", path, WDG_KEY, kind="mesh_gz", transport=Service((200, answer)))
    assert result["state"] == state and words in result["detail"]


def test_mesh_file_with_no_reported_position_sends_nothing(tmp_path):
    service = Service((200, {}))
    path = mesh_file(tmp_path, [node("0a1b2c3d", reported=None)])
    assert W.send_file("wdgwars", path, WDG_KEY, kind="mesh_gz", transport=service)["state"] == W.NOTHING
    assert service.asked == []


def test_key_check_reports_each_answer_without_the_key():
    assert W.test_key("wigle", WIGLE_KEY, transport=Service((200, {"success": True})))["ok"] is True
    refused = Service((401, {"message": f"no such key {WDG_KEY}"}))
    answers = [
        W.test_key("wdgwars", WDG_KEY, transport=refused),
        W.test_key("wdgwars", WDG_KEY, transport=Service(OSError(f"X-API-Key: {WDG_KEY}"))),
        W.test_key("wigle", "two\nlines", transport=refused),
        W.test_key("elsewhere", WDG_KEY, transport=refused),
    ]
    assert [answer["state"] for answer in answers] == [W.AUTH, W.RETRY, W.AUTH, W.REJECTED]
    assert not any(answer["ok"] for answer in answers)
    assert WDG_KEY not in json.dumps(answers)
    assert [url for _, url, _, _ in refused.asked] == ["https://wdgwars.pl/api/me"]


def test_a_reply_that_repeats_the_key_is_masked(tmp_path):
    service = Service((400, {"message": f"key {WDG_KEY} may not upload"}))
    result = W.send_file("wdgwars", survey(tmp_path), WDG_KEY, kind="wigle", transport=service)
    assert result["state"] == W.REJECTED and WDG_KEY not in json.dumps(result)


def test_only_the_fixed_hosts_are_ever_contacted():
    for url in ("http://wdgwars.pl/api/me", "https://example.org/api/me", "https://wdgwars.pl:8443/api/me"):
        with pytest.raises(ValueError):
            W.https_request("GET", url, {}, None, 1)


def test_saved_keys_show_as_dots_and_the_last_four():
    assert W.mask_key("") == ""
    assert W.mask_key("12345678") == "••••"
    assert W.mask_key(WDG_KEY) == "••••ab12"


def test_ledger_keeps_outcomes_across_restarts_and_bounds_the_text(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json")
    ledger.set("drive1.wigle.csv", "wigle", "pending", "Waiting to send", "")
    ledger.set("drive1.wigle.csv", "wigle", "retry", "busy", "")
    entry = ledger.set("drive1.wigle.csv", "wigle", "done", "x" * 500, "r" * 500, sent=40)
    assert (entry["tries"], len(entry["detail"]), len(entry["ref"]), entry["sent"]) == (2, 160, 64, 40)
    assert Ledger(tmp_path / "ledger.json").get("drive1.wigle.csv") == {"wigle": entry}
    with pytest.raises(ValueError):
        ledger.set("drive1.wigle.csv", "wigle", "sent?", "", "")


def test_an_unreadable_ledger_is_kept_beside_the_new_one(tmp_path):
    path = tmp_path / "ledger.json"
    path.write_bytes(b"{not json")
    ledger = Ledger(path)
    assert ledger.entries() == {}
    ledger.set("a.wigle.csv", "wigle", "done", "", "")
    kept = [other for other in tmp_path.iterdir() if "unreadable" in other.name]
    assert [other.read_bytes() for other in kept] == [b"{not json"]
    assert Ledger(path).get("a.wigle.csv")["wigle"]["state"] == "done"


def test_nothing_is_sent_until_the_person_confirms(tmp_path):
    service, audit = Service((200, {"success": True})), []
    queue = queue_for(tmp_path, service, audit=lambda action, **details: audit.append((action, details)))
    path = survey(tmp_path)
    asked = queue.enqueue([path], ["wigle"], user="ace", confirmed=False)
    assert asked["error"] == "confirm_required" and asked["queued"] == 0
    assert queue.wait_idle(5) and service.asked == [] and audit == []
    assert queue.preview([path], ["wigle"])["files"][0]["services"]["wigle"] == {
        "eligible": True, "reason": "", "state": "new"}


def test_a_confirmed_file_is_sent_and_its_outcome_filed_per_service(tmp_path):
    service, audit = Service((200, {"success": True, "results": {"transids": [{"transId": "t-1"}]}})), []
    queue = queue_for(tmp_path, service, audit=lambda action, **details: audit.append((action, details)))
    path = survey(tmp_path)
    answer = queue.enqueue([path, survey(tmp_path, "drive1.aircraft.csv")], ["wigle"], user="ace", confirmed=True)
    assert answer["queued"] == 1 and [skip["file"] for skip in answer["skipped"]] == ["drive1.aircraft.csv"]
    assert queue.wait_idle(5)
    entry = Ledger(tmp_path / "ledger.json").get("drive1.wigle.csv")["wigle"]
    assert (entry["state"], entry["ref"], entry["tries"]) == ("done", "t-1", 1)
    state = queue.state()
    assert state["mode"] == "manual" and state["waiting"] == 0
    assert state["services"]["wigle"]["sent"] == 1
    assert state["services"]["wdgwars"]["key"] == "••••ab12"
    assert audit[0] == ("uploads_queue", {"user": "ace", "files": 2, "services": ["wigle"], "queued": 1})
    told = json.dumps([state, audit, answer])
    assert WIGLE_KEY not in told and WDG_KEY not in told
    again = queue.enqueue([path], ["wigle"], user="ace", confirmed=True)
    assert again["queued"] == 0 and len(service.asked) == 1


def test_a_refused_key_holds_the_service_until_a_test_passes(tmp_path):
    service = Service((401, {}), (200, {}), (202, {"ok": True, "job_id": 1}),
                      (200, {"ok": True, "status": "done"}), (202, {"ok": True, "job_id": 2}),
                      (200, {"ok": True, "status": "done"}))
    queue = queue_for(tmp_path, service)
    first, second = survey(tmp_path), survey(tmp_path, "drive2.wigle.csv")
    queue.enqueue([first, second], ["wdgwars"], user="ace", confirmed=True)
    assert queue.wait_idle(5)
    assert len(service.asked) == 1 and queue.state()["services"]["wdgwars"]["blocked"] is True
    assert queue.test("wdgwars")["wdgwars"]["ok"] is True
    assert queue.wait_idle(5)
    states = {key: row["wdgwars"]["state"] for key, row in Ledger(tmp_path / "ledger.json").entries().items()}
    assert states == {"drive1.wigle.csv": "done", "drive2.wigle.csv": "done"}


def test_retry_reopens_only_what_was_refused(tmp_path):
    service = Service((400, {"message": "bad file"}), (503, ""),
                      (202, {"ok": True, "job_id": 7}), (200, {"ok": True, "status": "done"}))
    queue = queue_for(tmp_path, service)
    queue.enqueue([survey(tmp_path)], ["wdgwars"], user="ace", confirmed=True)
    assert queue.wait_idle(5)
    assert queue.enqueue([survey(tmp_path)], ["wdgwars"], user="ace", confirmed=True)["queued"] == 0
    assert queue.retry()["reopened"] == 1 and queue.wait_idle(5)
    assert queue.state()["services"]["wdgwars"]["last"]["state"] == "retry"
    assert queue.retry("drive1.wigle.csv")["reopened"] == 0 and queue.wait_idle(5)
    entry = queue.state()["services"]["wdgwars"]["last"]
    assert (entry["state"], entry["tries"]) == ("done", 3)
    assert queue.retry()["reopened"] == 0 and queue.wait_idle(5) and len(service.asked) == 4


def test_a_file_that_is_gone_gets_no_new_result(tmp_path):
    service = Service((200, {"ok": True}))
    queue = queue_for(tmp_path, service)
    path = survey(tmp_path)
    queue._queue([Q.upload_file(path)], ["wdgwars"])
    path.unlink()
    queue.retry()
    assert queue.wait_idle(5) and service.asked == []
    assert Ledger(tmp_path / "ledger.json").get("drive1.wigle.csv")["wdgwars"]["tries"] == 0


def test_finished_files_queue_themselves_only_in_auto_mode_and_never_from_an_import(tmp_path):
    service = Service((200, {"success": True, "ok": True}))
    manual = queue_for(tmp_path, service)
    assert manual.offer([survey(tmp_path)]) == {"queued": 0, "skipped": [], "mode": "manual"}
    auto = queue_for(tmp_path, service, load=settings(auto_upload=True, wdgwars_token=""))
    assert auto.offer([survey(tmp_path)], imported=True)["queued"] == 0
    assert auto.wait_idle(5) and service.asked == []
    assert auto.offer([survey(tmp_path)])["queued"] == 1
    assert auto.wait_idle(5) and [url for _, url, _, _ in service.asked] == [W.PROVIDERS["wigle"].url]


@pytest.mark.parametrize("view, on", [
    ({"uploads": {"auto_upload": True}}, True), ({"uploads": {"auto_upload": 1}}, False),
    ({"uploads": {"auto_upload": "on"}}, False), ({"uploads": {}}, False),
    ({"uploads": ["bad"]}, False), ({}, False), (None, False),
])
def test_uploading_on_its_own_needs_a_plain_yes(view, on):
    assert Q.automatic(view) is on


def test_a_service_that_skips_a_file_is_not_named_for_it(tmp_path):
    service = Service(*[(200, {"success": True, "ok": True})] * 4)
    queue = queue_for(tmp_path, service, load=settings(auto_upload=True))
    path = survey(tmp_path)
    queue.enqueue([path], ["wigle"], user="tester", confirmed=True)
    assert queue.wait_idle(5)
    answer = queue.offer([path])
    assert answer["said"] == "Queued 1 file for WDG Wars." and answer["queued"] == 1
    assert [row["service"] for row in answer["skipped"]] == ["wigle"]
    assert queue.wait_idle(5)
    other = survey(tmp_path, "other.wigle.csv", OTHER_CSV)
    answer = queue.offer([path, other])
    assert answer["said"] == "Queued 1 file for WiGLE and WDG Wars." and answer["queued"] == 2
    assert {(row["file"], row["service"]) for row in answer["skipped"]} == {
        (path.name, "wigle"), (path.name, "wdgwars")}
    assert queue.wait_idle(5)


class Writer:
    """Somebody who takes a lock when told, the one of the settings if no other is named, and
    holds it until let go."""

    def __init__(self, lock=app_settings._WRITE_LOCK):
        self.lock, self.held, self.let_go = lock, threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._hold)

    def _hold(self):
        with self.lock:
            self.held.set()
            self.let_go.wait(30)

    def start(self):
        self.thread.start()
        assert self.held.wait(10)

    def end(self):
        self.let_go.set()
        if self.thread.ident:
            self.thread.join()


def answered(offer):
    """What *offer* gives the thread that asks, or a failure when it never comes back."""
    answers = []
    asking = threading.Thread(target=lambda: answers.append(offer()), daemon=True)
    asking.start()
    asking.join(10)
    assert answers, "no answer while somebody else holds the offer up"
    return answers[0]


def filled(answer, field="mode"):
    """An answer given early, once the offer behind it is through."""
    for _ in range(500):
        if field in answer:
            break
        time.sleep(0.02)
    return answer


def switched_on():
    """The settings with the switch on, read under their lock as the app reads them."""
    view = settings(auto_upload=True)

    def load():
        with app_settings._WRITE_LOCK:
            return view()
    return load


def test_a_stop_that_keeps_the_files_asks_the_queue_nothing(tmp_path, monkeypatch):
    touched, begun, start = [], [], threading.Thread.start

    def load():
        touched.append("settings")
        return {"uploads": {"auto_upload": True}}

    def files():
        touched.append("files")
        yield survey(tmp_path)

    def starting(thread):
        begun.append(thread.name)
        start(thread)

    queue = queue_for(tmp_path, Service(), load=load)
    monkeypatch.setattr(threading.Thread, "start", starting)
    holders = Writer(), Writer(queue._lock)
    try:
        for holder in holders:
            holder.start()
        answer = answered(lambda: queue.offer(files(), asked_at=-1))
    finally:
        for holder in holders:
            holder.end()
    assert answer == {"queued": 0, "skipped": [],
                      "said": "Saved on this computer. Nothing was queued."}
    assert touched == [] and "upload-offer" not in begun


@pytest.mark.parametrize("holds", ["the settings", "the queue", "the files"])
def test_a_stop_that_uploads_is_answered_whatever_holds_the_offer_up(tmp_path, holds):
    service = Service((200, {"success": True, "ok": True}))
    queue = queue_for(tmp_path, service, load=switched_on())
    holder = Writer({"the settings": app_settings._WRITE_LOCK, "the queue": queue._lock}.get(
        holds, threading.Lock()))

    def files():
        if holds == "the files":
            holder.let_go.wait(30)
        yield survey(tmp_path)

    holder.start()
    try:
        answer = answered(lambda: queue.offer(files()))
        assert answer == {"queued": 0, "skipped": [], "said": (
            "The drive is saved. Its files are still being made ready. They are queued when that "
            "is done, if uploads are on.")}
    finally:
        holder.end()
    assert filled(answer)["said"] == "Queued 1 file for WiGLE and WDG Wars."
    assert queue.wait_idle(5) and len(service.asked) == 2


def test_a_stop_that_uploads_waits_half_a_second_once(tmp_path):
    queue = queue_for(tmp_path, Service((200, {"success": True, "ok": True})), load=switched_on())
    holder, file, best, answers = Writer(queue._lock), survey(tmp_path), math.inf, []

    def timed():
        began = time.monotonic()
        answers.append(queue.offer([file]))
        return time.monotonic() - began

    holder.start()
    try:
        for _ in range(4):
            best = min(best, answered(timed))
    finally:
        holder.end()
    # The best of four, so that a busy machine does not decide.
    assert 0.4 < best < 1
    assert all("mode" in filled(answer) for answer in answers) and queue.wait_idle(5)


@pytest.mark.parametrize("since, said", [
    ("STOP ALL", "STOP ALL came first. Nothing was queued."),
    ("switched off", "Saved on this computer. Nothing was queued."),
    ("switched off as the files are made", "Saved on this computer. Nothing was queued."),
])
def test_an_offer_made_later_goes_by_what_came_since(tmp_path, since, said):
    service, view = Service((200, {"success": True, "ok": True})), settings(auto_upload=True)()
    midway, making = since == "switched off as the files are made", threading.Event()

    def load():
        with app_settings._WRITE_LOCK:
            return view

    def files():
        making.set()
        if midway:
            writer.let_go.wait(30)
        yield survey(tmp_path)

    queue = queue_for(tmp_path, service, load=load)
    writer = Writer(threading.Lock() if midway else app_settings._WRITE_LOCK)
    writer.start()
    try:
        answer = answered(lambda: queue.offer(files()))
        assert answer["said"] == Q.LATER
        assert making.is_set() is midway
        if since == "STOP ALL":
            queue.cancel_all()
        else:
            view = {}
    finally:
        writer.end()
    assert filled(answer)["said"] == said
    assert queue.wait_idle(5) and service.asked == []
    assert queue._ledger.entries() == {}


def test_with_the_switch_off_no_file_is_made(tmp_path):
    touched = []

    def files():
        touched.append("files")
        yield survey(tmp_path)

    queue = queue_for(tmp_path, Service(), load=settings(auto_upload=False))
    assert queue.offer(files()) == {"queued": 0, "skipped": [], "mode": "manual"}
    assert touched == []


def test_a_reader_of_the_settings_does_not_put_an_offer_off(tmp_path):
    queue = queue_for(tmp_path, Service((200, {"success": True, "ok": True})),
                      load=settings(auto_upload=True))
    held = threading.Event()

    def reading():
        with app_settings._WRITE_LOCK:
            held.set()
            time.sleep(0.05)

    reader = threading.Thread(target=reading)
    reader.start()
    assert held.wait(10)
    assert queue.offer([survey(tmp_path)])["said"] == "Queued 1 file for WiGLE and WDG Wars."
    reader.join()
    assert queue.wait_idle(5)


def test_a_stop_that_stop_all_came_before_is_not_told_its_files_come_later(tmp_path):
    queue, writer = queue_for(tmp_path, Service(), load=switched_on()), Writer()
    before = queue.admit()
    queue.cancel_all()
    writer.start()
    try:
        answer = answered(lambda: queue.offer([survey(tmp_path)], asked_at=before))
        assert answer["said"] == "STOP ALL came first. Nothing was queued."
    finally:
        writer.end()
    assert filled(answer)["queued"] == 0


@pytest.mark.parametrize("read", [1, 2, 3])
def test_a_write_that_begins_during_an_offer_does_not_hold_it_up(tmp_path, monkeypatch, read):
    view, writer, reads = settings(auto_upload=True), Writer(), []
    look = keys._look

    def begins(service):
        reads.append(service)
        if len(reads) == read:
            writer.start()
        return look(service)

    queue = queue_for(tmp_path, Service((200, {"success": True, "ok": True})), load=view)
    monkeypatch.setattr(keys, "_look", begins)
    answers = []
    offer = threading.Thread(target=lambda: answers.append(queue.offer([survey(tmp_path)])))
    offer.start()
    try:
        offer.join(10)
        assert len(reads) == read and answers and answers[0]["said"] == Q.LATER
    finally:
        writer.end()
        offer.join()
    for _ in range(500):
        if "mode" in answers[0]:
            break
        time.sleep(0.02)
    assert answers[0]["said"] == "Queued 1 file for WiGLE and WDG Wars."
    assert queue.wait_idle(5)


def test_what_goes_wrong_in_an_offer_in_time_is_raised(tmp_path):
    queue = queue_for(tmp_path, Service(), load=settings(auto_upload=True))

    def broken():
        raise OSError("private place")
        yield

    with pytest.raises(OSError, match="private place"):
        queue.offer(broken())


def test_the_audit_entry_of_an_offer_knows_who_asked(tmp_path):
    asker, entries = ContextVar("asker", default="nobody"), []
    queue = queue_for(tmp_path, Service((200, {"success": True, "ok": True})),
                      load=settings(auto_upload=True),
                      audit=lambda action, **details: entries.append((action, asker.get())))
    asker.set("operator")
    queue.offer([survey(tmp_path)])
    assert ("uploads_auto_queue", "operator") in entries
    assert queue.wait_idle(5)


def test_what_goes_wrong_in_an_offer_made_later_is_said(tmp_path):
    queue = queue_for(tmp_path, Service(), load=settings(auto_upload=True))
    answered = threading.Event()

    def files():
        assert answered.wait(10)
        raise OSError("private place")
        yield

    answer = queue.offer(files())
    answered.set()
    for _ in range(500):
        if "error" in answer:
            break
        time.sleep(0.02)
    assert (answer["said"], answer["error"], answer["queued"]) == (
        "Upload preparation failed.", "Upload preparation failed.", 0)


def test_an_automatic_offer_says_what_it_did(tmp_path):
    service = Service((200, {"success": True}), (200, {"ok": True}))
    queue = queue_for(tmp_path, service, load=settings(auto_upload=True))
    assert queue.ready() == ["WiGLE", "WDG Wars"] and service.asked == []
    path = survey(tmp_path)
    assert queue.offer([path])["said"] == "Queued 1 file for WiGLE and WDG Wars."
    assert queue.wait_idle(5)
    assert queue.offer([path])["said"] == "No new file for WiGLE and WDG Wars. Nothing was queued."
    second = survey(tmp_path, "second.wigle.csv", CSV + b"\n")
    third = survey(tmp_path, "third.wigle.csv", OTHER_CSV + b"\n")
    before = queue.admit()
    assert queue.offer([second, third])["said"] == "Queued 2 files for WiGLE and WDG Wars."
    queue.cancel_all()
    assert queue.offer([third], asked_at=before)["said"] == (
        "STOP ALL came first. Nothing was queued.")
    settings(wigle_token="", wdgwars_token="")
    assert queue.ready() == []
    assert queue.offer([third])["said"] == "No service has a usable key. Nothing was queued."
    assert "said" not in queue.offer([third], imported=True)


def test_build_keeps_the_ledger_in_the_uploads_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_UPLOADS_DIR", str(tmp_path / "uploads"))

    class Context:
        load_settings = staticmethod(settings())
        audit = None

    queue = Q.build(Context())
    assert set(queue.state()["services"]) >= {"wigle", "wdgwars"}
    queue._ledger.set("a.wigle.csv", "wigle", "done", "", "")
    assert (tmp_path / "uploads" / "ledger.json").is_file()
    queue.cancel_all()
    queue.close()


def test_outcomes_are_found_by_the_digest_of_the_file_that_was_sent(tmp_path):
    service = Service((200, {"success": True, "results": {"transids": [{"transId": "t-1"}]}}))
    queue = queue_for(tmp_path, service)
    files = [survey(tmp_path), survey(tmp_path, "drive2.wigle.csv", OTHER_CSV)]
    queue.enqueue(files, ["wigle"], user="ace", confirmed=True)
    assert queue.wait_idle(5)
    found = queue.outcomes(digest().upper())
    assert set(found) == {"wigle"} and set(found["wigle"]) == {"state", "detail", "ref", "time"}
    assert (found["wigle"]["state"], found["wigle"]["ref"]) == ("done", "t-1")
    assert queue.outcomes(digest(b"another file")) == {} and queue.outcomes("not a digest") == {}
    assert Ledger(tmp_path / "ledger.json").outcomes(digest(OTHER_CSV))["wigle"]["state"] == "done"
    assert WIGLE_KEY not in json.dumps(found)


def test_state_counts_and_names_the_files_not_yet_sent(tmp_path):
    service = Service((401, {}))
    queue = queue_for(tmp_path, service)
    files = [survey(tmp_path), survey(tmp_path, "drive2.wigle.csv", OTHER_CSV)]
    queue.enqueue(files, ["wdgwars"], user="ace", confirmed=True)
    assert queue.wait_idle(5)
    state = queue.state()
    assert state["waiting"] == 2 and state["waiting_files"] == [
        {"key": "drive1.wigle.csv", "name": "drive1.wigle.csv", "ready": True, "services": {"wdgwars": "auth"}},
        {"key": "drive2.wigle.csv", "name": "drive2.wigle.csv", "ready": True, "services": {"wdgwars": "pending"}},
    ]
    assert queue.outcomes(digest(OTHER_CSV))["wdgwars"]["state"] == "pending"
    restarted = queue_for(tmp_path, service).state()
    assert restarted["waiting"] == 2 and [row["ready"] for row in restarted["waiting_files"]] == [False, False]


def test_entries_filed_before_digests_were_kept_still_load(tmp_path):
    path = tmp_path / "ledger.json"
    old = {"state": "done", "detail": "WiGLE took the file", "ref": "t-0", "time": 1767225600, "tries": 1}
    path.write_text(json.dumps({"version": 1, "files": {"old.wigle.csv": {"wigle": old}}}), encoding="utf-8")
    ledger = Ledger(path)
    assert ledger.get("old.wigle.csv") == {"wigle": old} and ledger.outcomes(digest()) == {}
    ledger.set("new.wigle.csv", "wigle", "pending", "", "", sha256=digest())
    assert not [other for other in tmp_path.iterdir() if "unreadable" in other.name]
    assert Ledger(path).outcomes(digest())["wigle"]["state"] == "pending"
    with pytest.raises(ValueError):
        ledger.set("new.wigle.csv", "wigle", "done", "", "", sha256="abc")


def test_reusing_a_name_needs_confirmation_and_keeps_both_receipts(tmp_path):
    path = survey(tmp_path)
    service = Service((202, {"ok": True, "job_id": 1}), (200, {"ok": True, "status": "done"}),
                      (202, {"ok": True, "job_id": 2}), (200, {"ok": True, "status": "done"}))
    queue = queue_for(tmp_path, service)
    queue.enqueue([path], ["wdgwars"], user="tester", confirmed=True)
    assert queue.wait_idle(5)
    first = queue.outcomes(digest())["wdgwars"]
    assert first["ref"] == "1"
    queue.close()

    queue = queue_for(tmp_path, service, settings(auto_upload=True, wigle_token=""))
    assert queue.offer([path])["queued"] == 0
    assert queue.enqueue([path], ["wdgwars"], user="tester", confirmed=True)["queued"] == 0
    path.write_bytes(OTHER_CSV)
    preview = queue.preview([path], ["wdgwars"])["files"][0]["services"]["wdgwars"]
    assert preview["state"] == "changed"
    assert queue.offer([path])["queued"] == 0
    assert queue.enqueue([path], ["wdgwars"], user="tester", confirmed=False)["queued"] == 0
    assert queue.wait_idle(5) and len(service.asked) == 2
    assert queue.outcomes(digest(OTHER_CSV)) == {}
    assert queue.enqueue([path], ["wdgwars"], user="tester", confirmed=True)["queued"] == 1
    assert queue.wait_idle(5) and len(service.asked) == 4
    queue.close()

    restarted = queue_for(tmp_path, service)
    assert restarted.outcomes(digest())["wdgwars"] == first
    assert restarted.outcomes(digest(OTHER_CSV))["wdgwars"]["ref"] == "2"
    assert restarted.state()["services"]["wdgwars"]["sent"] == 2
    for data in (OTHER_CSV, CSV):
        path.write_bytes(data)
        assert restarted.enqueue([path], ["wdgwars"], user="tester", confirmed=True)["queued"] == 0
    assert restarted.wait_idle(5) and len(service.asked) == 4


def test_a_legacy_receipt_cannot_identify_new_bytes_or_supply_progress(tmp_path):
    path = survey(tmp_path)
    ledger = tmp_path / "ledger.json"
    old = Ledger(ledger).set(path.name, "wdgwars", W.DONE, "accepted", "old", sent=33)
    service = Service((202, {"ok": True, "job_id": 3}), (200, {"ok": True, "status": "done"}))
    queue = queue_for(tmp_path, service, settings(auto_upload=True, wigle_token=""))
    preview = queue.preview([path], ["wdgwars"])["files"][0]["services"]["wdgwars"]
    assert preview["state"] == "unknown"
    assert queue.offer([path])["queued"] == 0
    assert queue.wait_idle(5) and not service.asked
    assert queue.outcomes(digest()) == {}
    assert queue.enqueue([path], ["wdgwars"], user="tester", confirmed=True)["queued"] == 1
    assert queue.wait_idle(5)
    entries = [row["wdgwars"] for row in Ledger(ledger).entries().values()]
    assert old in entries and len(entries) == 2
    new, = [row for row in entries if row["ref"] == "3"]
    assert new["sha256"] == digest() and new["tries"] == 1 and "sent" not in new


def test_automatic_offers_do_not_restart_retries_or_send_replacement_bytes(tmp_path):
    path = survey(tmp_path)
    service = Service((503, ""), (200, {"ok": True}))
    load = settings(auto_upload=True, wigle_token="")
    queue = queue_for(tmp_path, service, load)
    assert queue.offer([path])["queued"] == 1 and queue.wait_idle(5)
    assert queue.outcomes(digest())["wdgwars"]["state"] == W.RETRY
    assert queue.offer([path])["queued"] == 0
    assert queue.wait_idle(5) and len(service.asked) == 1
    other = survey(tmp_path, "separate.wigle.csv", CSV + b"\n")
    assert queue.offer([other])["queued"] == 1
    assert queue.wait_idle(5) and len(service.asked) == 2
    assert queue.outcomes(digest())["wdgwars"]["state"] == W.RETRY
    path.write_bytes(OTHER_CSV)
    queue.retry()
    assert queue.wait_idle(5) and len(service.asked) == 2
    queue.close()
    queue = queue_for(tmp_path, service, load)
    assert queue.offer([path])["queued"] == 0
    assert queue.wait_idle(5) and len(service.asked) == 2
    assert queue.outcomes(digest())["wdgwars"]["state"] == W.RETRY
    assert queue.outcomes(digest(OTHER_CSV)) == {}


def test_replacing_a_file_while_it_waits_does_not_transfer_confirmation(tmp_path):
    service = Service((200, {"ok": True}))
    queue = queue_for(tmp_path, service)
    path = survey(tmp_path)
    assert queue._queue([Q.upload_file(path)], ["wdgwars"])["queued"] == 1
    path.write_bytes(OTHER_CSV)
    queue.retry()
    assert queue.wait_idle(5) and not service.asked
    assert queue.outcomes(digest())["wdgwars"]["state"] == Q.PENDING
    assert queue.outcomes(digest(OTHER_CSV)) == {}


@pytest.mark.parametrize("answer", ['{"success":true}', ""])
def test_an_answered_file_is_not_sent_twice_if_both_saves_fail(tmp_path, monkeypatch, answer):
    service = Service((200, answer), (200, {"success": True}))
    queue = queue_for(tmp_path, service)
    save = queue._ledger._save
    first = survey(tmp_path)
    attempts = []

    def refuse_answer(rows):
        if rows[first.name]["wigle"]["state"] != "pending" and len(attempts) < 2:
            attempts.append(rows)
            raise OSError("busy")
        save(rows)

    monkeypatch.setattr(queue._ledger, "_save", refuse_answer)
    queue.enqueue([first], ["wigle"], user="test", confirmed=True)
    assert queue.wait_idle(5) and len(attempts) == 2 and queue.state()["failures"] == 1
    second = survey(tmp_path, "second.wigle.csv", OTHER_CSV)
    queue.enqueue([second], ["wigle"], user="test", confirmed=True)
    assert queue.wait_idle(5)
    assert [CSV in body for _, _, _, body in service.asked] == [True, False]
    waiting, = queue.state()["waiting_files"]
    assert waiting["key"] == first.name and not waiting["ready"]


@pytest.mark.parametrize("failure", ["request", "getresponse", "read"])
@pytest.mark.parametrize("service,kind", [
    ("wigle", "wigle"), ("wdgwars", "wigle"), ("wdgwars", "aircraft_gz"), ("wdgwars", "mesh_gz"),
])
def test_failure_before_or_after_a_file_went_out(tmp_path, monkeypatch, failure, service, kind):
    remote = Replies(monkeypatch)
    remote.failure = failure
    remote.replies.append((200, ""))
    if kind == "mesh_gz":
        path = mesh_file(tmp_path, [node("0123abcd")])
    elif kind == "aircraft_gz":
        path = survey(tmp_path, "drive.aircraft.json.gz", gzip.compress(b"{}"))
    else:
        path = survey(tmp_path)
    queue = queue_for(tmp_path, W.https_request)
    queue.enqueue([path], [service], confirmed=True, user="tester")
    assert queue.wait_idle(5) and len(remote.calls) == 1
    row = queue.state()["services"][service]["last"]
    if failure == "request" or kind == "mesh_gz":
        assert row["state"] == "retry" and "could not be reached" in row["detail"]
    else:
        assert row["state"] == "unconfirmed" and row["ref"] == ""
        assert row["detail"] == (W.PROVIDERS[service].label + " gave no answer after the whole "
                                 "file went out. Check your uploads there before sending again.")
    assert "private" not in str(row)


@pytest.mark.parametrize("service", ["wigle", "wdgwars"])
@pytest.mark.parametrize("size", [67108864, 67108865])
@pytest.mark.parametrize("via_provider", [False, True])
def test_csv_upload_reads_once_up_to_the_limit(tmp_path, monkeypatch, service, size, via_provider):
    from tests.test_wardrive_upload_sends_only_a_wigle_csv import _Reads

    settings()
    path = tmp_path / "large.wigle.csv"
    row = b"00:11:22:33:44:55,cafe\n"
    count, tail = divmod(size - len(CSV), len(row))
    with path.open("wb") as stream:
        stream.write(CSV)
        stream.write(row * (count - 1))
        stream.write(row[:-1] + b"x" * tail + b"\n")
    assert path.stat().st_size == size
    reads, calls = [], []
    monkeypatch.setattr(W, "open", lambda path, mode: _Reads(path, reads), raising=False)

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        assert body.count(b'name="file"') == 1
        start = body.index(b"\r\n\r\n") + 4
        assert body[start + size:].startswith(b"\r\n--")
        assert hashlib.sha256(memoryview(body)[start:start + size]).hexdigest() == Q._digest(path)
        return 200, '{"success":true}'

    if via_provider:
        result = Q.ServiceProvider(service, transport=transport).send(Q.upload_file(path))
    else:
        result = W.send_file(service, path, keys.key(service), kind="wigle", transport=transport)
    assert reads == [67108865]
    if size > 67108864:
        assert calls == [] and result["state"] == "rejected"
    else:
        assert calls == ["POST"]


@pytest.mark.parametrize("service", ["wigle", "wdgwars"])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("other", [False, True])
def test_queue_never_follows_a_redirect(tmp_path, monkeypatch, service, status, other):
    remote = Replies(monkeypatch)
    host = "api.wigle.net" if service == "wigle" else "wdgwars.pl"
    remote.location = "https://" + ("other.invalid" if other else host) + "/elsewhere"
    remote.replies.append((status, '{"message":"duplicate","ok":true,"success":true}'))
    queue = queue_for(tmp_path, W.https_request)
    queue.enqueue([survey(tmp_path)], [service], user="test", confirmed=True)
    assert queue.wait_idle(5)
    assert [call[:2] for call in remote.calls] == [(host, "POST")]
    answer = queue.outcomes(digest())[service]
    assert answer["state"] == "rejected" and "redirect" in answer["detail"]


@pytest.mark.parametrize("end", ["done", "failed", "pending", "timeout", "stopped"])
def test_a_job_is_checked_without_reposting_the_file(tmp_path, monkeypatch, end):
    remote = Replies(monkeypatch)
    remote.replies.append((202, json.dumps({"ok": True, "job_id": 42,
                                           "poll_url": "https://other.invalid/elsewhere"})))
    states = ["queued", "processing", end] if end in ("done", "failed") else ["queued"] * 7
    for state in states:
        remote.replies.append((200, json.dumps({"ok": True, "job_id": 42, "status": state,
                                               "result": {"imported": 900, "captured": 30}})))

    def request(*args):
        if len(remote.calls) == 2 and end == "stopped":
            queue.cancel_all()
            raise W.UploadStopped
        remote.failure = "getresponse" if end == "timeout" and len(remote.calls) == 2 else None
        return W.https_request(*args)

    queue = queue_for(tmp_path, request)
    queue.enqueue([survey(tmp_path)], ["wdgwars"], user="test", confirmed=True)
    assert queue.wait_idle(5)
    result = queue.outcomes(digest())["wdgwars"]
    assert result["state"] == {"done": "done", "failed": "rejected"}.get(end, "unconfirmed")
    if end != "failed":
        assert result["ref"] == "42"
    reads = 1 if end == "stopped" else len(states)
    assert remote.waits == [2.0] + [3.0] * (1 if end == "stopped" else reads - 1)
    first, *rest = remote.calls
    assert first[:3] == ("wdgwars.pl", "POST", "/api/v2/upload-csv")
    assert len(rest) == reads
    for host, method, path, headers, body, timeout in rest:
        assert (host, method, path) == ("wdgwars.pl", "GET", "/api/v2/upload-job/42")
        assert headers["X-API-Key"] == WDG_KEY and body is None and timeout == W.TEST_TIMEOUT


def test_unconfirmed_bytes_need_a_deliberate_resend_even_after_restart(tmp_path):
    service = Service((200, ""), (200, ""), (200, '{"success":true}'))
    load = settings(auto_upload=True)
    path = survey(tmp_path)
    queue = queue_for(tmp_path, service, load)
    assert queue.offer([path])["queued"] == 2 and queue.wait_idle(5)
    for destination in queue.state()["services"].values():
        assert destination["unconfirmed"] == 1
        assert not any(destination[k] for k in ("sent", "waiting", "nothing", "refused"))
    assert queue.state()["waiting_files"] == []
    assert queue.offer([path])["queued"] == 0
    queue.cancel_all()
    queue.close()
    queue = queue_for(tmp_path, service, load)
    assert not queue._ledger.incomplete and queue._next(set(), set()) is None
    assert queue.retry()["reopened"] == queue.retry(path.name)["reopened"] == 0
    assert queue.test("wigle")["wigle"]["ok"] and queue.wait_idle(5)
    assert queue.offer([path])["queued"] == 0
    for again in (False, 1, "true"):
        result = queue.enqueue([path], ["wigle"], user="test", confirmed=True, again=again)
        assert result["queued"] == 0 and "Check your uploads" in result["skipped"][0]["reason"]
    check = queue.enqueue([path], ["wigle", "wdgwars"], user="test", confirmed=False)
    assert check["again"] == 2 and "second copy" in check["reasons"][1]
    assert all(label in check["reasons"][1] for label in ("WiGLE", "WDG Wars"))
    path.write_bytes(OTHER_CSV)
    assert queue.enqueue([path], ["wigle"], user="test", confirmed=False)["again"] == 0
    path.write_bytes(CSV)
    before = queue.admit()
    queue.cancel_all()
    assert queue.enqueue([path], ["wigle"], user="test", confirmed=True, again=True,
                         asked_at=before)["stopped"]
    assert queue.wait_idle(5) and [call[0] for call in service.asked] == ["POST", "POST", "GET"]
    assert queue.enqueue([path], ["wigle"], user="test", confirmed=True, again=True)["queued"] == 1
    assert queue.wait_idle(5) and len(service.asked) == 4
    rows = Ledger(tmp_path / "ledger.json").get(path.name)
    assert rows["wigle"]["state"] == "done" and rows["wigle"]["tries"] == 2
    assert rows["wdgwars"]["state"] == "unconfirmed" and rows["wdgwars"]["tries"] == 1


def test_review_checks_only_known_names_and_counts_only_matching_versions(tmp_path, monkeypatch):
    service = Service((200, '{"success":true}'), (200, ""))
    queue = queue_for(tmp_path, service)
    path = survey(tmp_path)
    queue.enqueue([path], ["wigle"], confirmed=True, user="test")
    assert queue.wait_idle(5)
    path.write_bytes(OTHER_CSV)
    queue.enqueue([path], ["wigle"], confirmed=True, user="test")
    assert queue.wait_idle(5)
    read = Q._digest
    seen = []

    def trace(file):
        seen.append(file)
        return read(file)

    monkeypatch.setattr(Q, "_digest", trace)
    other = survey(tmp_path, "new.wigle.csv")
    result = queue.enqueue([path, other], ["wigle", "wdgwars"], user="test", confirmed=False)
    assert seen == [path] and result["again"] == 1
    assert "WiGLE" in result["reasons"][1] and "WDG Wars" not in result["reasons"][1]
    preview = queue.preview([path], ["wigle"])["files"][0]
    assert preview["services"]["wigle"]["state"] == "unconfirmed"
    assert queue.enqueue([path], ["wigle"], user="test", confirmed=True)["queued"] == 0
    path.write_bytes(CSV)
    assert queue.enqueue([path], ["wigle"], user="test", confirmed=False)["again"] == 0
    assert json.loads((tmp_path / "ledger.json").read_text())["version"] == 1
    assert len(service.asked) == 2
