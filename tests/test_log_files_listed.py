"""The files of the app's log folder, listed (``log_files.known``).

The folder is the one of the suite's throwaway home, emptied for each test. A handler of the
test's own writes to it, at a level no line of the run reaches, so that only the test writes.
"""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

import conftest
import pytest

from src.core import log_files

NAME = "cyber-controller.log"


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

    def start(path=None, file_bytes=200, files=3):
        handler = log_files.KeptLogHandler(str(path or folder / NAME), file_bytes, files,
                                           encoding="utf-8")
        handler.setLevel(logging.CRITICAL + 1)
        root.addHandler(handler)
        made.append(handler)
        return handler

    yield start
    for handler in made:
        root.removeHandler(handler)
        handler.close()


def at(path: Path, seconds: int, text: str = "x") -> Path:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (seconds, seconds))
    return path


def test_the_app_s_log_folder_is_the_one_its_default_file_is_in():
    from src import app

    assert app._default_log_file() == Path(log_files.folder()) / NAME


def test_every_file_of_the_log_is_listed_newest_first_with_no_path(folder, writing):
    writing()
    at(folder / NAME, 3000, "current\n")
    at(folder / "cyber-controller-2.log", 2000, "second\n")
    at(folder / "cyber-controller-1.log", 1000, "first one\n")
    at(folder / "cyber-controller.log.1", 500, "older\n")
    at(folder / "cyber-controller.log.3", 100, "oldest of all\n")

    rows = log_files.known()

    sizes = {name: os.path.getsize(folder / name) for name in os.listdir(folder)}
    assert rows == [
        {"name": NAME, "size": sizes[NAME], "written": 3000, "current": True},
        {"name": "cyber-controller-2.log", "size": sizes["cyber-controller-2.log"],
         "written": 2000, "current": False},
        {"name": "cyber-controller-1.log", "size": sizes["cyber-controller-1.log"],
         "written": 1000, "current": False},
        {"name": "cyber-controller.log.1", "size": sizes["cyber-controller.log.1"],
         "written": 500, "current": False},
        {"name": "cyber-controller.log.3", "size": sizes["cyber-controller.log.3"],
         "written": 100, "current": False},
    ]
    assert str(folder) not in repr(rows) and "logs" not in repr(rows)


def test_a_newer_file_is_listed_first_whatever_its_number(folder):
    at(folder / "cyber-controller-10.log", 900)
    at(folder / "cyber-controller-9.log", 1100)
    at(folder / "cyber-controller-11.log", 1000)

    assert [row["name"] for row in log_files.known()] == [
        "cyber-controller-9.log", "cyber-controller-11.log", "cyber-controller-10.log"]


def test_what_is_not_a_file_of_the_log_is_not_listed(folder):
    at(folder / "cyber-controller-1.log", 100)
    for other in ("notes.txt", "cyber-controller.txt", "cyber-controller-x.log",
                  "cyber-controller.log.old", "other-1.log", "cyber-controller-1.log.part",
                  "cyber-controller.log.1.bak", "cyber-controller-3xlog",
                  "cyber-controller-١.log", "cyber-controller.log.٢"):
        at(folder / other, 200)
    (folder / "cyber-controller-2.log").mkdir()

    assert [row["name"] for row in log_files.known()] == ["cyber-controller-1.log"]


def _stand_in_link(monkeypatch, path: Path) -> None:
    """The system says *path*, and nothing else, is a link. It stands in where the system gives
    this account no link to a file (Windows without the right to make one)."""
    real = os.path.islink
    monkeypatch.setattr(log_files.os.path, "islink", lambda asked: (
        os.path.normcase(str(asked)) == os.path.normcase(str(path)) or real(asked)))


def test_a_link_is_not_listed(folder, monkeypatch):
    at(folder / "cyber-controller-1.log", 100)
    at(folder / "cyber-controller-2.log", 200)
    _stand_in_link(monkeypatch, folder / "cyber-controller-2.log")

    assert [row["name"] for row in log_files.known()] == ["cyber-controller-1.log"]


@pytest.fixture
def linked_file(folder, tmp_path):
    """A real link called like a file of the log, to a file outside the folder."""
    target = tmp_path / "elsewhere.txt"
    target.write_text("someone else's\n", encoding="utf-8")
    try:
        os.symlink(target, folder / "cyber-controller-1.log")
    except OSError as refused:
        pytest.skip(f"the system gives this account no link to a file: {refused}")
    return target


def test_a_real_link_to_a_file_is_not_listed_or_deleted_and_its_file_is_kept(folder,
                                                                              linked_file):
    at(folder / "cyber-controller-2.log", 200)

    assert [row["name"] for row in log_files.known()] == ["cyber-controller-2.log"]
    assert log_files.delete("cyber-controller-1.log") is False
    assert (folder / "cyber-controller-1.log").is_symlink()
    assert linked_file.read_text(encoding="utf-8") == "someone else's\n"


def test_a_real_link_to_a_folder_is_not_listed_or_deleted_and_its_files_are_kept(folder,
                                                                                tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    at(elsewhere / "kept.txt", 100)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(folder / "cyber-controller-1.log"))
    else:
        os.symlink(elsewhere, folder / "cyber-controller-1.log", target_is_directory=True)

    assert log_files.known() == []
    assert log_files.delete("cyber-controller-1.log") is False
    assert (folder / "cyber-controller-1.log" / "kept.txt").is_file()
    assert sorted(os.listdir(elsewhere)) == ["kept.txt"]


def test_a_file_an_earlier_version_numbered_past_3_is_listed_too(folder):
    at(folder / "cyber-controller.log.12", 100)

    assert [row["name"] for row in log_files.known()] == ["cyber-controller.log.12"]


def test_the_time_a_file_was_written_is_given_in_whole_seconds(folder):
    at(folder / "cyber-controller-1.log", 100)
    os.utime(folder / "cyber-controller-1.log", (1000.75, 1000.75))

    (row,) = log_files.known()
    assert row["written"] == 1000 and type(row["written"]) is int


def test_a_file_that_goes_while_the_list_is_made_is_left_out(folder, monkeypatch):
    at(folder / "cyber-controller-1.log", 100)
    at(folder / "cyber-controller-2.log", 200)
    real = os.stat

    def gone(path, *rest, **how):
        if str(path).endswith("-2.log"):
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return real(path, *rest, **how)

    monkeypatch.setattr(log_files.os, "stat", gone)

    assert [row["name"] for row in log_files.known()] == ["cyber-controller-1.log"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows takes other letters for the same name")
def test_the_app_s_own_file_named_in_other_letters_is_the_one_being_written(folder, writing):
    at(folder / NAME, 100)
    writing(Path(str(folder / NAME).upper()))

    (row,) = log_files.known()
    assert row["current"] is True
    with pytest.raises(log_files.kept_files.NotDeleted):
        log_files.delete(NAME)


CURRENT = "{} is the file the app is writing now, so it is not deleted."


@pytest.mark.parametrize("name", ["cyber-controller-3.log", "cyber-controller.log.1"])
def test_a_file_of_the_folder_named_at_the_start_is_the_one_being_written(folder, writing, name):
    at(folder / NAME, 100)
    writing(folder / name)

    assert {row["name"]: row["current"] for row in log_files.known()} == {
        NAME: False, name: True}
    with pytest.raises(log_files.kept_files.NotDeleted) as refused:
        log_files.delete(name)
    assert str(refused.value) == CURRENT.format(name)
    assert (folder / name).is_file()


def _linked_folder(folder: Path, linked: Path) -> Path:
    """*linked*, made a link to *folder*: a junction on Windows, a symbolic link elsewhere."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(folder), str(linked))
    else:
        os.symlink(folder, linked, target_is_directory=True)
    return linked


def _long_path(folder: Path, _linked: Path) -> Path:
    if os.name != "nt":
        pytest.skip("only Windows reads a path that begins with \\\\?\\")
    return Path("\\\\?\\" + str(folder))


@pytest.mark.parametrize("spelled", [_linked_folder, _long_path], ids=["linked", "long-path"])
def test_the_app_s_own_file_reached_by_another_spelling_is_the_one_being_written(
        folder, writing, tmp_path, spelled):
    at(folder / NAME, 100)
    handler = writing(spelled(folder, tmp_path / "linked") / NAME)
    assert os.path.normcase(handler.baseFilename) != os.path.normcase(str(folder / NAME))

    (row,) = log_files.known()
    assert row["current"] is True and log_files.writes_here(handler)
    with pytest.raises(log_files.kept_files.NotDeleted) as refused:
        log_files.delete(NAME)
    assert str(refused.value) == CURRENT.format(NAME)
    assert (folder / NAME).is_file()


def test_no_file_is_current_while_the_app_writes_to_no_file(folder):
    at(folder / NAME, 100)

    assert log_files.known() == [{"name": NAME, "size": 1, "written": 100, "current": False}]


def test_a_folder_that_was_never_made_lists_nothing(folder):
    shutil.rmtree(folder)

    assert log_files.known() == []


# -- one file deleted by its name ------------------------------------------------------------------

#: What Windows says of a file that another program has open, when it is asked to delete it.
IN_USE = "The process cannot access the file because it is being used by another process"


def test_one_file_is_deleted_by_its_name_and_the_others_stay(folder, writing):
    writing()
    for name in ("cyber-controller-1.log", "cyber-controller-2.log", "cyber-controller.log.2"):
        at(folder / name, 100)

    assert log_files.delete("cyber-controller-1.log") is True
    assert log_files.delete("cyber-controller.log.2") is True

    assert sorted(os.listdir(folder)) == ["cyber-controller-2.log", NAME]


def test_a_file_that_is_not_there_is_no_file_of_the_log(folder):
    assert log_files.delete("cyber-controller-4.log") is False


def test_the_file_the_app_writes_now_is_never_deleted(folder, writing):
    writing()

    with pytest.raises(log_files.kept_files.NotDeleted) as refused:
        log_files.delete(NAME)

    assert str(refused.value) == (
        "cyber-controller.log is the file the app is writing now, so it is not deleted.")
    assert (folder / NAME).is_file()


@pytest.fixture
def outside(folder):
    """Files a wrong name could reach: in the app's own folder above the log folder, and in the
    home folder."""
    above = folder.parent
    made = [at(above / "cyber-controller-1.log", 100), at(above / "settings.json", 100),
            at(above.parent / "cyber-controller-1.log", 100),
            at(folder / "cyber-controller-1.log", 100)]
    (folder / "cyber-controller-2.log").mkdir()
    yield made
    for path in made[:3]:
        path.unlink(missing_ok=True)


def _names_that_are_no_file_of_the_folder(folder: Path) -> list[str]:
    return [
        "../cyber-controller-1.log", "..\\cyber-controller-1.log", "../settings.json",
        "../../cyber-controller-1.log", "logs/cyber-controller-1.log",
        "logs\\cyber-controller-1.log", str(folder / "cyber-controller-1.log"),
        str(folder.parent / "cyber-controller-1.log"),
        "\\\\?\\" + str(folder / "cyber-controller-1.log"),
        "C:cyber-controller-1.log", "cyber-controller-1.log:stream",
        "cyber-controller-1.log::$DATA", "cyber-controller-1.log.", "cyber-controller-1.log ",
        " cyber-controller-1.log", "cyber-controller-1.log/", "CYBER-CONTROLLER-1.LOG",
        "cyber-controller-١.log", "cyber-controller-1.log\0", "", ".", "..", "settings.json",
        "CON", "NUL", "COM3", "COM3.log", "LPT1.log", "cyber-controller-2.log",
    ]


def test_a_name_that_is_not_a_plain_file_of_the_folder_removes_nothing(folder, outside,
                                                                       monkeypatch):
    names = _names_that_are_no_file_of_the_folder(folder)
    removed = []
    with monkeypatch.context() as patched:
        patched.setattr(log_files.kept_files, "remove_file",
                        lambda path, name: removed.append(name))
        refused = [name for name in names if log_files.delete(name) is False]

    assert refused == names and removed == []
    assert all(path.is_file() for path in outside)
    assert (folder / "cyber-controller-2.log").is_dir()


def test_the_system_is_not_asked_about_a_name_that_is_no_file_of_the_log(folder, monkeypatch):
    def asked(path, *_more):
        pytest.fail(f"the system was asked about {path!r}")

    names = [name for name in _names_that_are_no_file_of_the_folder(folder)
             if name != "cyber-controller-2.log"]
    for question in ("isfile", "islink", "exists", "lexists"):
        monkeypatch.setattr(log_files.os.path, question, asked)
    monkeypatch.setattr(log_files.os, "remove", asked)

    assert [log_files.delete(name) for name in names] == [False] * len(names)


def test_a_name_longer_than_a_file_s_name_can_be_is_no_file_of_the_log(folder, monkeypatch):
    asked = []
    monkeypatch.setattr(log_files.os.path, "isfile", lambda path: asked.append(path) or False)
    longest = "cyber-controller-" + "9" * (255 - len("cyber-controller-.log")) + ".log"

    assert len(longest) == 255
    assert log_files.delete(longest) is False and len(asked) == 1
    for longer in ("cyber-controller-9" + longest[17:], longest + ".1",
                   "cyber-controller-" + "9" * 5000 + ".log"):
        assert log_files.delete(longer) is False
    assert len(asked) == 1


def test_a_link_is_not_deleted(folder, monkeypatch):
    at(folder / "cyber-controller-1.log", 100)
    _stand_in_link(monkeypatch, folder / "cyber-controller-1.log")

    assert log_files.delete("cyber-controller-1.log") is False
    assert (folder / "cyber-controller-1.log").is_file()


@pytest.mark.skipif(os.name != "nt", reason="this system deletes a file that is open")
def test_a_file_another_program_holds_is_not_deleted_and_the_system_s_words_say_why(folder):
    path = at(folder / "cyber-controller-1.log", 100)

    with open(path, "rb"), pytest.raises(log_files.kept_files.NotDeleted) as refused:
        log_files.delete("cyber-controller-1.log")

    assert str(refused.value) == (
        "cyber-controller-1.log is in use, so it was not deleted. It can be deleted when that "
        f"is done. The system said: {IN_USE}.")
    assert path.is_file() and log_files.delete("cyber-controller-1.log") is True
