"""The app's log files (``src/core/log_files.py``): no file is deleted by the app.

Every handler here is made by its test, in a folder of the test's own, with a limit of a few
hundred bytes. A line of 50 letters takes 51 or 52 bytes, so three of them fill a file of 200.
"""
from __future__ import annotations

import logging
import os

import pytest

from src.core import log_files

LIMIT = 200


def record(text: str) -> logging.LogRecord:
    return logging.LogRecord("tests.log-files", logging.INFO, __file__, 0, text, None, None)


def line(n: int) -> str:
    return f"line {n:02d} ".ljust(50, "x")


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "logs"
    path.mkdir()
    return path


@pytest.fixture
def made():
    handlers = []
    yield handlers
    for handler in handlers:
        handler.close()


@pytest.fixture
def handler_in(made):
    def make(folder, **how):
        handler = log_files.KeptLogHandler(str(folder / "cc.log"), how.pop("file_bytes", LIMIT),
                                           encoding="utf-8", **how)
        made.append(handler)
        return handler
    return make


def write(handler, first: int, last: int) -> None:
    for n in range(first, last + 1):
        handler.handle(record(line(n)))


def lines_of(path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def names(folder) -> list[str]:
    return sorted(os.listdir(folder))


# -- a file is set aside, and none is removed ------------------------------------------------------

def test_lines_past_the_limit_go_on_in_a_new_file_and_the_full_one_is_kept(folder, handler_in):
    handler = handler_in(folder)
    write(handler, 1, 4)

    assert names(folder) == ["cc-1.log", "cc.log"]
    assert lines_of(folder / "cc-1.log") == [line(1), line(2), line(3)]
    assert lines_of(folder / "cc.log") == [line(4)]


def test_every_file_is_kept_and_every_line_is_in_one_of_them(folder, handler_in):
    handler = handler_in(folder)
    write(handler, 1, 10)

    assert names(folder) == ["cc-1.log", "cc-2.log", "cc-3.log", "cc.log"]
    kept = [text for name in ("cc-1.log", "cc-2.log", "cc-3.log", "cc.log")
            for text in lines_of(folder / name)]
    assert kept == [line(n) for n in range(1, 11)]


def test_a_full_file_takes_the_number_after_the_highest_there(folder, handler_in):
    (folder / "cc-7.log").write_text("seventh\n", encoding="utf-8")
    (folder / "cc-2.log").write_text("second\n", encoding="utf-8")
    handler = handler_in(folder)
    write(handler, 1, 4)

    assert names(folder) == ["cc-2.log", "cc-7.log", "cc-8.log", "cc.log"]
    assert lines_of(folder / "cc-8.log") == [line(1), line(2), line(3)]
    assert lines_of(folder / "cc-7.log") == ["seventh"]
    assert lines_of(folder / "cc-2.log") == ["second"]


def test_files_an_earlier_version_left_are_not_renamed_or_removed(folder, handler_in):
    for n in (1, 2, 3):
        (folder / f"cc.log.{n}").write_text(f"older {n}\n", encoding="utf-8")
    handler = handler_in(folder)
    write(handler, 1, 7)

    for n in (1, 2, 3):
        assert lines_of(folder / f"cc.log.{n}") == [f"older {n}"]
    assert "cc-2.log" in names(folder)


def test_a_line_longer_than_a_file_is_written_whole_in_a_file_of_its_own(folder, handler_in):
    handler = handler_in(folder)
    write(handler, 1, 1)
    handler.handle(record("y" * 300))

    assert lines_of(folder / "cc-1.log") == [line(1)]
    assert lines_of(folder / "cc.log") == ["y" * 300]


# -- a handler never raises into a caller of logging -----------------------------------------------

def test_a_full_disk_raises_nothing_into_the_caller(folder, handler_in, monkeypatch):
    handler = handler_in(folder)
    refused = []

    def no_room(text):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(handler.stream, "write", no_room)
    monkeypatch.setattr(handler, "handleError", refused.append)
    handler.handle(record(line(1)))

    assert len(refused) == 1


def test_a_folder_that_is_gone_raises_nothing_into_the_caller(folder, handler_in, monkeypatch):
    import shutil

    handler = handler_in(folder)
    write(handler, 1, 1)
    handler.stream.close()
    handler.stream = None
    shutil.rmtree(folder)
    refused = []
    monkeypatch.setattr(handler, "handleError", refused.append)
    write(handler, 2, 5)

    assert len(refused) == 4 and not folder.exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps a file that a program has open")
def test_a_file_another_program_holds_is_written_on_and_nothing_raises(folder, handler_in,
                                                                        monkeypatch):
    handler = handler_in(folder)
    refused = []
    monkeypatch.setattr(handler, "handleError", refused.append)
    write(handler, 1, 3)
    with open(folder / "cc.log", "rb"):
        write(handler, 4, 5)
    write(handler, 6, 6)

    assert refused == []
    assert lines_of(folder / "cc-1.log") == [line(n) for n in range(1, 6)]
    assert lines_of(folder / "cc.log") == [line(6)]
