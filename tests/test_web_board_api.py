"""A fake engine records what the board routes request and which refusals happen before
dispatch. No tool starts and no port opens."""
from __future__ import annotations

import io
import re
import shutil
import threading
from pathlib import Path

import conftest
import pytest

pytest.importorskip("flask")

from src.core import backup, firmware_files, flash_core, tool_process
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FlashEngine,
    FlashOutcome,
    RestoreOutcome,
)
from src.models.device import Device
from src.ui.web import app as web_app
from src.ui.web import server_lifecycle
from src.ui.web.app import create_app
from tests.esp_image_vectors import MIB, arduino_esp8266_bytes, merged_image_bytes
from tests.held_clock import HeldClock
from tests.job_events import local_events

PORT = "PORT-OF-A-TEST"
TOKEN = {"X-CSRF-Token": "tok"}
#: A request from another machine of the network.
ELSEWHERE = {"REMOTE_ADDR": "192.168.1.50"}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def an_empty_store():
    for store in (backup, firmware_files):
        folder = Path(store.folder()).resolve()
        assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
        shutil.rmtree(folder)


class Engine(FlashEngine):
    """Answers each piece of work with the record it was given, and notes what it was asked."""

    #: Set by a test that has a backup wait until the request for it has been answered.
    hold = None

    def __init__(self, **answers):
        super().__init__()
        self.answers, self.asked, self.ids = answers, [], []

    def _answer(self, what, progress, *asked):
        self.asked.append((what, *asked))
        answer = self.answers[what]
        if progress and getattr(answer, "message", ""):
            progress(0, answer.message)
        return answer

    def board(self, port, progress_callback=None):
        return self._answer("board", None, port)

    def backup_outcome(self, port, progress_callback=None, *, label="", baud=921600,
                       work_id="", same_board=None):
        self.ids.append(work_id)
        if self.hold is not None:
            self.let_go = self.hold.wait(5)
        if progress_callback:
            progress_callback(37, "Reading from 0x00060000 [==>   ] 37.0% 393216/1048576 bytes...")
        return self._answer("backup", progress_callback, port, label, baud)

    def restore_outcome(self, port, name, progress_callback=None, *, baud=921600, work_id="",
                        same_board=None, sha256=""):
        self.ids.append(work_id)
        return self._answer("restore", progress_callback, port, name, baud)

    def erase_outcome(self, port, progress_callback=None, *, chip="auto", work_id="",
                      same_board=None):
        self.ids.append(work_id)
        return self._answer("erase", progress_callback, port, chip)

    def flash_file_outcome(self, port, name, progress_callback=None, *, baud=921600, place=None,
                           work_id="", same_board=None, sha256=""):
        self.ids.append(work_id)
        return self._answer("flash-file", progress_callback, port, name, baud, place)


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app around a stood-in engine. It is open to this computer alone, as the app
    is unless it is started for the network, and *how* says otherwise."""

    def __init__(self, engine, signed_in=True, **how):
        self.engine, self.records, self.events, self.released = engine, Records(), [], []
        devices = DeviceManager()
        devices.add_device(Device(port=PORT, name="a board of the test"))
        devices.close_connection = lambda port, *a, **k: self.released.append(port)
        self.app, sio = create_app(devices, engine, EventBus(), TargetPool(), audit=self.records,
                                   **{"host_shell_loopback": True, **how})
        sio.emit = local_events(self.events)
        self.client = self.app.test_client()
        if signed_in:
            with self.client.session_transaction() as sess:
                sess["authenticated"] = True
                sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
                sess["csrf"] = "tok"
                sess["user"] = "admin"

    def post(self, path, headers=TOKEN, **asked):
        return self.client.post(path, json=asked, headers=headers)

    def close(self):
        """End the app, which waits for the work it started."""
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()


@pytest.fixture
def rig():
    made = []

    def make(how=None, **answers):
        made.append(Rig(Engine(**answers), **(how or {})))
        return made[-1]

    yield make
    for one in made:
        one.close()


def events_of(r, name):
    """Every event of one kind the app sent, once the work it started has ended."""
    r.close()
    return [payload for event, payload in r.events if event == name]


def kept(name="kept.bin", chip="esp32", label=""):
    path = Path(backup.folder(), name)
    path.write_bytes(b"\x5a" * 64)
    backup.write_meta(str(path), chip=chip, port=PORT, flash_size="0x40", size_detected=True,
                      label=label)
    return name


def mine(name="mine.bin", content=b"\xe9" + b"\x00" * 63):
    return firmware_files.take(name, len(content), io.BytesIO(content).read)


def warnings_off(monkeypatch):
    """A person who has read the notice and turned the warnings off is not asked again."""
    real = web_app.app_settings.load_settings

    def settings():
        loaded = dict(real())
        loaded["_disclaimer_ack"] = True
        loaded["safety"] = {**loaded.get("safety", {}), "suppress_all_warnings": True}
        return loaded

    monkeypatch.setattr(web_app.app_settings, "load_settings", settings)


def test_the_board_question_answers_with_the_chip_and_the_flash(rig):
    r = rig(board=flash_core.Board("esp32s3", 8))

    answer = r.post("/api/board", port=PORT)

    assert answer.status_code == 200
    assert answer.get_json() == {"port": PORT, "chip": "esp32s3", "flash_mb": 8, "not_read": "",
                                 "said": "", "message": ""}
    assert r.engine.asked == [("board", PORT)] and r.released == [PORT]
    assert r.records.made == [("board_read", {"user": "admin", "port": PORT})]


def test_a_board_that_could_not_be_read_answers_with_the_reason_and_the_words(rig):
    r = rig(board=flash_core.Board(None, None, flash_core.NO_PORT, "Access is denied."))

    answer = r.post("/api/board", port=PORT)

    assert answer.status_code == 200, "the question was answered: the answer is that it cannot"
    assert answer.get_json() == {
        "port": PORT, "chip": "", "flash_mb": None, "not_read": "no port",
        "said": "Access is denied.",
        "message": (f"The board was not read. The port {PORT} could not be opened, so the board "
                    "was not asked. Another program may have it open, or the board is no longer "
                    "plugged in. The system said: Access is denied.")}


def test_a_board_on_a_port_that_became_busy_is_not_answered_for(rig):
    r = rig(board=None)

    answer = r.post("/api/board", port=PORT)

    assert answer.status_code == 409
    assert answer.get_json() == {"error": f"Port {PORT} is busy with another operation"}


def test_a_board_on_a_port_a_tool_came_to_hold_is_answered_in_the_words_that_say_so(rig):
    r = rig(board=None)

    def held_as_it_was_asked(port, progress_callback=None):
        with r.engine._port_guard(port, "backup", HELD):
            r.engine._busy_ports[port].held.append(NotGone())

    r.engine.board = held_as_it_was_asked
    answer = r.post("/api/board", port=PORT)

    assert (answer.status_code, answer.get_json()) == (409, {"error": (
        f"A tool the app ended on {PORT} has not gone yet and may still hold the port. Unplug "
        "the board, or close the app and open it again.")})


WORK = [("/api/board", {}), ("/api/backup", {}), ("/api/restore", {"name": "kept.bin"}),
        ("/api/erase", {}), ("/api/flash-file", {"name": "mine.bin", "place": "0x0"})]


@pytest.mark.parametrize("path, more", WORK, ids=[path for path, _more in WORK])
def test_a_request_with_no_port_or_one_the_app_does_not_know_is_refused(rig, path, more):
    kept()
    mine()
    r = rig()

    missing = r.post(path, **more)
    assert (missing.status_code, missing.get_json()) == (400, {"error": "port is required"})
    unknown = r.post(path, port="NO-SUCH-PORT-FOR-A-TEST", confirm=True, **more)

    assert unknown.status_code == 400
    assert unknown.get_json() == {"error": "Unknown/unregistered port: NO-SUCH-PORT-FOR-A-TEST"}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


@pytest.mark.parametrize("path, more", WORK, ids=[path for path, _more in WORK])
def test_a_port_that_is_busy_is_refused_before_anything_starts(rig, path, more):
    kept()
    mine()
    r = rig()

    with r.engine._port_guard(PORT):
        answer = r.post(path, port=PORT, confirm=True, **more)

    assert answer.status_code == 409
    assert answer.get_json() == {"error": f"Port {PORT} is busy with another operation"}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


class NotGone:
    """A tool the app ended and does not see gone."""

    @staticmethod
    def gone() -> bool:
        return False


@pytest.mark.parametrize("path, more", WORK, ids=[path for path, _more in WORK])
def test_a_port_held_by_a_tool_the_app_ended_is_refused_in_words(rig, path, more):
    """A port whose cancelled tool might still hold it was called free."""
    kept()
    mine()
    r = rig()
    with r.engine._port_guard(PORT, "backup", HELD):
        r.engine._busy_ports[PORT].held.append(NotGone())

    answer = r.post(path, port=PORT, confirm=True, **more)
    cancel = r.post("/api/cancel", port=PORT)

    assert (answer.status_code, answer.get_json()) == (409, {"error": (
        f"A tool the app ended on {PORT} has not gone yet and may still hold the port. Unplug "
        "the board, or close the app and open it again.")})
    assert (cancel.status_code, cancel.get_json()["error"]) == (409, "not_running")
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


@pytest.mark.parametrize("path, more", WORK, ids=[path for path, _more in WORK])
def test_a_request_without_the_token_or_a_session_is_refused(path, more):
    kept()
    mine()
    signed_in, stranger = Rig(Engine()), Rig(Engine(), signed_in=False)
    try:
        assert signed_in.post(path, headers={}, port=PORT, confirm=True, **more).status_code == 403
        assert stranger.post(path, port=PORT, confirm=True, **more).status_code in (401, 302)
        assert signed_in.engine.asked == [] and stranger.engine.asked == []
    finally:
        signed_in.close()
        stranger.close()


def test_the_limit_on_requests_holds_for_these_routes(rig):
    clock = HeldClock()
    r = rig({"clock": clock}, board=flash_core.Board("esp32", 4))

    answers = [r.post("/api/board", port=PORT).status_code for _ in range(61)]

    assert answers[:60] == [200] * 60 and answers[60] == 429
    assert r.post("/api/erase", port=PORT, confirm=True).get_json() == {"error": "rate limited"}
    assert r.post("/api/backup", port=PORT).status_code == 429
    assert r.post("/api/restore", port=PORT, name="x.bin", confirm=True).status_code == 429
    over = r.post("/api/flash-file", port=PORT, name="x.bin")
    assert (over.status_code, over.get_json()) == (429, {"error": "rate limited"})
    clock.now += 11
    assert r.post("/api/board", port=PORT).status_code == 200


def test_a_backup_is_started_and_its_events_say_whose_they_are(rig):
    made = BackupOutcome(True, name="esp32_20261113_102030.bin", chip="esp32", size=1048576,
                         sha256="ab" * 32, size_detected=True)
    r = rig(backup=made)

    answer = r.post("/api/backup", port=PORT, label="desk " + "x" * 100)

    which = answer.get_json()
    assert answer.status_code == 200 and which == {"status": "backup", "port": PORT,
                                                   "work": which["work"]}
    assert re.fullmatch(r"[0-9a-f]{8}", which["work"])
    events = events_of(r, "backup_progress")
    assert all((event["port"], event["work"]) == (PORT, which["work"]) for event in events)
    assert events[0]["percent"] == 37 and "Reading from" in events[0]["message"]
    assert events[-1] == {"port": PORT, "work": which["work"], "percent": 100, "message": "",
                          "masked": "", "done": True, "success": True, "busy": False,
                          "not_read": "", "chip": "esp32", "stopped": "",
                          "name": "esp32_20261113_102030.bin", "size": 1048576,
                          "sha256": "ab" * 32, "size_detected": True}
    assert r.engine.asked == [("backup", PORT, "desk " + "x" * 75, 921600)], (
        "a label is cut to 80 letters, and the speed is the usual one")
    assert r.records.made == [("backup", {"user": "admin", "port": PORT})]
    assert r.released == [PORT], "a connection the app holds would keep esptool off the port"


def test_the_request_is_answered_while_the_work_goes_on(rig):
    """A backup of 16 MB takes minutes. The request is answered when it has been started."""
    r = rig(backup=BackupOutcome(True))
    r.engine.hold = threading.Event()

    answer = r.post("/api/backup", port=PORT)
    r.engine.hold.set()

    assert answer.status_code == 200
    r.close()
    assert r.engine.let_go is True, "the work was still going when the request was answered"


@pytest.mark.parametrize("label", [None, 5, ["desk"], {"a": 1}, True])
def test_a_label_that_is_no_text_is_no_label(rig, label):
    r = rig(backup=BackupOutcome(True))

    assert r.post("/api/backup", port=PORT, label=label).status_code == 200
    r.close()

    assert r.engine.asked == [("backup", PORT, "", 921600)]


def test_the_app_waits_for_this_work_when_it_closes(rig, monkeypatch):
    """A board that loses its power halfway through a write or an erase is left with neither
    the old flash nor the new. The work is named, for the line that says what a close is
    waiting for."""
    started, real = [], server_lifecycle.WorkTracker.dispatch

    def dispatch(tracker, start, work, label="", *, must_finish=False,
                 kind="work", target="", relation="on"):
        started.append((label, must_finish))
        return real(tracker, start, work, label, must_finish=must_finish,
                    kind=kind, target=target, relation=relation)

    monkeypatch.setattr(server_lifecycle.WorkTracker, "dispatch", dispatch)
    kept()
    r = rig(backup=BackupOutcome(True), restore=RestoreOutcome(True, wrote=True),
            erase=EraseOutcome(True, started=True))

    r.post("/api/backup", port=PORT)
    r.post("/api/restore", port=PORT, name="kept.bin", confirm=True)
    r.post("/api/erase", port=PORT, confirm=True)

    assert started == [(f"backup on {PORT}", True), (f"restore on {PORT}", True),
                       (f"erase on {PORT}", True)]


def test_a_backup_that_was_not_made_ends_with_the_reason(rig):
    r = rig(backup=BackupOutcome(False, message="No backup was made. The board did not answer.",
                                 not_read="no answer"))

    r.post("/api/backup", port=PORT)

    last = events_of(r, "backup_progress")[-1]
    assert (last["done"], last["success"], last["percent"]) == (True, False, 0)
    assert (last["not_read"], last["name"], last["size_detected"]) == ("no answer", "", None)
    assert last["message"] == "No backup was made. The board did not answer."


def test_work_that_found_its_port_taken_ends_with_a_last_event_that_says_so(rig):
    """Two requests can pass the look at the port together, and the second finds it taken when
    its work starts. A page that waits for the end of its work has to hear of it. Every event
    names its work, so the page of the work that holds the port does not take this ending for
    its own."""
    busy = f"Port {PORT} is busy with another flash/backup/erase. No backup was made."
    r = rig(backup=BackupOutcome(False, busy=True, message=busy))

    which = r.post("/api/backup", port=PORT).get_json()

    events = events_of(r, "backup_progress")
    last = events[-1]
    assert (last["work"], last["done"], last["success"], last["busy"], last["percent"],
            last["message"]) == (which["work"], True, False, True, 0, busy)
    assert [event.get("done", False) for event in events].count(True) == 1


def test_a_backup_is_read_at_the_speed_the_person_set(rig, monkeypatch):
    real = web_app.app_settings.load_settings
    monkeypatch.setattr(web_app.app_settings, "load_settings",
                        lambda: {**real(), "flash": {"flash_baud": 115200}})
    r = rig(backup=BackupOutcome(True), restore=RestoreOutcome(True, wrote=True))
    kept()

    r.post("/api/backup", port=PORT)
    r.post("/api/restore", port=PORT, name="kept.bin", confirm=True)
    r.close()

    assert r.engine.asked == [("backup", PORT, "", 115200), ("restore", PORT, "kept.bin", 115200)]


def test_checking_a_saved_backup_returns_only_the_digest_verdict(rig):
    name = kept()
    r = rig()

    answer = r.post("/api/backups/check", name=name)
    assert answer.status_code == 200 and answer.get_json() == {"status": "ok"}

    Path(backup.folder(), name).write_bytes(b"changed")
    answer = r.post("/api/backups/check", name=name)
    assert answer.status_code == 200 and answer.get_json() == {"status": "mismatch"}
    assert r.engine.asked == [] and r.released == [] and r.events == []


@pytest.mark.parametrize("local_only, origin", [(True, ELSEWHERE), (False, ELSEWHERE), (False, {})])
def test_network_session_cannot_check_a_backup(rig, monkeypatch, local_only, origin):
    r = rig(how={"host_shell_loopback": local_only})

    def no_store_access(*_args, **_kwargs):
        pytest.fail("A network request reached the backup store.")

    monkeypatch.setattr(backup, "path_of", no_store_access)
    monkeypatch.setattr(backup, "verify_backup_integrity", no_store_access)
    answer = r.client.post("/api/backups/check", json={"name": "kept.bin"}, headers=TOKEN,
                           environ_overrides=origin)

    assert answer.status_code == 403
    assert answer.get_json()["error"] == "not_here"
    assert "only at this computer" in answer.get_json()["message"]
    assert r.engine.asked == [] and r.released == [] and r.records.made == []


def test_the_backups_are_listed_and_one_can_be_deleted(rig):
    kept("a.bin")
    kept("b.bin", chip="esp32s3")
    r = rig()

    listed = r.client.get("/api/backups").get_json()["backups"]
    assert sorted(row["name"] for row in listed) == ["a.bin", "b.bin"]
    assert {row["chip"] for row in listed} == {"esp32", "esp32s3"} and "path" not in listed[0]

    gone = r.client.delete("/api/backups/a.bin", headers=TOKEN)

    assert gone.status_code == 200 and gone.get_json() == {"deleted": "a.bin"}
    assert [row["name"] for row in r.client.get("/api/backups").get_json()["backups"]] == ["b.bin"]
    assert r.records.made == [("backup_delete", {"user": "admin", "name": "a.bin"})]


def test_deleting_a_labeled_backup_records_its_digest_without_its_name(rig):
    name = kept("esp32_FieldSample.bin", label="FieldSample")
    digest = backup.known()[0]["sha256"]
    r = rig()

    gone = r.client.delete(f"/api/backups/{name}", headers=TOKEN)

    assert gone.status_code == 200
    assert r.records.made == [("backup_delete", {"user": "admin", "sha256": digest})]


@pytest.mark.parametrize("record", ["missing", "damaged"])
def test_delete_identifies_an_old_backup_even_if_its_record_cannot_be_used(rig, record):
    name = "esp32_FieldSample.bin"
    path = Path(backup.folder(), name)
    path.write_bytes(b"old backup")
    digest = flash_core._sha256_file(str(path))
    if record == "damaged":
        Path(str(path) + ".meta").write_text("sha256=FieldSample\n", encoding="utf-8")
    r = rig()

    gone = r.client.delete(f"/api/backups/{name}", headers=TOKEN)

    assert gone.status_code == 200
    assert r.records.made == [("backup_delete", {"user": "admin", "sha256": digest})]


@pytest.mark.parametrize("name", ["no-such.bin", "a.bin.meta", "..%5Ca.bin", "a"])
def test_a_backup_the_store_does_not_have_cannot_be_deleted(rig, name):
    kept("a.bin")
    r = rig()

    answer = r.client.delete(f"/api/backups/{name}", headers=TOKEN)

    assert answer.status_code == 404 and r.records.made == []
    assert Path(backup.folder(), "a.bin").exists() and Path(backup.folder(), "a.bin.meta").exists()


def test_a_stranger_can_neither_list_the_backups_nor_delete_one():
    kept("a.bin")
    stranger = Rig(Engine(), signed_in=False)
    try:
        assert stranger.client.get("/api/backups").status_code in (401, 302)
        assert stranger.client.delete("/api/backups/a.bin",
                                      headers=TOKEN).status_code in (401, 302)
        assert Path(backup.folder(), "a.bin").exists()
    finally:
        stranger.close()


def test_deleting_needs_the_token(rig):
    kept("a.bin")

    assert rig().client.delete("/api/backups/a.bin").status_code == 403
    assert Path(backup.folder(), "a.bin").exists()


def test_a_backup_the_system_keeps_hold_of_is_not_deleted_and_the_answer_says_so(rig,
                                                                                 monkeypatch):
    """Windows says this of a file that a program has open, a restore that is written from it
    among them."""
    in_use = "The process cannot access the file because it is being used by another process"

    def refuse(path):
        refused = PermissionError(13, in_use, path)
        refused.winerror = 32
        raise refused

    kept("a.bin")
    r = rig()

    with monkeypatch.context() as held:
        held.setattr(backup.os, "remove", refuse)
        answer = r.client.delete("/api/backups/a.bin", headers=TOKEN)

    assert answer.status_code == 409 and r.records.made == []
    assert answer.get_json() == {"error": (
        "a.bin is in use, so it was not deleted. It can be deleted when that is done. The "
        f"system said: {in_use}.")}
    assert Path(backup.folder(), "a.bin").exists() and Path(backup.folder(), "a.bin.meta").exists()


@pytest.mark.parametrize("local_only", [True, False], ids=["desktop", "network listener"])
def test_network_request_cannot_make_list_or_delete_backups(rig, monkeypatch, local_only):
    kept("a.bin")
    r = rig(how={"host_shell_loopback": local_only})

    def no_store_access(*_args, **_kwargs):
        pytest.fail("The backup store was reached by a network request.")

    with monkeypatch.context() as held:
        held.setattr(backup, "known", no_store_access)
        held.setattr(backup, "path_of", no_store_access)
        held.setattr(backup, "delete", no_store_access)
        answers = [
            r.client.post("/api/backup", json={"port": PORT}, headers=TOKEN,
                          environ_overrides=ELSEWHERE),
            r.client.get("/api/backups", environ_overrides=ELSEWHERE),
            r.client.delete("/api/backups/a.bin", headers=TOKEN,
                            environ_overrides=ELSEWHERE),
        ]

    assert all(answer.status_code == 403 for answer in answers)
    assert all(answer.get_json()["error"] == "not_here" and
               "only at this computer" in answer.get_json()["message"] for answer in answers)
    assert r.engine.asked == [] and r.released == [] and r.records.made == []
    assert Path(backup.folder(), "a.bin").exists()


@pytest.mark.parametrize("local_only", [True, False], ids=["desktop", "network listener"])
def test_network_request_cannot_restore_a_backup(rig, monkeypatch, local_only):
    kept()
    r = rig(restore=RestoreOutcome(True, wrote=True, verified=True),
            how={"host_shell_loopback": local_only})

    def no_store_access(*_args, **_kwargs):
        pytest.fail("The backup store was reached by a network restore request.")

    with monkeypatch.context() as held:
        held.setattr(backup, "path_of", no_store_access)
        answer = r.client.post("/api/restore", json={"port": PORT, "name": "kept.bin",
                                                     "confirm": True}, headers=TOKEN,
                               environ_overrides=ELSEWHERE)

    assert answer.status_code == 403
    assert answer.get_json()["error"] == "not_here"
    assert "only at this computer" in answer.get_json()["message"]
    assert r.engine.asked == [] and r.released == [] and r.records.made == []


def test_a_restore_asks_whether_it_is_meant(rig):
    kept()
    r = rig(restore=RestoreOutcome(True, wrote=True, verified=True, chip="esp32"))

    asked = r.post("/api/restore", port=PORT, name="kept.bin")

    assert asked.status_code == 409
    assert asked.get_json() == {
        "error": "confirm_required", "what": "restore",
        "message": f"This writes kept.bin over everything that is on the board on {PORT}."}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []
    for not_the_word in ("true", 1, "yes"):
        assert r.post("/api/restore", port=PORT, name="kept.bin",
                      confirm=not_the_word).status_code == 409


def test_a_restore_that_is_meant_goes_through(rig):
    kept()
    r = rig(restore=RestoreOutcome(True, wrote=True, verified=True, chip="esp32"))

    answer = r.post("/api/restore", port=PORT, name="kept.bin", confirm=True)

    which = answer.get_json()
    assert answer.status_code == 200 and which["status"] == "restore"
    assert events_of(r, "restore_progress")[-1] == {
        "port": PORT, "work": which["work"], "percent": 100, "message": "", "masked": "",
        "done": True, "success": True, "busy": False, "not_read": "",
        "chip": "esp32", "stopped": "",
        "wrote": True, "verified": True}
    assert r.engine.asked == [("restore", PORT, "kept.bin", 921600)]
    assert r.records.made == [("restore", {"user": "admin", "port": PORT, "name": "kept.bin"})]


def test_restore_keeps_labels_in_older_filenames_out_of_the_job_log(rig):
    name = kept("esp32_FieldSample.bin", label="FieldSample")
    words = f"Nothing was written. {name} was taken from an ESP32-S3."
    r = rig(restore=RestoreOutcome(False, message=words, chip="esp32"))
    r.post("/api/restore", port=PORT, name=name, confirm=True)
    events = events_of(r, "restore_progress")
    assert len(events) == 2
    for event in events:
        assert "FieldSample" not in event["message"] + event["masked"]
        assert "ESP32-S3" in event["masked"]
    digest = backup.known()[0]["sha256"]
    assert r.records.made == [("restore", {"user": "admin", "port": PORT, "sha256": digest})]


def test_a_restore_that_wrote_nothing_says_so(rig):
    kept()
    words = "Nothing was written. kept.bin was taken from an ESP32-S3."
    r = rig(restore=RestoreOutcome(False, message=words, chip="esp32"))

    r.post("/api/restore", port=PORT, name="kept.bin", confirm=True)

    events = events_of(r, "restore_progress")
    assert [event["message"] for event in events] == [words, words], (
        "the engine's own line as it goes, and the last event")
    last = events[-1]
    assert (last["success"], last["wrote"], last["verified"], last["message"]) == (
        False, False, False, words)


@pytest.mark.parametrize("name", ["no-such.bin", "", "../kept.bin"])
def test_a_backup_the_store_does_not_have_is_not_restored(rig, name):
    kept()
    r = rig()

    answer = r.post("/api/restore", port=PORT, name=name, confirm=True)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": f"There is no backup called {name}."}
    assert r.engine.asked == [] and r.records.made == []


def test_a_person_who_turned_the_warnings_off_is_not_asked(rig, monkeypatch):
    kept()
    warnings_off(monkeypatch)
    r = rig(restore=RestoreOutcome(True, wrote=True), erase=EraseOutcome(True, started=True))

    assert r.post("/api/restore", port=PORT, name="kept.bin").status_code == 200
    r.close()
    assert r.post("/api/erase", port=PORT).status_code in (200, 503), "the app is closing"
    assert r.engine.asked[0] == ("restore", PORT, "kept.bin", 921600)


def test_an_erase_asks_whether_it_is_meant(rig):
    r = rig(erase=EraseOutcome(True, started=True, chip="esp32"))

    asked = r.post("/api/erase", port=PORT)

    assert asked.status_code == 409
    assert asked.get_json() == {
        "error": "confirm_required", "what": "erase",
        "message": (f"This erases everything that is on the board on {PORT}. It cannot be taken "
                    "back.")}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


def test_an_erase_that_is_meant_goes_through(rig):
    r = rig(erase=EraseOutcome(True, started=True, chip="esp32c3"))

    answer = r.post("/api/erase", port=PORT, confirm=True)

    which = answer.get_json()
    assert answer.status_code == 200 and which["status"] == "erase"
    assert events_of(r, "erase_progress")[-1] == {
        "port": PORT, "work": which["work"], "percent": 100, "message": "", "masked": "",
        "done": True, "success": True, "busy": False, "not_read": "",
        "chip": "esp32c3", "stopped": "",
        "started": True}
    assert r.engine.asked == [("erase", PORT, "auto")]
    assert r.records.made == [("erase", {"user": "admin", "port": PORT})]


def test_an_erase_that_esptool_refused_ends_with_what_esptool_said(rig):
    words = "Erase failed. esptool said: Active security features detected."
    r = rig(erase=EraseOutcome(False, started=True, chip="esp32", message=words))

    r.post("/api/erase", port=PORT, confirm=True)

    events = events_of(r, "erase_progress")
    assert [event["message"] for event in events] == [words, words], (
        "the engine's own line as it goes, and the last event")
    last = events[-1]
    assert (last["success"], last["started"], last["message"], last["percent"]) == (
        False, True, words, 0)


def test_two_pieces_of_work_do_not_share_an_id(rig):
    r = rig(erase=EraseOutcome(True, started=True))

    first = r.post("/api/erase", port=PORT, confirm=True).get_json()["work"]
    second = r.post("/api/erase", port=PORT, confirm=True).get_json()["work"]

    assert first != second


def test_a_flash_of_a_file_is_started_and_ends_with_the_engines_record(rig):
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")})

    answer = r.post("/api/flash-file", port=PORT, name="mine.bin")

    which = answer.get_json()
    assert answer.status_code == 200 and which == {"status": "flash-file", "port": PORT,
                                                   "work": which["work"]}
    assert events_of(r, "flash_file_progress")[-1] == {
        "port": PORT, "work": which["work"], "percent": 100, "message": "", "masked": "",
        "done": True, "success": True, "busy": False, "not_read": "",
        "chip": "esp32s3", "stopped": "",
        "wrote": True, "verified": True}
    assert r.engine.asked == [("flash-file", PORT, "mine.bin", 921600, None)]
    assert r.records.made == [("flash_file", {"user": "admin", "port": PORT, "name": "mine.bin",
                                              "place": ""})]
    assert r.released == [PORT]


def test_a_file_that_was_written_and_not_verified_ends_as_written_and_not_verified(rig):
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True, verified=False, chip="esp32s3")})

    r.post("/api/flash-file", port=PORT, name="mine.bin")

    last = events_of(r, "flash_file_progress")[-1]
    assert (last["success"], last["wrote"], last["verified"]) == (True, True, False)


def test_a_flash_of_a_file_that_wrote_nothing_ends_with_the_reason(rig):
    mine()
    words = "Nothing was written. mine.bin was built for an ESP32, and the board is an ESP32-S3."
    r = rig(**{"flash-file": FlashOutcome(False, wrote=False, chip="esp32s3", message=words)})

    r.post("/api/flash-file", port=PORT, name="mine.bin")

    events = events_of(r, "flash_file_progress")
    assert [event["message"] for event in events] == [words, words]
    assert (events[-1]["success"], events[-1]["wrote"], events[-1]["percent"]) == (False, False, 0)


@pytest.mark.parametrize("name", ["no-such.bin", "", "../mine.bin", "COM3.bin"])
def test_a_file_the_store_does_not_have_is_not_flashed(rig, name):
    mine()
    r = rig()

    answer = r.post("/api/flash-file", port=PORT, name=name, place="0x0", confirm=True)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": f"There is no firmware file called {name}."}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


def test_a_flash_that_names_no_file_is_told_that_there_is_no_file_of_no_name(rig):
    mine()
    r = rig()

    answer = r.post("/api/flash-file", port=PORT)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "There is no firmware file called ."}
    assert r.engine.asked == [] and r.records.made == []


@pytest.mark.parametrize("place", ["0x9000", " 0x9000 ", "36864", 36864])
def test_a_file_at_a_place_is_asked_about_before_it_is_written(rig, place):
    """The question says what happens and no more. A file built for another chip is refused
    at a place as well, so it does not say "whatever it is"."""
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    asked = r.post("/api/flash-file", port=PORT, name="mine.bin", place=place)

    assert asked.status_code == 409
    assert asked.get_json() == {
        "error": "confirm_required", "what": "flash-file",
        "message": f"This writes mine.bin to the board on {PORT} as it is, from 0x9000 on."}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


@pytest.mark.parametrize("place, at", [(0, 0), ("0", 0), ("0x0", 0)])
def test_the_start_of_the_flash_is_a_place_like_any_other(rig, place, at):
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    asked = r.post("/api/flash-file", port=PORT, name="mine.bin", place=place)
    elsewhere = r.client.post("/api/flash-file", headers=TOKEN, environ_base=ELSEWHERE, json={
        "port": PORT, "name": "mine.bin", "place": place, "confirm": True})

    assert asked.status_code == 409 and asked.get_json()["message"] == (
        f"This writes mine.bin to the board on {PORT} as it is, from 0x0 on.")
    assert elsewhere.status_code == 403
    assert at == 0 and r.engine.asked == []


@pytest.mark.parametrize("place", [0, "0", "0x0", " 0x0 "])
@pytest.mark.parametrize("request_from", [{}, {"environ_base": ELSEWHERE}],
                         ids=["at this computer", "from another machine"])
def test_the_image_the_rom_of_an_esp8266_loads_is_written_at_0x0_as_without_a_place(
        rig, place, request_from):
    """esptool sets the size in its header there, so it is not written as it is, and nothing
    is asked about, said or recorded as if it were. It is written as it is with no place."""
    mine(content=arduino_esp8266_bytes())
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    answer = r.client.post("/api/flash-file", headers=TOKEN, **request_from,
                           json={"port": PORT, "name": "mine.bin", "place": place})
    r.close()

    assert answer.status_code == 200
    assert r.engine.asked == [("flash-file", PORT, "mine.bin", 921600, None)]
    assert r.records.made == [("flash_file", {"user": "admin", "port": PORT, "name": "mine.bin",
                                              "place": ""})]


def test_the_image_the_rom_of_an_esp8266_loads_is_asked_about_at_another_place(rig):
    mine(content=arduino_esp8266_bytes())
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    asked = r.post("/api/flash-file", port=PORT, name="mine.bin", place="0x1000")

    assert asked.status_code == 409 and asked.get_json()["message"] == (
        f"This writes mine.bin to the board on {PORT} as it is, from 0x1000 on.")
    assert r.engine.asked == [] and r.records.made == []


def test_a_whole_image_at_0x0_is_asked_about_as_a_place_like_any_other(rig):
    mine(content=merged_image_bytes(chip="esp32s3", flash_size_bytes=4 * MIB)[0])
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    asked = r.post("/api/flash-file", port=PORT, name="mine.bin", place="0x0")

    assert asked.status_code == 409 and asked.get_json()["message"] == (
        f"This writes mine.bin to the board on {PORT} as it is, from 0x0 on.")
    assert r.engine.asked == []


@pytest.mark.parametrize("place, at", [("0x9000", 0x9000), (" 0x9000 ", 0x9000),
                                       (36864, 0x9000), ("36864", 0x9000), (0, 0), ("0", 0)])
def test_a_file_at_a_place_that_is_meant_goes_through_with_the_place(rig, place, at):
    """The engine is handed the place as the number it was read as, and the record says it
    the way the question did."""
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    assert r.post("/api/flash-file", port=PORT, name="mine.bin", place=place,
                  confirm=True).status_code == 200
    r.close()

    assert r.engine.asked == [("flash-file", PORT, "mine.bin", 921600, at)]
    assert type(r.engine.asked[0][-1]) is int
    assert r.records.made == [("flash_file", {"user": "admin", "port": PORT, "name": "mine.bin",
                                              "place": hex(at)})]


@pytest.mark.parametrize("place", ["", "   ", None])
def test_what_names_no_place_is_no_place_and_nothing_is_asked_about(rig, place):
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    assert r.post("/api/flash-file", port=PORT, name="mine.bin", place=place).status_code == 200
    r.close()

    assert r.engine.asked == [("flash-file", PORT, "mine.bin", 921600, None)]
    assert r.records.made[0][1]["place"] == ""


@pytest.mark.parametrize("place", [True, False, ["0x0"], {"at": 0}, 1.5, 4096.0, "abc", "1.5",
                                   "-1", -4096, "0x1001", 4097], ids=repr)
@pytest.mark.parametrize("meant", [{}, {"confirm": True}], ids=["not said to be meant", "meant"])
def test_a_place_that_cannot_be_read_is_refused_before_anything_is_asked_or_started(
        rig, place, meant):
    """A place that is dropped would leave the file to be written where its kind says, which
    is another write than the one the request named. And a question about a place that is
    none asks the person to confirm a write that can never happen."""
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    answer = r.post("/api/flash-file", port=PORT, name="mine.bin", place=place, **meant)

    assert answer.status_code == 400
    assert answer.get_json() == {"error": (
        f"Nothing was written. {place} is no place in a flash. A place is a whole number that "
        "is a multiple of 0x1000, as in 0x10000.")}
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


NOT_HERE = {"error": "not_here", "message": (
    "A file is written at a place you name only at this computer: in the app's own window, or "
    "in a browser on it while the app is open to this computer alone.")}


@pytest.mark.parametrize("meant", [{}, {"confirm": True}], ids=["not said to be meant", "meant"])
@pytest.mark.parametrize("request_from", [
    {"environ_base": ELSEWHERE},
    {"headers": {**TOKEN, "X-Forwarded-For": "127.0.0.1"}},
    {"headers": {**TOKEN, "X-Real-IP": "127.0.0.1"}},
], ids=["another machine", "through something that forwards", "through a proxy's header"])
def test_a_file_at_a_place_is_not_written_for_a_request_that_was_not_made_here(
        rig, request_from, meant):
    """With a file and a place of its own choosing, a signed-in device on the network could
    put any bytes anywhere on a board. It is refused before the question: a question is no
    use to a request that is refused whatever it answers."""
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    answer = r.client.post("/api/flash-file", **{"headers": TOKEN, **request_from}, json={
        "port": PORT, "name": "mine.bin", "place": "0x9000", **meant})

    assert answer.status_code == 403 and answer.get_json() == NOT_HERE
    assert r.engine.asked == [] and r.records.made == [] and r.released == []


@pytest.mark.parametrize("how", [{"host_shell_loopback": False},
                                 {"trusted_proxies": ["127.0.0.1"]}],
                         ids=["an app that is open to the network", "an app behind a proxy"])
def test_a_file_at_a_place_is_not_written_where_no_request_can_be_told_to_be_made_here(
        rig, how):
    mine()
    r = rig(how, **{"flash-file": FlashOutcome(True, wrote=True)})

    answer = r.post("/api/flash-file", port=PORT, name="mine.bin", place="0x9000", confirm=True)

    assert answer.status_code == 403 and answer.get_json() == NOT_HERE
    assert r.engine.asked == [] and r.records.made == []


def test_a_kept_file_with_no_place_is_flashed_for_a_signed_in_device_of_the_network(rig):
    """As a firmware from the list is: the file says what it is, and every check is made."""
    mine()
    r = rig({"host_shell_loopback": False}, **{"flash-file": FlashOutcome(True, wrote=True)})

    answer = r.client.post("/api/flash-file", headers=TOKEN, environ_base=ELSEWHERE,
                           json={"port": PORT, "name": "mine.bin"})

    assert answer.status_code == 200
    r.close()
    assert r.engine.asked == [("flash-file", PORT, "mine.bin", 921600, None)]


def test_a_place_that_is_none_is_told_so_wherever_the_request_was_made(rig):
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    answer = r.client.post("/api/flash-file", headers=TOKEN, environ_base=ELSEWHERE,
                           json={"port": PORT, "name": "mine.bin", "place": "up"})

    assert answer.status_code == 400 and "up is no place in a flash" in answer.get_json()["error"]


def test_a_person_who_turned_the_warnings_off_is_not_asked_about_a_place(rig, monkeypatch):
    mine()
    warnings_off(monkeypatch)
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    assert r.post("/api/flash-file", port=PORT, name="mine.bin", place="0x0").status_code == 200


def test_a_file_is_flashed_at_the_speed_the_person_set(rig, monkeypatch):
    real = web_app.app_settings.load_settings
    monkeypatch.setattr(web_app.app_settings, "load_settings",
                        lambda: {**real(), "flash": {"flash_baud": 115200}})
    mine()
    r = rig(**{"flash-file": FlashOutcome(True, wrote=True)})

    r.post("/api/flash-file", port=PORT, name="mine.bin")
    r.close()

    assert r.engine.asked == [("flash-file", PORT, "mine.bin", 115200, None)]


#: The id of the work that holds the port in these tests.
HELD = "0a1b2c3d"


def test_each_piece_of_work_reaches_the_engine_with_the_id_its_events_carry(rig):
    """The caller needs the work ID to request cancellation."""
    kept()
    mine()
    r = rig(backup=BackupOutcome(True), restore=RestoreOutcome(True, wrote=True),
            erase=EraseOutcome(True, started=True), **{"flash-file": FlashOutcome(True)})

    ids = [r.post("/api/backup", port=PORT).get_json()["work"],
           r.post("/api/restore", port=PORT, name="kept.bin", confirm=True).get_json()["work"],
           r.post("/api/erase", port=PORT, confirm=True).get_json()["work"],
           r.post("/api/flash-file", port=PORT, name="mine.bin").get_json()["work"]]
    r.close()

    assert r.engine.ids == ids


def test_work_on_a_port_is_asked_to_stop_and_the_answer_says_only_that(rig):
    r = rig()

    with r.engine._port_guard(PORT, "backup", HELD):
        answer = r.post("/api/cancel", port=PORT, work=HELD)
        asked = r.engine._busy_ports[PORT].stop.is_set()

    assert (answer.status_code, answer.get_json()) == (
        200, {"cancel_requested": True, "port": PORT, "work": HELD})
    assert asked
    assert r.records.made == [("work_cancel", {"user": "admin", "port": PORT, "work": HELD})]


def test_work_is_cancelled_by_its_port_alone(rig):
    r = rig()

    with r.engine._port_guard(PORT, "backup", HELD):
        answer = r.post("/api/cancel", port=PORT)
        asked = r.engine._busy_ports[PORT].stop.is_set()

    assert (answer.status_code, answer.get_json()["work"], asked) == (200, "", True)


@pytest.mark.parametrize("held", [None, "ffffffff"], ids=["no work", "other work"])
def test_a_cancel_of_work_that_is_not_running_is_refused_in_words(rig, held):
    r = rig()

    if held is None:
        answer = r.post("/api/cancel", port=PORT, work=HELD)
    else:
        with r.engine._port_guard(PORT, "backup", held):
            answer = r.post("/api/cancel", port=PORT, work=HELD)
            assert not r.engine._busy_ports[PORT].stop.is_set()

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "not_running",
        "message": f"Nothing that can be cancelled is running on {PORT}."})
    assert r.records.made == []


def test_a_write_is_stopped_in_its_middle_only_when_the_request_says_it_is_meant(rig):
    r = rig()

    with r.engine._port_guard(PORT, "restore", HELD):
        assert r.engine._writing()
        refused = r.post("/api/cancel", port=PORT, work=HELD)
        refused_asked = r.engine._busy_ports[PORT].stop.is_set()
        meant = r.post("/api/cancel", port=PORT, work=HELD, confirm=True)
        meant_asked = r.engine._busy_ports[PORT].stop.is_set()

    assert (refused.status_code, refused.get_json()) == (409, {
        "error": "confirm_required", "what": "cancel",
        "message": (f"This stops a write on {PORT} in its middle. The board may not start "
                    "until it is flashed again.")})
    assert (refused_asked, meant.status_code, meant_asked) == (False, 200, True)
    assert r.records.made == [("work_cancel", {"user": "admin", "port": PORT, "work": HELD})]


def test_a_write_is_stopped_in_its_middle_by_the_requests_own_word_whatever_the_warnings(
        rig, monkeypatch):
    """Turning off page warnings doesn't authorize a cancellation. The page still sends
    confirmation."""
    warnings_off(monkeypatch)
    r = rig()

    with r.engine._port_guard(PORT, "erase", HELD):
        assert r.engine._writing()
        refused = r.post("/api/cancel", port=PORT, work=HELD)
        refused_asked = r.engine._busy_ports[PORT].stop.is_set()
        meant = r.post("/api/cancel", port=PORT, work=HELD, confirm=True)

    assert (refused.status_code, refused.get_json().get("error"), refused_asked) == (
        409, "confirm_required", False)
    assert meant.status_code == 200


@pytest.mark.parametrize("confirm", [False, True], ids=["without the word", "with the word"])
def test_work_that_cannot_be_stopped_is_answered_so(rig, confirm):
    """Only report a stop request for work the app can actually stop."""
    r = rig()

    with r.engine._port_guard(PORT, "flash", HELD):
        assert r.engine._writing(stoppable=False)
        answer = r.post("/api/cancel", port=PORT, work=HELD, confirm=confirm)
        asked = r.engine._busy_ports[PORT].stop.is_set()

    assert (answer.status_code, answer.get_json()) == (409, {
        "error": "cannot_stop",
        "message": f"The app cannot stop this work on {PORT}. It goes on to its end."})
    assert not asked and r.records.made == []


def test_a_cancel_is_held_to_what_the_board_routes_are_held_to_but_a_busy_port(rig):
    r, stranger = rig(), Rig(Engine(), signed_in=False)
    try:
        with r.engine._port_guard(PORT, "backup", HELD):
            missing = r.post("/api/cancel", work=HELD)
            unknown = r.post("/api/cancel", port="NO-SUCH-PORT-FOR-A-TEST", work=HELD)
            no_token = r.post("/api/cancel", headers={}, port=PORT, work=HELD)
            not_signed_in = stranger.post("/api/cancel", port=PORT, work=HELD)
            asked = r.engine._busy_ports[PORT].stop.is_set()
    finally:
        stranger.close()

    assert (missing.status_code, missing.get_json()) == (400, {"error": "port is required"})
    assert (unknown.status_code, unknown.get_json()) == (
        400, {"error": "Unknown/unregistered port: NO-SUCH-PORT-FOR-A-TEST"})
    assert no_token.status_code == 403 and not_signed_in.status_code in (401, 302)
    assert not asked and r.records.made == []


def test_the_limit_on_requests_holds_for_a_cancel(rig):
    r = rig(board=flash_core.Board("esp32", 4))

    for _ in range(60):
        r.post("/api/board", port=PORT)

    assert r.post("/api/cancel", port=PORT).get_json() == {"error": "rate limited"}


def test_a_window_opened_after_another_closed_lets_work_in():
    """The engine outlives a window that could not open, and the next window is built on it.
    The first one's close asks the work that comes in to stop: the next one's must not."""
    engine = Engine()
    first = Rig(engine)
    first.close()
    second = Rig(engine)
    try:
        with engine._port_guard(PORT, "board", HELD):
            asked = tool_process.stop_asked()
    finally:
        second.close()

    assert asked is False


def test_every_last_event_says_how_the_work_was_stopped(rig):
    message = ("Cancelled. No backup was made. Press the board's reset button before you use it "
               "again.")
    r = rig(backup=BackupOutcome(False, message=message, chip="esp32", stopped="cancelled"))

    r.post("/api/backup", port=PORT)

    last = events_of(r, "backup_progress")[-1]
    assert (last["stopped"], last["message"], last["success"]) == ("cancelled", message, False)


def test_a_board_whose_reading_was_cancelled_is_answered_as_not_read(rig):
    said = "The work was cancelled, so the app ended esptool."
    r = rig(board=flash_core.Board(None, None, flash_core.CANCELLED, said))

    answer = r.post("/api/board", port=PORT)

    assert answer.get_json() == {
        "port": PORT, "chip": "", "flash_mb": None, "not_read": "cancelled", "said": said,
        "message": ("Cancelled. The board was not read. Press the board's reset button before "
                    "you use it again.")}


@pytest.mark.parametrize("target", [{}, {"port": ""}], ids=["id alone", "empty port"])
def test_only_the_named_portless_flash_is_asked_to_stop(rig, target):
    from src.core.flash_backends import held_as

    r = rig()
    with (r.engine._port_guard(PORT, "backup", "11111111"),
          r.engine._port_guard(held_as("adb"), "flash", "22222222"),
          r.engine._port_guard(held_as("uf2"), "flash", HELD)):
        answer = r.post("/api/cancel", work=HELD, **target)
        stopped = [port for port, work in r.engine._busy_ports.items() if work.stop.is_set()]

    assert (answer.status_code, answer.get_json()) == (
        200, {"cancel_requested": True, "port": "", "work": HELD})
    assert stopped == [held_as("uf2")]
    assert r.records.made == [("work_cancel", {"user": "admin", "port": "", "work": HELD})]


def test_a_portless_cancel_needs_a_matching_id(rig):
    from src.core.flash_backends import held_as

    r = rig()
    with r.engine._port_guard(held_as("uf2"), "flash", HELD):
        for work in ("", " ", None, False):
            assert r.post("/api/cancel", port="", work=work).status_code == 400
        other = r.post("/api/cancel", port="", work="ffffffff")
        assert (other.status_code, other.get_json()["error"]) == (409, "not_running")
        assert not tool_process.stop_asked()
    assert r.records.made == []


@pytest.mark.parametrize("stoppable", [True, False])
def test_a_portless_write_waits_for_its_final_event_even_with_confirmation(rig, stoppable):
    from src.core.flash_backends import held_as

    r = rig()
    with r.engine._port_guard(held_as("dfu"), "flash", HELD):
        assert r.engine._writing(stoppable=stoppable)
        answer = r.post("/api/cancel", port="", work=HELD, confirm=True)
        assert not tool_process.stop_asked()

    assert (answer.status_code, answer.get_json()["error"]) == (409, "cannot_stop")
    assert "Wait for it to finish" in answer.get_json()["message"]
    assert r.records.made == []
