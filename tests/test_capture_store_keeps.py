"""The capture list keeps what it holds: a full list refuses a new capture, and nothing of the
list is thrown away by the app on its own."""

from __future__ import annotations

import json
import logging
import re
from types import SimpleNamespace

import pytest

from src.core import capture_store, install, kept_files
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus
from src.models.capture import CaptureRecord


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
    assert store.remove(_capture(7).key) is not None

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
    store.remove(_capture(0).key)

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
                             "unread": 0, "saved": True, "problem": ""}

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


def test_a_list_one_short_of_full_is_not_full():
    store = _full_store()
    store.remove(_capture(0).key)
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

    store = CaptureStore(persist_path=str(path))
    assert store.add(_capture(1)) is True
    monkeypatch.undo()

    assert path.read_bytes() == b"garbage"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["captures.json"]
    assert store.state()["saved"] is False
    assert store.state()["problem"] == (
        "The saved capture list could not be read, and it could not be set aside, so nothing is "
        "written to it this run. The system said: Access is denied.")


def test_a_row_that_cannot_be_read_is_kept_as_it_was_and_written_back(tmp_path):
    path = tmp_path / "captures.json"
    good = _capture(1, ssid="LabNet").to_dict()
    unknown = {**_capture(2).to_dict(), "a_field_of_a_later_version": [1, 2]}
    no_identity = {**_capture(3).to_dict(), "bssid": None}
    path.write_text(json.dumps([unknown, good, 7, no_identity]), encoding="utf-8")

    store = CaptureStore(persist_path=str(path))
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
    store = CaptureStore(persist_path=str(path))
    assert store.add(_capture(1)) is True
    store.mark_cracked(_capture(1).key, "made-up-for-a-test")

    assert opened == [(str(path), "r")]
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
    assert len(logged) == 1 and "No space left on device" in logged[0]
    assert not path.exists()

    failing[0] = False
    store.add(_capture(3))
    assert (store.state()["saved"], store.state()["problem"]) == (True, "")
    assert len(json.loads(path.read_text("utf-8"))) == 3

    failing[0] = True
    store.add(_capture(4))
    assert said == [{"problem": SAVE_FAILED}, {"problem": SAVE_FAILED}]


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


def test_the_list_and_its_folder_are_kept_to_the_account(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "_CONFIG_DIR", tmp_path / ".cyber-controller")
    monkeypatch.delenv("CC_CAPTURES_DIR")
    folder = install.captures_dir()
    path = folder / "captures.json"
    folders: list[str] = []
    files: list[tuple[str, int]] = []
    monkeypatch.setattr(kept_files, "secure_dir", folders.append)
    monkeypatch.setattr(kept_files, "secure_file", lambda name: files.append(
        (name, len(json.loads(path.read_text("utf-8"))))))
    store = CaptureStore(persist_path=str(path))

    store.add(_capture(1))
    store.add(_capture(2))
    failing = _failing_replace(monkeypatch)
    store.add(_capture(3))
    failing[0] = False
    store.add(_capture(4))

    assert folders == [str(folder)]
    assert files == [(str(path), 1), (str(path), 2), (str(path), 4)]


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


def test_a_refusal_never_raises_into_the_caller():
    bus = EventBus()

    def broken(_topic, _payload):
        raise RuntimeError("a subscriber that fails")

    bus.subscribe("capture.refused", broken)
    store = _full_store(bus)
    assert store.add(_capture(capture_store.MOST)) is None
