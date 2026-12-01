"""The capture list keeps what it holds: a full list refuses a new capture, and nothing of the
list is thrown away by the app on its own."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from types import SimpleNamespace

import pytest

from src.core import capture_store, install, kept_files
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.capture import CaptureRecord
from src.protocols.base import ParsedEvent
from src.security import win_acl


def _capture(n: int, **fields) -> CaptureRecord:
    return CaptureRecord(bssid=f"02:00:00:{n >> 16 & 255:02x}:{n >> 8 & 255:02x}:{n & 255:02x}",
                         capture_type="pmkid", **fields)


def _full_store(bus: EventBus | None = None) -> CaptureStore:
    store = CaptureStore(bus)
    for n in range(capture_store.MOST):
        assert store.add(_capture(n)) is True
    return store


# -- the limit ------------------------------------------------------------------------------------

def test_the_list_keeps_five_thousand_captures():
    assert capture_store.MOST == 5000


def test_a_full_list_keeps_what_it_holds_and_refuses_a_new_capture():
    store = _full_store()

    assert store.add(_capture(capture_store.MOST)) is None
    assert store.count == capture_store.MOST
    assert store.get(_capture(0).key) is not None
    assert store.get(_capture(capture_store.MOST).key) is None


def test_a_capture_of_a_key_the_full_list_holds_is_merged_in():
    store = _full_store()

    assert store.add(_capture(0, ssid="LabNet")) is False
    merged = store.get(_capture(0).key)
    assert (merged.times_seen, merged.ssid) == (2, "LabNet")
    assert store.count == capture_store.MOST


def test_after_a_delete_the_list_has_room_for_the_next_new_capture():
    store = _full_store()
    assert store.take(_capture(7).key) is not None

    assert store.add(_capture(capture_store.MOST)) is True
    assert store.get(_capture(capture_store.MOST).key) is not None
    assert store.add(_capture(capture_store.MOST + 1)) is None


# -- a refusal is said ----------------------------------------------------------------------------

FULL_WORDS = ("The capture list is full: it keeps 5,000 captures. New captures are not kept until "
              "some are deleted.")


def _refusals(bus: EventBus) -> list[dict]:
    said: list[dict] = []
    bus.subscribe("capture.refused", lambda _topic, payload: said.append(payload))
    return said


def test_the_first_refusal_while_the_list_is_full_is_said_once(caplog):
    bus = EventBus()
    said = _refusals(bus)
    store = _full_store(bus)

    with caplog.at_level(logging.WARNING, logger="src.core.capture_store"):
        for n in range(3):
            assert store.add(_capture(capture_store.MOST + n)) is None

    assert said == [{"limit": 5000}]
    assert [r.getMessage() for r in caplog.records if r.name == "src.core.capture_store"] == [
        FULL_WORDS]


def test_a_refusal_is_said_again_once_the_list_has_had_room_and_filled_again():
    bus = EventBus()
    said = _refusals(bus)
    store = _full_store(bus)
    store.add(_capture(capture_store.MOST))
    store.take(_capture(0).key)

    assert store.add(_capture(capture_store.MOST + 1)) is True
    assert store.add(_capture(capture_store.MOST + 2)) is None
    assert said == [{"limit": 5000}, {"limit": 5000}]


def test_a_merge_into_the_full_list_gives_it_no_room_to_be_said_full_again():
    bus = EventBus()
    said = _refusals(bus)
    store = _full_store(bus)

    store.add(_capture(capture_store.MOST))
    assert store.add(_capture(0)) is False
    store.add(_capture(capture_store.MOST + 1))

    assert said == [{"limit": 5000}]


def test_a_list_says_what_it_is_in_one_call():
    store = CaptureStore()
    assert store.state() == {"kept": 0, "limit": 5000, "refused": 0, "full": False,
                             "unread": 0, "other_key_rows": 0, "saved": True, "problem": ""}

    store.add(_capture(1))
    store.add(_capture(1))
    assert store.state()["kept"] == 1


def test_a_full_list_says_it_is_full_and_counts_every_capture_it_did_not_keep():
    store = _full_store()
    assert store.state()["full"] is True
    assert store.state()["refused"] == 0

    for n in range(3):
        store.add(_capture(capture_store.MOST + n))
    store.add(_capture(0))

    assert (store.state()["kept"], store.state()["refused"]) == (capture_store.MOST, 3)


def test_a_capture_reported_again_while_the_list_is_full_is_counted_once():
    store = _full_store()

    for _ in range(3):
        assert store.add(_capture(capture_store.MOST)) is None

    assert store.state()["refused"] == 1


def test_the_file_of_a_handshake_a_full_list_refused_goes_to_no_other_row(monkeypatch):
    monkeypatch.setattr(capture_store, "MOST", 2)
    store = CaptureStore()
    store.add(CaptureRecord(bssid="", capture_type="eapol", pcap_path="first.pcap"))
    store.add(_capture(1))
    ingestor = TargetIngestor(TargetPool(store.bus), captures=store)

    ingestor._route(ParsedEvent(event_type="handshake_captured",
                                data={"bssid": _capture(2).bssid}, raw="HS"), "COM7")
    ingestor._route(ParsedEvent(event_type="pcap_saved", data={"path": "second.pcap"},
                                raw="PCAP"), "COM7")

    assert store.get("eapol:").pcap_path == "first.pcap"
    assert (store.count, store.state()["refused"]) == (2, 1)


def test_a_list_one_short_of_full_is_not_full():
    store = _full_store()
    store.take(_capture(0).key)
    assert store.state()["full"] is False


def _aside(folder) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.startswith("captures.unreadable-"))


def _stamped(monkeypatch, stamp: str = "20261123_101010") -> list[str]:
    asked: list[str] = []

    def strftime(form):
        asked.append(form)
        return stamp

    monkeypatch.setattr(capture_store, "time", SimpleNamespace(strftime=strftime))
    return asked


@pytest.mark.parametrize("text", [b"{ not json ]", b'{"bssid": "aa:bb:cc:dd:ee:ff"}', b"",
                                  b"\xff\xfe garbage"])
def test_a_file_that_is_not_a_list_is_set_aside_byte_for_byte_and_never_written_over(
        tmp_path, text):
    path = tmp_path / "captures.json"
    path.write_bytes(text)
    store = CaptureStore(persist_path=str(path))

    (aside,) = _aside(tmp_path)
    assert re.fullmatch(r"captures\.unreadable-\d{8}_\d{6}\.json", aside)
    assert (tmp_path / aside).read_bytes() == text
    assert store.state()["problem"] == (
        f"The saved capture list could not be read. It was kept as {aside}, and a new list was "
        "started.")
    assert store.count == 0

    assert store.add(_capture(1)) is True
    assert (tmp_path / aside).read_bytes() == text
    assert [row["bssid"] for row in json.loads(path.read_text("utf-8"))] == [_capture(1).bssid]
    assert _aside(tmp_path) == [aside]


def test_a_list_is_set_aside_under_a_name_no_file_has(tmp_path, monkeypatch):
    asked = _stamped(monkeypatch)
    taken = tmp_path / "captures.unreadable-20261123_101010.json"
    taken.write_bytes(b"an earlier list set aside")
    path = tmp_path / "captures.json"
    path.write_bytes(b"garbage")

    store = CaptureStore(persist_path=str(path))

    assert asked == ["%Y%m%d_%H%M%S"]
    assert taken.read_bytes() == b"an earlier list set aside"
    assert (tmp_path / "captures.unreadable-20261123_101010-2.json").read_bytes() == b"garbage"
    assert "captures.unreadable-20261123_101010-2.json," in store.state()["problem"]


def test_a_list_set_aside_takes_the_next_number_no_file_has(tmp_path, monkeypatch):
    _stamped(monkeypatch)
    for name in ("captures.unreadable-20261123_101010.json",
                 "captures.unreadable-20261123_101010-2.json"):
        (tmp_path / name).write_bytes(b"an earlier list set aside")
    path = tmp_path / "captures.json"
    path.write_bytes(b"garbage")

    CaptureStore(persist_path=str(path))

    assert (tmp_path / "captures.unreadable-20261123_101010-3.json").read_bytes() == b"garbage"
    assert len(_aside(tmp_path)) == 3


def test_a_name_a_link_that_leads_nowhere_has_is_not_taken(tmp_path, monkeypatch):
    _stamped(monkeypatch)
    link = str(tmp_path / "captures.unreadable-20261123_101010.json")
    real = os.path.lexists
    # What the system answers for a link whose file is gone: there is a name, and no file.
    monkeypatch.setattr(capture_store.os.path, "lexists", lambda name: name == link or real(name))
    path = tmp_path / "captures.json"
    path.write_bytes(b"garbage")

    CaptureStore(persist_path=str(path))

    assert (tmp_path / "captures.unreadable-20261123_101010-2.json").read_bytes() == b"garbage"


def _writes(monkeypatch) -> list[str]:
    """Every file the store starts to write, by the folder it is made in."""
    made: list[str] = []

    def mkstemp(*args, dir=None, **kwargs):
        made.append(dir)
        return tempfile.mkstemp(*args, dir=dir, **kwargs)

    monkeypatch.setattr(capture_store, "tempfile", SimpleNamespace(mkstemp=mkstemp))
    return made


def test_the_list_set_aside_is_kept_to_the_account(tmp_path, monkeypatch):
    kept: list[str] = []
    monkeypatch.setattr(kept_files, "secure_file", kept.append)
    path = tmp_path / "captures.json"
    path.write_bytes(b"garbage")

    CaptureStore(persist_path=str(path))

    assert kept == [str(tmp_path / _aside(tmp_path)[0])]


def test_a_list_that_cannot_be_set_aside_is_not_written_to(tmp_path, monkeypatch):
    def refused(_from, _to):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(capture_store.os, "rename", refused)
    path = tmp_path / "captures.json"
    path.write_bytes(b"garbage")
    written = _writes(monkeypatch)

    store = CaptureStore(persist_path=str(path))
    assert store.add(_capture(1)) is True
    monkeypatch.undo()

    assert written == []
    assert path.read_bytes() == b"garbage"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["captures.json"]
    assert store.state()["saved"] is False
    assert store.state()["problem"] == (
        "The saved capture list could not be read, and it could not be set aside, so nothing is "
        "written to it this run. The system said: Access is denied.")


def test_a_row_that_cannot_be_read_is_kept_as_it_was_and_written_back(tmp_path, caplog):
    path = tmp_path / "captures.json"
    good = _capture(1, ssid="LabNet").to_dict()
    unknown = {**_capture(2).to_dict(), "a_field_of_a_later_version": [1, 2]}
    no_identity = {**_capture(3).to_dict(), "bssid": None}
    path.write_text(json.dumps([unknown, good, 7, no_identity]), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="src.core.capture_store"):
        store = CaptureStore(persist_path=str(path))
    assert [r.getMessage() for r in caplog.records if r.name == "src.core.capture_store"] == [
        f"Holding apart capture row {n} in {path}, which cannot be read" for n in (0, 2, 3)]
    assert [record.to_dict() for record in store.all()] == [good]
    assert store.get(_capture(2).key) is None
    assert store.state()["unread"] == 3

    store.add(_capture(4))
    written = json.loads(path.read_text("utf-8"))
    assert [row["bssid"] for row in written[:2]] == [_capture(1).bssid, _capture(4).bssid]
    assert written[2:] == [unknown, 7, no_identity]
    assert _aside(tmp_path) == []

    again = CaptureStore(persist_path=str(path))
    assert (again.count, again.state()["unread"]) == (2, 3)


def test_a_row_that_cannot_be_written_is_held_apart_as_it_was(tmp_path):
    path = tmp_path / "captures.json"
    good = _capture(1).to_dict()
    a_number = {**_capture(2).to_dict(), "captured_at": 1763891410}
    no_time = {**_capture(3).to_dict(), "last_seen": None}
    path.write_text(json.dumps([a_number, good, no_time]), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))
    assert [record.key for record in store.all()] == [_capture(1).key]
    assert store.state()["unread"] == 2

    assert store.add(_capture(4)) is True
    assert store.state()["saved"] is True
    assert json.loads(path.read_text("utf-8"))[2:] == [a_number, no_time]


@pytest.mark.parametrize("cracked_first", [True, False])
def test_two_rows_of_one_key_are_one_capture_and_keep_its_recovered_key(tmp_path, cracked_first):
    path = tmp_path / "captures.json"
    seen = _capture(1, ssid="LabNet", channel=6, times_seen=4).to_dict()
    cracked = _capture(1, crack_status="cracked", password="made-up-for-a-test",
                       wordlist="words.txt").to_dict()
    rows = [cracked, seen] if cracked_first else [seen, cracked]
    path.write_text(json.dumps(rows), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))

    (one,) = store.all()
    assert (one.ssid, one.channel, one.crack_status, one.password, one.wordlist) == (
        "LabNet", 6, "cracked", "made-up-for-a-test", "words.txt")
    assert store.state()["unread"] == 0
    store.add(_capture(2))
    assert [row["password"] for row in json.loads(path.read_text("utf-8"))] == [
        "made-up-for-a-test", ""]


def test_a_capture_of_a_row_held_apart_is_one_capture_to_a_reader_that_reads_both(tmp_path):
    path = tmp_path / "captures.json"
    later = {**_capture(1, crack_status="cracked", password="made-up-for-a-test").to_dict(),
             "a_field_of_a_later_version": 1}
    path.write_text(json.dumps([later]), encoding="utf-8")
    CaptureStore(persist_path=str(path)).add(_capture(1, ssid="LabNet"))

    rows = json.loads(path.read_text("utf-8"))
    rows[1].pop("a_field_of_a_later_version")
    path.write_text(json.dumps(rows), encoding="utf-8")
    (one,) = CaptureStore(persist_path=str(path)).all()
    assert (one.ssid, one.password) == ("LabNet", "made-up-for-a-test")


def test_a_file_the_system_will_not_open_is_not_written_to_this_run(tmp_path, monkeypatch):
    path = tmp_path / "captures.json"
    path.write_bytes(b"[]  the list as it was")
    opened: list[tuple] = []

    def refusing_open(name, mode="r", *args, **kwargs):
        opened.append((name, mode))
        if mode == "r":
            raise PermissionError(13, "Access is denied", str(name))
        return open(name, mode, *args, **kwargs)

    monkeypatch.setattr(capture_store, "open", refusing_open, raising=False)
    written = _writes(monkeypatch)
    kept: list[str] = []
    monkeypatch.setattr(kept_files, "secure_dir", kept.append)
    store = CaptureStore(persist_path=str(path))
    assert store.add(_capture(1)) is True
    store.mark_cracked(_capture(1).key, "made-up-for-a-test")

    assert (opened, written, kept) == ([(str(path), "r")], [], [])
    assert path.read_bytes() == b"[]  the list as it was"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["captures.json"]
    assert store.count == 1
    assert (store.state()["saved"], store.state()["problem"]) == (
        False, "The saved capture list could not be opened, so nothing is written to it this "
               "run. The system said: Access is denied.")


def test_a_file_that_is_not_there_starts_a_list_with_nothing_to_say(tmp_path):
    path = tmp_path / "captures.json"
    store = CaptureStore(persist_path=str(path))
    assert (store.state()["saved"], store.state()["problem"]) == (True, "")

    store.add(_capture(1))
    assert len(json.loads(path.read_text("utf-8"))) == 1


def test_a_list_named_without_a_folder_is_written_beside_the_app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    kept: list[str] = []
    monkeypatch.setattr(kept_files, "secure_dir", kept.append)
    store = CaptureStore(persist_path="captures.json")

    assert store.add(_capture(1)) is True
    assert kept == [str(tmp_path / "captures.saving")]
    assert len(json.loads((tmp_path / "captures.json").read_text("utf-8"))) == 1


def test_a_folder_that_cannot_be_made_is_said_at_the_first_save(tmp_path, monkeypatch):
    kept: list[str] = []
    monkeypatch.setattr(kept_files, "secure_dir", kept.append)
    real = os.makedirs

    def refused(name, *args, **kwargs):
        if str(name).endswith(".saving"):
            raise PermissionError(13, "Access is denied", str(name))
        real(name, *args, **kwargs)

    monkeypatch.setattr(capture_store.os, "makedirs", refused)
    store = CaptureStore(persist_path=str(tmp_path / "captures.json"))
    assert kept == []

    assert store.add(_capture(1)) is True
    assert store.state()["saved"] is False
    assert store.state()["problem"].startswith("The capture list could not be saved.")


def test_a_capture_the_full_list_refused_rewrites_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(capture_store, "MOST", 2)
    store = CaptureStore(persist_path=str(tmp_path / "captures.json"))
    store.add(_capture(1))
    store.add(_capture(2))
    written = _writes(monkeypatch)

    assert store.add(_capture(3)) is None
    assert written == []


SAVE_FAILED = ("The capture list could not be saved. The system said: No space left on device. "
               "Captures since then are kept until the app closes.")


def _failing_replace(monkeypatch):
    real = capture_store.os.replace
    failing = [True]

    def replace(source, target):
        if failing[0]:
            raise OSError(28, "No space left on device", str(target))
        real(source, target)

    monkeypatch.setattr(capture_store.os, "replace", replace)
    return failing


def test_a_save_that_fails_is_said_once_and_the_next_that_works_clears_it(
        tmp_path, monkeypatch, caplog):
    path = tmp_path / "captures.json"
    bus = EventBus()
    said: list[dict] = []
    bus.subscribe("capture.save_failed", lambda _topic, payload: said.append(payload))
    store = CaptureStore(bus, persist_path=str(path))
    failing = _failing_replace(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="src.core.capture_store"):
        store.add(_capture(1))
        store.add(_capture(2))

    assert (store.state()["saved"], store.state()["problem"]) == (False, SAVE_FAILED)
    assert said == [{"problem": SAVE_FAILED}]
    assert str(tmp_path) not in store.state()["problem"]
    logged = [r.getMessage() for r in caplog.records if r.name == "src.core.capture_store"]
    assert logged == [f"The capture list could not be saved to {path}: No space left on device"]
    assert not path.exists()
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == []

    failing[0] = False
    store.add(_capture(3))
    assert (store.state()["saved"], store.state()["problem"]) == (True, "")
    assert len(json.loads(path.read_text("utf-8"))) == 3

    failing[0] = True
    store.add(_capture(4))
    assert said == [{"problem": SAVE_FAILED}, {"problem": SAVE_FAILED}]


def test_a_failed_save_is_said_after_the_save_lets_go_of_the_list(tmp_path, monkeypatch):
    store = CaptureStore(persist_path=str(tmp_path / "captures.json"))
    saving: list[bool] = []
    store.bus.subscribe("capture.save_failed", lambda _topic, _payload: saving.append(
        store._save_lock.locked()))
    _failing_replace(monkeypatch)

    assert store.add(_capture(1)) is True
    assert saving == [False]


@pytest.mark.parametrize("error, said", [
    (OSError("blocked by a program that watches files"), "blocked by a program that watches files"),
    (OSError(), "OSError")])
def test_a_reason_the_system_gave_no_words_for_is_never_none(tmp_path, monkeypatch, error, said):
    def refused(*_args, **_kwargs):
        raise error

    store = CaptureStore(persist_path=str(tmp_path / "captures.json"))
    monkeypatch.setattr(capture_store.os, "replace", refused)
    store.add(_capture(1))
    assert f"The system said: {said}." in store.state()["problem"]

    path = tmp_path / "another.json"
    path.write_bytes(b"[]")
    monkeypatch.setattr(capture_store, "open", refused, raising=False)
    assert f"The system said: {said}." in CaptureStore(persist_path=str(path)).state()["problem"]


def test_a_list_set_aside_is_said_again_once_a_failed_save_is_cleared(tmp_path, monkeypatch):
    path = tmp_path / "captures.json"
    path.write_bytes(b"garbage")
    store = CaptureStore(persist_path=str(path))
    set_aside = store.state()["problem"]
    failing = _failing_replace(monkeypatch)

    store.add(_capture(1))
    assert store.state()["problem"] == SAVE_FAILED
    failing[0] = False
    store.add(_capture(2))
    assert store.state()["problem"] == set_aside


@pytest.mark.parametrize("own", [True, False], ids=["the app's own folder", "a folder named"])
def test_the_list_is_the_person_s_from_its_first_byte(tmp_path, monkeypatch, own):
    monkeypatch.setattr(install, "_CONFIG_DIR", tmp_path / ".cyber-controller")
    if own:
        monkeypatch.delenv("CC_CAPTURES_DIR")
    else:
        monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path / "a folder of the person's"))
    folder = install.captures_dir()
    path = folder / "captures.json"
    kept: list[str] = []
    monkeypatch.setattr(kept_files, "secure_dir", kept.append)
    monkeypatch.setattr(kept_files, "secure_file", kept.append)
    real = capture_store.os.replace
    written: list[tuple] = []

    def replace(source, target):
        assert re.fullmatch(r"captures\.json\..+\.tmp", os.path.basename(source))
        written.append((os.path.dirname(source), list(kept), os.stat(source).st_mode & 0o077))
        real(source, target)

    monkeypatch.setattr(capture_store.os, "replace", replace)
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(1))
    store.add(_capture(2))

    where = str(folder if own else folder / "captures.saving")
    assert kept == [where]
    assert written == [(where, [where], 0 if os.name == "posix" else written[0][2])] * 2
    assert len(json.loads(path.read_text("utf-8"))) == 2


def test_a_save_starts_no_program(tmp_path, monkeypatch):
    started: list = []
    monkeypatch.setattr(win_acl, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(win_acl, "_current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(win_acl.subprocess, "run", lambda argv, **_kwargs: (
        started.append(argv), SimpleNamespace(returncode=0, stderr=""))[1])
    store = CaptureStore(persist_path=str(tmp_path / "captures.json"))
    at_the_start = len(started)

    for _ in range(100):
        store.add(_capture(1))

    assert len(started) == at_the_start
    assert store.get(_capture(1).key).times_seen == 100


def test_a_folder_the_person_named_keeps_its_rights(tmp_path, monkeypatch):
    folder = tmp_path / "a folder of the person's"
    monkeypatch.setenv("CC_CAPTURES_DIR", str(folder))
    folders: list[str] = []
    monkeypatch.setattr(kept_files, "secure_dir", folders.append)
    monkeypatch.setattr(kept_files, "secure_file", lambda _path: None)
    path = install.captures_dir() / "captures.json"
    store = CaptureStore(persist_path=str(path))

    store.add(_capture(1))

    assert str(folder) not in folders
    assert len(json.loads(path.read_text("utf-8"))) == 1


def test_a_refusal_never_raises_into_the_thread_that_reads_a_board():
    store = _full_store()
    ingestor = TargetIngestor(TargetPool(store.bus), captures=store)

    ingestor._route(ParsedEvent(event_type="pcap_saved", data={"path": "lone.pcap"}, raw="P"),
                    "COM7")
    ingestor._route(ParsedEvent(event_type="pmkid_captured",
                                data={"bssid": _capture(capture_store.MOST).bssid,
                                      "pmkid": "00" * 16}, raw="PMKID"), "COM7")

    assert store.get("eapol:") is None and store.get(_capture(capture_store.MOST).key) is None
    assert (store.count, store.state()["refused"]) == (capture_store.MOST, 2)


# -- rows this version cannot use --------------------------------------------------------------

def _pmkid_report(ingestor: TargetIngestor, n: int) -> None:
    ingestor._route(ParsedEvent(event_type="pmkid_captured",
                                data={"bssid": _capture(n).bssid, "pmkid": "00" * 16},
                                raw="PMKID"), "COM7")


@pytest.mark.parametrize("count", ["3", True, 2.5, None, -1, -2.0, float("inf")], ids=repr)
def test_a_row_whose_count_is_no_whole_number_is_held_apart_and_its_network_captured_anew(
        tmp_path, count):
    path = tmp_path / "captures.json"
    wrong = {**_capture(1).to_dict(), "times_seen": count}
    good = _capture(2, ssid="LabNet").to_dict()
    path.write_text(json.dumps([wrong, good]), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))
    _pmkid_report(TargetIngestor(TargetPool(store.bus), captures=store), 1)

    assert store.state()["unread"] == 1
    assert store.get(_capture(1).key).times_seen == 1
    assert store.get(_capture(2).key).to_dict() == good
    written = json.loads(path.read_text("utf-8"))
    assert [row["bssid"] for row in written[:2]] == [_capture(2).bssid, _capture(1).bssid]
    assert written[2:] == [wrong] and store.state()["saved"] is True


@pytest.mark.parametrize("count", [0, 7])
def test_a_row_whose_count_is_a_whole_number_is_read_and_merged(tmp_path, count):
    path = tmp_path / "captures.json"
    path.write_text(json.dumps([{**_capture(1).to_dict(), "times_seen": count}]),
                    encoding="utf-8")

    store = CaptureStore(persist_path=str(path))
    _pmkid_report(TargetIngestor(TargetPool(store.bus), captures=store), 1)

    assert store.state()["unread"] == 0 and store.count == 1
    assert store.get(_capture(1).key).times_seen == count + 1


def test_a_count_written_as_a_whole_number_with_a_point_is_that_number(tmp_path):
    path = tmp_path / "captures.json"
    path.write_text(json.dumps([{**_capture(1, crack_status="cracked",
                                             password="made-up-one").to_dict(),
                                 "times_seen": 3.0}]), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))

    assert (store.count, store.state()["unread"]) == (1, 0)
    shown = store.get(_capture(1).key)
    assert (shown.password, shown.times_seen, type(shown.times_seen)) == ("made-up-one", 3, int)
    _pmkid_report(TargetIngestor(TargetPool(store.bus), captures=store), 1)
    assert json.loads(path.read_text("utf-8"))[0]["times_seen"] == 4


@pytest.mark.parametrize("second", [
    {"password": "made-up-two"},
    {"password": "", "password_hex": "6d6164652d75702d6f6e65"},
    {"password": "made-up-one", "password_hex": "00"},
], ids=["another password", "the same key as bytes", "the same text with bytes"])
def test_two_rows_of_one_key_with_two_recovered_keys_keep_both_keys(tmp_path, second):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    other = {**first, **second}
    path.write_text(json.dumps([first, other]), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))
    store.add(_capture(2))

    assert store.get(_capture(1).key).password == "made-up-one"
    assert store.other_keys(_capture(1).key) == [
        {"ssid": "", "password": other["password"], "password_hex": other["password_hex"]}]
    assert store.other_keys(_capture(2).key) == []
    assert (store.state()["other_key_rows"], store.state()["unread"]) == (1, 0)
    written = json.loads(path.read_text("utf-8"))
    assert [(row["bssid"], row["password"], row["password_hex"]) for row in written] == [
        (_capture(1).bssid, "made-up-one", ""), (_capture(2).bssid, "", ""),
        (_capture(1).bssid, other["password"], other["password_hex"])]


def test_a_second_recovered_key_is_logged_as_one_and_not_as_a_row_that_cannot_be_read(
        tmp_path, caplog):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    path.write_text(json.dumps([first, 7, {**first, "password": "made-up-two"}]),
                    encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="src.core.capture_store"):
        store = CaptureStore(persist_path=str(path))

    assert [r.getMessage() for r in caplog.records if r.name == "src.core.capture_store"] == [
        f"Holding apart capture row 1 in {path}, which cannot be read",
        f"Holding apart capture row 2 in {path}, which holds a second recovered key"]
    assert "made-up" not in caplog.text
    assert (store.state()["other_key_rows"], store.state()["unread"]) == (1, 1)


def test_a_capture_taken_out_takes_the_rows_of_its_other_keys_and_leaves_what_cannot_be_read(
        tmp_path):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    later = {**first, "password": "made-up-three", "a_field_of_a_later_version": 1}
    path.write_text(json.dumps([first, {**first, "password": "made-up-two"},
                                {**first, "password": "made-up-four"}, later,
                                _capture(2).to_dict()]), encoding="utf-8")
    store = CaptureStore(persist_path=str(path))
    assert (store.state()["other_key_rows"], store.state()["unread"]) == (2, 1)
    assert len(store.other_keys(_capture(1).key)) == 2

    taken, other_rows, networks = store.take(_capture(1).key)
    store.save()

    assert (taken.password, other_rows, networks) == ("made-up-one", 2, [""])
    assert (store.other_keys(_capture(1).key), store.state()["other_key_rows"]) == ([], 0)
    assert store.take(_capture(2).key)[1:] == (0, []) and store.take(_capture(2).key) is None
    store.save()
    again = CaptureStore(persist_path=str(path))
    assert (again.count, again.state()["other_key_rows"], again.state()["unread"]) == (0, 0, 1)
    assert json.loads(path.read_text("utf-8")) == [later]


def test_a_row_held_apart_is_written_back_as_it_was_once_over_saves_and_starts(tmp_path):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    # Rows of other shapes: fields in another order, some missing, some this version does not
    # know, a count that is yes or no, which compares equal to 1.
    second = {"password": "made-up-two", "crack_status": "cracked", "bssid": first["bssid"],
              "capture_type": "pmkid", "times_seen": 2}
    unknown = {"a_field_of_a_later_version": {"nested": [1, 2.0]}, **_capture(2).to_dict()}
    yes = {**_capture(3).to_dict(), "times_seen": True}
    path.write_text(json.dumps([first, unknown, second, yes]), encoding="utf-8")

    CaptureStore(persist_path=str(path)).add(_capture(4))
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(5))

    text = path.read_text("utf-8")
    for row in (second, unknown, yes):
        as_saved = "\n".join("  " + line for line in json.dumps(row, indent=2).split("\n"))
        assert text.count(as_saved) == 1, row
    assert len(json.loads(text)) == 6
    assert (store.state()["other_key_rows"], store.state()["unread"]) == (1, 2)
    assert [c.key for c in store.all()] == [_capture(n).key for n in (1, 4, 5)]
    assert store.get(_capture(1).key).to_dict() == first


def test_the_rows_held_apart_are_read_and_not_changed_by_their_reader(tmp_path):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    second = {**first, "password": "made-up-two", "pmkid": "11" * 16}
    unknown = {**_capture(2).to_dict(), "a_field_of_a_later_version": {"password": "made-up"}}
    wrong_count = {**_capture(3).to_dict(), "times_seen": "3", "hc22000_line": "WPA*02*made"}
    path.write_text(json.dumps([first, second, unknown, wrong_count]), encoding="utf-8")
    store = CaptureStore(persist_path=str(path))

    held = store.rows_held_apart()
    assert held == [second, unknown, wrong_count]
    held[0]["password"] = "changed"
    held[1]["a_field_of_a_later_version"]["password"] = "changed"
    held.clear()

    assert store.rows_held_apart() == [second, unknown, wrong_count]
    assert CaptureStore().rows_held_apart() == []


def test_two_rows_of_one_key_with_one_recovered_key_are_one_capture(tmp_path):
    path = tmp_path / "captures.json"
    cracked = _capture(1, crack_status="cracked", password="made-up-one",
                       password_hex="00").to_dict()
    path.write_text(json.dumps([cracked, {**cracked, "ssid": "LabNet"}]), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))

    (one,) = store.all()
    assert (one.ssid, one.password, one.password_hex) == ("LabNet", "made-up-one", "00")
    assert store.state()["unread"] == 0


# -- a key that a new crack replaces ---------------------------------------------------------------

@pytest.mark.parametrize("first, kept", [
    ({"password": "made-up-one"}, {"ssid": "LabNet", "password": "made-up-one",
                                   "password_hex": ""}),
    ({"password": "", "password_hex": "00ff"}, {"ssid": "LabNet", "password": "",
                                                "password_hex": "00ff"}),
], ids=["a key that is text", "a key that is bytes"])
def test_a_key_a_new_crack_replaces_is_kept_beside_it_until_the_capture_is_deleted(
        tmp_path, caplog, first, kept):
    path = tmp_path / "captures.json"
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(1, ssid="LabNet"))
    store.add(_capture(2))
    key = _capture(1).key

    with caplog.at_level(logging.DEBUG):
        store.mark_cracked(key, first["password"], password_hex=first.get("password_hex", ""))
        store.mark_cracked(key, "made-up-three")
        store.mark_cracked(key, "made-up-three")
        again = CaptureStore(persist_path=str(path))

    for shown in (store, again):
        assert (shown.get(key).password, shown.get(key).password_hex) == ("made-up-three", "")
        assert shown.other_keys(key) == [kept], "the key the crack replaced is shown once"
        assert shown.other_keys(_capture(2).key) == []
        assert shown.state()["other_key_rows"] == 1
    assert again.get(key).to_dict() == store.get(key).to_dict()

    assert again.take(key)[1:] == (1, ["LabNet"])
    again.save()

    assert [c.key for c in CaptureStore(persist_path=str(path)).all()] == [_capture(2).key]
    assert "made-up" not in path.read_text("utf-8") and "00ff" not in path.read_text("utf-8")
    assert "made-up" not in caplog.text and "00ff" not in caplog.text


def test_a_crack_that_recovers_a_key_shown_beside_the_capture_shows_each_key_once(tmp_path):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="made-up-one").to_dict()
    path.write_text(json.dumps([first, {**first, "password": "made-up-two", "times_seen": 5}]),
                    encoding="utf-8")
    store = CaptureStore(persist_path=str(path))
    key = _capture(1).key

    store.mark_cracked(key, "made-up-two")
    again = CaptureStore(persist_path=str(path))

    for shown in (store, again):
        assert shown.get(key).password == "made-up-two"
        assert shown.other_keys(key) == [{"ssid": "", "password": "made-up-one",
                                          "password_hex": ""}]
        assert shown.state()["other_key_rows"] == 1
    assert again.get(key).to_dict() == store.get(key).to_dict(), "a row was merged at the start"
    assert again.get(key).times_seen == first["times_seen"]


def test_keys_that_are_bytes_and_differ_only_in_their_bytes_are_each_kept_over_a_crack(
        tmp_path):
    path = tmp_path / "captures.json"
    first = _capture(1, crack_status="cracked", password="", password_hex="00ff").to_dict()
    path.write_text(json.dumps([first, {**first, "password_hex": "0102"}]), encoding="utf-8")
    store = CaptureStore(persist_path=str(path))
    key = _capture(1).key

    store.mark_cracked(key, "", password_hex="0a0b")

    for shown in (store, CaptureStore(persist_path=str(path))):
        assert (shown.get(key).password, shown.get(key).password_hex) == ("", "0a0b")
        assert [(other["password"], other["password_hex"]) for other in shown.other_keys(key)
                ] == [("", "0102"), ("", "00ff")]


def test_a_key_a_new_crack_replaces_keeps_the_network_it_was_recovered_for(tmp_path):
    path = tmp_path / "captures.json"
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(1, ssid="Home"))
    key = _capture(1).key
    store.mark_cracked(key, "made-up-one")
    # The access point carries another name now, and a new crack of it finds another key.
    store.add(_capture(1, ssid="Home2"))
    store.mark_cracked(key, "made-up-two")

    for shown in (store, CaptureStore(persist_path=str(path))):
        assert (shown.get(key).ssid, shown.get(key).password) == ("Home2", "made-up-two")
        assert shown.other_keys(key) == [{"ssid": "Home", "password": "made-up-one",
                                          "password_hex": ""}]
    assert store.take(key)[1:] == (1, ["Home"])


def test_a_key_is_kept_for_the_network_the_crack_named(tmp_path):
    store = CaptureStore()
    store.add(_capture(1, ssid="Shown"))
    key = _capture(1).key

    store.mark_cracked(key, "made-up-one", ssid="FromTheFile")
    store.mark_cracked(key, "made-up-two")

    assert store.other_keys(key) == [{"ssid": "FromTheFile", "password": "made-up-one",
                                      "password_hex": ""}]
    assert store.get(key).ssid == "Shown"


def test_a_key_keeps_its_network_over_a_restart_and_a_new_name_of_the_capture(tmp_path):
    path = tmp_path / "captures.json"
    store = CaptureStore(persist_path=str(path))
    store.add(_capture(1, ssid="Home"))
    key = _capture(1).key
    store.mark_cracked(key, "made-up-one")

    again = CaptureStore(persist_path=str(path))
    again.add(_capture(1, ssid="Home2"))
    again.mark_cracked(key, "made-up-two")

    assert again.get(key).cracked_ssid == "Home2"
    assert again.other_keys(key) == [{"ssid": "Home", "password": "made-up-one",
                                      "password_hex": ""}]


def test_a_key_an_older_version_saved_is_kept_under_its_capture_s_name_when_replaced(tmp_path):
    path = tmp_path / "captures.json"
    row = _capture(1, ssid="Home", crack_status="cracked", password="made-up-one").to_dict()
    path.write_text(json.dumps([{name: value for name, value in row.items()
                                 if name != "cracked_ssid"}]), encoding="utf-8")
    store = CaptureStore(persist_path=str(path))
    key = _capture(1).key

    store.mark_cracked(key, "made-up-two")

    assert store.other_keys(key) == [{"ssid": "Home", "password": "made-up-one",
                                      "password_hex": ""}]
