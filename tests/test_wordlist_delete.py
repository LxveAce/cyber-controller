"""Use a temporary wordlist directory. Device names must be refused before any filesystem call
because Windows can open them as devices."""
from __future__ import annotations

import os

import pytest

from src.core import kept_files
from src.core import wordlist_manager as wl

#: What Windows says of a file that another program has open, when it is asked to delete it.
IN_USE = "The process cannot access the file because it is being used by another process"


def recorded_isfile(asked):
    def record(path):
        asked.append(path)
        return False
    return record


def test_a_reserved_name_standin_never_calls_the_real_filesystem(folder, monkeypatch):
    asked = []
    monkeypatch.setattr(kept_files, "is_device_name", lambda name: False)
    monkeypatch.setattr(os.path, "isfile", recorded_isfile(asked))

    assert wl.delete_installed("NUL.txt") is False
    assert asked == [str(folder / "NUL.txt")]


@pytest.fixture
def folder(tmp_path, monkeypatch):
    path = tmp_path / "wordlists"
    path.mkdir()
    monkeypatch.setenv("CC_WORDLIST_DIR", str(path))
    return path


def test_an_installed_list_is_deleted_by_its_name_and_the_others_stay(folder):
    (folder / "mine.txt").write_text("one\ntwo\n", encoding="utf-8")
    (folder / "other.txt").write_text("three\n", encoding="utf-8")

    assert wl.delete_installed("mine.txt") is True

    assert sorted(os.listdir(folder)) == ["other.txt"]
    assert [entry["name"] for entry in wl.scan_installed()] == ["other.txt"]


def test_a_name_the_folder_does_not_hold_is_no_file(folder):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")

    assert wl.delete_installed("absent.txt") is False
    assert wl.delete_installed("") is False
    assert os.listdir(folder) == ["mine.txt"]


def test_a_name_in_capitals_is_the_same_kind_of_file_the_folder_lists(folder):
    (folder / "BIG.TXT").write_text("one\n", encoding="utf-8")
    assert [entry["name"] for entry in wl.scan_installed()] == ["BIG.TXT"]

    assert wl.delete_installed("BIG.TXT") is True
    assert os.listdir(folder) == []


@pytest.mark.parametrize("name", ["notes.md", "mine", "mine.txt.bak"])
def test_a_file_that_is_no_wordlist_by_its_ending_is_not_deleted(folder, name):
    (folder / name).write_text("one\n", encoding="utf-8")

    assert wl.delete_installed(name) is False
    assert os.listdir(folder) == [name]


@pytest.mark.parametrize("name", ["sub/inner.txt", "sub\\inner.txt", "./mine.txt", "../outer.txt",
                                  "..\\outer.txt", "sub/../mine.txt"])
def test_a_name_with_a_folder_in_it_is_no_file(folder, name):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub" / "inner.txt").write_text("two\n", encoding="utf-8")
    (folder.parent / "outer.txt").write_text("three\n", encoding="utf-8")

    assert wl.delete_installed(name) is False

    assert (folder / "mine.txt").is_file() and (folder / "sub" / "inner.txt").is_file()
    assert (folder.parent / "outer.txt").is_file()


def test_a_folder_that_is_called_like_a_list_is_not_removed(folder):
    (folder / "sub.txt").mkdir()
    (folder / "sub.txt" / "inner.txt").write_text("one\n", encoding="utf-8")

    assert wl.delete_installed("sub.txt") is False
    assert (folder / "sub.txt" / "inner.txt").is_file()


@pytest.mark.parametrize("name", ["COM3.txt", "com3.txt", "NUL.txt", "LPT1.txt", "CONIN$.txt",
                                  "AUX.tar.txt"])
def test_a_name_that_a_device_has_is_refused_before_the_system_is_asked(
        folder, monkeypatch, name):
    asked = []
    monkeypatch.setattr(os.path, "isfile", recorded_isfile(asked))
    monkeypatch.setattr(os, "remove", lambda path: asked.append(path))

    assert wl.delete_installed(name) is False
    assert asked == []


@pytest.mark.parametrize("name", ["a:b.txt", "mine.txt:stream.txt", "C:mine.txt"])
def test_a_name_with_a_colon_in_it_is_refused_before_the_system_is_asked(
        folder, monkeypatch, name):
    asked = []
    monkeypatch.setattr(os.path, "isfile", recorded_isfile(asked))
    monkeypatch.setattr(os, "remove", lambda path: asked.append(path))

    assert wl.delete_installed(name) is False
    assert asked == []


def test_a_link_is_no_file_of_the_folder_and_what_it_points_at_stays(folder, monkeypatch):
    """Making a link takes a right that an account may not have, so the system says that the
    file is one."""
    (folder / "linked.txt").write_text("one\n", encoding="utf-8")
    real_islink = os.path.islink
    monkeypatch.setattr(os.path, "islink",
                        lambda path: os.path.basename(path) == "linked.txt" or real_islink(path))

    assert wl.delete_installed("linked.txt") is False

    assert (folder / "linked.txt").read_text("utf-8") == "one\n"


def test_a_bundled_list_is_never_in_the_folder_and_is_never_deleted(folder):
    bundled = wl.bundled_wordlists()[0]
    assert os.listdir(folder) == []

    assert wl.delete_installed(bundled["name"]) is False
    assert os.path.isfile(bundled["path"])


def test_a_list_read_where_it_is_stays_where_it_is(folder, tmp_path):
    theirs = tmp_path / "theirs.txt"
    theirs.write_text("one\n", encoding="utf-8")
    assert wl.register_byo(str(theirs))

    assert wl.delete_installed("theirs.txt") is False
    assert wl.delete_installed(str(theirs)) is False
    assert theirs.is_file()


def test_a_list_the_system_refuses_to_delete_says_so_in_the_systems_words(folder, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")

    def refuse(path):
        raise PermissionError(13, IN_USE, path)

    monkeypatch.setattr(os, "remove", refuse)
    monkeypatch.setattr(kept_files.os, "remove", refuse)

    with pytest.raises(kept_files.NotDeleted) as refused:
        wl.delete_installed("mine.txt")

    assert str(refused.value) == (
        f"mine.txt was not deleted. The system said: {IN_USE}.")
    assert os.listdir(folder) == ["mine.txt"]


@pytest.mark.skipif(os.name != "nt", reason="this system deletes a file that is open")
def test_on_windows_a_list_that_is_open_is_not_deleted_until_it_is_let_go_of(folder):
    path = folder / "mine.txt"
    path.write_text("one\n", encoding="utf-8")

    with open(path, "rb"), pytest.raises(kept_files.NotDeleted) as refused:
        wl.delete_installed("mine.txt")

    assert str(refused.value).startswith("mine.txt is in use, so it was not deleted. ")
    assert str(folder) not in str(refused.value), "the system's reason, and not its path"
    assert path.is_file() and wl.delete_installed("mine.txt") is True


def test_a_list_that_another_delete_took_first_is_no_file(folder, monkeypatch):
    (folder / "mine.txt").write_text("one\n", encoding="utf-8")

    def gone(path):
        raise FileNotFoundError(2, "No such file or directory", path)

    monkeypatch.setattr(kept_files.os, "remove", gone)

    assert wl.delete_installed("mine.txt") is False
