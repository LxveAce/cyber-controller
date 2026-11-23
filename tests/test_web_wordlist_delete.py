"""DELETE /api/wordlists/<name>: an installed wordlist is deleted by its name, and not while a
crack is reading it."""
from __future__ import annotations

import os
import threading

import pytest

pytest.importorskip("flask")

from src.core import crack_pipeline, kept_files, native_crack
from src.core import wordlist_manager as wl
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.capture import CaptureRecord
from src.ui.web.app import create_app

TOKEN = {"X-CSRF-Token": "tok"}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    path = tmp_path / "wordlists"
    path.mkdir()
    monkeypatch.setenv("CC_WORDLIST_DIR", str(path))
    return path


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    def __init__(self, signed_in=True, capture_store=None):
        self.records = Records()
        self.app, self.socketio = create_app(
            DeviceManager(), FlashEngine(), EventBus(), TargetPool(), audit=self.records,
            capture_store=capture_store)
        self.work = []
        self.socketio.start_background_task = self._start_work
        self.client = self.app.test_client()
        if signed_in:
            with self.client.session_transaction() as sess:
                sess["authenticated"] = True
                sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
                sess["csrf"] = "tok"
                sess["user"] = "admin"

    def _start_work(self, target, *args, **how):
        """Background work on a thread the test keeps, so that it can wait for it to end."""
        thread = threading.Thread(target=target, args=args, kwargs=how)
        thread.start()
        self.work.append(thread)
        return thread

    def wait_for_work(self):
        for thread in self.work:
            thread.join()

    def delete(self, name, headers=TOKEN):
        return self.client.delete(f"/api/wordlists/{name}", headers=headers)

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()


@pytest.fixture
def rig():
    made = []

    def make(**how):
        made.append(Rig(**how))
        return made[-1]

    yield make
    for one in made:
        one.close()


def test_an_installed_list_is_deleted_and_the_record_names_it(folder, rig):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    (folder / "other.txt").write_text("two\n", encoding="utf-8")
    one = rig()

    answer = one.delete("mine.txt")

    assert answer.status_code == 200 and answer.get_json() == {"deleted": "mine.txt"}
    assert os.listdir(folder) == ["other.txt"]
    assert one.records.made == [("wordlist_delete", {"user": "admin", "name": "mine.txt"})]


def test_a_name_the_folder_does_not_hold_is_404_with_words_and_no_record(folder, rig):
    one = rig()

    answer = one.delete("absent.txt")

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "There is no installed wordlist called absent.txt."}
    assert one.records.made == []


def test_a_bundled_list_is_404_and_stays(folder, rig):
    bundled = wl.bundled_wordlists()[0]
    one = rig()

    answer = one.delete(bundled["name"])

    assert answer.status_code == 404
    assert os.path.isfile(bundled["path"])


@pytest.mark.skipif(os.sep != "\\", reason="a backslash is a folder mark on Windows only")
def test_a_name_that_reaches_a_file_outside_the_folder_or_in_a_folder_of_it_is_404(
        folder, rig, tmp_path):
    (tmp_path / "outer.txt").write_text("outside\n", encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub" / "inner.txt").write_text("inside\n", encoding="utf-8")
    one = rig()

    for name in ("..%5Couter.txt", "sub%5Cinner.txt"):
        assert one.delete(name).status_code == 404, name

    assert (tmp_path / "outer.txt").read_text("utf-8") == "outside\n"
    assert (folder / "sub" / "inner.txt").read_text("utf-8") == "inside\n"


@pytest.mark.skipif(os.name != "nt", reason="a colon names a data stream on Windows only")
def test_a_name_with_a_colon_that_reaches_a_data_stream_of_a_file_is_404(folder, rig):
    (folder / "held").write_text("kept\n", encoding="utf-8")
    with open(folder / "held:stream.txt", "w", encoding="utf-8") as stream:
        stream.write("hidden\n")
    one = rig()

    assert one.delete("held:stream.txt").status_code == 404

    with open(folder / "held:stream.txt", encoding="utf-8") as stream:
        assert stream.read() == "hidden\n"


def test_a_folder_called_like_a_list_is_404_and_stays(folder, rig):
    (folder / "folder.txt").mkdir()
    (folder / "folder.txt" / "inner.txt").write_text("inside\n", encoding="utf-8")

    assert rig().delete("folder.txt").status_code == 404

    assert (folder / "folder.txt" / "inner.txt").is_file()


def test_the_request_token_and_a_sign_in_are_needed(folder, rig):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")

    assert rig().delete("mine.txt", headers={}).status_code in (400, 403)
    assert rig(signed_in=False).delete("mine.txt").status_code == 401
    assert os.listdir(folder) == ["mine.txt"]


def test_only_a_delete_removes_a_list(folder, rig):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    one = rig()

    for method in (one.client.get, one.client.post, one.client.put):
        assert method("/api/wordlists/mine.txt", headers=TOKEN).status_code == 405
    assert os.listdir(folder) == ["mine.txt"]


def test_a_list_the_system_refuses_to_delete_is_409_with_the_systems_words(
        folder, rig, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")

    def refuse(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(kept_files.os, "remove", refuse)
    one = rig()

    answer = one.delete("mine.txt")

    assert answer.status_code == 409
    assert answer.get_json() == {
        "error": "mine.txt was not deleted. The system said: Permission denied."}
    assert os.listdir(folder) == ["mine.txt"] and one.records.made == []


# -- while a crack reads the list -------------------------------------------------------------

def _store():
    store = CaptureStore()
    store.add(CaptureRecord(bssid="fc:69:0c:15:82:64", ssid="netbyte", capture_type="pmkid",
                            device_source="COM4", hc22000_line=_pmkid_line()))
    return store


def _pmkid_line(pw="password1", essid="netbyte"):
    ap = bytes.fromhex("fc690c158264")
    sta = bytes.fromhex("f4747f87f9f4")
    pmkid = native_crack.compute_pmkid(native_crack.pmk(pw, essid), ap, sta)
    return f"WPA*01*{pmkid.hex()}*{ap.hex()}*{sta.hex()}*{essid.encode().hex()}***"


class StandInCrack:
    """A crack that reads its list for as long as the test lets it."""

    def __init__(self, monkeypatch):
        self.reading = threading.Event()
        self.let_go = threading.Event()
        monkeypatch.setattr(crack_pipeline, "run_native", self)

    def __call__(self, capture_path, wordlist, emit, **_how):
        self.reading.set()
        assert self.let_go.wait(10), "the test never let the crack end"
        return crack_pipeline.CrackResult(cracked=False, detail="stood in")


def _start(one, store, wordlist):
    return one.client.post(
        "/api/crack/run", headers=TOKEN,
        json={"consent": True, "capture_key": store.all()[0].key, "wordlist": str(wordlist)})


def test_a_list_a_crack_is_reading_is_409_until_the_crack_ends(folder, rig, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    (folder / "other.txt").write_text("two\n", encoding="utf-8")
    store = _store()
    one = rig(capture_store=store)
    crack = StandInCrack(monkeypatch)
    assert _start(one, store, folder / "mine.txt").status_code == 202
    assert crack.reading.wait(10)

    held = one.delete("mine.txt")
    another = one.delete("other.txt")

    assert held.status_code == 409
    assert held.get_json() == {
        "error": "A crack is reading mine.txt. Delete it when the crack ends."}
    assert (folder / "mine.txt").is_file()
    assert another.status_code == 200, "a list the crack does not read goes"

    crack.let_go.set()
    one.wait_for_work()
    answer = one.delete("mine.txt")
    assert answer.status_code == 200 and os.listdir(folder) == []


def test_a_crack_that_reads_a_list_by_another_spelling_of_its_path_holds_it(
        folder, rig, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    (folder / "sub").mkdir()
    store = _store()
    one = rig(capture_store=store)
    crack = StandInCrack(monkeypatch)
    spelled = os.sep.join([str(folder), "sub", "..", "mine.txt"])
    assert _start(one, store, spelled).status_code == 202
    assert crack.reading.wait(10)

    assert one.delete("mine.txt").status_code == 409

    crack.let_go.set()
    one.wait_for_work()


def test_a_crack_that_reads_a_list_of_the_same_name_elsewhere_does_not_hold_this_one(
        folder, rig, monkeypatch, tmp_path):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    elsewhere = tmp_path / "theirs"
    elsewhere.mkdir()
    (elsewhere / "mine.txt").write_text("two\n", encoding="utf-8")
    store = _store()
    one = rig(capture_store=store)
    crack = StandInCrack(monkeypatch)
    assert _start(one, store, elsewhere / "mine.txt").status_code == 202
    assert crack.reading.wait(10)

    assert one.delete("mine.txt").status_code == 200
    assert (elsewhere / "mine.txt").is_file()

    crack.let_go.set()
    one.wait_for_work()


def test_a_name_the_folder_does_not_hold_is_404_while_a_crack_runs(folder, rig, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    store = _store()
    one = rig(capture_store=store)
    crack = StandInCrack(monkeypatch)
    assert _start(one, store, folder / "mine.txt").status_code == 202
    assert crack.reading.wait(10)

    assert one.delete("absent.txt").status_code == 404

    crack.let_go.set()
    one.wait_for_work()


#: How long a crack that is asked to start is given to claim the crack lock while a delete holds it.
#: Nothing is waited for when the lock is held: the time is the most a missing lock is let through.
START_GIVEN = 1.0


def test_a_crack_cannot_start_between_the_check_and_the_delete(folder, rig, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    store = _store()
    one = rig(capture_store=store)
    crack = StandInCrack(monkeypatch)
    started, answers = threading.Event(), []
    real_delete = wl.delete_installed

    def start_a_crack():
        answers.append(_start(one, store, folder / "mine.txt"))
        started.set()

    def delete_while_a_crack_asks_to_start(name):
        threading.Thread(target=start_a_crack).start()
        answers.append(started.wait(START_GIVEN))
        return real_delete(name)

    monkeypatch.setattr(wl, "delete_installed", delete_while_a_crack_asks_to_start)

    deleted = one.delete("mine.txt")

    assert deleted.status_code == 200
    assert answers[0] is False, "a crack started while the list was being deleted"
    assert started.wait(10), "the crack never got to start"
    assert answers[1].status_code == 202
    assert crack.reading.wait(10)
    crack.let_go.set()
    one.wait_for_work()


@pytest.mark.skipif(os.name != "nt", reason="this system deletes a file that is open")
def test_on_windows_a_list_that_is_open_is_409_in_use_with_the_systems_words(folder, rig):
    path = folder / "mine.txt"
    path.write_text("one\n", encoding="utf-8")
    one = rig()

    with open(path, "rb"):
        answer = one.delete("mine.txt")

    assert answer.status_code == 409
    assert answer.get_json()["error"].startswith(
        "mine.txt is in use, so it was not deleted. It can be deleted when that is done. "
        "The system said: ")
    assert path.is_file() and one.records.made == []
