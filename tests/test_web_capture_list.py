"""/api/captures says what the capture list is beside its rows, and one capture is deleted by
its key."""
from __future__ import annotations

import inspect
import json
import threading

import pytest

pytest.importorskip("flask")

from src.core import capture_store
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.capture import CaptureRecord
from src.ui.web.app import create_app

TOKEN = {"X-CSRF-Token": "tok"}
#: How long a wait may take before the test is taken for one that hangs. No answer depends on it.
HANG = 120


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
    """The real app around a capture list of the test's own."""

    def __init__(self, store):
        self.store, self.records = store, Records()
        self.app, self.socketio = create_app(DeviceManager(), FlashEngine(), EventBus(),
                                             TargetPool(), audit=self.records,
                                             capture_store=store)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"


def _capture(n: int, **fields) -> CaptureRecord:
    return CaptureRecord(bssid=f"02:00:00:00:00:{n:02x}", capture_type="pmkid", **fields)


def test_the_list_s_state_stands_beside_its_rows():
    store = CaptureStore()
    store.add(_capture(1, ssid="LabNet"))
    body = Rig(store).client.get("/api/captures").get_json()

    assert [(row["ssid"], row["other_keys"]) for row in body["captures"]] == [("LabNet", [])]
    assert {name: value for name, value in body.items() if name != "captures"} == {
        "kept": 1, "limit": 5000, "refused": 0, "full": False, "unread": 0,
        "other_key_rows": 0, "saved": True, "problem": ""}


def _two_recovered_keys(path) -> None:
    """A saved list that holds two recovered keys of one network, one as text and one as bytes,
    and a network with none."""
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    path.write_text(json.dumps([
        first, {**first, "password": "", "password_hex": "6d6164652d75702d74776f"},
        _capture(2).to_dict()]), encoding="utf-8")


def test_a_capture_shows_the_other_recovered_keys_its_saved_rows_hold(tmp_path):
    path = tmp_path / "captures.json"
    _two_recovered_keys(path)
    body = Rig(CaptureStore(persist_path=str(path))).client.get("/api/captures").get_json()

    assert [(row["key"], row["password"], row["other_keys"]) for row in body["captures"]] == [
        (_capture(1).key, "made-up-one", [{"ssid": "", "password": "", "password_hex":
                                            "6d6164652d75702d74776f"}]),
        (_capture(2).key, "", [])]
    assert (body["other_key_rows"], body["unread"]) == (1, 0)


KEYS = ("made-up-one", "made-up-two", "6d6164652d75702d74776f")


def test_both_recovered_keys_are_kept_until_the_person_deletes_their_capture(tmp_path, caplog):
    path = tmp_path / "captures.json"
    _two_recovered_keys(path)
    cannot_be_read = {**_capture(1).to_dict(), "a_field_of_a_later_version": 1}
    path.write_text(json.dumps([*json.loads(path.read_text("utf-8")), cannot_be_read]),
                    encoding="utf-8")

    def both_shown(rig):
        (shown,) = [row for row in rig.client.get("/api/captures").get_json()["captures"]
                    if row["key"] == _capture(1).key]
        assert (shown["password"], shown["other_keys"]) == ("made-up-one", [
            {"ssid": "", "password": "", "password_hex": "6d6164652d75702d74776f"}])

    with caplog.at_level("DEBUG"):
        first = CaptureStore(persist_path=str(path))
        both_shown(Rig(first))
        assert first.add(_capture(1, ssid="LabNet")) is False
        second = Rig(CaptureStore(persist_path=str(path)))
        both_shown(second)
        assert second.store.get(_capture(1).key).ssid == "LabNet"

        answer = second.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)

        assert (answer.status_code, answer.get_json()) == (200, {
            "deleted": _capture(1).key, "other_key_rows": 1, "other_key_networks": [""],
            "saved": True, "problem": ""})
        assert second.records.made == [("capture_delete", {
            "user": "admin", "key": _capture(1).key, "other_key_rows": 1,
            "other_key_networks": [""], "saved": True})]
        after = CaptureStore(persist_path=str(path))
    assert (after.get(_capture(1).key), after.other_keys(_capture(1).key)) == (None, [])
    assert [c.key for c in after.all()] == [_capture(2).key]
    assert after.rows_held_apart() == [cannot_be_read]
    said = json.dumps([answer.get_json(), second.records.made]) + caplog.text
    assert [key for key in KEYS if key in said] == []
    assert [key for key in KEYS if key in path.read_text("utf-8")] == []


def test_one_capture_is_deleted_by_its_key_and_recorded(tmp_path):
    path = tmp_path / "captures.json"
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(1))
    store.add(_capture(2))
    rig = Rig(store)

    answer = rig.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {
        "deleted": _capture(1).key, "other_key_rows": 0, "other_key_networks": [],
        "saved": True, "problem": ""})
    assert [c.key for c in store.all()] == [_capture(2).key]
    assert [row["bssid"] for row in json.loads(path.read_text("utf-8"))] == [_capture(2).bssid]
    assert rig.records.made == [("capture_delete", {"user": "admin", "key": _capture(1).key,
                                                    "other_key_rows": 0,
                                                    "other_key_networks": [], "saved": True})]


def test_a_delete_that_was_not_saved_says_so(tmp_path, monkeypatch):
    path = tmp_path / "captures.json"
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(1, crack_status="cracked", password="made-up-for-a-test"))
    rig = Rig(store)

    def full_disk(_source, _target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(capture_store.os, "replace", full_disk)
    answer = rig.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)
    monkeypatch.undo()

    assert (answer.status_code, answer.get_json()) == (200, {
        "deleted": _capture(1).key, "other_key_rows": 0, "other_key_networks": [],
        "saved": False,
        "problem": "The capture list could not be saved. The system said: No space left on "
                   "device. Captures since then are kept until the app closes."})
    assert rig.records.made == [("capture_delete", {"user": "admin", "key": _capture(1).key,
                                                    "other_key_rows": 0,
                                                    "other_key_networks": [], "saved": False})]
    assert CaptureStore(persist_path=str(path)).get(_capture(1).key).password == (
        "made-up-for-a-test")


def test_a_capture_with_no_bssid_is_deleted_by_its_key():
    store = CaptureStore()
    store.add(CaptureRecord(bssid="", capture_type="eapol"))

    answer = Rig(store).client.delete("/api/captures/eapol:", headers=TOKEN)

    assert (answer.status_code, store.count) == (200, 0)


def test_a_delete_leaves_the_capture_file_the_record_names(tmp_path):
    kept = tmp_path / "handshake.pcap"
    kept.write_bytes(b"the bytes of a capture")
    store = CaptureStore()
    store.add(_capture(1, pcap_path=str(kept), hc22000_path=str(kept)))

    assert Rig(store).client.delete(f"/api/captures/{_capture(1).key}",
                                    headers=TOKEN).status_code == 200
    assert kept.read_bytes() == b"the bytes of a capture"


@pytest.mark.parametrize("store", [CaptureStore(), None])
def test_a_key_the_list_does_not_hold_is_404(store):
    rig = Rig(store)
    answer = rig.client.delete("/api/captures/pmkid:02:00:00:00:00:09", headers=TOKEN)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "There is no capture pmkid:02:00:00:00:00:09."}
    assert rig.records.made == []


def test_a_delete_needs_the_page_s_token():
    store = CaptureStore()
    store.add(_capture(1))
    rig = Rig(store)

    for headers in ({}, {"X-CSRF-Token": "another"}):
        assert rig.client.delete(f"/api/captures/{_capture(1).key}",
                                 headers=headers).status_code == 403
    assert store.count == 1
    assert rig.records.made == []


def test_a_delete_needs_a_session():
    store = CaptureStore()
    store.add(_capture(1))
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           capture_store=store)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["csrf"] = "tok"

    answer = client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)
    assert answer.status_code in (401, 302, 403)
    assert store.count == 1


def test_a_capture_whose_key_has_a_slash_is_deleted_by_it():
    store = CaptureStore()
    store.add(CaptureRecord(bssid="aa/bb", capture_type="pmkid"))

    answer = Rig(store).client.delete("/api/captures/pmkid:aa/bb", headers=TOKEN)

    assert (answer.status_code, answer.get_json()["deleted"], store.count) == (
        200, "pmkid:aa/bb", 0)


@pytest.mark.parametrize("bssid", ["aa//bb", "aa/", "/aa", "aa///bb//"])
def test_a_capture_whose_key_has_slashes_together_or_at_an_end_is_deleted_by_it(bssid):
    store = CaptureStore()
    store.add(CaptureRecord(bssid=bssid, capture_type="pmkid"))
    store.add(CaptureRecord(bssid="aa/bb", capture_type="pmkid"))

    answer = Rig(store).client.delete(f"/api/captures/pmkid:{bssid}", headers=TOKEN)

    assert (answer.status_code, [c.key for c in store.all()]) == (200, ["pmkid:aa/bb"])


def test_the_capture_a_crack_runs_for_is_not_deleted_until_the_crack_ends(tmp_path, monkeypatch):
    from src.core import crack_pipeline

    started, finish = threading.Event(), threading.Event()

    def cracking(*_args, **_kwargs):
        started.set()
        assert finish.wait(HANG)
        return crack_pipeline.CrackResult(cracked=False, detail="key not in wordlist")

    monkeypatch.setattr(crack_pipeline, "run_native", cracking)
    line = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("made-up-for-a-test\n", encoding="utf-8")
    store = CaptureStore()
    for n in (1, 2):
        store.add(_capture(n, hc22000_line=line))
    store.add(_capture(3))
    rig = Rig(store)
    rig.socketio.emit = lambda *_args, **_kwargs: None
    workers: list[threading.Thread] = []

    def start(work, *args):
        workers.append(threading.Thread(target=work, args=args))
        workers[-1].start()
        return workers[-1]

    rig.socketio.start_background_task = start

    def crack(n):
        return rig.client.post("/api/crack/run", headers=TOKEN, json={
            "consent": True, "capture_key": _capture(n).key, "wordlist": str(wordlist)})

    assert crack(1).status_code == 202 and started.wait(HANG)
    try:
        assert crack(2).status_code == 409
        held = rig.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)
        assert (held.status_code, held.get_json()) == (409, {
            "error": "That capture is being cracked. Stop the crack, or delete it when the "
                     "crack ends."})
        assert store.get(_capture(1).key) is not None
        assert [action for action, _details in rig.records.made] == ["crack_run"]
        other = rig.client.delete(f"/api/captures/{_capture(2).key}", headers=TOKEN)
        assert other.status_code == 200
    finally:
        finish.set()

    (worker,) = workers
    worker.join(HANG)
    assert not worker.is_alive()
    after = rig.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)
    assert after.status_code == 200
    assert [c.key for c in store.all()] == [_capture(3).key]
    assert [(action, details["key"]) for action, details in rig.records.made[1:]] == [
        ("capture_delete", _capture(2).key), ("capture_delete", _capture(1).key)]


def _crack_lock(app):
    view = inspect.unwrap(app.view_functions["api_capture_delete"])
    return view.__closure__[view.__code__.co_freevars.index("_crack_lock")].cell_contents


@pytest.mark.parametrize("put_back", [False, True], ids=["deleted", "deleted and captured again"])
def test_a_capture_deleted_while_its_crack_starts_is_not_cracked(tmp_path, monkeypatch, put_back):
    from src.core import crack_pipeline

    store = CaptureStore()
    store.add(_capture(1, pmkid="00" * 16))
    rig = Rig(store)
    deleted: list[int] = []

    def deleted_meanwhile(_wordlist):
        deleted.append(rig.client.delete(f"/api/captures/{_capture(1).key}",
                                         headers=TOKEN).status_code)
        if put_back:
            store.add(_capture(1, pmkid="11" * 16))

    monkeypatch.setattr(crack_pipeline, "validate_wordlist", deleted_meanwhile)
    monkeypatch.setattr(crack_pipeline, "hashline_from_capture", lambda _record: "WPA*01*made")
    monkeypatch.setattr(crack_pipeline, "write_hc22000", lambda _line, _path: None)
    started: list = []
    rig.socketio.start_background_task = lambda work, *_args: started.append(work)

    run = rig.client.post("/api/crack/run", headers=TOKEN, json={
        "consent": True, "capture_key": _capture(1).key, "wordlist": "words.txt"})

    assert deleted == [200]
    assert (run.status_code, run.get_json()) == (400, {
        "error": "That capture was deleted just now, so no crack was started. "
                 "Choose another capture."})
    assert started == []
    assert [action for action, _details in rig.records.made] == ["capture_delete"]


def test_a_crack_of_a_capture_the_list_does_not_hold_asks_for_one(monkeypatch):
    from src.core import crack_pipeline

    rig = Rig(CaptureStore())
    checked: list[str] = []
    monkeypatch.setattr(crack_pipeline, "validate_wordlist", checked.append)
    started: list = []
    rig.socketio.start_background_task = lambda work, *_args: started.append(work)

    run = rig.client.post("/api/crack/run", headers=TOKEN, json={
        "consent": True, "capture_key": _capture(1).key, "wordlist": "words.txt"})

    assert (run.status_code, run.get_json()) == (400, {
        "error": "select a captured handshake first"})
    assert checked == [] and started == [] and rig.records.made == []


def test_a_delete_holds_the_crack_lock_for_the_removal_and_not_for_the_save(
        tmp_path, monkeypatch):
    store = CaptureStore(persist_path=str(tmp_path / "captures.json"))
    store.add(_capture(1))
    rig = Rig(store)
    lock = _crack_lock(rig.app)
    held: list[tuple[str, bool]] = []
    store.bus.subscribe("capture.removed", lambda _topic, _payload: held.append(
        ("removed", lock.locked())))
    real_replace = capture_store.os.replace

    def replace(source, target):
        held.append(("saved", lock.locked()))
        real_replace(source, target)

    monkeypatch.setattr(capture_store.os, "replace", replace)
    answer = rig.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)

    assert answer.status_code == 200
    assert held == [("removed", True), ("saved", False)]


def test_a_full_list_says_so_in_the_answer(monkeypatch):
    monkeypatch.setattr(capture_store, "MOST", 2)
    store = CaptureStore()
    for n in range(3):
        store.add(_capture(n))
    body = Rig(store).client.get("/api/captures").get_json()

    assert (len(body["captures"]), body["full"], body["refused"], body["limit"]) == (2, True, 1, 2)


def test_each_other_key_says_which_network_it_is_for_and_a_delete_names_them(tmp_path, caplog):
    # One access point that carried two networks, each with its own key.
    path = tmp_path / "captures.json"
    home = _capture(1, ssid="Home", crack_status="cracked", password="made-up-one").to_dict()
    path.write_text(json.dumps([home, {**home, "ssid": "Cafe", "password": "made-up-two"},
                                {**home, "ssid": "Cafe", "password": "made-up-three"}]),
                    encoding="utf-8")
    rig = Rig(CaptureStore(persist_path=str(path)))

    (shown,) = rig.client.get("/api/captures").get_json()["captures"]

    assert (shown["ssid"], shown["password"], shown["other_keys"]) == ("Home", "made-up-one", [
        {"ssid": "Cafe", "password": "made-up-two", "password_hex": ""},
        {"ssid": "Cafe", "password": "made-up-three", "password_hex": ""}])

    with caplog.at_level("DEBUG"):
        answer = rig.client.delete(f"/api/captures/{_capture(1).key}", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {
        "deleted": _capture(1).key, "other_key_rows": 2, "other_key_networks": ["Cafe"],
        "saved": True, "problem": ""})
    assert rig.records.made == [("capture_delete", {
        "user": "admin", "key": _capture(1).key, "other_key_rows": 2,
        "other_key_networks": ["Cafe"], "saved": True})]
    said = json.dumps([answer.get_json(), rig.records.made]) + caplog.text
    assert "made-up" not in said and "made-up" not in path.read_text("utf-8")
