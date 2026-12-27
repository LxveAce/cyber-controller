"""Unreadable settings must survive a save attempt. Each test uses its own settings file."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading

import pytest

from src.config import settings as S

#: The most a test waits for a hand-over between threads. It ends a test that would hang, and
#: no test is paced by it.
HAND_OVER_LIMIT = 20
KEPT = re.compile(r"settings\.unreadable-\d{8}_\d{6}(?:_\d+)?\.json")
GARBAGE = b'{"serial": {"default_baud": 9600}, "uploads": {"wigle_token": "secret"}, \xff\x00 <<'


@pytest.fixture
def path(data_root):
    data_root.mkdir()
    settings_file = data_root / "settings.json"
    return settings_file


def kept_beside(path):
    return sorted(f for f in path.parent.iterdir() if KEPT.fullmatch(f.name))


@pytest.mark.parametrize("unreadable", [GARBAGE, b"", b"[1, 2, 3]", b'"text"', b"null", b"12"])
def test_a_file_that_is_no_json_object_is_set_aside_and_the_defaults_are_used(path, unreadable):
    path.write_bytes(unreadable)

    loaded = S.load_settings()

    assert loaded == S._defaults_copy()
    assert not path.exists()
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == unreadable


def test_what_was_set_aside_is_still_there_byte_for_byte_after_a_save(path):
    path.write_bytes(GARBAGE)

    S.save_settings(S.load_settings())
    S.patch_settings({"serial": {"default_baud": 9600}})

    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE
    assert S.load_settings()["serial"]["default_baud"] == 9600


def test_a_first_direct_save_keeps_an_unreadable_file_before_replacing_it(path):
    path.write_bytes(GARBAGE)

    S.save_settings({"serial": {"default_baud": 9600}})

    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE
    assert S.load_settings()["serial"]["default_baud"] == 9600
    assert S.last_change_written()


def test_the_file_is_kept_under_the_time_it_was_set_aside_and_to_the_account(path, monkeypatch):
    path.write_bytes(GARBAGE)
    monkeypatch.setattr(S.time, "strftime", lambda fmt, *_t: "20261123_101500")
    calls, modes = [], []
    monkeypatch.setattr(S, "owner_only", calls.append)
    monkeypatch.setattr(S.os, "chmod", lambda file, mode: modes.append((file, mode)))

    S.load_settings()

    kept = path.parent / "settings.unreadable-20261123_101500.json"
    assert [f.name for f in kept_beside(path)] == [kept.name]
    assert calls == [kept] and modes == [(kept, 0o600)]


def test_the_time_in_the_name_is_year_month_day_and_hour_minute_second(path, monkeypatch):
    path.write_bytes(GARBAGE)
    real_strftime = S.time.strftime
    monkeypatch.setattr(S.time, "strftime",
                        lambda fmt, *_t: real_strftime(fmt, S.time.gmtime(1_000_000_000)))

    S.load_settings()

    assert [f.name for f in kept_beside(path)] == ["settings.unreadable-20010909_014640.json"]


def test_a_name_that_a_file_has_is_not_taken_again(path, monkeypatch):
    monkeypatch.setattr(S.time, "strftime", lambda fmt, *_t: "20261123_101500")
    (path.parent / "settings.unreadable-20261123_101500.json").write_bytes(b"older")
    path.write_bytes(GARBAGE)

    S.load_settings()

    assert sorted(f.name for f in kept_beside(path)) == [
        "settings.unreadable-20261123_101500.json", "settings.unreadable-20261123_101500_2.json"]
    assert (path.parent / "settings.unreadable-20261123_101500.json").read_bytes() == b"older"
    assert (path.parent / "settings.unreadable-20261123_101500_2.json").read_bytes() == GARBAGE


def test_the_next_name_after_a_second_taken_one_is_the_third(path, monkeypatch):
    monkeypatch.setattr(S.time, "strftime", lambda fmt, *_t: "20261123_101500")
    for taken in ("", "_2"):
        (path.parent / f"settings.unreadable-20261123_101500{taken}.json").write_bytes(b"older")
    path.write_bytes(GARBAGE)

    S.load_settings()

    assert (path.parent / "settings.unreadable-20261123_101500_3.json").read_bytes() == GARBAGE
    assert len(kept_beside(path)) == 3


def test_a_kept_file_whose_mode_cannot_be_set_is_still_kept_and_the_defaults_are_used(
        path, monkeypatch):
    path.write_bytes(GARBAGE)

    def refuse(file, mode):
        raise PermissionError(13, "Permission denied", str(file))

    monkeypatch.setattr(S.os, "chmod", refuse)

    assert S.load_settings() == S._defaults_copy()

    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE and not path.exists()
    assert S.problem() == (f"Your settings could not be read. They were kept as {kept.name}, "
                           "and the defaults are in use.")


def test_a_second_unreadable_file_is_kept_beside_the_first(path):
    path.write_bytes(GARBAGE)
    S.load_settings()
    path.write_bytes(b"[]")

    S.load_settings()

    assert sorted(f.read_bytes() for f in kept_beside(path)) == [b"[]", GARBAGE]


def test_the_log_says_what_was_kept_and_that_the_defaults_are_in_use(path, caplog):
    path.write_bytes(GARBAGE)

    with caplog.at_level(logging.WARNING, logger=S.log.name):
        S.load_settings()

    (kept,) = kept_beside(path)
    assert [r.getMessage() for r in caplog.records] == [
        f"settings.json could not be read. It was kept as {kept.name}, "
        "and the defaults are in use."]


def test_a_file_that_reads_and_a_file_that_is_not_there_set_nothing_aside(path):
    assert S.load_settings() == S._defaults_copy()
    path.write_text('{"serial": {"default_baud": 9600}}', encoding="utf-8")

    assert S.load_settings()["serial"]["default_baud"] == 9600

    assert kept_beside(path) == []


@pytest.mark.parametrize("callers", [2, 3])
def test_readers_do_not_hold_the_unreadable_file_open_during_its_move(
        path, monkeypatch, callers):
    path.write_bytes(GARBAGE)
    first_read = threading.Event()
    contended = threading.Event()
    other_read = threading.Event()
    release_first = threading.Event()
    release_others = threading.Event()
    real_load = S.json.load
    real_rename = S.os.rename
    monkeypatch.setattr(S, "_WRITE_LOCK", WriteLockWatched(S._WRITE_LOCK, contended))

    def load(fh):
        try:
            return real_load(fh)
        except ValueError:
            if threading.current_thread().name == "first-reader" and not first_read.is_set():
                first_read.set()
                assert release_first.wait(HAND_OVER_LIMIT)
            elif threading.current_thread().name.startswith("other-reader"):
                other_read.set()
                contended.set()
                assert release_others.wait(HAND_OVER_LIMIT)
            raise

    def rename(source, target):
        try:
            return real_rename(source, target)
        finally:
            release_others.set()

    monkeypatch.setattr(S.json, "load", load)
    monkeypatch.setattr(S.os, "rename", rename)
    loaded = []
    errors = []

    def call():
        try:
            loaded.append(S.load_settings())
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=call, name="first-reader")
    others = [threading.Thread(target=call, name=f"other-reader-{n}")
              for n in range(callers - 1)]
    first.start()
    try:
        assert first_read.wait(HAND_OVER_LIMIT)
        for thread in others:
            thread.start()
        assert contended.wait(HAND_OVER_LIMIT)
    finally:
        release_first.set()
    for thread in [first, *others]:
        thread.join(HAND_OVER_LIMIT)

    assert not errors and all(not thread.is_alive() for thread in [first, *others])
    assert not other_read.is_set()
    assert loaded == [S._defaults_copy()] * callers
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE
    assert path not in S._NOT_TO_WRITE
    S.save_settings(loaded[0])
    assert path.is_file()


def test_a_missing_rename_source_is_another_callers_success(path, monkeypatch):
    path.write_bytes(GARBAGE)
    real_rename = S.os.rename

    def another_caller_moved_it(source, target):
        real_rename(source, target)
        raise FileNotFoundError(2, "No such file", str(source))

    monkeypatch.setattr(S.os, "rename", another_caller_moved_it)

    assert S.load_settings() == S._defaults_copy()
    assert path not in S._NOT_TO_WRITE
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE
    S.save_settings({"serial": {"default_baud": 230400}})
    assert S.load_settings()["serial"]["default_baud"] == 230400


@pytest.mark.skipif(os.name != "nt", reason="Windows holds open files against rename")
def test_a_file_released_by_an_outside_reader_writes_held_changes_on_the_next_save(path):
    path.write_bytes(GARBAGE)
    with open(path, "rb"):
        held = S.patch_settings({"serial": {"default_baud": 230400}})
        assert path in S._NOT_TO_WRITE and not S.last_change_written()
        assert path.read_bytes() == GARBAGE
        assert held["serial"]["default_baud"] == 230400

    S.save_settings(S.load_settings())

    assert path not in S._NOT_TO_WRITE and S.last_change_written()
    assert S.load_settings()["serial"]["default_baud"] == 230400
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE


def test_a_view_made_while_the_file_was_busy_cannot_replace_the_saved_choices(path, monkeypatch):
    path.write_bytes(SAVED)
    with monkeypatch.context() as stand_in:
        refuse_to_open(stand_in, path)
        busy = S.patch_settings({"serial": {"default_baud": 230400}})
    assert busy["uploads"]["wigle_token"] == ""

    with pytest.raises(ValueError, match="Nothing was changed"):
        S.save_settings(busy)

    assert path.read_bytes() == SAVED
    assert S.load_settings()["uploads"]["wigle_token"] == "secret"
    assert S.load_settings()["serial"]["default_baud"] == 230400


@pytest.mark.skipif(os.name != "nt", reason="Windows holds open files against rename")
def test_two_processes_leave_one_kept_file_and_clear_a_stale_refusal(path):
    path.write_bytes(GARBAGE)
    script = """
import sys
from pathlib import Path
from src.config import settings as S
path = Path(sys.argv[1])
with open(path, "rb"):
    print("file open", flush=True)
    sys.stdin.readline()
assert S.load_settings() == S._defaults_copy()
print("defaults", flush=True)
"""
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(path)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        assert child.stdout.readline().strip() == "file open"
        assert S.load_settings() == S._defaults_copy()
        assert path in S._NOT_TO_WRITE
        S.patch_settings({"serial": {"default_baud": 230400}})
        child.stdin.write("release\n")
        child.stdin.close()
        child.stdin = None
        out, err = child.communicate(timeout=HAND_OVER_LIMIT)
        assert child.returncode == 0 and out.strip() == "defaults", err
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate()

    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE and not path.exists()
    S.save_settings(S.load_settings())
    assert path not in S._NOT_TO_WRITE
    assert S.last_change_written()
    assert S.load_settings()["serial"]["default_baud"] == 230400
    assert kept.read_bytes() == GARBAGE


class WriteLockWatched:
    """The write lock, which says when a thread asks for it while another thread holds it."""

    def __init__(self, real, asked):
        self._real, self._asked = real, asked
        self._holder, self._depth = None, 0

    def __enter__(self):
        if self._holder not in (None, threading.get_ident()):
            self._asked.set()
        self._real.acquire()
        self._holder, self._depth = threading.get_ident(), self._depth + 1
        return self

    def __exit__(self, *_error):
        self._depth -= 1
        if not self._depth:
            self._holder = None
        self._real.release()


def test_a_save_that_comes_while_the_file_is_set_aside_waits_and_is_not_set_aside_itself(
        path, monkeypatch):
    path.write_bytes(GARBAGE)
    real_set_aside = S._set_aside
    asked = threading.Event()
    monkeypatch.setattr(S, "_WRITE_LOCK", WriteLockWatched(S._WRITE_LOCK, asked))
    saver = threading.Thread(target=lambda: S.save_settings({"serial": {"default_baud": 9600}}))

    def with_a_save_coming():
        saver.start()
        assert asked.wait(HAND_OVER_LIMIT), "the save never asked for the lock the load holds"
        real_set_aside()

    monkeypatch.setattr(S, "_set_aside", with_a_save_coming)

    S.load_settings()
    saver.join()

    assert path.is_file() and S.load_settings()["serial"]["default_baud"] == 9600
    (kept,) = kept_beside(path)
    assert kept.read_bytes() == GARBAGE


def test_a_good_file_written_after_another_caller_read_the_garbage_is_not_set_aside(
        path, monkeypatch):
    path.write_bytes(GARBAGE)
    real_load = S.json.load
    reads = []

    def load(fh):
        try:
            return real_load(fh)
        except ValueError:
            if not reads:
                reads.append(1)
                fh.close()
                path.write_text('{"serial": {"default_baud": 9600}}', encoding="utf-8")
            raise

    monkeypatch.setattr(S.json, "load", load)

    loaded = S.load_settings()

    assert loaded["serial"]["default_baud"] == 9600
    assert kept_beside(path) == []
    assert path.read_text("utf-8") == '{"serial": {"default_baud": 9600}}'


HELD = ("Your settings could not be opened, so they are not written over. "
        "What you set now holds until the app closes. The system said: Permission denied.")
SAVED = b'{"serial": {"default_baud": 9600}, "uploads": {"wigle_token": "secret"}}'


def refuse_to_open(monkeypatch, path):
    """The system refuses to open *path* for reading, and any other file opens as it does."""
    real_open = open

    def opening(file, mode="r", *args, **how):
        if file == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(file))
        return real_open(file, mode, *args, **how)

    monkeypatch.setattr(S, "open", opening, raising=False)


def untouched(path, bytes_):
    assert path.read_bytes() == bytes_
    assert sorted(f.name for f in path.parent.iterdir()) == ["settings.json"]


def test_a_file_the_system_refuses_to_open_is_not_written_over(path, monkeypatch):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)

    assert S.load_settings() == S._defaults_copy()
    S.save_settings(S._defaults_copy())
    S.patch_settings({"serial": {"default_baud": 230400}})
    S.patch_settings({}, reset=True)

    untouched(path, SAVED)


def test_a_first_direct_save_holds_the_edit_when_the_file_cannot_be_opened(path, monkeypatch):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)

    S.save_settings({"serial": {"default_baud": 230400}})

    untouched(path, SAVED)
    assert S.load_settings()["serial"]["default_baud"] == 230400
    assert S.problem() == HELD
    assert not S.last_change_written()


def test_what_is_set_while_the_file_is_refused_holds_until_the_app_closes(path, monkeypatch):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)
    S.load_settings()

    S.save_settings({**S._defaults_copy(), "_disclaimer_ack": True})
    S.patch_settings({"serial": {"default_baud": 230400}})
    S.patch_settings({"flash": {"flash_baud": 460800}})

    held = S.load_settings()
    assert held["_disclaimer_ack"] is True
    assert held["serial"]["default_baud"] == 230400 and held["flash"]["flash_baud"] == 460800
    assert held["uploads"] == S._defaults_copy()["uploads"]
    assert S.patch_settings({}, reset=True) == S._defaults_copy()
    assert S.load_settings() == S._defaults_copy()


def test_what_a_caller_changes_in_the_settings_it_got_is_not_what_is_held(path, monkeypatch):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)
    S.patch_settings({"serial": {"default_baud": 230400}})

    S.load_settings()["serial"]["default_baud"] = 1
    S.load_settings()["serial"].clear()

    assert S.load_settings()["serial"]["default_baud"] == 230400
    S.patch_settings({"serial": {"ports": ["COM1"]}})
    S.load_settings()["serial"]["ports"].append("COM2")
    assert S.load_settings()["serial"]["ports"] == ["COM1"]
    given = {"serial": {"default_baud": 9600}}
    S.save_settings(given)
    given["serial"]["default_baud"] = 1
    assert S.load_settings()["serial"]["default_baud"] == 9600


def test_a_file_that_opens_again_keeps_its_saved_values_and_writes_the_held_edits(
        path, monkeypatch):
    path.write_bytes(SAVED)
    with monkeypatch.context() as stand_in:
        refuse_to_open(stand_in, path)
        S.patch_settings({"serial": {"default_baud": 230400}})

    recovered = S.load_settings()
    assert recovered["serial"]["default_baud"] == 230400
    assert recovered["uploads"]["wigle_token"] == "secret"
    assert path not in S._NOT_TO_WRITE and not S.last_change_written()
    S.patch_settings({"flash": {"flash_baud": 460800}})

    assert S.load_settings()["serial"]["default_baud"] == 230400
    assert S.load_settings()["flash"]["flash_baud"] == 460800
    assert S.load_settings()["uploads"]["wigle_token"] == "secret"
    assert json.loads(path.read_text("utf-8"))["serial"]["default_baud"] == 230400
    assert json.loads(path.read_text("utf-8"))["flash"]["flash_baud"] == 460800
    assert path not in S._NOT_TO_WRITE and S.last_change_written()


def test_a_second_refusal_still_holds_values_read_between_the_refusals(path, monkeypatch):
    path.write_bytes(SAVED)
    with monkeypatch.context() as stand_in:
        refuse_to_open(stand_in, path)
        S.patch_settings({"serial": {"default_baud": 230400}})

    assert S.load_settings()["uploads"]["wigle_token"] == "secret"
    with monkeypatch.context() as stand_in:
        refuse_to_open(stand_in, path)
        held = S.load_settings()
        assert held["serial"]["default_baud"] == 230400
        assert held["uploads"]["wigle_token"] == "secret"
        assert not S.last_change_written()


def test_a_refusal_to_open_is_no_unreadable_file_and_sets_nothing_aside(path, monkeypatch):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)

    S.load_settings()

    assert kept_beside(path) == [] and path not in S._KEPT_AS


def test_the_problem_is_that_the_file_could_not_be_opened_with_the_systems_words(
        path, monkeypatch):
    path.write_bytes(SAVED)
    assert S.problem() is None
    refuse_to_open(monkeypatch, path)

    S.load_settings()

    assert S.problem() == HELD


def test_the_log_says_once_that_the_file_could_not_be_opened_and_what_holds(
        path, monkeypatch, caplog):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)

    with caplog.at_level(logging.WARNING, logger=S.log.name):
        S.load_settings()
        S.patch_settings({"serial": {"default_baud": 230400}})
        S.load_settings()

    (said,) = [r.getMessage() for r in caplog.records]
    assert said.startswith("settings.json could not be opened (") and "Permission denied" in said
    assert said.endswith("). It is not written over, and what is set now holds until the app "
                         "closes.")


def test_a_value_that_is_not_ascii_is_read_as_it_was_written_and_nothing_is_set_aside(path):
    note = "caf\u00e9 \u2603"
    path.write_bytes(('{"serial": {"default_baud": 9600, "note": "%s"}}' % note).encode("utf-8"))

    assert S.load_settings()["serial"]["note"] == note

    assert kept_beside(path) == []
    S.patch_settings({})
    assert S.load_settings()["serial"]["note"] == note


def test_a_file_that_is_not_there_is_written_as_always(path):
    S.load_settings()

    S.patch_settings({"serial": {"default_baud": 9600}})

    assert S.load_settings()["serial"]["default_baud"] == 9600
    assert json.loads(path.read_text("utf-8"))["serial"]["default_baud"] == 9600


def test_a_refusal_for_one_file_is_not_a_refusal_for_another(path, monkeypatch):
    path.write_bytes(SAVED)
    refuse_to_open(monkeypatch, path)
    S.load_settings()
    other = path.parent / "other" / "settings.json"
    other.parent.mkdir()
    monkeypatch.setenv("CC_DATA_DIR", str(other.parent))

    S.save_settings({"serial": {"default_baud": 921600}})

    assert other.is_file() and S.problem() is None
    assert S.load_settings()["serial"]["default_baud"] == 921600
    monkeypatch.setenv("CC_DATA_DIR", str(path.parent))
    assert S.load_settings()["serial"]["default_baud"] == 115200


def test_two_files_refused_for_different_reasons_each_hold_their_own_settings(
        path, monkeypatch):
    other = path.parent / "other" / "settings.json"
    other.parent.mkdir()
    for file in (path, other):
        file.write_bytes(SAVED)
    real_open = open

    def opening(file, mode="r", *args, **how):
        if file == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(file))
        if file == other and "r" in mode:
            raise OSError(5, "Input/output error", str(file))
        return real_open(file, mode, *args, **how)

    monkeypatch.setattr(S, "open", opening, raising=False)
    S.patch_settings({"serial": {"default_baud": 230400}})
    monkeypatch.setenv("CC_DATA_DIR", str(other.parent))
    S.patch_settings({"serial": {"default_baud": 460800}})

    assert S.load_settings()["serial"]["default_baud"] == 460800
    assert S.problem().endswith("The system said: Input/output error.")
    monkeypatch.setenv("CC_DATA_DIR", str(path.parent))
    assert S.load_settings()["serial"]["default_baud"] == 230400
    assert S.problem().endswith("The system said: Permission denied.")


def test_a_file_that_could_not_be_set_aside_is_held_and_not_written_over_either(
        path, monkeypatch, caplog):
    path.write_bytes(GARBAGE)

    def refuse(source, target):
        raise PermissionError(13, "Permission denied", str(source))

    monkeypatch.setattr(S.os, "rename", refuse)

    with caplog.at_level(logging.WARNING, logger=S.log.name):
        assert S.load_settings() == S._defaults_copy()
    S.patch_settings({"serial": {"default_baud": 230400}})

    assert S.load_settings()["serial"]["default_baud"] == 230400
    untouched(path, GARBAGE)
    assert S.problem() == HELD
    assert path not in S._KEPT_AS
    assert not any("was kept as" in r.getMessage() for r in caplog.records)
