"""The store of backups (``src/core/backup.py``): its folder, its names, its sidecars.

A backup holds everything that was on a board. The store is one folder of the app's own that
only the person's account reads, and a backup is asked for by its name and by nothing else.
No esptool is started and no port is opened: the files here are made by the tests.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path

import conftest
import pytest

from src.core import backup
from src.security import win_acl

A_TIME = time.mktime((2026, 11, 13, 10, 20, 30, 0, 0, -1))


@pytest.fixture(autouse=True)
def an_empty_store():
    """The suite has one home for the whole run, so what one test put into the store is there
    for the next. Each test here begins with the store emptied. It is the store of the
    suite's throwaway home, and that is looked at before anything is removed."""
    folder = Path(backup.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


@pytest.fixture
def secured(monkeypatch):
    """Note what is handed to the two things that keep a path to the person's account."""
    seen = {"folders": [], "files": []}
    monkeypatch.setattr(win_acl, "secure_dir",
                        lambda path: seen["folders"].append(str(path)) or True)
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda path, **_how: seen["files"].append(str(path)) or True)
    return seen


def a_backup(name: str = "esp32_20261113_102030.bin", content: bytes = b"\x00" * 64,
             **meta) -> str:
    path = os.path.join(backup.folder(), name)
    Path(path).write_bytes(content)
    if meta:
        backup.write_meta(path, **{"chip": "esp32", "port": "PORT-OF-A-TEST",
                                   "flash_size": "0x400000", "size_detected": True, **meta})
    return path


# -- the folder -----------------------------------------------------------------------------------

def test_the_store_is_a_folder_of_the_apps_own_for_the_persons_account_only(secured):
    folder = backup.folder()

    assert Path(folder) == Path.home() / ".cyber-controller" / "backups"
    assert os.path.isdir(folder) and secured["folders"] == [folder]


def test_the_command_line_lists_the_store_when_it_is_given_no_folder(capsys):
    """It used to look in a folder named for an older name of the app, where nothing wrote."""
    a_backup(chip="esp32s3")

    assert backup.list_backups_cli(None) == 0

    said = capsys.readouterr().out
    assert f"1 backup(s) in {backup.folder()}" in said and "chip=esp32s3" in said


def test_a_folder_ending_in_bin_is_not_a_backup():
    a_backup("mine.bin")
    Path(backup.folder(), "folder.bin").mkdir()

    assert [row["file"] for row in backup.list_backups()] == ["mine.bin"]
    assert [row["name"] for row in backup.known()] == ["mine.bin"]


# -- a name for a new backup ----------------------------------------------------------------------

def test_a_new_backup_is_named_for_its_chip_and_the_time():
    path = backup.new_path("esp32s3", now=A_TIME)

    assert path == os.path.join(backup.folder(), "esp32s3_20261113_102030.bin")
    assert not os.path.lexists(path), "the name is held, and nothing is made under it yet"


@pytest.mark.parametrize("label, ending", [
    ("before the update", "_before_the_update.bin"), ("  desk 2  ", "_desk_2.bin"),
    ("../../up", "_.._.._up.bin"), ("a\\b/c:d", "_a_b_c_d.bin"), ("", ".bin"), ("   ", ".bin"),
    ("x" * 60, "_" + "x" * 40 + ".bin"),
])
def test_a_label_becomes_part_of_the_name_and_cannot_leave_the_folder(label, ending):
    path = backup.new_path("esp32", label, now=A_TIME)

    assert os.path.dirname(path) == backup.folder()
    assert os.path.basename(path) == "esp32_20261113_102030" + ending


def test_a_chip_goes_into_the_name_as_a_label_does():
    path = backup.new_path("esp32/../s3", now=A_TIME)

    assert os.path.dirname(path) == backup.folder()
    assert os.path.basename(path) == "esp32_.._s3_20261113_102030.bin"


def test_a_chip_with_no_name_is_a_board():
    assert os.path.basename(backup.new_path("", now=A_TIME)) == "board_20261113_102030.bin"


def test_backups_of_one_chip_and_one_second_are_each_given_a_name_of_their_own():
    """A backup's file is written when the whole flash has been read, minutes after its name
    was chosen. The name is taken all the same."""
    given = [os.path.basename(backup.new_path("esp32", "desk", now=A_TIME)) for _ in range(3)]

    assert given == ["esp32_20261113_102030_desk.bin", "esp32_20261113_102030_desk_2.bin",
                     "esp32_20261113_102030_desk_3.bin"]


# -- the sidecar ----------------------------------------------------------------------------------

def test_the_sidecar_says_what_the_backup_is(secured):
    path = a_backup(content=b"flash of a board")

    sha = backup.write_meta(path, chip="esp32c3", port="PORT-OF-A-TEST",
                            flash_size="0x400000", size_detected=False,
                            label="  the  desk\nboard = 2 ")

    assert sha == hashlib.sha256(b"flash of a board").hexdigest()
    lines = Path(path + ".meta").read_text(encoding="utf-8").splitlines()
    assert lines[:5] == ["chip=esp32c3", "port=PORT-OF-A-TEST", "flash_size=0x400000",
                         "size_detected=False", f"sha256={sha}"]
    assert lines[5].startswith("timestamp=20")
    assert len(lines[5]) == len("timestamp=20261113_102030")
    assert lines[6:] == ["label=the desk board = 2"], "a label is one line, whatever was typed"
    assert secured["files"] == [path + ".meta"], "the sidecar names the port and the chip"


@pytest.mark.parametrize("label", ["", "   ", "\n"])
def test_a_backup_with_no_label_has_no_line_for_one(label):
    path = a_backup(chip="esp32", label=label)

    assert "label" not in Path(path + ".meta").read_text(encoding="utf-8")
    assert backup._read_meta(path)["size_detected"] == "True"


# -- a backup by its name -------------------------------------------------------------------------

def test_a_backup_is_found_by_its_name():
    path = a_backup("mine.bin")

    assert backup.path_of("mine.bin") == path


@pytest.mark.parametrize("name", [
    "../mine.bin", "..\\mine.bin", "sub/mine.bin", "sub\\mine.bin", "/mine.bin", "\\mine.bin",
    "C:mine.bin", "C:\\mine.bin", "mine.bin.meta", "mine", "mine.BIN", ".bin", ".hidden.bin", "",
    None, "mine.bin\x00", "mi\x00ne.bin", "no-such.bin", "a-folder.bin",
])
def test_a_name_is_the_name_of_a_file_in_the_store_and_nothing_else(name):
    a_backup("mine.bin", chip="esp32")
    outside = Path(backup.folder()).parent / "mine.bin"
    outside.write_bytes(b"not a backup of the store")
    os.mkdir(os.path.join(backup.folder(), "a-folder.bin"))
    os.mkdir(os.path.join(backup.folder(), "sub"))
    Path(backup.folder(), "sub", "mine.bin").write_bytes(b"x")

    assert backup.path_of(name) is None
    assert backup.delete(name) is False
    assert outside.exists() and Path(backup.folder(), "sub", "mine.bin").exists()


def test_a_link_in_the_store_is_no_backup(tmp_path):
    elsewhere = tmp_path / "elsewhere.bin"
    elsewhere.write_bytes(b"a file somewhere else")
    try:
        os.symlink(elsewhere, os.path.join(backup.folder(), "linked.bin"))
    except (OSError, NotImplementedError):
        pytest.skip("this account may not make a link")

    assert backup.path_of("linked.bin") is None
    assert backup.delete("linked.bin") is False and elsewhere.exists()


def test_a_file_the_system_calls_a_link_is_no_backup(monkeypatch):
    """The same, where the account may not make a link: the system's word is stood in for."""
    path = a_backup("mine.bin", chip="esp32")
    assert backup.path_of("mine.bin") == path
    monkeypatch.setattr(backup.os.path, "islink", lambda asked: asked == path)

    assert backup.path_of("mine.bin") is None
    assert backup.delete("mine.bin") is False and os.path.isfile(path)


def test_deleting_a_backup_takes_its_sidecar_with_it():
    path = a_backup("mine.bin", chip="esp32")
    other = a_backup("other.bin", chip="esp32")

    assert backup.delete("mine.bin") is True

    assert not os.path.exists(path) and not os.path.exists(path + ".meta")
    assert os.path.exists(other) and os.path.exists(other + ".meta")
    assert backup.delete("mine.bin") is False, "it is gone"


def test_a_backup_with_no_sidecar_is_deleted_too():
    path = a_backup("bare.bin")

    assert backup.delete("bare.bin") is True and not os.path.exists(path)


# -- what a page is told --------------------------------------------------------------------------

def test_what_is_known_of_the_backups_the_newest_first(monkeypatch):
    stamps = iter(["20261113_090000", "20261113_110000", "20261112_230000"])
    monkeypatch.setattr(backup.time, "strftime", lambda *_args: next(stamps))
    a_backup("a.bin", content=b"a" * 10, chip="esp32", label="first")
    a_backup("b.bin", content=b"b" * 20, chip="esp32s3", size_detected=False)
    a_backup("c.bin", content=b"c" * 30, chip="esp32c3")
    a_backup("d.bin", content=b"d" * 40)

    known = backup.known()

    assert [row["name"] for row in known] == ["b.bin", "a.bin", "c.bin", "d.bin"]
    assert known[0] == {"name": "b.bin", "size": 20, "chip": "esp32s3",
                        "port": "PORT-OF-A-TEST",
                        "flash_size": "0x400000", "size_detected": False,
                        "sha256": hashlib.sha256(b"b" * 20).hexdigest(),
                        "taken": "20261113_110000", "label": ""}
    assert (known[1]["label"], known[1]["size_detected"]) == ("first", True)
    assert known[3] == {"name": "d.bin", "size": 40, "chip": "", "port": "", "flash_size": "",
                        "size_detected": None, "sha256": "", "taken": "", "label": ""}, (
        "a file with no sidecar is listed with what is known of it, which is its size")
    assert not any("path" in row for row in known), "a backup is asked for by its name"


def test_two_backups_of_one_second_are_told_the_later_first(monkeypatch):
    """The second of them has a number after its name, and it is the newer."""
    monkeypatch.setattr(backup.time, "strftime", lambda *_args: "20261113_102030")
    a_backup("esp32_20261113_102030.bin", chip="esp32")
    a_backup("esp32_20261113_102030_2.bin", chip="esp32")

    assert [row["name"] for row in backup.known()] == [
        "esp32_20261113_102030_2.bin", "esp32_20261113_102030.bin"]


def test_an_empty_store_has_nothing_to_tell():
    assert backup.known() == [] and backup.list_backups() == []


# -- a backup that is being read ------------------------------------------------------------------

def test_a_backup_whose_name_is_held_is_not_listed_and_cannot_be_deleted():
    """Its flash is read for minutes before esptool writes the file. A page that lists the
    store or deletes by that name meanwhile finds nothing, and the name stays the backup's."""
    path = backup.new_path("esp32", now=A_TIME)
    name = os.path.basename(path)

    assert backup.known() == [] and backup.list_backups() == []
    assert backup.path_of(name) is None and backup.delete(name) is False
    assert backup.new_path("esp32", now=A_TIME) != path


def test_a_backup_that_was_made_stays_when_its_name_is_let_go_of():
    path = backup.new_path("esp32", now=A_TIME)
    a_backup(os.path.basename(path), chip="esp32")

    backup.let_go(path, made=True)

    assert sorted(os.listdir(backup.folder())) == [
        "esp32_20261113_102030.bin", "esp32_20261113_102030.bin.meta"]
    assert backup.new_path("esp32", now=A_TIME).endswith("_2.bin")


@pytest.mark.parametrize("what", ["the file and its sidecar", "the file alone", "nothing"])
def test_what_there_is_of_a_backup_that_failed_goes_with_its_name(what):
    path = backup.new_path("esp32", now=A_TIME)
    if what != "nothing":
        a_backup(os.path.basename(path), **({"chip": "esp32"} if "sidecar" in what else {}))

    backup.let_go(path, made=False)

    assert os.listdir(backup.folder()) == []
    assert backup.new_path("esp32", now=A_TIME) == path


# -- a backup that goes away ----------------------------------------------------------------------

def test_a_backup_that_goes_away_while_the_list_is_made_is_left_out(monkeypatch):
    """A delete, or a backup that failed and removes its own file, after the folder was read."""
    a_backup("gone.bin", chip="esp32")
    a_backup("stays.bin", chip="esp32")
    listed = os.listdir

    def meanwhile(path):
        names = listed(path)
        for gone in ("gone.bin", "gone.bin.meta"):
            if gone in names:
                os.remove(os.path.join(path, gone))
        return sorted(names)

    monkeypatch.setattr(backup.os, "listdir", meanwhile)

    assert [row["name"] for row in backup.known()] == ["stays.bin"]
