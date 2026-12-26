"""The activity log from inside the app: read by any signed-in session, cleared only at this
computer after the gate was asked again, and not filled by whoever has no session."""
from __future__ import annotations

import base64
import contextlib
import errno
import json
import os
import re
import stat
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.config import settings
from src.core import redaction
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import access_gate, audit_trail
from src.security import physical_key as pk
from src.ui.web import activity_api, activity_words
from src.ui.web import app as webapp
from tests.support.gate_home import GateHome
from tests.support.web_inputs import web_inputs as web_inputs

HDR = {"X-CSRF-Token": "tok"}
ELSEWHERE = {"REMOTE_ADDR": "192.168.1.50"}


class Rig:
    def __init__(self, home, app, trail):
        self.home, self.app, self.trail = home, app, trail
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"

    def log(self):
        return self.client.get("/api/activity-log").get_json()

    def clear(self, body=None, **how):
        return self.client.post("/api/activity-log/clear", json=body or {}, headers=HDR, **how)

    def actions(self):
        return [entry.action for entry in self.trail.entries]


def app_for(home, monkeypatch, audit=None, **how):
    """The web app with *audit* as its sink, or the app's own trail as the real app has it."""
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    trail = audit_trail.app_trail() if audit is None else audit
    bus = EventBus()
    how.setdefault("host_shell_loopback", True)
    app, _sio = webapp.create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                                  audit=trail, **how)
    return Rig(home, app, trail)


@pytest.fixture
def home(tmp_path, monkeypatch, web_inputs):
    return GateHome.make(tmp_path, monkeypatch)


@pytest.fixture
def rig(home, monkeypatch):
    made = app_for(home, monkeypatch)
    yield made
    made.app.extensions["cc_begin_close"]()


def basic(name, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()}


def test_the_log_is_shown_newest_first_with_where_it_is_and_how_large(home, rig):
    for number in range(3):
        rig.trail.record("flash", {"port": "COM7", "n": number})

    shown = rig.log()

    assert shown["kept"] is True and shown["path"] == "audit-trail.jsonl"
    assert shown["bytes"] == (home.root / "audit-trail.jsonl").stat().st_size > 0
    assert shown["limit_bytes"] == 4 * audit_trail.MAX_BYTES and shown["older_records"] is False
    assert shown["shown"] == activity_api.SHOWN == 200
    assert [record["details"].get("n") for record in shown["records"]] == [2, 1, 0]
    assert set(shown["records"][0]) == {"at", "action", "details"}, "no hash is sent to the page"


USER = "Jane Q. Example"


@pytest.fixture
def user_home(tmp_path, monkeypatch):
    """A home folder that holds the name of the computer's user, as Windows and Linux make one."""
    folder = tmp_path / "Users" / USER
    folder.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(folder))
    monkeypatch.setenv("HOME", str(folder))
    assert Path.home() == folder
    return folder


def shown_by(home, monkeypatch, trail):
    rig = app_for(home, monkeypatch, audit=trail)
    try:
        trail.record("flash", {"port": "COM7"})
        answer = rig.client.get("/api/activity-log")
        assert answer.status_code == 200
        return answer.get_json(), answer.get_data(as_text=True)
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_a_log_in_the_home_folder_is_named_from_it_and_names_no_user(home, user_home,
                                                                      monkeypatch):
    trail = audit_trail.AuditTrail(user_home / ".cyber-controller" / "audit-trail.jsonl")

    shown, text = shown_by(home, monkeypatch, trail)

    assert shown["path"] == os.path.join("~", ".cyber-controller", "audit-trail.jsonl")
    assert USER not in text and "Users" not in text and str(home.root) not in text


def test_a_log_written_with_the_home_folder_in_other_letters_is_named_from_it(home, user_home,
                                                                             monkeypatch):
    if os.path.normcase("A") != "a":
        pytest.skip("only Windows reads a path in any case")
    trail = audit_trail.AuditTrail(Path(str(user_home).upper()) / "cc" / "audit-trail.jsonl")

    shown, text = shown_by(home, monkeypatch, trail)

    assert shown["path"] == os.path.join("~", "cc", "audit-trail.jsonl")
    assert USER.upper() not in text.upper()


@pytest.mark.parametrize("beside", [f"{USER}-files", "elsewhere"])
def test_a_log_outside_the_home_folder_gives_its_file_s_name_alone(home, user_home, monkeypatch,
                                                                  beside):
    trail = audit_trail.AuditTrail(user_home.parent / beside / "audit-trail.jsonl")

    shown, text = shown_by(home, monkeypatch, trail)

    assert shown["path"] == "audit-trail.jsonl"
    assert beside not in text and "Users" not in text and str(home.root) not in text


def test_a_log_in_memory_gives_no_place(home, user_home, monkeypatch):
    shown, text = shown_by(home, monkeypatch, audit_trail.AuditTrail())

    assert shown["path"] is None and shown["kept"] is True
    assert USER not in text and "Users" not in text


class NoRecon:
    """The scan service as far as the Nmap path needs it: nothing is looked for or started."""

    def attach_boards(self, boards):
        pass

    def cancel_all(self):
        pass

    def nmap(self, path):
        return SimpleNamespace(path=path)

    def engines(self, path):
        return {"nmap": {"available": bool(path), "path": path}}


def test_records_written_with_the_home_folder_name_it_as_tilde(home, user_home, monkeypatch,
                                                                tmp_path):
    trail = audit_trail.AuditTrail(tmp_path / "log" / "audit-trail.jsonl")
    inside = str(user_home / "scoop" / "nmap.exe")
    trail.record("recon_nmap_path", {"path": inside, "user": "admin"})
    trail.record("note", {"said": f"copied {user_home}{os.sep}a.bin to D:{os.sep}b.bin",
                          "paths": [inside, {"deeper": str(user_home).upper()}], "n": 3})
    stored = trail.path.read_bytes()

    shown, text = shown_by(home, monkeypatch, trail)

    note, nmap = shown["records"][1:3]
    assert nmap["details"] == {"path": os.path.join("~", "scoop", "nmap.exe"), "user": "admin"}
    assert note["details"] == {"said": f"copied ~{os.sep}a.bin to D:{os.sep}b.bin",
                               "paths": [os.path.join("~", "scoop", "nmap.exe"),
                                         {"deeper": "~"}], "n": 3}
    assert USER.upper() not in text.upper()
    assert trail.path.read_bytes().startswith(stored)
    assert trail.verify_integrity()[0] is True


def known(*homes: str) -> redaction.Known:
    return redaction.Known(homes=homes, user_names=(USER,))


@pytest.mark.parametrize("home_folder", [Path.cwd().anchor, os.sep, "", "~"],
                         ids=["a drive", "the root", "empty", "not found"])
def test_a_home_folder_that_is_no_folder_of_a_person_s_has_nothing_below_it(home_folder):
    log = Path(Path.cwd().anchor, "Users", USER, ".cyber-controller", "audit-trail.jsonl")

    assert activity_api.where(log, known(home_folder)) == "audit-trail.jsonl"


HOME = rf"C:\Users\{USER}"
SHARE = rf"\\server\profiles\{USER}"
LINKED = r"D:\homes\jane"
#: Each spelling of a path, the home folders it is read against, and what the answer holds.
SPELLINGS = {
    "the home folder's own": (rf"{HOME}\.cyber-controller\audit-trail.jsonl", (HOME,),
                              r"~\.cyber-controller\audit-trail.jsonl"),
    "another case": (rf"c:\users\{USER.lower()}\cc\audit-trail.jsonl", (HOME,),
                     r"~\cc\audit-trail.jsonl"),
    "forward slashes": (rf"C:/Users/{USER}/cc/audit-trail.jsonl", (HOME,),
                        r"~\cc\audit-trail.jsonl"),
    "a home written with forward slashes": (rf"{HOME}\cc\audit-trail.jsonl",
                                            (HOME.replace("\\", "/"),), r"~\cc\audit-trail.jsonl"),
    "a home written with a separator at its end": (rf"{HOME}\cc\audit-trail.jsonl",
                                                   (HOME + "\\",), r"~\cc\audit-trail.jsonl"),
    "the short form": (r"C:\Users\JANEQ~1.EXA\cc\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "a long-path prefix": (rf"\\?\{HOME}\cc\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "a share beside it": (rf"\\server\share\Users\{USER}\cc\audit-trail.jsonl", (HOME,),
                          "audit-trail.jsonl"),
    "a home on a share": (rf"{SHARE}\cc\audit-trail.jsonl", (SHARE,), r"~\cc\audit-trail.jsonl"),
    "a link to it": (r"D:\link-to-home\cc\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "a home that is a link": (rf"{LINKED}\cc\audit-trail.jsonl", (HOME, LINKED),
                              r"~\cc\audit-trail.jsonl"),
    "relative": (r"cc\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "relative from ~": (r"~\cc\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "relative up to it": (rf"..\Users\{USER}\cc\audit-trail.jsonl", (HOME,),
                          "audit-trail.jsonl"),
    "out of it by ..": (rf"{HOME}\..\Other\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "back into it by ..": (rf"{HOME}\a\..\b\audit-trail.jsonl", (HOME,),
                           r"~\b\audit-trail.jsonl"),
    "a folder beside it": (rf"{HOME}-files\audit-trail.jsonl", (HOME,), "audit-trail.jsonl"),
    "a folder beside it with a dot": (rf"{HOME}.old\audit-trail.jsonl", (HOME,),
                                      "audit-trail.jsonl"),
    "a file named after the user": (rf"D:\logs\{USER}.jsonl", (HOME,), None),
    "a file named after the user in capitals": (rf"D:\logs\{USER.upper()}-log.jsonl", (HOME,),
                                                None),
    "a folder in it named after the user": (rf"{HOME}\{USER}\audit-trail.jsonl", (HOME,), None),
}


@pytest.mark.parametrize("path, homes, shown", SPELLINGS.values(), ids=SPELLINGS.keys())
def test_each_spelling_of_a_path_is_shown_with_no_part_of_the_home_folder(path, homes, shown):
    if os.name != "nt":
        pytest.skip("Windows spellings")

    answer = activity_api.where(PureWindowsPath(path), known(*homes))

    assert answer == shown
    for part in ("Users", USER, "JANEQ~1", "jane", "profiles", "homes"):
        assert part.casefold() not in (answer or "").casefold()


#: A path of the Nmap program that was set, the home folder and the user name of the computer,
#: and what the log's answer gives of the path.
SET_PATHS = {
    "below the home": (rf"{HOME}\scoop\apps\nmap\current\nmap.exe", HOME, USER,
                       r"~\scoop\apps\nmap\current\nmap.exe"),
    "in a folder whose name holds the login": (r"C:\Users\Me\Documents\nmap\nmap.exe",
                                              r"C:\Users\Me", "Me", r"~\Documents\nmap\nmap.exe"),
    "in a folder named after the user": (rf"{HOME}\{USER}-tools\nmap.exe", HOME, USER,
                                         rf"~\{USER}-tools\nmap.exe"),
    "outside the home": (r"D:\tools\Nmap\nmap.exe", HOME, USER, r"D:\tools\Nmap\nmap.exe"),
}


@pytest.mark.parametrize("path, home_folder, user, shown", SET_PATHS.values(),
                         ids=SET_PATHS.keys())
def test_a_set_nmap_path_is_recorded_as_given_and_never_read_as_a_clear(
        home, monkeypatch, tmp_path, path, home_folder, user, shown):
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(redaction.Known, "here", classmethod(
        lambda cls: redaction.Known(homes=(home_folder,), user_names=(user,))))
    trail = audit_trail.AuditTrail(tmp_path / "log" / "audit-trail.jsonl")
    rig = app_for(home, monkeypatch, audit=trail, recon=lambda _start: NoRecon())
    try:
        for given in (path, ""):
            assert rig.client.post("/api/recon/engines/nmap", json={"path": given},
                                   headers=HDR).status_code == 200
        answer = rig.client.get("/api/activity-log")
    finally:
        rig.app.extensions["cc_begin_close"]()

    assert [entry.details["path"] for entry in trail.entries
            if entry.action == "recon_nmap_path"] == [path, ""]
    assert [record["details"]["path"] for record in answer.get_json()["records"]
            if record["action"] == "recon_nmap_path"] == ["", shown]
    assert "users" not in answer.get_data(as_text=True).casefold()
    assert trail.verify_integrity()[0] is True


#: Texts of a record's details, and what the log's answer gives of each.
TEXTS = {
    HOME: "~",
    HOME + "\\": "~\\",
    HOME.replace("\\", "/") + "/": "~/",
    HOME.upper() + r"\a.bin": r"~\a.bin",
    rf"copied {HOME}\a.bin to {HOME}\b.bin": r"copied ~\a.bin to ~\b.bin",
    f'"{HOME}"': '"~"',
    "~": "~",
    " ": " ",
    "0": "0",
    "-": "-",
    "": "",
    r"D:\tools\nmap.exe": r"D:\tools\nmap.exe",
}


def test_no_text_of_a_record_is_given_as_nothing_or_left_out(home, monkeypatch, tmp_path):
    monkeypatch.setattr(redaction.Known, "here", classmethod(
        lambda cls: redaction.Known(homes=(HOME,), user_names=(USER,))))
    trail = audit_trail.AuditTrail(tmp_path / "log" / "audit-trail.jsonl")
    texts = list(TEXTS)
    trail.record("note", {"texts": texts, "named": dict(enumerate(texts)),
                          "deeper": [[{"text": text}] for text in texts],
                          "others": [0, 1.5, True, False, None, [], {}]})

    shown, _text = shown_by(home, monkeypatch, trail)

    given = list(TEXTS.values())
    assert shown["records"][1]["details"] == {
        "texts": given, "named": {str(at): text for at, text in enumerate(given)},
        "deeper": [[{"text": text}] for text in given],
        "others": [0, 1.5, True, False, None, [], {}]}


@pytest.mark.parametrize("home_is", ["the drive's root", "not found"])
def test_a_home_folder_that_is_no_folder_of_a_person_s_gives_the_log_s_name(home, user_home,
                                                                           monkeypatch, home_is):
    trail = audit_trail.AuditTrail(user_home / ".cyber-controller" / "audit-trail.jsonl")
    for name in ("USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH"):
        if home_is == "not found":
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, user_home.anchor)

    shown, text = shown_by(home, monkeypatch, trail)

    assert shown["path"] == "audit-trail.jsonl"
    assert USER not in text and "Users" not in text


def test_the_answers_of_a_delete_and_a_clear_name_no_user(home, user_home, monkeypatch):
    trail = audit_trail.AuditTrail(user_home / ".cyber-controller" / "audit-trail.jsonl",
                                   max_bytes=2000, kept_files=2)
    for _ in range(500):
        if trail.not_written():
            break
        trail.record("note", {"path": str(user_home / "a.bin")})
    rig = app_for(home, monkeypatch, audit=trail)
    try:
        answers = [delete(rig, "audit-trail.2.jsonl"), rig.clear()]
    finally:
        rig.app.extensions["cc_begin_close"]()

    for answer in answers:
        assert answer.status_code == 200
        assert answer.get_json()["path"] == os.path.join("~", ".cyber-controller",
                                                         "audit-trail.jsonl")
        assert USER not in answer.get_data(as_text=True)
    notes = [record["details"] for record in answers[0].get_json()["records"]
             if record["action"] == "note"]
    assert notes and all(details == {"path": os.path.join("~", "a.bin")} for details in notes)


def test_the_page_is_told_when_the_log_holds_records_an_earlier_version_wrote(home, rig):
    old = audit_trail.AuditEntry("2020-01-01T12:00:00+00:00", "serial_command",
                                 {"command": "join -a 3 -p hunter2"}, "0" * 64)
    (home.root / "audit-trail.jsonl").write_text(
        json.dumps(audit_trail.asdict(old), separators=(",", ":")) + "\n", encoding="utf-8")

    assert rig.log()["older_records"] is True
    assert rig.clear().get_json()["older_records"] is False


def test_no_more_than_the_last_two_hundred_records_are_sent(home, rig):
    for number in range(230):
        rig.trail.record("flash", {"n": number})

    records = rig.log()["records"]

    assert [record["details"]["n"] for record in records] == list(range(229, 29, -1))


def test_a_device_on_the_network_that_is_signed_in_reads_the_log(home, rig):
    rig.trail.record("flash", {"port": "COM7"})

    shown = rig.client.get("/api/activity-log", environ_base=ELSEWHERE)

    assert shown.status_code == 200 and shown.get_json()["records"][0]["action"] == "flash"


def test_words_are_loaded_at_start_and_only_sent_for_the_records_shown(home, monkeypatch, tmp_path):
    folder = tmp_path / "activity_words"
    folder.mkdir()
    path = folder / "sample_2-a.json"
    path.write_text('{"example":"The report opened.","unused":"An older entry."}', "utf-8")
    (folder / "other.json").write_text('{"second":"The report closed."}', "utf-8")
    monkeypatch.setattr(webapp, "_STATIC_DIR", tmp_path)
    made = app_for(home, monkeypatch)
    try:
        path.write_text("broken after startup", "utf-8")
        made.trail.record("unused", {})
        for _ in range(activity_api.SHOWN):
            made.trail.record("app_start", {})
        for action in ("example", "second", "unrecognized"):
            made.trail.record(action, {})
        assert made.log()["words"] == {
            "app_start": "The app started.", "example": "The report opened.",
            "second": "The report closed."}
        assert made.log()["words"]["example"] == "The report opened."
        denied = made.app.test_client().get("/api/activity-log")
        assert denied.status_code == 401 and b"The report opened." not in denied.data
        assert made.clear().get_json()["words"] == {"log_cleared": "The log was cleared."}
    finally:
        made.app.extensions["cc_begin_close"]()
        made.app.extensions["cc_finish_close"]()


@pytest.mark.parametrize("method, path", [
    ("get", "/api/activity-log"), ("post", "/api/activity-log/check"),
    ("post", "/api/activity-log/clear"), ("delete", "/api/activity-log/files/audit-trail.jsonl")])
def test_nothing_of_the_log_is_given_without_a_session(home, rig, method, path):
    rig.trail.record("flash", {"port": "COM7"})
    stranger = rig.app.test_client()

    answer = getattr(stranger, method)(path, headers=HDR)

    assert answer.status_code == 401 and b"COM7" not in answer.data
    assert "flash" in rig.actions()


def test_an_app_that_keeps_no_log_says_so(home, monkeypatch):
    class OnlyTakesRecords:
        def record(self, action, details):
            pass

    rig = app_for(home, monkeypatch, audit=OnlyTakesRecords())
    try:
        assert rig.log() == {"kept": False}
        assert rig.client.post("/api/activity-log/check", headers=HDR).status_code == 404
        assert rig.clear().status_code == 404
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_the_export_names_a_board_line_without_its_job_or_write_details(rig):
    entry = rig.trail.record("recon_board_line", {
        "scan": "job", "line": 3, "port": "SIM7", "disposition": "DELIVERY_UNCERTAIN"})
    answer = rig.client.post("/api/activity-log/export", headers=HDR)
    assert answer.status_code == 200
    assert answer.get_json()["records"] == [{"action": "recon_board_line", "at": entry.timestamp}]


def test_a_check_walks_the_chain_and_says_where_it_breaks(home, rig):
    for name in ("one", "two", "three"):
        rig.trail.record(name)

    whole = rig.client.post("/api/activity-log/check", headers=HDR).get_json()
    assert whole == {"whole": True, "first_bad": -1, "records": 3, "unread": 0,
                     "unchecked": 0}

    path = home.root / "audit-trail.jsonl"
    lines = path.read_bytes().split(b"\n")
    record = json.loads(lines[1])
    record["action"] = "nothing happened"
    lines[1] = json.dumps(record, separators=(",", ":")).encode()
    path.write_bytes(b"\n".join(lines))

    broken = rig.client.post("/api/activity-log/check", headers=HDR).get_json()
    assert broken == {"whole": False, "first_bad": 1, "records": 3, "unread": 0,
                      "unchecked": 0}


def test_a_check_needs_the_page_s_token(home, rig):
    assert rig.client.post("/api/activity-log/check").status_code == 403


def test_the_log_is_cleared_at_this_computer_and_one_record_says_so(home, rig):
    for number in range(5):
        rig.trail.record("flash", {"n": number})

    answer = rig.clear()

    assert answer.status_code == 200
    reply = answer.get_json()
    assert reply["ok"] is True and reply["removed"] == 5
    assert [(record["action"], record["details"]) for record in reply["records"]] == [
        ("log_cleared", {"records_removed": 5})]
    assert rig.actions() == ["log_cleared"] and rig.trail.verify_integrity() == (True, -1)


def test_a_clear_without_the_shared_lock_removes_nothing(home, rig, monkeypatch):
    rig.trail.record("before")

    @contextlib.contextmanager
    def unavailable(_path):
        yield False

    monkeypatch.setattr(audit_trail, "advisory_lock", unavailable)
    answer = rig.clear()
    assert answer.status_code == 409
    assert "Another program holds the activity log" in answer.get_json()["message"]
    assert rig.actions() == ["before"]


def test_a_clear_reports_when_its_own_record_could_not_be_written(home, rig, monkeypatch):
    rig.trail.record("before")

    def refused(_path, _entry):
        raise OSError(28, "disk full")

    monkeypatch.setattr(rig.trail, "_write", refused)
    answer = rig.clear().get_json()
    assert (answer["removed"], answer["recorded"]) == (1, "not_written")
    assert "clear was not recorded" in answer["message"]


def test_an_oldest_file_delete_without_the_shared_lock_removes_nothing(
        home, full, monkeypatch):
    before = {path.name: path.read_bytes() for path in full.trail.files()}

    @contextlib.contextmanager
    def unavailable(_path):
        yield False

    monkeypatch.setattr(audit_trail, "advisory_lock", unavailable)
    answer = delete(full, "audit-trail.2.jsonl")
    assert answer.status_code == 409
    assert "Another program holds the activity log" in answer.get_json()["message"]
    assert {path.name: path.read_bytes() for path in full.trail.files()} == before


def test_an_oldest_file_delete_reports_when_its_own_record_could_not_be_written(
        home, full, monkeypatch):
    def refused(_path, _entry):
        raise OSError(28, "disk full")

    monkeypatch.setattr(full.trail, "_write", refused)
    answer = delete(full, "audit-trail.2.jsonl").get_json()
    assert answer["recorded"] == "not_written"
    assert answer["removed"] > 0
    assert "delete was not recorded" in answer["message"]


@pytest.mark.parametrize("how", [
    {"environ_base": ELSEWHERE},
    {"headers": {**HDR, "X-Forwarded-For": "127.0.0.1"}},
], ids=["from another computer", "through a proxy"])
def test_the_log_is_not_cleared_from_anywhere_else(home, rig, how):
    opened = home.with_password("p0")
    access_gate._CURRENT_VAULT = opened
    rig.trail.record("flash", {"port": "COM7"})
    before = rig.actions()

    answer = rig.client.post("/api/activity-log/clear", json={"current": "p0"},
                             **{"headers": HDR, **how})

    assert answer.status_code == 403 and answer.get_json()["error"] == "not_here"
    assert "The activity log is cleared only at this computer" in answer.get_json()["message"]
    assert rig.actions() == before


@pytest.mark.parametrize("how", [{"host_shell_loopback": False},
                                 {"trusted_proxies": ["127.0.0.1"]}],
                         ids=["open to the network", "behind a trusted proxy"])
def test_an_app_that_is_not_open_to_this_computer_alone_clears_nothing(home, monkeypatch, how):
    rig = app_for(home, monkeypatch, **how)
    try:
        rig.trail.record("flash", {"port": "COM7"})

        assert rig.clear().status_code == 403 and "flash" in rig.actions()
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_a_gate_that_is_set_is_asked_again_before_the_log_is_cleared(home, rig):
    opened = home.with_password("p0")
    access_gate._CURRENT_VAULT = opened
    rig.trail.record("flash", {"port": "COM7"})

    nothing_typed = rig.clear()
    assert nothing_typed.status_code == 403
    assert nothing_typed.get_json()["error"] == "not_proved"
    assert "current admin password" in nothing_typed.get_json()["message"]

    wrong = rig.clear({"current": "not the password"})
    assert wrong.status_code == 403 and wrong.get_json()["error"] == "not_proved"
    assert rig.actions()[-2:] == ["flash", "access_gate_attempt_failed"], "nothing went"
    assert pk.lockout_status()["failed_attempts"] == 1
    assert "not the password" not in (home.root / "audit-trail.jsonl").read_text("utf-8")

    right = rig.clear({"current": "p0"})
    assert right.status_code == 200 and rig.actions() == ["log_cleared"]


def test_a_clear_that_could_not_remove_a_copy_of_the_log_says_so(home, rig, monkeypatch):
    rig.trail.record("flash", {"port": "COM7"})
    # What a mend of a run that has ended since left when the system kept its copy.
    copy = home.root / "audit-trail.jsonl.tmp.4242"
    copy.write_bytes((home.root / "audit-trail.jsonl").read_bytes())
    real = Path.unlink

    def held(self, missing_ok=False):
        if self.name == copy.name:
            raise a_hold(self)
        return real(self, missing_ok=missing_ok)

    with monkeypatch.context() as holding:
        holding.setattr(Path, "unlink", held)
        answer = rig.clear()

    assert answer.status_code == 200 and rig.actions() == ["log_cleared"] and copy.exists()
    assert answer.get_json()["message"] == (
        "The activity log was cleared, and a copy of it that the app made to mend it could not "
        "be removed: audit-trail.jsonl.tmp.4242. It holds records from before the clear. "
        "Clearing again removes it once the system lets it go.")
    assert rig.log()["message"] is None, "said of a read that cleared nothing"

    again = rig.clear()

    assert again.get_json()["message"] is None and not copy.exists()


def test_a_clear_that_leaves_a_copy_says_it_with_the_rest_of_what_the_log_says(
        home, rig, monkeypatch):
    rig.trail.record("flash", {"port": "COM7"})
    copy = home.root / "audit-trail.jsonl.tmp.4242"
    copy.write_bytes((home.root / "audit-trail.jsonl").read_bytes())
    real_unlink, real_write = Path.unlink, audit_trail.AuditTrail._write

    def held(self, missing_ok=False):
        if self.name == copy.name:
            raise a_hold(self)
        return real_unlink(self, missing_ok=missing_ok)

    def full_disk(self, file, entry):
        if entry.action == audit_trail.CLEARED:
            raise OSError(errno.ENOSPC, "There is not enough space on the disk")
        return real_write(self, file, entry)

    with monkeypatch.context() as refusing:
        refusing.setattr(Path, "unlink", held)
        refusing.setattr(audit_trail.AuditTrail, "_write", full_disk)
        answer = rig.clear()

    assert answer.get_json()["message"] == " ".join([
        activity_api.COPY_LEFT.format(copy.name),
        "The clear was not recorded in the activity log.",
        activity_api.REFUSED.format("There is not enough space on the disk"),
        "1 record was not written."])


def test_clearing_takes_only_the_answer_to_the_gate(home, rig):
    answer = rig.clear({"current": "p0", "path": "C:/Windows"})

    assert answer.status_code == 400 and answer.get_json()["error"] == "invalid"


def test_a_log_cleared_only_in_part_says_that_records_may_be_gone(home, rig, monkeypatch):
    rig.trail.record("flash", {"port": "COM7"})

    def held(self):
        raise PermissionError(13, "The file is open in another program",
                              str(home.root / "audit-trail.1.jsonl"))

    monkeypatch.setattr(audit_trail.AuditTrail, "clear", held)

    answer = rig.clear()

    assert answer.status_code == 500 and answer.get_json() == {
        "error": "cleared_in_part",
        "message": "The activity log was cleared only in part. The system said: The file is open "
                   "in another program. Some of its records may be gone."}
    assert str(home.root) not in answer.get_data(as_text=True)


def test_a_flood_of_requests_with_no_session_costs_a_line_for_each_kind(home, rig):
    stranger = rig.app.test_client()

    for _ in range(40):
        assert stranger.get("/api/activity-log", environ_base=ELSEWHERE).status_code in (401, 429)

    assert sorted(rig.actions()) == ["web_auth_fail", "web_auth_ratelimited"]
    rig.trail.flush()
    counted = sum(entry.details.get("repeats", 0) for entry in rig.trail.entries)
    assert counted == 38, "every refusal is in a count, and none has a line of its own"
    assert all(entry.details.get("source", "192.168.1.50") == "192.168.1.50"
               for entry in rig.trail.entries)


def full_rig(home, monkeypatch, **how):
    """The app with a small log that is full: two older files and the one it writes."""
    trail = audit_trail.AuditTrail(home.root / "audit-trail.jsonl", max_bytes=2000, kept_files=2)
    for _ in range(500):
        if trail.not_written():
            break
        trail.record("flash", {"port": "COM7"})
    assert trail.not_written(), "500 records did not fill the log"
    return app_for(home, monkeypatch, audit=trail, **how)


@pytest.fixture
def full(home, monkeypatch):
    made = full_rig(home, monkeypatch)
    yield made
    made.app.extensions["cc_begin_close"]()


def delete(rig, name, body=None, **how):
    """Use the oldest file's first record as the page does when requesting deletion."""
    how["headers"] = {**HDR, **how.get("headers", {})}
    body = dict(body or {})
    if "first" not in body:
        body["first"] = rig.trail.described_files()[0]["first"]
    return rig.client.delete(f"/api/activity-log/files/{name}", json=body, **how)


def first_of_the_oldest(home) -> str:
    """The kind of the first record of the oldest file. The log's first record is a flash."""
    return json.loads((home.root / "audit-trail.2.jsonl").read_bytes().split(b"\n")[0])["action"]


def test_the_oldest_file_is_deleted_at_this_computer_and_a_record_says_so(home, full):
    oldest = home.root / "audit-trail.2.jsonl"
    held = sum(1 for line in oldest.read_bytes().split(b"\n") if line.strip())
    counted = full.trail.not_written()

    answer = delete(full, "audit-trail.2.jsonl")

    assert answer.status_code == 200
    reply = answer.get_json()
    assert reply["ok"] is True and reply["deleted"] == "audit-trail.2.jsonl"
    assert reply["removed"] == held and reply["kept"] is True
    assert [(record["action"], record["details"]) for record in reply["records"][:3]] == [
        ("activity_log_file_deleted", {"name": "audit-trail.2.jsonl", "records": held}),
        (audit_trail.UNWRITTEN, counted), (audit_trail.CONTINUED, {"file_before":
                                                                   "audit-trail.1.jsonl"})]
    assert first_of_the_oldest(home) == audit_trail.CONTINUED
    assert full.trail.verify_integrity() == (True, -1)
    assert reply["files"] == full.trail.described_files() and reply["full"] is False


def test_the_page_is_told_which_files_are_kept_and_that_the_log_has_room(home, rig):
    first = rig.trail.record("app_start")
    last = rig.trail.record("flash", {"port": "COM7"})

    shown = rig.log()

    assert shown["files"] == [{"name": "audit-trail.jsonl",
                               "bytes": (home.root / "audit-trail.jsonl").stat().st_size,
                               "from": first.timestamp, "to": last.timestamp,
                               "first": first.entry_hash}]
    assert shown["full"] is False and shown["not_written"] is None and shown["message"] is None


def test_the_page_is_told_when_the_log_is_full_and_what_it_did_not_write(home, full):
    shown = full.log()

    assert [file["name"] for file in shown["files"]] == [
        "audit-trail.2.jsonl", "audit-trail.1.jsonl", "audit-trail.jsonl"]
    assert shown["files"] == full.trail.described_files()
    assert shown["full"] is True and shown["not_written"] == full.trail.not_written()
    assert shown["message"] == activity_api.FULL == (
        "The activity log is full. Nothing more is written to it until its oldest file is "
        "deleted or it is cleared.")

    after = delete(full, "audit-trail.2.jsonl").get_json()

    assert after["full"] is False and after["not_written"] is None and after["message"] is None


def test_a_delete_that_was_done_is_answered_as_done_while_another_process_is_at_the_files(
        home, full, monkeypatch):
    current = home.root / "audit-trail.jsonl"
    real_delete = audit_trail.AuditTrail.delete_oldest
    real_exists = Path.exists

    def and_another_process_sets_the_file_aside(self, name, first):
        held = real_delete(self, name, first)
        # It was there when the files were looked for, and is gone when they are read.
        current.replace(home.root / "set-aside")
        monkeypatch.setattr(Path, "exists",
                            lambda path, **how: path == current or real_exists(path, **how))
        return held

    monkeypatch.setattr(audit_trail.AuditTrail, "delete_oldest",
                        and_another_process_sets_the_file_aside)

    answer = delete(full, "audit-trail.2.jsonl")

    assert answer.status_code == 200 and answer.get_json()["deleted"] == "audit-trail.2.jsonl"
    assert answer.get_json()["full"] is False


def test_a_delete_sent_again_deletes_nothing_more(home, full):
    seen = full.log()["files"][0]
    kept = json.loads((home.root / "audit-trail.1.jsonl").read_bytes().split(b"\n")[0])

    assert delete(full, seen["name"], {"first": seen["first"]}).status_code == 200
    again = delete(full, seen["name"], {"first": seen["first"]})

    assert again.status_code == 409 and again.get_json() == {
        "error": "no_longer_oldest",
        "message": "That file is no longer the oldest of the log. Look at the list again."}
    assert kept["entry_hash"] in {entry.entry_hash for entry in full.trail.entries}
    assert full.actions().count("activity_log_file_deleted") == 1


def test_a_delete_that_does_not_say_which_file_was_seen_is_refused(home, full):
    before = {file.name: file.read_bytes() for file in full.trail.files()}

    for body in ({}, {"first": ""}, None):
        answer = full.client.delete("/api/activity-log/files/audit-trail.2.jsonl", json=body,
                                    headers=HDR)
        assert answer.status_code == 400, body
    assert answer.get_json() == {"error": "invalid", "message": "Send only: current, first."}
    assert full.client.delete("/api/activity-log/files/audit-trail.2.jsonl", json={},
                              headers=HDR).get_json() == {
        "error": "invalid", "message": "Say which file: send the first the list gave for it."}
    assert {file.name: file.read_bytes() for file in full.trail.files()} == before


@pytest.mark.parametrize("name", ["..%2Faudit-trail.2.jsonl", "e7d%2Faudit-trail.2.jsonl",
                                  "..%5Caudit-trail.2.jsonl"])
def test_a_name_with_a_folder_in_it_is_no_file_of_the_log(home, full, name):
    before = {file.name: file.read_bytes() for file in full.trail.files()}

    answer = delete(full, name)

    assert answer.status_code == 404
    assert {file.name: file.read_bytes() for file in full.trail.files()} == before


def test_the_page_is_told_when_the_count_cannot_be_kept_on_disk(home, monkeypatch):
    (home.root / "audit-trail.jsonl.unwritten").mkdir(parents=True)
    rig = full_rig(home, monkeypatch)
    try:
        shown = rig.log()

        assert shown["full"] is True and shown["not_written"] == rig.trail.not_written()
        assert re.fullmatch(
            re.escape(activity_api.FULL + " The activity log cannot keep its count of unwritten "
                      "records on disk. The system said: ") + r"[^:\\/]+\.", shown["message"])

        after = delete(rig, "audit-trail.2.jsonl").get_json()

        assert after["message"] is None and after["not_written"] is None
        assert [record["action"] for record in after["records"][:2]] == [
            "activity_log_file_deleted", audit_trail.UNWRITTEN]
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_a_name_that_is_no_file_of_the_log_is_not_found(home, full):
    answer = delete(full, "audit-trail.9.jsonl")

    assert answer.status_code == 404 and answer.get_json() == {
        "error": "no_such_file",
        "message": "There is no file of the activity log called audit-trail.9.jsonl."}


def test_a_file_that_is_not_the_oldest_is_refused_with_the_one_to_delete_first(home, full):
    before = [file.name for file in full.trail.files()]

    answer = delete(full, "audit-trail.1.jsonl")

    assert answer.status_code == 409 and answer.get_json() == {
        "error": "not_oldest",
        "message": "Only the oldest file can be deleted, so that the log can still be checked. "
                   "Delete audit-trail.2.jsonl first."}
    assert [file.name for file in full.trail.files()] == before


def test_the_file_the_log_is_writing_is_refused(home, full):
    answer = delete(full, "audit-trail.jsonl")

    assert answer.status_code == 409 and answer.get_json() == {
        "error": "current",
        "message": "audit-trail.jsonl is the file the log is writing now. Clear the log to "
                   "remove it."}
    assert (home.root / "audit-trail.jsonl").exists()


def test_a_file_the_system_holds_is_kept_and_the_answer_says_why(home, full, monkeypatch):
    oldest = home.root / "audit-trail.2.jsonl"
    counted = full.trail.not_written()

    def held(self, missing_ok=False):
        raise PermissionError(13, "The file is open in another program", str(self))

    monkeypatch.setattr(Path, "unlink", held)

    answer = delete(full, "audit-trail.2.jsonl")

    assert answer.status_code == 409 and answer.get_json() == {
        "error": "not_deleted",
        "message": "audit-trail.2.jsonl was not deleted. The system said: The file is open in "
                   "another program."}
    assert str(home.root) not in answer.get_data(as_text=True)
    assert oldest.exists()
    assert "activity_log_file_deleted" not in full.actions()
    assert full.trail.not_written() == counted, "a record of the delete was counted"


def test_a_clear_whose_count_the_system_holds_is_refused_and_removes_nothing(home, full,
                                                                            monkeypatch):
    counted = full.trail.not_written()
    before = {file.name: file.read_bytes() for file in full.trail.files()}
    real = Path.unlink

    def held(self, missing_ok=False):
        if self.name == "audit-trail.jsonl.unwritten":
            raise PermissionError(13, "The file is open in another program", str(self))
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)

    answer = full.clear()

    assert answer.status_code == 409 and answer.get_json() == {
        "error": "not_cleared",
        "message": "The activity log could not be cleared. The system said: The file is open in "
                   "another program. Nothing was removed."}
    assert {file.name: file.read_bytes() for file in full.trail.files()} == before
    assert full.trail.not_written() == counted and "log_cleared" not in full.actions()
    assert full.trail.verify_integrity() == (True, -1)


@pytest.mark.parametrize("how", [
    {"environ_base": ELSEWHERE},
    {"headers": {"X-Forwarded-For": "127.0.0.1"}},
], ids=["from another computer", "through a proxy"])
def test_no_file_of_the_log_is_deleted_from_anywhere_else(home, full, how):
    answer = delete(full, "audit-trail.2.jsonl", **how)

    assert answer.status_code == 403 and answer.get_json()["error"] == "not_here"
    assert answer.get_json()["message"].startswith(
        "An activity log file is deleted only at this computer")
    assert first_of_the_oldest(home) == "flash", "the first record of the log went"


@pytest.mark.parametrize("how", [{"host_shell_loopback": False},
                                 {"trusted_proxies": ["127.0.0.1"]}],
                         ids=["open to the network", "behind a trusted proxy"])
def test_an_app_that_is_not_open_to_this_computer_alone_deletes_no_file(home, monkeypatch, how):
    rig = full_rig(home, monkeypatch, **how)
    try:
        assert delete(rig, "audit-trail.2.jsonl").status_code == 403
        assert first_of_the_oldest(home) == "flash", "the first record of the log went"
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_a_gate_that_is_set_is_asked_again_before_a_file_is_deleted(home, full):
    access_gate._CURRENT_VAULT = home.with_password("p0")

    nothing_typed = delete(full, "audit-trail.2.jsonl")
    assert nothing_typed.status_code == 403
    assert nothing_typed.get_json()["error"] == "not_proved"
    wrong = delete(full, "audit-trail.2.jsonl", {"current": "not the password"})
    assert wrong.status_code == 403 and wrong.get_json()["error"] == "not_proved"
    assert first_of_the_oldest(home) == "flash", "the first record of the log went"

    right = delete(full, "audit-trail.2.jsonl", {"current": "p0"})
    assert right.status_code == 200 and first_of_the_oldest(home) == audit_trail.CONTINUED


def test_a_delete_that_does_not_say_which_file_costs_no_attempt_at_the_gate(home, full):
    access_gate._CURRENT_VAULT = home.with_password("p0")

    answer = delete(full, "audit-trail.2.jsonl", {"current": "not the password", "first": ""})

    assert answer.status_code == 400 and pk.lockout_status()["failed_attempts"] == 0
    assert first_of_the_oldest(home) == "flash", "the first record of the log went"


def test_deleting_a_file_takes_only_the_answer_to_the_gate_and_the_page_s_token(home, full):
    assert delete(full, "audit-trail.2.jsonl", {"current": "p0", "path": "C:/"}).status_code == 400
    no_token = full.client.delete("/api/activity-log/files/audit-trail.2.jsonl", json={})
    assert no_token.status_code == 403
    assert first_of_the_oldest(home) == "flash", "the first record of the log went"


def test_an_app_that_keeps_no_log_deletes_no_file(home, monkeypatch):
    class OnlyTakesRecords:
        def record(self, action, details):
            pass

    rig = app_for(home, monkeypatch, audit=OnlyTakesRecords())
    try:
        answer = delete(rig, "audit-trail.2.jsonl", {"first": "0" * 64})
        assert answer.status_code == 404 and answer.get_json() == {
            "error": "not_kept", "message": "The app keeps no activity log."}
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_a_sign_in_is_let_in_while_the_log_is_full(home, monkeypatch):
    rig = full_rig(home, monkeypatch)
    try:
        before = rig.trail.not_written()["records"]
        stranger = rig.app.test_client()

        answer = stranger.get("/api/activity-log", headers=basic("admin", "test-pass-123"))

        assert answer.status_code == 200
        assert rig.trail.not_written()["records"] == before + 1
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_a_failed_sign_in_does_not_record_what_was_typed_as_the_name(home, rig):
    stranger = rig.app.test_client()

    stranger.get("/api/activity-log", headers=basic("hunter2", "admin"), environ_base=ELSEWHERE)

    (entry,) = rig.trail.entries
    assert entry.action == "web_auth_fail"
    assert entry.details == {"ip": "192.168.1.50", "user": None, "presented": True}
    assert "hunter2" not in (home.root / "audit-trail.jsonl").read_text("utf-8")


def test_a_failed_sign_in_under_the_right_name_records_the_name(home, rig):
    stranger = rig.app.test_client()

    stranger.get("/api/activity-log", headers=basic("admin", "hunter2"), environ_base=ELSEWHERE)
    stranger.get("/api/activity-log", environ_base={"REMOTE_ADDR": "192.168.1.51"})

    named, no_header = rig.trail.entries
    assert named.details == {"ip": "192.168.1.50", "user": "admin", "presented": True}
    assert no_header.details == {"ip": "192.168.1.51", "user": None, "presented": False}
    assert "hunter2" not in (home.root / "audit-trail.jsonl").read_text("utf-8")


SOURCE = Path(__file__).resolve().parents[1] / "src"
WRITES = re.compile(r'(?:\baudit|\b_audit|_audit_counted|_?audit_command|\brecord'
                    r'|audit_trail\.note)\(\s*"([a-z_0-9]+)"')


def _check_words(written, worded):
    problems = []
    for action in sorted(written.keys() - worded.keys()):
        module = written[action]
        row = json.dumps({action: "<One sentence describing what was recorded.>"})
        problems.append(f"Add to src/ui/web/static/activity_words/{module}.json\n{row}")
    for action in sorted(worded.keys() - written.keys()):
        problems.append(f"Nothing writes the activity record {action!r}. Remove its words.")
    assert not problems, "\n".join(problems)


def test_the_card_has_words_for_every_record_the_app_writes_and_for_no_other():
    written = dict.fromkeys((audit_trail.CONTINUED, audit_trail.CLEARED,
                             audit_trail.CLEARED_IN_PART, audit_trail.UNWRITTEN), "audit_trail")
    for file in sorted(SOURCE.rglob("*.py")):
        for action in WRITES.findall(file.read_text("utf-8")):
            written.setdefault(action, file.stem.lower())
    static = SOURCE / "ui/web/static"
    card = (static / "activity_log.js").read_text("utf-8")
    start = card.index("const WORDS = {")
    names = re.findall(r"^    ([a-z_0-9]+): ", card[start:card.index("\n  };", start)],
                       re.MULTILINE)

    assert len(written) > 70, "the source was not read"
    assert sorted(names) == sorted(activity_words.CARD_WORDS)
    _check_words(written, activity_words.load(static / "activity_words"))


def test_missing_words_suggest_the_module_file_and_obsolete_words_fail(tmp_path):
    written = {"example": "report_api"}
    with pytest.raises(AssertionError) as error:
        _check_words(written, {"obsolete": "An old report."})
    hint, row, stale, *_ = str(error.value).splitlines()
    assert "src/ui/web/static/activity_words/report_api.json" in hint
    assert set(json.loads(row)) == {"example"}
    assert "obsolete" in stale
    (tmp_path / "report_api.json").write_text('{"example":"A report opened."}', "utf-8")
    _check_words({**activity_words.CARD_WORDS, **written}, activity_words.load(tmp_path))


def test_missing_and_empty_folders_use_only_the_card_words(tmp_path):
    assert activity_words.load(tmp_path) == activity_words.CARD_WORDS
    assert activity_words.load(tmp_path / "absent") == activity_words.CARD_WORDS


@pytest.mark.parametrize("folder_link", [False, True])
@pytest.mark.parametrize("link", ["symlink", "reparse"])
def test_activity_words_never_follow_a_link(tmp_path, monkeypatch, folder_link, link):
    file = tmp_path / "example.json"
    file.write_text("{}", encoding="utf-8")
    target = tmp_path if folder_link else file
    original = Path.lstat

    def inspect(path):
        if path != target:
            return original(path)
        if link == "symlink":
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return SimpleNamespace(st_mode=stat.S_IFDIR if folder_link else stat.S_IFREG,
                               st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)

    monkeypatch.setattr(Path, "lstat", inspect)
    monkeypatch.setattr(activity_words, "_open_without_following_links",
                        lambda *_: pytest.fail("opened a link"))
    with pytest.raises(ValueError, match="without links") as error:
        activity_words.load(tmp_path)
    assert target.name in str(error.value)


def test_activity_words_reject_a_device_name_before_looking_it_up(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "iterdir", lambda path: iter([path / "con.json"]))
    original = Path.lstat

    def inspect(path):
        assert path == tmp_path
        return original(path)

    monkeypatch.setattr(Path, "lstat", inspect)
    with pytest.raises(ValueError, match=r"con\.json"):
        activity_words.load(tmp_path)


@pytest.mark.parametrize("name, content", [
    ("broken.json", "{"), ("list.json", "[]"), ("nested.json", '{"example":{}}'),
    ("number.json", '{"example":1}'), ("blank.json", '{"example":"   "}'),
    ("Invalid.json", "{}"), ("two.parts.json", "{}"), ("script.js", "{}"),
    ("bad_name.json", '{"not a record":"An example."}'),
    ("twice.json", '{"example":"First.","example":"Second."}'),
])
def test_invalid_words_stop_startup_and_name_the_file(name, content, tmp_path):
    from flask import Flask

    folder = tmp_path / "activity_words"
    folder.mkdir()
    (folder / name).write_text(content, encoding="utf-8")
    app = Flask(__name__, static_folder=str(tmp_path))
    with pytest.raises(ValueError) as error:
        activity_api.register(app, requires_auth=lambda f: f, requires_csrf=lambda f: f,
                              trail=None, local_only=True, behind_proxy=False)
    assert name in str(error.value)


@pytest.mark.parametrize("first, action", [
    ("activity_log.js", "app_start"), ("first.json", "example")])
def test_repeated_words_name_the_record_and_both_sources(tmp_path, first, action):
    if first == "first.json":
        (tmp_path / first).write_text('{"example":"First."}', encoding="utf-8")
    (tmp_path / "second.json").write_text(json.dumps({action: "Second."}), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        activity_words.load(tmp_path)
    assert all(part in str(error.value) for part in (action, first, "second.json"))


def test_each_address_is_counted_apart(home, rig):
    for address in ("192.168.1.50", "192.168.1.51"):
        stranger = rig.app.test_client()
        for _ in range(3):
            stranger.get("/api/activity-log", environ_base={"REMOTE_ADDR": address})

    refused = [entry.details["ip"] for entry in rig.trail.entries]
    assert refused == ["192.168.1.50", "192.168.1.51"], "one line for each address, and no more"


def test_an_oldest_file_with_no_record_is_deleted_with_null_for_its_first(home, full):
    (home.root / "audit-trail.2.jsonl").write_bytes(b"{damaged\n")
    assert full.log()["files"][0]["first"] is None

    answer = delete(full, "audit-trail.2.jsonl", {"first": None})

    assert answer.status_code == 200, answer.get_json()
    reply = answer.get_json()
    assert (reply["deleted"], reply["removed"], reply["lines"]) == ("audit-trail.2.jsonl", 0, 1)
    assert (reply["records"][0]["action"], reply["records"][0]["details"]) == (
        "activity_log_file_deleted", {"name": "audit-trail.2.jsonl", "records": 0, "lines": 1})
    assert full.trail.verify_integrity() == (True, -1)


def test_an_oldest_file_with_damaged_lines_is_said_to_hold_its_records_and_its_lines(home, full):
    oldest = home.root / "audit-trail.2.jsonl"
    oldest.write_bytes(oldest.read_bytes().split(b"\n")[0] + b"\n{damaged\n{damaged\n")

    reply = delete(full, "audit-trail.2.jsonl").get_json()

    assert (reply["deleted"], reply["removed"], reply["lines"]) == ("audit-trail.2.jsonl", 1, 3)
    assert (reply["records"][0]["action"], reply["records"][0]["details"]) == (
        "activity_log_file_deleted", {"name": "audit-trail.2.jsonl", "records": 1, "lines": 3})


def test_null_for_an_oldest_file_that_begins_with_a_record_deletes_nothing(home, full):
    before = {file.name: file.read_bytes() for file in full.trail.files()}

    answer = delete(full, "audit-trail.2.jsonl", {"first": None})

    assert answer.status_code == 409 and answer.get_json() == {
        "error": "no_longer_oldest",
        "message": "That file is no longer the oldest of the log. Look at the list again."}
    assert {file.name: file.read_bytes() for file in full.trail.files()} == before
    assert "activity_log_file_deleted" not in full.actions()
    assert full.trail.verify_integrity() == (True, -1)


def test_a_clear_the_system_stops_at_an_older_file_says_in_the_log_how_many_records_went(
        home, full, monkeypatch):
    went = sum(1 for line in (home.root / "audit-trail.2.jsonl").read_bytes().split(b"\n")
               if line.strip())
    real = Path.unlink

    def held(self, missing_ok=False):
        if self.name == "audit-trail.1.jsonl":
            raise PermissionError(13, "The file is open in another program", str(self))
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)

    answer = full.clear()

    assert answer.status_code == 500 and answer.get_json() == {
        "error": "cleared_in_part",
        "message": "The activity log was cleared only in part. The system said: The file is open "
                   "in another program. Some of its records may be gone."}
    last = full.trail.entries[-1]
    assert (last.action, last.details) == ("log_cleared_in_part", {"records_removed": went})
    assert full.trail.verify_integrity() == (True, -1)


def test_a_clear_stopped_part_way_whose_record_is_refused_too_says_the_log_does_not_hold_it(
        home, full, monkeypatch):
    real = Path.unlink

    def held(self, missing_ok=False):
        if self.name == "audit-trail.1.jsonl":
            raise PermissionError(13, "The file is open in another program", str(self))
        return real(self, missing_ok=missing_ok)

    def refused(self, file, entry):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "unlink", held)
    monkeypatch.setattr(audit_trail.AuditTrail, "_write", refused)

    answer = full.clear()

    assert answer.status_code == 500 and answer.get_json() == {
        "error": "cleared_in_part",
        "message": "The activity log was cleared only in part, and the log could not record "
                   "that. The system said: The file is open in another program. Some of its "
                   "records may be gone."}
    assert "log_cleared_in_part" not in full.actions()
    assert full.trail.verify_integrity() == (True, -1)


def a_hold(file) -> OSError:
    """What the system gives when another program holds *file*: on Windows its number of a
    sharing violation, elsewhere EBUSY."""
    if sys.platform == "win32":
        return OSError(errno.EACCES, "The file is open in another program", str(file), 32)
    return OSError(errno.EBUSY, "The file is open in another program", str(file))


#: What the system said of the file it held, as the page is told it after the words for a hold.
SAID = " The system said: The file is open in another program."


def holding_the_first_older_file(holding):
    real_unlink, real_replace = Path.unlink, audit_trail.os.replace

    def held(self, missing_ok=False):
        if self.name == "audit-trail.1.jsonl":
            raise a_hold(self)
        return real_unlink(self, missing_ok=missing_ok)

    def not_moved(source, target):
        if Path(source).name == "audit-trail.1.jsonl":
            raise a_hold(source)
        return real_replace(source, target)

    holding.setattr(Path, "unlink", held)
    holding.setattr(audit_trail.os, "replace", not_moved)


def test_the_page_is_told_when_a_held_file_stops_the_log_recording(home, full, monkeypatch):
    with monkeypatch.context() as holding:
        holding_the_first_older_file(holding)
        assert full.clear().status_code == 500
        said = []
        for number in range(2):
            full.trail.record("flash", {"n": number})
            shown = full.log()
            assert shown["full"] is False and shown["not_written"] == full.trail.not_written()
            said.append((shown["not_written"]["records"], shown["message"]))
        count = home.root / "audit-trail.jsonl.unwritten"
        kept = count.read_bytes()
        count.write_bytes(b"not json")
        assert full.log()["message"] == (activity_api.HELD + SAID + " An unknown number of "
                                         "records were not written.")
        count.write_bytes(kept)

    assert said == [
        (1, "The activity log could not write its last record: a file of the log was held by "
            "another program. Closing that program lets the log record again. The system said: "
            "The file is open in another program. 1 record was not written."),
        (2, "The activity log could not write its last record: a file of the log was held by "
            "another program. Closing that program lets the log record again. The system said: "
            "The file is open in another program. 2 records were not written.")]
    assert full.trail.verify_integrity() == (True, -1)

    full.trail.record("app_start")
    after = full.log()

    assert after["message"] is None and after["not_written"] is None
    assert [record["action"] for record in after["records"][:2]] == [
        "app_start", audit_trail.UNWRITTEN]
    assert full.trail.verify_integrity() == (True, -1)


def test_a_hold_is_said_of_the_last_record_and_not_as_so_now(home, full, monkeypatch):
    with monkeypatch.context() as holding:
        holding_the_first_older_file(holding)
        assert full.clear().status_code == 500
        full.trail.record("flash")

    # Only a new write can tell us that the other program released the file.
    shown = full.log()

    assert shown["message"] == activity_api.HELD + SAID + " 1 record was not written."
    assert "is not recording" not in shown["message"]


def test_the_page_is_told_what_the_system_said_when_it_refused_the_append_of_a_record(
        rig, monkeypatch):
    rig.trail.record("app_start")
    real = audit_trail.os.open

    def refused(file, flags, mode=0o777):
        if Path(file).name.startswith("audit-trail.jsonl"):
            raise PermissionError(errno.EACCES, "Permission denied", str(file))
        return real(file, flags, mode)

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail.os, "open", refused)
        rig.trail.record("flash")
        shown = rig.log()

    assert shown["not_written"]["records"] == 1 and shown["full"] is False
    assert shown["message"] == (
        "The activity log cannot keep its count of unwritten records on disk. The system said: "
        "Permission denied. The activity log could not write its last record: a file of the log "
        "could not be written. The system said: Permission denied. 1 record was not written.")


def test_the_page_is_told_when_the_system_did_not_confirm_the_last_record(rig, monkeypatch):
    rig.trail.record("app_start")

    def unsure(fd):
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail.os, "fsync", unsure)
        rig.trail.record("flash")
    shown = rig.log()

    assert shown["message"] == (
        "The activity log wrote its last record, and the system did not confirm that it is on "
        "the disk. The system said: Input/output error.")
    assert shown["not_written"] is None and shown["records"][0]["action"] == "flash"
    rig.trail.record("flash")
    assert rig.log()["message"] is None


def test_a_lost_line_end_a_full_disk_keeps_from_being_given_back_is_not_said_to_be_held(
        rig, monkeypatch):
    rig.trail.record("app_start")
    rig.trail.path.write_bytes(rig.trail.path.read_bytes()[:-1])
    real = audit_trail._atomic_write_bytes

    def full_disk(where, data):
        if where == rig.trail.path:
            raise OSError(errno.ENOSPC, "There is not enough space on the disk", str(where))
        return real(where, data)

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail, "_atomic_write_bytes", full_disk)
        rig.trail.record("flash")
        shown = rig.log()

    assert shown["message"] == activity_api.REFUSED.format(
        "There is not enough space on the disk") + " 1 record was not written."
    assert "held" not in shown["message"]


def test_a_refused_record_whose_count_another_process_wrote_meanwhile_is_still_said(
        rig, monkeypatch):
    rig.trail.record("app_start")
    real = audit_trail.os.open

    def refused(file, flags, mode=0o777):
        if Path(file).name == rig.trail.path.name:
            raise PermissionError(errno.EACCES, "Permission denied", str(file))
        return real(file, flags, mode)

    with monkeypatch.context() as refusing:
        refusing.setattr(audit_trail.os, "open", refused)
        rig.trail.record("flash")
    # A gate command in a terminal wrote the record of the count, and let the count go.
    rig.trail.path.with_name(rig.trail.path.name + ".unwritten").unlink()

    shown = rig.log()

    assert shown["not_written"] is None
    assert shown["message"] == activity_api.REFUSED.format("Permission denied")
