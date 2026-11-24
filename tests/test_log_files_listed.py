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
                  "cyber-controller.log.old", "other-1.log", "cyber-controller-1.log.part"):
        at(folder / other, 200)
    (folder / "cyber-controller-2.log").mkdir()

    assert [row["name"] for row in log_files.known()] == ["cyber-controller-1.log"]


def test_a_link_is_not_listed(folder, monkeypatch):
    at(folder / "cyber-controller-1.log", 100)
    at(folder / "cyber-controller-2.log", 200)
    real = os.path.islink
    monkeypatch.setattr(log_files.os.path, "islink",
                        lambda path: path.endswith("-2.log") or real(path))

    assert [row["name"] for row in log_files.known()] == ["cyber-controller-1.log"]


def test_no_file_is_current_while_the_app_writes_to_no_file(folder):
    at(folder / NAME, 100)

    assert log_files.known() == [{"name": NAME, "size": 1, "written": 100, "current": False}]


def test_a_folder_that_was_never_made_lists_nothing(folder):
    shutil.rmtree(folder)

    assert log_files.known() == []
