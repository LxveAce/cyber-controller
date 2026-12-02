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
    def make(folder, file_bytes=LIMIT, files=10):
        handler = log_files.KeptLogHandler(str(folder / "cc.log"), file_bytes, files,
                                           encoding="utf-8")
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


def _sees_the_folder_as(monkeypatch, folder, names) -> None:
    """From now on the handlers see *folder* as it was when *names* were listed."""
    real = os.listdir
    monkeypatch.setattr(log_files.os, "listdir",
                        lambda path: list(names) if path == str(folder) else real(path))


def test_two_handlers_on_one_folder_that_see_the_same_highest_number_lose_no_file(
        folder, handler_in, monkeypatch):
    first = handler_in(folder)
    write(first, 1, 3)
    before = os.listdir(folder)
    write(first, 4, 4)
    first.stream.close()
    first.stream = None
    second = handler_in(folder)
    write(second, 5, 6)
    _sees_the_folder_as(monkeypatch, folder, before)

    write(second, 7, 7)

    assert names(folder) == ["cc-1.log", "cc-2.log", "cc.log"]
    assert lines_of(folder / "cc-1.log") == [line(1), line(2), line(3)]
    assert lines_of(folder / "cc-2.log") == [line(4), line(5), line(6)]
    assert lines_of(folder / "cc.log") == [line(7)]


def test_when_every_number_tried_is_taken_the_lines_go_on_in_the_same_file(folder, handler_in,
                                                                           monkeypatch):
    handler = handler_in(folder, files=3)
    write(handler, 1, 3)
    for n in (1, 2, 3):
        (folder / f"cc-{n}.log").write_text(f"another's {n}\n", encoding="utf-8")
    _sees_the_folder_as(monkeypatch, folder, ["cc.log"])

    write(handler, 4, 4)

    assert names(folder) == ["cc-1.log", "cc-2.log", "cc-3.log", "cc.log"]
    for n in (1, 2, 3):
        assert lines_of(folder / f"cc-{n}.log") == [f"another's {n}"]
    assert lines_of(folder / "cc.log") == [line(1), line(2), line(3), line(4)]


def _a_folder(path, _elsewhere) -> None:
    path.mkdir()


def _a_link_to_a_folder(path, elsewhere) -> None:
    """A junction on Windows, which any account may make, and a symbolic link elsewhere."""
    elsewhere.mkdir()
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(path))
    else:
        os.symlink(elsewhere, path, target_is_directory=True)


@pytest.mark.parametrize("entry", [_a_folder, _a_link_to_a_folder], ids=["folder", "link"])
def test_a_folder_or_a_link_with_a_log_s_name_is_not_counted_and_its_number_is_passed_over(
        folder, handler_in, tmp_path, entry):
    entry(folder / "cc-1.log", tmp_path / "elsewhere")
    handler = handler_in(folder, files=2)

    write(handler, 1, 4)

    assert not handler.full and handler.not_written == 0
    assert names(folder) == ["cc-1.log", "cc-2.log", "cc.log"]
    assert lines_of(folder / "cc-2.log") == [line(1), line(2), line(3)]
    assert lines_of(folder / "cc.log") == [line(4)]


@pytest.mark.parametrize("entry", [_a_folder, _a_link_to_a_folder], ids=["folder", "link"])
def test_a_start_does_not_count_a_folder_or_a_link_with_a_log_s_name(folder, handler_in,
                                                                     tmp_path, entry):
    entry(folder / "cc-1.log", tmp_path / "elsewhere")
    (folder / "cc.log").write_bytes(b"y" * LIMIT)

    assert not handler_in(folder, files=2).full


def test_a_set_aside_the_system_refuses_loses_the_one_line_and_the_next_goes_on(
        folder, handler_in, monkeypatch):
    handler = handler_in(folder)
    monkeypatch.setattr(handler, "handleError", lambda record: None)
    write(handler, 1, 3)
    refused = [PermissionError(13, "Access is denied")]

    def taken(path, mode):
        if refused:
            raise refused.pop()
        return open(path, mode)

    monkeypatch.setattr(log_files, "open", taken, raising=False)
    write(handler, 4, 5)

    assert lines_of(folder / "cc-1.log") == [line(1), line(2), line(3)]
    assert lines_of(folder / "cc.log") == [CERTAIN_NOT_WRITTEN, line(5)]


# -- the limit -------------------------------------------------------------------------------------

FULL = ("The log file is full: 3 files of 200 bytes are kept. Nothing more is written to a file "
        "until one is deleted.")


def test_the_app_keeps_32_files_of_one_mebibyte_and_says_so_when_they_are_full():
    assert (log_files.FILES, log_files.FILE_BYTES) == (32, 1024 * 1024)
    assert log_files.full_words(log_files.FILES, log_files.FILE_BYTES) == (
        "The log file is full: 32 files of 1 MiB are kept. Nothing more is written to a file "
        "until one is deleted.")


def test_a_size_that_is_not_whole_mebibytes_is_said_in_bytes():
    assert "4 files of 2 MiB are kept" in log_files.full_words(4, 2 * 1024 * 1024)
    assert "4 files of 1048577 bytes are kept" in log_files.full_words(4, 1024 * 1024 + 1)


def test_when_every_file_is_full_one_last_line_is_written_and_nothing_more(folder, handler_in):
    handler = handler_in(folder, files=3)
    write(handler, 1, 9)
    assert not handler.full and handler.not_written == 0

    write(handler, 10, 14)

    assert names(folder) == ["cc-1.log", "cc-2.log", "cc.log"]
    assert lines_of(folder / "cc-1.log") == [line(1), line(2), line(3)]
    assert lines_of(folder / "cc-2.log") == [line(4), line(5), line(6)]
    assert lines_of(folder / "cc.log") == [line(7), line(8), line(9), FULL]
    assert handler.full and handler.not_written == 5


def test_after_the_last_line_a_short_line_that_would_fit_is_not_written_either(folder, handler_in):
    handler = handler_in(folder, file_bytes=400, files=1)
    write(handler, 1, 1)
    handler.handle(record("y" * 380))
    write(handler, 2, 2)

    assert lines_of(folder / "cc.log") == [line(1), FULL.replace("3 files of 200 bytes",
                                                                 "1 files of 400 bytes")]
    assert handler.not_written == 2


def test_the_last_line_goes_through_the_file_s_own_formatter(folder, handler_in):
    handler = handler_in(folder, files=2)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    write(handler, 1, 7)

    assert lines_of(folder / "cc.log")[-1] == "WARNING src.core.log_files: " + FULL.replace(
        "3 files", "2 files")


def test_a_full_log_still_reaches_the_other_handlers(folder, handler_in):
    handler = handler_in(folder, files=1)
    seen = []
    other = logging.Handler()
    other.emit = lambda rec: seen.append(rec.getMessage())
    logger = logging.getLogger("tests.log-files.full")
    logger.propagate, logger.level = False, logging.INFO
    logger.addHandler(handler)
    logger.addHandler(other)
    try:
        for n in range(1, 6):
            logger.info(line(n))
    finally:
        logger.handlers.clear()

    assert seen == [line(n) for n in range(1, 6)]
    assert handler.not_written == 2


# -- writing comes back by itself ------------------------------------------------------------------

def test_once_a_file_is_deleted_the_next_line_sets_the_full_one_aside_and_says_what_went(
        folder, handler_in):
    handler = handler_in(folder, files=3)
    write(handler, 1, 12)
    os.remove(folder / "cc-1.log")

    write(handler, 13, 14)

    assert names(folder) == ["cc-2.log", "cc-3.log", "cc.log"]
    assert lines_of(folder / "cc-3.log") == [line(7), line(8), line(9), FULL]
    assert lines_of(folder / "cc.log") == [
        "3 lines were not written to a file while the log was full.", line(13), line(14)]
    assert not handler.full and handler.not_written == 0


def test_one_line_not_written_is_said_as_one(folder, handler_in):
    handler = handler_in(folder, files=2)
    write(handler, 1, 7)
    os.remove(folder / "cc-1.log")

    write(handler, 8, 8)

    assert lines_of(folder / "cc.log") == [
        "1 line was not written to a file while the log was full.", line(8)]


def test_files_an_earlier_version_left_are_counted_in_the_limit(folder, handler_in):
    for n in (1, 2):
        (folder / f"cc.log.{n}").write_text(f"older {n}\n", encoding="utf-8")
    (folder / "cc.log.notes").write_text("not of the log\n", encoding="utf-8")
    handler = handler_in(folder, files=4)
    write(handler, 1, 7)

    assert names(folder) == ["cc-1.log", "cc.log", "cc.log.1", "cc.log.2", "cc.log.notes"]
    assert handler.full and handler.not_written == 1


# -- a start that finds every file full ------------------------------------------------------------

def _every_file_full(folder, last_bytes: int) -> bytes:
    for n in (1, 2):
        (folder / f"cc-{n}.log").write_bytes(b"x" * LIMIT)
    (folder / "cc.log").write_bytes(b"y" * last_bytes)
    return (folder / "cc.log").read_bytes()


@pytest.mark.parametrize("last_bytes", [LIMIT, LIMIT + 120])
def test_a_start_that_finds_every_file_full_writes_nothing_to_a_file(folder, handler_in,
                                                                     last_bytes):
    before = _every_file_full(folder, last_bytes)
    handler = handler_in(folder, files=3)
    assert handler.full

    write(handler, 1, 2)

    assert (folder / "cc.log").read_bytes() == before
    assert names(folder) == ["cc-1.log", "cc-2.log", "cc.log"]
    assert handler.not_written == 2


def test_a_start_whose_last_file_has_room_writes_until_it_is_full(folder, handler_in):
    _every_file_full(folder, LIMIT - 60)
    handler = handler_in(folder, files=3)
    assert not handler.full

    write(handler, 1, 2)

    assert lines_of(folder / "cc.log") == ["y" * (LIMIT - 60) + line(1), FULL]
    assert handler.full and handler.not_written == 1


def test_a_start_with_fewer_files_than_are_kept_is_not_full(folder, handler_in):
    (folder / "cc-1.log").write_bytes(b"x" * LIMIT)
    (folder / "cc.log").write_bytes(b"y" * LIMIT)
    handler = handler_in(folder, files=3)

    assert not handler.full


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


def test_a_line_that_cannot_be_put_together_raises_nothing_into_the_caller(folder, handler_in,
                                                                            monkeypatch):
    handler = handler_in(folder)
    refused = []
    monkeypatch.setattr(handler, "handleError", refused.append)
    broken = logging.LogRecord("tests.log-files", logging.INFO, __file__, 0, "%d lines", ("x",),
                               None)
    handler.handle(broken)

    assert refused == [broken]


# -- every line that reached no file is counted ----------------------------------------------------

CERTAIN_NOT_WRITTEN = "1 line was not written to a file."
CERTAIN_NOT_WRITTEN_COUNT = "{} lines were not written to a file."
MAY_NOT_WRITTEN = "{} lines may not have been written to a file."


def _refusing(handler, monkeypatch, refuse) -> None:
    """The handler's file, and each it opens after it, refuses each write of a text for which
    *refuse* says so."""
    def refusing(stream):
        real = stream.write

        def write(text):
            if refuse(text):
                raise OSError(28, "No space left on device")
            return real(text)

        monkeypatch.setattr(stream, "write", write)
        return stream

    refusing(handler.stream)
    opened = handler._open
    monkeypatch.setattr(handler, "_open", lambda: refusing(opened()))


def test_lines_a_full_disk_refused_are_counted_and_said_once_it_takes_lines_again(
        folder, handler_in, monkeypatch, capsys):
    handler = handler_in(folder)
    write(handler, 1, 1)
    refusing = [True]
    _refusing(handler, monkeypatch, lambda text: refusing[0])

    write(handler, 2, 4)
    assert handler.not_written == 3 and not handler.full
    assert capsys.readouterr().err.count("--- Logging error ---") == 3

    refusing[0] = False
    write(handler, 5, 5)

    assert lines_of(folder / "cc.log") == [line(1), MAY_NOT_WRITTEN.format(3), line(5)]
    assert handler.not_written == 0


def test_lines_written_while_the_folder_is_gone_are_counted(folder, handler_in, monkeypatch):
    import shutil

    handler = handler_in(folder)
    write(handler, 1, 1)
    handler.stream.close()
    handler.stream = None
    shutil.rmtree(folder)
    monkeypatch.setattr(handler, "handleError", lambda record: None)
    write(handler, 2, 3)
    assert handler.not_written == 2

    folder.mkdir()
    write(handler, 4, 4)

    assert lines_of(folder / "cc.log") == [CERTAIN_NOT_WRITTEN_COUNT.format(2), line(4)]


def test_a_last_line_the_disk_refused_is_counted_and_written_with_the_next(folder, handler_in,
                                                                           monkeypatch):
    handler = handler_in(folder, files=2)
    write(handler, 1, 6)
    once = ["The log file is full"]
    _refusing(handler, monkeypatch, lambda text: once and once[0] in text and once.pop())
    monkeypatch.setattr(handler, "handleError", lambda record: None)

    write(handler, 7, 8)

    assert lines_of(folder / "cc.log") == [line(4), line(5), line(6), FULL.replace("3 files",
                                                                                   "2 files")]
    assert handler.full and handler.not_written == 2
    os.remove(folder / "cc-1.log")
    write(handler, 9, 9)
    assert lines_of(folder / "cc.log") == [MAY_NOT_WRITTEN.format(2), line(9)]


def test_a_count_line_the_disk_refused_is_counted_with_the_others(folder, handler_in,
                                                                  monkeypatch):
    handler = handler_in(folder, files=2)
    write(handler, 1, 8)
    os.remove(folder / "cc-1.log")
    once = ["not written"]
    _refusing(handler, monkeypatch, lambda text: once and once[0] in text and once.pop())
    monkeypatch.setattr(handler, "handleError", lambda record: None)

    write(handler, 9, 10)

    assert lines_of(folder / "cc.log") == [MAY_NOT_WRITTEN.format(3), line(10)]


def test_once_a_failure_is_said_lines_later_lost_to_a_full_log_are_said_as_such(
        folder, handler_in, monkeypatch):
    handler = handler_in(folder, files=2)
    write(handler, 1, 1)
    refusing = [True]
    _refusing(handler, monkeypatch, lambda text: refusing[0])
    monkeypatch.setattr(handler, "handleError", lambda record: None)
    write(handler, 2, 2)
    refusing[0] = False
    write(handler, 3, 9)
    assert handler.full and handler.not_written == 2

    os.remove(folder / "cc-1.log")
    write(handler, 10, 10)

    assert lines_of(folder / "cc.log") == [
        "2 lines were not written to a file while the log was full.", line(10)]


def test_a_line_past_the_limit_of_the_stack_is_counted_and_raises_nothing(folder, handler_in,
                                                                         monkeypatch):
    handler = handler_in(folder)
    refused = []
    monkeypatch.setattr(handler, "handleError", refused.append)

    class TooDeep(logging.Formatter):
        def format(self, record):
            raise RecursionError("maximum recursion depth exceeded")

    handler.setFormatter(TooDeep())
    handler.handle(record(line(1)))

    assert refused == [] and handler.not_written == 1


# -- what breaking the handler on purpose asked for ------------------------------------------------

def test_a_handler_whose_file_was_closed_opens_it_again_for_the_next_line(folder, handler_in):
    handler = handler_in(folder)
    write(handler, 1, 1)
    handler.stream.close()
    handler.stream = None

    write(handler, 2, 2)

    assert lines_of(folder / "cc.log") == [line(1), line(2)]


def test_a_first_line_longer_than_a_file_sets_no_empty_file_aside(folder, handler_in):
    handler = handler_in(folder)
    handler.handle(record("y" * 300))

    assert names(folder) == ["cc.log"]


def _two_lines_bytes() -> int:
    """A limit that two lines fill exactly: the first as it lies on the disk, the second as it
    is handed over."""
    return len(line(1)) + len(os.linesep) + len(line(2)) + 1


def test_a_line_that_fills_the_file_exactly_is_written_into_it(folder, handler_in):
    handler = handler_in(folder, file_bytes=_two_lines_bytes())
    write(handler, 1, 2)

    assert names(folder) == ["cc.log"]


def test_a_line_one_byte_too_long_goes_into_a_new_file(folder, handler_in):
    handler = handler_in(folder, file_bytes=_two_lines_bytes() - 1)
    write(handler, 1, 2)

    assert names(folder) == ["cc-1.log", "cc.log"]
    assert lines_of(folder / "cc.log") == [line(2)]


def test_a_number_of_two_digits_is_the_highest_there(folder, handler_in):
    (folder / "cc-12.log").write_text("twelfth\n", encoding="utf-8")
    (folder / "cc-9.log").write_text("ninth\n", encoding="utf-8")
    handler = handler_in(folder)
    write(handler, 1, 4)

    assert names(folder) == ["cc-12.log", "cc-13.log", "cc-9.log", "cc.log"]


def test_a_name_that_differs_where_the_log_s_name_has_a_dot_is_not_the_log_s(folder, made):
    for other in ("myxapp-5.log", "my.app-7xlog", "my.app.log.txt"):
        (folder / other).write_text("not of the log\n", encoding="utf-8")
    handler = log_files.KeptLogHandler(str(folder / "my.app.log"), LIMIT, 2, encoding="utf-8")
    made.append(handler)
    write(handler, 1, 6)

    assert "my.app-1.log" in names(folder)
    assert not handler.full


def test_the_size_of_a_file_is_said_in_mebibytes_of_1024_kibibytes():
    assert "1 files of 32 MiB are kept" in log_files.full_words(1, 32 * 1024 * 1024)
