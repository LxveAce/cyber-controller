"""/api/logs: the app's log files listed, and one deleted by its name, never the one the app
writes to now. No answer names a path.

The folder is the app's log folder in the suite's throwaway home, emptied for each test. A
handler of the test's own writes there, at a level no line of the run reaches.
"""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

import conftest
import pytest

pytest.importorskip("flask")

from src.core import log_files
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app

TOKEN = {"X-CSRF-Token": "tok"}
NAME = "cyber-controller.log"
FULL = ("The log file is full: 2 files of 200 bytes are kept. Nothing more is written to a file "
        "until one is deleted.")


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def folder():
    path = Path(log_files.folder())
    assert Path(conftest.TEST_HOME).resolve() in path.resolve().parents, path
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def writing(folder):
    """The app's own handler, on the root logger as the app puts it there."""
    root = logging.getLogger()
    made = []

    def start(path=None):
        handler = log_files.KeptLogHandler(str(path or folder / NAME), 200, 2, encoding="utf-8")
        handler.setLevel(logging.CRITICAL + 1)
        root.addHandler(handler)
        made.append(handler)
        return handler

    yield start
    for handler in made:
        root.removeHandler(handler)
        handler.close()


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    def __init__(self, signed_in=True):
        self.records = Records()
        self.app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                 audit=self.records)
        self.client = self.app.test_client()
        if signed_in:
            with self.client.session_transaction() as sess:
                sess["authenticated"] = True
                sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
                sess["csrf"] = "tok"
                sess["user"] = "admin"

    def logs(self):
        return self.client.get("/api/logs")

    def delete(self, name, headers=TOKEN):
        return self.client.delete(f"/api/logs/{name}", headers=headers)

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


def at(path: Path, seconds: int, text: str = "x") -> Path:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (seconds, seconds))
    return path


def line(n: int) -> logging.LogRecord:
    text = f"line {n:02d} ".ljust(50, "x")
    return logging.LogRecord("tests.web-logs", logging.INFO, __file__, 0, text, None, None)


def fill(handler, lines: int) -> None:
    for n in range(lines):
        handler.handle(line(n))


def no_path_in(answer) -> None:
    text = answer.get_data(as_text=True)
    for path in (log_files.folder(), str(Path.home())):
        for spelling in (path, path.replace("\\", "/"), path.replace("\\", "\\\\")):
            assert spelling not in text, spelling


# -- the list --------------------------------------------------------------------------------------

def test_the_files_are_listed_with_the_limit_and_no_path(folder, writing, rig):
    writing()
    at(folder / NAME, 3000)
    at(folder / "cyber-controller-1.log", 1000, "first\n")

    answer = rig().logs()

    assert answer.status_code == 200
    assert answer.get_json() == {
        "files": [
            {"name": NAME, "size": 1, "written": 3000, "current": True},
            {"name": "cyber-controller-1.log", "size": os.path.getsize(
                folder / "cyber-controller-1.log"), "written": 1000, "current": False}],
        "limit_bytes": 400, "full": False, "not_written": 0, "elsewhere": False}
    no_path_in(answer)


def test_a_full_log_says_so_and_how_many_lines_were_not_written(folder, writing, rig):
    fill(writing(), 9)

    answer = rig().logs().get_json()

    assert (answer["full"], answer["not_written"], answer["message"]) == (True, 3, FULL)


def test_the_app_s_own_limit_is_given_while_it_writes_to_no_file(folder, rig):
    answer = rig().logs().get_json()

    assert answer == {"files": [], "limit_bytes": 32 * 1024 * 1024, "full": False,
                      "not_written": 0, "elsewhere": False}


# -- a file the person named -----------------------------------------------------------------------

def test_a_log_written_elsewhere_lists_only_the_app_s_folder_and_names_no_other_place(
        folder, writing, rig, tmp_path):
    other = tmp_path / "chosen-place"
    other.mkdir()
    fill(writing(other / "chosen-name.log"), 9)
    at(folder / NAME, 3000)

    answer = rig().logs()

    assert answer.get_json() == {
        "files": [{"name": NAME, "size": 1, "written": 3000, "current": False}],
        "limit_bytes": 400, "full": True, "not_written": 3, "message": FULL, "elsewhere": True}
    assert "chosen" not in answer.get_data(as_text=True)
    assert sorted(os.listdir(other)) == ["chosen-name-1.log", "chosen-name.log"]


def test_while_the_log_is_written_elsewhere_the_app_s_own_file_can_be_deleted(folder, writing,
                                                                             rig, tmp_path):
    writing(tmp_path / "chosen-name.log")
    at(folder / NAME, 3000)

    answer = rig().delete(NAME)

    assert answer.status_code == 200 and answer.get_json()["files"] == []
    assert (tmp_path / "chosen-name.log").is_file()


def test_another_file_in_the_app_s_folder_is_elsewhere_too(folder, writing, rig):
    writing(folder / "chosen-name.log")

    assert rig().logs().get_json()["elsewhere"] is True


def test_a_log_folder_that_is_a_file_is_a_list_with_no_files(folder, rig):
    shutil.rmtree(folder)
    folder.write_text("not a folder\n", encoding="utf-8")
    try:
        one = rig()
        listed, deleted = one.logs(), one.delete("cyber-controller-1.log")

        assert listed.status_code == 200 and listed.get_json()["files"] == []
        assert deleted.status_code == 404
        assert folder.read_text(encoding="utf-8") == "not a folder\n"
        for answer in (listed, deleted):
            no_path_in(answer)
    finally:
        folder.unlink()
        folder.mkdir()


def test_a_log_folder_the_system_will_not_list_is_a_list_with_no_files(folder, writing, rig,
                                                                       monkeypatch):
    fill(writing(), 9)
    real = os.listdir

    def refused(path):
        if os.path.normcase(str(path)) == os.path.normcase(str(folder)):
            raise PermissionError(13, "Access is denied", str(path))
        return real(path)

    monkeypatch.setattr(log_files.os, "listdir", refused)

    answer = rig().logs()

    assert answer.status_code == 200
    assert {key: answer.get_json()[key] for key in ("files", "full", "not_written")} == {
        "files": [], "full": True, "not_written": 3}
    no_path_in(answer)


def test_nothing_is_listed_or_deleted_without_a_sign_in(folder, rig):
    at(folder / "cyber-controller-1.log", 100)
    one = rig(signed_in=False)

    assert one.logs().status_code == 401
    assert one.delete("cyber-controller-1.log").status_code == 401
    assert (folder / "cyber-controller-1.log").is_file()


# -- one deleted -----------------------------------------------------------------------------------

def test_one_file_is_deleted_and_the_answer_is_the_list_and_a_record_names_it(folder, writing,
                                                                               rig):
    writing()
    at(folder / "cyber-controller-1.log", 100)
    at(folder / "cyber-controller-2.log", 200)
    one = rig()

    answer = one.delete("cyber-controller-1.log")

    assert answer.status_code == 200
    assert [row["name"] for row in answer.get_json()["files"]] == [NAME, "cyber-controller-2.log"]
    assert answer.get_json() == one.logs().get_json()
    assert one.records.made == [("log_file_delete",
                                 {"user": "admin", "name": "cyber-controller-1.log"})]
    no_path_in(answer)


def test_once_a_file_is_deleted_a_full_log_writes_again(folder, writing, rig):
    handler = writing()
    fill(handler, 8)
    one = rig()
    assert one.logs().get_json()["full"] is True

    assert one.delete("cyber-controller-1.log").status_code == 200
    fill(handler, 1)

    answer = one.logs().get_json()
    assert (answer["full"], answer["not_written"], "message" in answer) == (False, 0, False)


def test_a_delete_that_makes_room_answers_that_the_log_is_not_full(folder, writing, rig):
    fill(writing(), 9)
    one = rig()

    answer = one.delete("cyber-controller-1.log")

    assert answer.status_code == 200
    for picture in (answer.get_json(), one.logs().get_json()):
        assert (picture["full"], picture["not_written"], "message" in picture) == (False, 3, False)


def test_a_delete_while_another_file_was_added_leaves_the_log_full(folder, writing, rig):
    fill(writing(), 9)
    at(folder / "cyber-controller-5.log", 100)
    one = rig()

    picture = one.delete("cyber-controller-1.log").get_json()

    assert (picture["full"], picture["message"]) == (True, FULL)


def test_a_file_that_is_not_there_is_404_with_words_and_no_record(folder, rig):
    one = rig()

    answer = one.delete("cyber-controller-3.log")

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "There is no log file called cyber-controller-3.log."}
    assert one.records.made == []


def test_the_file_the_app_writes_now_is_409_and_stays(folder, writing, rig):
    writing()
    one = rig()

    answer = one.delete(NAME)

    assert answer.status_code == 409
    assert answer.get_json() == {
        "error": "cyber-controller.log is the file the app is writing now, so it is not deleted."}
    assert (folder / NAME).is_file() and one.records.made == []


def test_a_file_of_the_folder_the_app_was_started_with_is_409_and_stays(folder, writing, rig):
    writing(folder / "cyber-controller-3.log")
    one = rig()

    answer = one.delete("cyber-controller-3.log")

    assert answer.status_code == 409
    assert answer.get_json() == {"error": "cyber-controller-3.log is the file the app is writing "
                                          "now, so it is not deleted."}
    assert (folder / "cyber-controller-3.log").is_file() and one.records.made == []
    assert one.logs().get_json()["files"][0]["current"] is True


@pytest.mark.skipif(os.name != "nt", reason="this system deletes a file that is open")
def test_a_file_another_program_holds_is_409_with_the_system_s_words(folder, rig):
    path = at(folder / "cyber-controller-1.log", 100)
    one = rig()

    with open(path, "rb"):
        answer = one.delete("cyber-controller-1.log")

    assert answer.status_code == 409
    assert answer.get_json()["error"].startswith(
        "cyber-controller-1.log is in use, so it was not deleted. ")
    assert "The system said: " in answer.get_json()["error"]
    assert path.is_file() and one.records.made == []
    no_path_in(answer)


def test_the_request_token_is_needed(folder, rig):
    at(folder / "cyber-controller-1.log", 100)
    one = rig()

    for headers in ({}, {"X-CSRF-Token": "other"}):
        assert one.delete("cyber-controller-1.log", headers=headers).status_code == 403
    assert (folder / "cyber-controller-1.log").is_file()


@pytest.mark.parametrize("name", [
    "..%5Ccyber-controller-1.log", "..%2Fcyber-controller-1.log", "..%5Csettings.json",
    "logs%5Ccyber-controller-2.log", "C:cyber-controller-1.log",
    "cyber-controller-2.log%3Astream", "cyber-controller-2.log.", "cyber-controller-2.log%20",
    "CYBER-CONTROLLER-2.LOG", "CON", "NUL.log", "COM3.log", "%2E%2E", "settings.json",
    "cyber-controller-3.log"])
def test_a_name_that_is_not_a_plain_file_of_the_folder_is_404_and_removes_nothing(
        folder, rig, name):
    above = folder.parent
    outside = [at(above / "cyber-controller-1.log", 100), at(above / "settings.json", 100)]
    at(folder / "cyber-controller-2.log", 100)
    (folder / "cyber-controller-3.log").mkdir()
    one = rig()

    answer = one.delete(name)

    assert answer.status_code == 404
    assert all(path.is_file() for path in outside)
    assert (folder / "cyber-controller-2.log").is_file()
    assert (folder / "cyber-controller-3.log").is_dir()
    assert one.records.made == []
    for path in outside:
        path.unlink()


def test_a_name_with_more_digits_than_a_file_s_number_can_have_is_404(folder, rig):
    name = "cyber-controller-" + "9" * 5000 + ".log"
    one = rig()

    answer = one.delete(name)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": f"There is no log file called {name}."}


def test_only_a_delete_removes_a_file(folder, rig):
    at(folder / "cyber-controller-1.log", 100)
    one = rig()

    for method in (one.client.post, one.client.put, one.client.patch):
        assert method("/api/logs/cyber-controller-1.log", headers=TOKEN).status_code == 405
    assert (folder / "cyber-controller-1.log").is_file()
