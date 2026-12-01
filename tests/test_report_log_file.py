"""A report can hold the end of the file the app logs to: at most its last 512 KiB, put back
together into records, records under INFO left out and counted, the newest 300 kept. The app
says which file that is when it opens it. A file that is gone or cannot be read gives one
sentence and no path.

Every file here is one the test writes under its own folder, never the person's. The module's
ring and its log file are put back as they were, and so are the root logger's handlers.
"""

from __future__ import annotations

import errno
import logging
import logging.handlers
import os
import stat
import sys
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src import app
from src.core import diagnostics, log_files
from src.core.redaction import Known

NOW = datetime(2026, 11, 23, 14, 5, 9, tzinfo=timezone.utc)
HOST = Known(user_names=("robin",), homes=("C:\\Users\\robin",))
UNREAD = "## End of the log file\nThe log file could not be read.\n"


@pytest.fixture(autouse=True)
def own_state(monkeypatch):
    monkeypatch.setattr(diagnostics, "_RING", diagnostics.RingLogHandler())
    monkeypatch.setattr(diagnostics, "_LOG_FILE", None)


def record(number: int, level: str = "INFO", message: str = "", width: int = 0) -> str:
    """A line as the app's log file writes it, *width* long when *width* is given."""
    line = f"2026-11-23 10:00:00,{number % 1000:03d}  {level:<8}  cc.test  {message or number}"
    return line.ljust(width, ".") if width else line


def note(path) -> None:
    """Note *path* as the file the app logs to, written by a handler that writes nothing."""
    diagnostics.note_log_file(path, logging.Handler())


def write(path, lines: list[str], *, end: str = "\n") -> None:
    path.write_bytes("".join(line + end for line in lines).encode("utf-8"))


def end_of(path) -> str:
    note(path)
    return log_section(diagnostics.build_report("", facts={}, logs="log_file", known=HOST,
                                                now=NOW).text)


def log_section(text: str) -> str:
    return text.split("## End of the log file\n", 1)[1]


def test_of_a_file_of_two_mebibytes_only_the_last_half_mebibyte_is_read(tmp_path):
    # 20,972 lines of 100 bytes. The last 524,288 bytes begin 12 bytes into line 15,729, so
    # that line goes, and lines 15,730 to 20,971 are read: 5,242, the last three at INFO.
    lines = [record(n, "DEBUG", width=99) for n in range(20969)]
    lines += [record(n, "INFO", f"kept {n}", width=99) for n in range(20969, 20972)]
    path = tmp_path / "cc.log"
    write(path, lines)
    assert path.stat().st_size == 2_097_200

    section = end_of(path)
    assert section.startswith("Left out: 5239 lines below INFO.\n")
    assert [line.split("cc.test  ")[1][:10] for line in section.splitlines()[1:]] == [
        "kept 20969", "kept 20970", "kept 20971"]


def test_a_traceback_stays_with_its_record_and_goes_with_a_record_under_info(tmp_path):
    traceback = ["Traceback (most recent call last):", '  File "flash.py", line 3, in write',
                 "    port.write(data)", "  File \"serial.py\", line 9, in write",
                 "OSError: the port is gone"]
    path = tmp_path / "cc.log"
    write(path, [record(1, message="before"), record(2, "ERROR", "the flash failed"), *traceback,
                 record(3, "DEBUG", "retrying"), *traceback, record(4, message="after")],
          end="\r\n")

    section = end_of(path)
    assert section == "\n".join([
        "Left out: 6 lines below INFO.", record(1, message="before"),
        record(2, "ERROR", "the flash failed"), *traceback, record(4, message="after"), ""])


def test_a_date_inside_a_line_does_not_start_a_record(tmp_path):
    lines = [record(1, "ERROR", "the flash failed"), "Traceback (most recent call last):",
             "ValueError: no answer since 2026-11-23 10:00:00,000 DEBUG"]
    path = tmp_path / "cc.log"
    write(path, lines)
    assert end_of(path) == "\n".join(lines) + "\n"


def test_a_line_whose_start_was_not_read_goes_also_when_the_read_starts_at_its_first_letter(
        tmp_path):
    # Two bytes before the last half mebibyte: the read begins at the first letter of the first
    # record, and it cannot see that the byte before it ended a line.
    body = [record(0, message="first", width=1023)]
    body += [record(n, "DEBUG", width=1023) for n in range(1, 512)]
    path = tmp_path / "cc.log"
    path.write_bytes(b"a\n" + "".join(line + "\n" for line in body).encode("utf-8"))
    assert path.stat().st_size == 512 * 1024 + 2
    assert end_of(path) == "Left out: 511 lines below INFO.\n"


def test_only_debug_and_lower_are_left_out(tmp_path):
    # "Level 5" is the name logging gives a level that has none. Each of the two comes after a
    # record of the other side of INFO, so that one read as no level would go with it.
    path = tmp_path / "cc.log"
    levels = ["NOTSET", "INFO", "Level 5", "DEBUG", "Level 25", "WARNING", "ERROR", "CRITICAL"]
    write(path, [record(n, level, f"at {level}") for n, level in enumerate(levels)])

    section = end_of(path)
    assert section.splitlines() == ["Left out: 3 lines below INFO."] + [
        record(n, level, f"at {level}") for n, level in enumerate(levels) if n in (1, 4, 5, 6, 7)]


def test_a_line_whose_word_after_the_time_is_no_level_stays_with_the_record_above(tmp_path):
    path = tmp_path / "cc.log"
    output = "2026-11-23 10:00:00,000  Level 5x  output"
    write(path, [record(1, message="ran a tool"), output,
                 record(2, "DEBUG", "scan"), "2026-11-23 10:00:00,000  home-wifi  joined",
                 "Took 10:00:00,000  ERROR  in all", record(3, message="kept")])
    assert end_of(path) == "\n".join(["Left out: 3 lines below INFO.",
                                      record(1, message="ran a tool"), output,
                                      record(3, message="kept"), ""])


def test_what_follows_the_last_line_break_is_left_out(tmp_path):
    path = tmp_path / "cc.log"
    path.write_bytes(f"{record(1, message='whole')}\n{record(2, message='joined home-wif')}"
                     .encode("utf-8"))
    note(path)
    text = diagnostics.build_report("", facts={}, logs="log_file", now=NOW,
                                    known=Known(network_names=("home-wifi",))).text
    assert log_section(text) == record(1, message="whole") + "\n"


@pytest.mark.parametrize("cut", [b"\xc3", b"\xe2\x82"])
def test_a_letter_cut_at_the_end_leaves_the_file_readable(tmp_path, cut):
    path = tmp_path / "cc.log"
    path.write_bytes(f"{record(1, message='whole')}\n{record(2, message='café')}".encode("utf-8")
                     + b"\n" + record(3, message="caf").encode("utf-8") + cut)
    assert end_of(path) == f"{record(1, message='whole')}\n{record(2, message='café')}\n"


def test_a_line_is_ended_by_a_line_feed_only(tmp_path):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="joined psk=abc\x1cdefgh\x0b\x0c\x1d\x1e\x85   end"),
                 record(2, message="next")], end="\r\n")
    note(path)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert log_section(text) == "\n".join([record(1, message="joined psk=<secret>"),
                                           record(2, message="next"), ""])


def test_an_empty_file_says_nothing_was_logged(tmp_path):
    path = tmp_path / "cc.log"
    path.write_bytes(b"")
    assert end_of(path) == "Nothing was logged.\n"


REAL_OPEN = open


class Opened:
    """The log file as a report opens it, each call handed on, for a test to step in."""

    def __init__(self, *args, **kwargs) -> None:
        self.file = REAL_OPEN(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.file.close()

    def fileno(self):
        return self.file.fileno()

    def seek(self, *args):
        return self.file.seek(*args)

    def read(self, size=-1):
        return self.file.read(size)


def changed_once_its_end_is_measured(monkeypatch, change) -> None:
    class Changing(Opened):
        def seek(self, offset, whence=os.SEEK_SET):
            at = self.file.seek(offset, whence)
            if whence == os.SEEK_END:
                change()
            return at
    monkeypatch.setattr(diagnostics, "open", Changing, raising=False)


def test_what_a_file_grew_by_after_its_end_was_measured_is_not_read(tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="before")])

    def grow() -> None:
        with REAL_OPEN(path, "ab") as more:
            more.write((record(2, message="after") + "\n").encode("utf-8"))
    changed_once_its_end_is_measured(monkeypatch, grow)
    assert end_of(path) == record(1, message="before") + "\n"


def test_a_file_that_rolled_over_after_its_end_was_measured_gives_its_whole_lines(
        tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    write(path, [record(n, message=f"old {n}") for n in range(3)])

    def roll_over() -> None:
        path.write_bytes(f"{record(9, message='new')}\n{record(10, message='half wr')}"
                         .encode("utf-8"))
    changed_once_its_end_is_measured(monkeypatch, roll_over)
    assert end_of(path) == record(9, message="new") + "\n"


def test_a_cut_leaves_records_of_several_lines_whole_and_counts_them_whole(tmp_path):
    # 300 records of two lines are read whole; a note of 16,000 bytes puts the report over.
    path = tmp_path / "cc.log"
    lines = []
    for number in range(300):
        lines += [record(number, "ERROR", f"failed {number:03d}"),
                  f"  detail {number:03d} " + "x" * 1650 + " password=hunter2"]
    write(path, lines)
    assert path.stat().st_size <= 512 * 1024
    note(path)
    made = diagnostics.build_report("\U0001d11e" * 4000, facts={}, logs="log_file", known=HOST,
                                    now=NOW)

    first, *kept = log_section(made.text).splitlines()
    assert 0 < len(kept) < 600 and len(kept) % 2 == 0
    cut = 300 - len(kept) // 2
    assert first == f"The oldest {cut} records were left out to keep the report under 512 KiB."
    assert kept == [line.replace("password=hunter2", "password=<secret>")
                    for line in lines[2 * cut:]]
    assert made.removed == {"secret": 300 - cut} and made.size <= 512 * 1024


def test_one_line_under_info_is_said_as_one(tmp_path):
    path = tmp_path / "cc.log"
    write(path, [record(1, "DEBUG"), record(2, message="kept")])
    assert end_of(path) == "Left out: 1 line below INFO.\n" + record(2, message="kept") + "\n"


def test_with_nothing_under_info_no_line_says_any_was_left_out(tmp_path):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="only this")])
    assert end_of(path) == record(1, message="only this") + "\n"


def test_lines_before_the_first_record_read_belong_to_a_record_that_was_not(tmp_path):
    path = tmp_path / "cc.log"
    write(path, ["    port.write(data)", "OSError: the port is gone", record(1, message="first")])
    assert end_of(path) == record(1, message="first") + "\n"


def test_the_newest_three_hundred_records_of_the_file_are_kept(tmp_path):
    path = tmp_path / "cc.log"
    write(path, [record(n, message=f"record {n:03d}") for n in range(400)])
    section = end_of(path)
    assert section.splitlines() == [record(n, message=f"record {n:03d}") for n in range(100, 400)]


def test_a_record_with_its_lines_below_counts_once_among_the_newest_three_hundred(tmp_path):
    path = tmp_path / "cc.log"
    lines = []
    for number in range(300):
        lines += [record(number, "ERROR", f"failed {number:03d}"), f"  detail of {number:03d}"]
    write(path, lines)
    assert end_of(path).splitlines() == lines


def test_a_file_of_exactly_half_a_mebibyte_is_read_from_its_first_line(tmp_path):
    path = tmp_path / "cc.log"
    lines = [record(0, message="the first record", width=1023)]
    lines += [record(n, "DEBUG", width=1023) for n in range(1, 512)]
    write(path, lines)
    assert path.stat().st_size == 512 * 1024
    assert end_of(path).splitlines()[1] == record(0, message="the first record", width=1023)


def test_a_read_that_starts_inside_a_letter_of_two_bytes_is_read(tmp_path):
    tail = "".join(record(n, message=f"tail {n}") + "\n" for n in range(5)).encode("utf-8")
    rest = 512 * 1024 + 1 - len(tail) - 1
    path = tmp_path / "cc.log"
    path.write_bytes(("é" * (rest // 2) + "x" * (rest % 2) + "\n").encode("utf-8") + tail)
    assert path.stat().st_size == 512 * 1024 + 1

    assert end_of(path).splitlines() == [record(n, message=f"tail {n}") for n in range(5)]


def test_a_section_cut_to_the_limit_says_so_before_what_was_under_info(tmp_path):
    # The file is read whole, and the note of 8,000 bytes puts the report over.
    path = tmp_path / "cc.log"
    write(path, [record(n, message=f"kept {n:03d}", width=1740) for n in range(300)]
          + [record(300, "DEBUG"), record(301, "DEBUG")])
    assert path.stat().st_size <= 512 * 1024
    note(path)
    made = diagnostics.build_report("é" * 4000, facts={}, logs="log_file", known=HOST, now=NOW)
    first, second, *kept = log_section(made.text).splitlines()
    assert 0 < len(kept) < 300
    cut = 300 - len(kept)
    assert first == f"The oldest {cut} records were left out to keep the report under 512 KiB."
    assert second == "Left out: 2 lines below INFO."
    assert kept == [record(n, message=f"kept {n:03d}", width=1740) for n in range(cut, 300)]
    assert made.size <= 512 * 1024


def test_the_end_of_the_file_goes_through_the_one_pass_with_the_note_and_its_sentence_stands(
        tmp_path):
    # COM7 comes first in the file and COM3 first in the note: one table of ports gives COM3 the
    # first mark wherever it is.
    path = tmp_path / "cc.log"
    write(path, [record(1, "DEBUG", "probing"),
                 record(2, message="opened COM7, then \x1b[33mCOM3\x1b[0m"),
                 record(3, message="joined with password=hunter2"),
                 record(4, message="robin saved C:\\Users\\robin\\x.bin")])
    note(path)
    known = Known(user_names=("robin",), homes=("C:\\Users\\robin",), network_names=("below",))
    made = diagnostics.build_report("It broke on COM3.", facts={}, logs="log_file", known=known,
                                    now=NOW)

    assert "## What happened\nIt broke on <port-1>.\n" in made.text
    assert log_section(made.text).splitlines() == [
        "Left out: 1 line below INFO.",
        record(2, message="opened <port-2>, then <port-1>"),
        record(3, message="joined with password=<secret>"),
        record(4, message="<user> saved ~\\x.bin")]
    assert made.removed == {"secret": 1, "user": 1, "home": 1, "port": 3}
    assert made.text.splitlines()[3] == (
        "Taken out before you saw it: 1 secret, 1 user name, 1 path in your home folder, "
        "3 port names.")
    assert "\x1b" not in made.text


def test_a_file_that_is_gone_says_so_and_names_no_path(tmp_path):
    path = tmp_path / "robin-was-here" / "cc.log"
    note(path)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=Known(), now=NOW).text
    assert text.endswith(UNREAD)
    assert "robin-was-here" not in text and str(tmp_path) not in text


NOT_PLAIN = "## End of the log file\nThe log file is not a plain file, so it was not read.\n"


class Watched(logging.Handler):
    """A handler that says whether a report held it."""

    held = False

    def acquire(self):
        self.held = True
        super().acquire()


def never_opened(*_args, **_kwargs):
    raise AssertionError("the log file was opened")


def found(mode, attributes=0, tag=0):
    """What the system says of a path: its *mode*, and on Windows its *attributes* and the tag
    of a reparse point. It holds them on every system, so that each case runs on each."""
    return SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag)


def asked_of(monkeypatch, path, answer, attributes=0, tag=0) -> list:
    """Stand in for os.lstat of *path*: it gives *answer*, a mode or an error to raise, with
    *attributes* and *tag*, and says each time it was asked. os.stat of *path*, which follows a
    link, fails the test. Every other path is asked of the system."""
    asked = []
    real_lstat, real_stat = os.lstat, os.stat

    def lstat(name, *args, **kwargs):
        if os.fspath(name) != str(path):
            return real_lstat(name, *args, **kwargs)
        asked.append(name)
        if isinstance(answer, BaseException):
            raise answer
        return found(answer, attributes, tag)

    def followed(name, *args, **kwargs):
        if os.fspath(name) == str(path):
            raise AssertionError("a link at the log file's path was followed")
        return real_stat(name, *args, **kwargs)
    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "stat", followed)
    return asked


def of_the_log_file(monkeypatch, path, known=HOST) -> str:
    """The report of the log file noted as *path*, which the report must neither open nor hold
    the handler of."""
    handler = Watched()
    monkeypatch.setattr(diagnostics, "_LOG_FILE", (path, handler))
    monkeypatch.setattr(diagnostics, "open", never_opened, raising=False)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=known, now=NOW).text
    assert not handler.held
    return text


DEVICE = ("## End of the log file\nThe log file has a name that Windows can take for a device, so "
          "it was not read.\n")


@pytest.mark.parametrize("name", ["COM3", "com3.log", "NUL", "nul.txt", "CONOUT$", "CONIN$",
                                  "LPT1", "COM¹", "COM0", "AUX .log", "COM3.", "COM3 ", "COM3:",
                                  "NUL:stream", "com3.txt:x", "aux:"])
def test_a_name_windows_takes_for_a_device_is_not_read_and_nothing_is_asked_of_it(
        tmp_path, monkeypatch, name):
    # On Linux and macOS, and on Windows 11 with an ending, such a name can be a plain file. The
    # report does not ask, and says only what it knows: what Windows can take the name for.
    path = os.path.join(str(tmp_path), name)
    asked = asked_of(monkeypatch, path, AssertionError("the system was asked"))
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(DEVICE)
    assert asked == [] and str(tmp_path) not in text


@pytest.mark.parametrize("name", ["cc.log:hidden", "com3x.log", "nul-and-void.log"])
def test_a_name_that_is_no_device_s_is_asked_of_the_system(tmp_path, monkeypatch, name):
    path = os.path.join(str(tmp_path), name)
    asked = asked_of(monkeypatch, path, stat.S_IFDIR | 0o755)
    assert of_the_log_file(monkeypatch, path).endswith(NOT_PLAIN) and asked == [path]


@pytest.mark.parametrize("path", ["\\\\.\\COM3", "//./COM3", "\\\\.\\pipe\\cc-log",
                                  "\\\\?\\GLOBALROOT\\Device\\Serial0", "\\\\?\\COM3",
                                  "\\??\\COM3", "\\??\\GLOBALROOT\\Device\\Serial0",
                                  "/??/C:/logs/cc.log"])
def test_a_path_in_windows_space_of_devices_is_not_read_and_nothing_is_asked_of_it(
        monkeypatch, path):
    asked = asked_of(monkeypatch, path, AssertionError("the system was asked"))
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(DEVICE)
    assert asked == [] and "pipe" not in text and "Serial0" not in text


ELSEWHERE = "## End of the log file\nThe log file is on a network path, so it was not read.\n"


def no_network(*_args, **_kwargs):
    raise AssertionError("the network was asked")


@pytest.mark.skipif(os.name != "nt", reason="two slashes and a host name another computer on "
                                            "Windows alone")
@pytest.mark.parametrize("path", ["\\\\server\\share\\cc.log", "//server/share/cc.log",
                                  "\\\\192.168.1.40\\logs\\cc.log",
                                  "\\\\?\\UNC\\server\\share\\cc.log", "//?/unc/nas/cc.log",
                                  "\\\\server\\share\\COM3"])
def test_a_log_file_on_another_computer_is_not_read_and_nothing_is_asked_of_the_network(
        monkeypatch, path):
    # A host that is gone can keep a question about the file waiting, and with the handler held
    # every thread that logs would wait with it.
    monkeypatch.setattr("socket.getaddrinfo", no_network)
    asked = asked_of(monkeypatch, path, AssertionError("the system was asked"))
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(ELSEWHERE)
    assert asked == [] and "server" not in text and "192.168" not in text


@pytest.mark.skipif(os.name == "nt",
                    reason="on Windows two slashes and a host are another computer")
def test_on_linux_and_macos_a_path_that_begins_with_two_slashes_is_asked_of_the_system(
        monkeypatch):
    path = "//server/share/cc.log"
    asked = asked_of(monkeypatch, path, stat.S_IFDIR | 0o755)
    assert of_the_log_file(monkeypatch, path).endswith(NOT_PLAIN) and asked == [path]


@pytest.mark.parametrize("path", ["\\\\localhost\\C$\\cc.log", "\\\\127.0.0.1\\c$\\logs\\cc.log",
                                  "\\\\wsl.localhost\\Ubuntu\\home\\robin\\cc.log",
                                  "\\\\wsl$\\Ubuntu\\cc.log"])
def test_a_share_of_this_computer_is_said_to_be_on_a_network_path_and_not_elsewhere(
        monkeypatch, path):
    # Windows reaches these through its network, so they are not read, but they are here.
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "nt")
        said = diagnostics._by_name(path)
    assert said == "The log file is on a network path, so it was not read."


@pytest.mark.parametrize("path", ["\\\\\\server\\share\\cc.log", "\\/\\server/share/cc.log",
                                  "\\\\\\\\server\\share\\cc.log", "///server/share/cc.log",
                                  "//\\?\\C:\\logs\\cc.log", "\\\\\\.\\COM3"])
def test_on_windows_a_path_that_begins_with_three_separators_or_more_is_a_network_path(
        monkeypatch, path):
    # Windows reads two separators or more at the start, of either kind, as a network path,
    # its device paths aside, and hands it to the network with no host named.
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "nt")
        patched.setattr(os, "lstat", no_network)
        patched.setattr("socket.getaddrinfo", no_network)
        patched.setattr(diagnostics, "open", never_opened, raising=False)
        said = diagnostics._by_name(path)
    assert said == "The log file is on a network path, so it was not read."


@pytest.mark.parametrize("path, said", [
    ("//server/share/cc.log", None),
    ("\\\\?\\UNC\\server\\share\\cc.log", DEVICE.splitlines()[1]),
])
def test_the_name_alone_says_on_linux_and_macos_only_what_two_slashes_are_there(
        monkeypatch, path, said):
    # Runs on every system, so that Windows, where the test above is skipped, holds it too.
    # The name is put back before anything else of the test runs: pathlib reads it.
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "posix")
        found = diagnostics._by_name(path)
    assert found == said


@pytest.mark.parametrize("path", ["C:\\logs\\\\nested\\cc.log", "C:/logs//./cc.log"])
def test_two_slashes_inside_a_path_on_a_drive_say_nothing_by_the_name(monkeypatch, path):
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "nt")
        said = diagnostics._by_name(path)
    assert said is None


@pytest.mark.skipif(os.name != "nt", reason="two slashes and a host name another computer on "
                                            "Windows alone")
@pytest.mark.parametrize("path, said", [
    ("\\/server/share/cc.log", ELSEWHERE), ("/\\server\\share\\cc.log", ELSEWHERE),
    ("//server\\share/cc.log", ELSEWHERE), ("\\\\?\\UNC/server/share/cc.log", ELSEWHERE),
    ("///server/share/cc.log", ELSEWHERE), ("\\\\\\\\server\\share\\cc.log", ELSEWHERE),
    ("/\\.\\COM3", DEVICE), ("\\/./COM3", DEVICE), ("\\\\?\\GLOBALROOT/Device/Serial0", DEVICE),
])
def test_a_path_of_mixed_slashes_as_the_app_notes_it_is_not_read_and_nothing_is_asked(
        monkeypatch, path, said):
    monkeypatch.setattr("socket.getaddrinfo", no_network)
    diagnostics.note_log_file(path, Watched())
    noted, handler = diagnostics._LOG_FILE
    asked = asked_of(monkeypatch, noted, AssertionError("the system was asked"))
    monkeypatch.setattr(diagnostics, "open", never_opened, raising=False)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(said) and asked == [] and not handler.held


@pytest.mark.skipif(os.name != "nt", reason="the name of a device is a path of its own on Windows")
def test_a_device_named_alone_is_noted_in_windows_space_of_devices_and_not_read(monkeypatch):
    diagnostics.note_log_file("COM3", Watched())
    noted, handler = diagnostics._LOG_FILE
    asked = asked_of(monkeypatch, noted, AssertionError("the system was asked"))
    monkeypatch.setattr(diagnostics, "open", never_opened, raising=False)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(DEVICE) and asked == [] and not handler.held


@pytest.mark.parametrize("drive", [str.upper, str.lower])
def test_a_drive_s_path_written_in_windows_space_of_devices_is_read(tmp_path, monkeypatch, drive):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="found")])
    written = drive(str(path)[0]) + str(path)[1:]
    noted = "\\\\?\\" + written if os.name == "nt" else str(path)
    monkeypatch.setattr(diagnostics, "_LOG_FILE", (noted, logging.Handler()))
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert log_section(text) == record(1, message="found") + "\n"


@pytest.mark.parametrize("mode", [stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR, stat.S_IFBLK,
                                  stat.S_IFSOCK])
def test_a_path_that_is_no_plain_file_is_asked_once_and_not_read(tmp_path, monkeypatch, mode):
    path = str(tmp_path / "cc.log")
    asked = asked_of(monkeypatch, path, mode | 0o644)
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(NOT_PLAIN)
    assert asked == [path] and str(tmp_path) not in text


@pytest.mark.parametrize("error", [FileNotFoundError(2, "gone"), PermissionError(13, "denied")])
def test_a_path_that_cannot_be_asked_could_not_be_read_and_nothing_is_held(
        tmp_path, monkeypatch, error):
    path = str(tmp_path / "cc.log")
    asked = asked_of(monkeypatch, path, error)
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(UNREAD) and asked == [path]


LINK = "## End of the log file\nThe log file is a link, so it was not read.\n"


REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT
#: Reparse tags of winnt.h: a symbolic link and a junction stand for another name.
SYMLINK, MOUNT_POINT = 0xA000000C, 0xA0000003


@pytest.mark.parametrize("mode, attributes, tag", [
    (stat.S_IFLNK, 0, 0),
    (stat.S_IFLNK, REPARSE, SYMLINK),
    (stat.S_IFREG, REPARSE, SYMLINK),
    (stat.S_IFDIR, REPARSE, MOUNT_POINT),
    (stat.S_IFREG, REPARSE, 0xA0000019),
])
def test_a_link_at_the_path_is_not_followed_and_nothing_is_opened(
        tmp_path, monkeypatch, mode, attributes, tag):
    # A symbolic link, and on Windows a junction or any reparse point that stands for another
    # name: to follow one to a serial port would open the port.
    path = str(tmp_path / "cc.log")
    asked = asked_of(monkeypatch, path, mode | 0o777, attributes, tag)
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(LINK)
    assert asked == [path] and str(tmp_path) not in text


KEPT = ("## End of the log file\nThe log file is kept by another program, such as a folder that "
        "syncs, so it was not read.\n")


@pytest.mark.parametrize("tag", [0x9000001A, 0x9000601A, 0x80000017, 0x80000013, 0x80000021,
                                 0x80000023, 0x8000001B, 0])
def test_a_file_another_program_keeps_is_not_called_a_link_and_is_not_opened(
        tmp_path, monkeypatch, tag):
    # A file of a folder that syncs, one the system keeps compressed or shared with its
    # duplicates, and one whose tag the system did not give: to read one can fetch it from
    # another computer.
    path = str(tmp_path / "cc.log")
    asked = asked_of(monkeypatch, path, stat.S_IFREG | 0o644, REPARSE, tag)
    text = of_the_log_file(monkeypatch, path)
    assert text.endswith(KEPT)
    assert asked == [path] and str(tmp_path) not in text


def made_link(tmp_path):
    """A link the test makes to a folder of its own: a junction on Windows, which needs no
    right of an administrator, and a symbolic link elsewhere."""
    target, link = tmp_path / "target", tmp_path / "cc.log"
    target.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link)
    return str(link)


def test_a_link_the_system_made_is_said_to_be_a_link_and_is_not_opened(tmp_path, monkeypatch):
    text = of_the_log_file(monkeypatch, made_link(tmp_path))
    assert text.endswith(LINK)


def swapped_once_asked(monkeypatch, path, mode, attributes=0) -> list:
    """The log file at *path* is a plain file when it is asked about, and the file the report
    then opens says it is *mode* with *attributes*: something else was put in its place."""
    asked_of(monkeypatch, path, stat.S_IFREG | 0o644, 0)
    opened, real_opened, real_fstat = [], diagnostics._opened, os.fstat

    def opening(name, flags):
        opened.append(real_opened(name, flags))
        return opened[-1]

    def fstat(descriptor):
        return found(mode, attributes) if opened and descriptor == opened[-1] else real_fstat(
            descriptor)
    monkeypatch.setattr(diagnostics, "_opened", opening)
    monkeypatch.setattr(os, "fstat", fstat)
    return opened


@pytest.mark.parametrize("mode, attributes, said", [
    (stat.S_IFIFO, 0, NOT_PLAIN),
    (stat.S_IFCHR, 0, NOT_PLAIN),
    # Windows gives no reparse tag of a file that is open: nothing says it stands for a name.
    (stat.S_IFREG, REPARSE, KEPT),
    (stat.S_IFLNK, 0, LINK),
])
def test_what_was_put_in_the_file_s_place_after_it_was_asked_is_not_read(
        tmp_path, monkeypatch, mode, attributes, said):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="swapped")])
    handler = Watched()
    opened = swapped_once_asked(monkeypatch, str(path), mode, attributes)
    files = files_opened(monkeypatch)
    monkeypatch.setattr(diagnostics, "_LOG_FILE", (str(path), handler))
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(said) and "swapped" not in text
    assert len(opened) == 1 and free_to_another_thread(handler)
    # On Windows a file left open would hold the log file against its rollover.
    assert [file.closed for file in files] == [True]


def test_on_linux_and_macos_a_link_is_not_followed_a_pipe_not_waited_on_and_no_terminal_taken(
        monkeypatch):
    for name, bit in [("O_NOFOLLOW", 0x100), ("O_NONBLOCK", 0x200), ("O_NOCTTY", 0x400)]:
        monkeypatch.setattr(os, name, bit, raising=False)
    asked = []
    monkeypatch.setattr(os, "open", lambda name, flags: asked.append((name, flags)) or 7)
    assert diagnostics._opened_on_posix("/home/robin/cc.log", os.O_RDONLY) == 7
    assert asked == [("/home/robin/cc.log", os.O_RDONLY | 0x100 | 0x200 | 0x400)]


@pytest.mark.skipif(os.name != "nt", reason="CreateFileW is Windows' own")
def test_on_windows_a_link_is_opened_itself_and_never_followed(tmp_path, monkeypatch):
    import _winapi
    path = tmp_path / "cc.log"
    write(path, [record(1, message="read")])
    asked, real = [], _winapi.CreateFile

    def create(*args):
        asked.append(args)
        return real(*args)
    monkeypatch.setattr(_winapi, "CreateFile", create)
    with open(str(path), "rb", opener=diagnostics._opened_on_windows) as file:
        assert file.read() == (record(1, message="read") + "\n").encode("utf-8")
    (name, access, share, _security, disposition, flags, _template), = asked
    assert (name, access, disposition) == (str(path), _winapi.GENERIC_READ, _winapi.OPEN_EXISTING)
    # FILE_FLAG_OPEN_REPARSE_POINT, and every other program may read, write and delete meanwhile.
    assert (flags, share) == (0x00200000, 0x7)


def files_opened(monkeypatch) -> list:
    """Each file the report opens, as it was opened."""
    files = []

    def opening(*args, **kwargs):
        files.append(open(*args, **kwargs))
        return files[-1]
    monkeypatch.setattr(diagnostics, "open", opening, raising=False)
    return files


HANDLE = 77


def windows_stood_in(monkeypatch, *, created=HANDLE, made=None) -> list:
    """Stand in for Windows' ``_winapi`` and ``msvcrt``, so that the report opens the log file
    the Windows way on any system: ``CreateFile`` gives *created* or raises it, and
    ``open_osfhandle`` gives what *made* makes of the handle or raises it. Each call is noted."""
    calls = []

    def create(*args):
        calls.append(("CreateFile", *args))
        if isinstance(created, BaseException):
            raise created
        return created

    def descriptor_of(handle, flags):
        calls.append(("open_osfhandle", handle, flags))
        if isinstance(made, BaseException):
            raise made
        return made(handle)
    monkeypatch.setitem(sys.modules, "_winapi", SimpleNamespace(
        CreateFile=create, GENERIC_READ="read", OPEN_EXISTING="existing",
        CloseHandle=lambda handle: calls.append(("CloseHandle", handle))))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=descriptor_of))
    monkeypatch.setattr(diagnostics, "_opened", diagnostics._opened_on_windows)
    return calls


def test_a_handle_no_descriptor_could_be_made_of_is_closed_and_the_file_could_not_be_read(
        tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="unread")])
    calls = windows_stood_in(monkeypatch, made=OSError(errno.EMFILE, "too many open files"))
    handler = Watched()
    monkeypatch.setattr(diagnostics, "_LOG_FILE", (str(path), handler))
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(UNREAD)
    assert [call for call in calls if call[0] == "CloseHandle"] == [("CloseHandle", HANDLE)]
    assert free_to_another_thread(handler)


def test_no_handle_is_closed_when_none_was_made(tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="unread")])
    calls = windows_stood_in(monkeypatch, created=FileNotFoundError(2, "gone"))
    note(path)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(UNREAD) and [call[0] for call in calls] == ["CreateFile"]


def test_a_handle_the_file_was_made_of_is_the_file_s_and_is_closed_with_it(tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    write(path, [record(1, message="read")])
    calls = windows_stood_in(monkeypatch, made=lambda _handle: os.open(
        path, os.O_RDONLY | getattr(os, "O_BINARY", 0)))
    files = files_opened(monkeypatch)
    note(path)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert log_section(text) == record(1, message="read") + "\n"
    # Read only, of a file that is there, opened itself, and every other program may read,
    # write and delete it meanwhile.
    assert calls == [("CreateFile", str(path), "read", 0x7, 0, "existing", 0x00200000, 0),
                     ("open_osfhandle", HANDLE, os.O_RDONLY)]
    assert [file.closed for file in files] == [True]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipe on this system")
def test_a_named_pipe_is_not_opened_and_the_report_is_made(tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    os.mkfifo(path)
    text = of_the_log_file(monkeypatch, str(path))
    assert text.endswith(NOT_PLAIN)


def test_a_file_that_cannot_be_decoded_says_so(tmp_path):
    path = tmp_path / "cc.log"
    path.write_bytes(record(1).encode("utf-8") + b" \xff\xfe\n")
    note(path)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(UNREAD)


def test_a_folder_in_the_place_of_the_file_is_no_plain_file(tmp_path):
    note(tmp_path)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(NOT_PLAIN)


def test_with_no_file_noted_the_log_file_could_not_be_read():
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(UNREAD)


def test_a_file_named_from_the_folder_the_app_started_in_is_found_from_any_other(
        tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    write(tmp_path / "logs" / "cc.log", [record(1, message="found")])
    monkeypatch.chdir(tmp_path)
    note("logs/cc.log")
    monkeypatch.chdir(tmp_path / "logs")
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert log_section(text) == record(1, message="found") + "\n"


@pytest.fixture
def root_logger():
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    yield root
    for handler in list(root.handlers):
        if handler not in saved_handlers:
            root.removeHandler(handler)
            handler.close()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def test_the_app_notes_the_file_it_logs_to_and_a_report_reads_it(root_logger, tmp_path):
    target = tmp_path / "logs" / "cyber-controller.log"
    handler = app._setup_logging("INFO", str(target))
    noted, writer = diagnostics._LOG_FILE
    assert os.path.samefile(noted, target) and writer is handler

    logging.getLogger("cc.test").info("the board answered")
    handler.flush()
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert log_section(text).rstrip("\n").endswith("cc.test  the board answered")


def test_a_file_the_app_could_not_open_is_not_noted(root_logger, tmp_path):
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="ascii")
    assert app._setup_logging("INFO", str(blocker / "cc.log")) is None
    assert diagnostics._LOG_FILE is None


class Writer(logging.handlers.RotatingFileHandler):
    """The app's kind of file handler, which says when a record asks to be written and whether
    the end of the file was still being read when it was."""

    def __init__(self, path, reading: threading.Event) -> None:
        super().__init__(path, maxBytes=2000, backupCount=3, encoding="utf-8")
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"))
        self.asked = threading.Event()
        self.during_the_read: list[bool] = []
        self._reading = reading

    def handle(self, record):
        self.asked.set()
        return super().handle(record)

    def emit(self, record):
        self.during_the_read.append(self._reading.is_set())
        super().emit(record)


def free_to_another_thread(handler: logging.Handler) -> bool:
    """Whether another thread could take *handler* now. It does not wait."""
    took = []

    def take() -> None:
        took.append(handler.lock.acquire(blocking=False))
        if took[0]:
            handler.lock.release()
    other = threading.Thread(target=take)
    other.start()
    other.join()
    return took[0]


def test_a_line_logged_while_the_end_is_read_is_written_after_the_read_and_kept(
        tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    reading = threading.Event()
    handler = Writer(path, reading)
    logger = logging.getLogger("cc.test.reading")
    logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(logging.INFO)
    # About 120 bytes a line, so 16 to a file: the first 20 roll over once, the other 30 twice.
    lines = [f"line {number:03d} " + "x" * 60 for number in range(50)]
    for line in lines[:20]:
        logger.info(line)
    handler.asked.clear()
    diagnostics.note_log_file(path, handler)

    held = []
    meanwhile = threading.Thread(target=lambda: [logger.info(line) for line in lines[20:]])

    class Read(Opened):
        """The file as the report reads it: while it is read, another thread logs lines that
        roll the file over."""

        def __enter__(self):
            reading.set()
            return self

        def __exit__(self, *exc) -> None:
            self.file.close()
            reading.clear()

        def read(self, size=-1):
            held.append(not free_to_another_thread(handler))
            meanwhile.start()
            handler.asked.wait()
            return self.file.read(size)

    monkeypatch.setattr(diagnostics, "open", Read, raising=False)
    try:
        section = log_section(diagnostics.build_report(
            "", facts={}, logs="log_file", known=Known(), now=NOW).text)
        # The report keeps no hold of the handler: a release here has nothing to let go. Were
        # one hold kept, the release lets it go, and the thread that logs is not left waiting.
        with pytest.raises(RuntimeError):
            handler.lock.release()
        meanwhile.join()
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
        logger.setLevel(logging.NOTSET)
        handler.close()

    assert held == [True]
    assert handler.during_the_read[20:] == [False] * 30
    assert "line 019" in section and "line 020" not in section
    written = "".join(file.read_text(encoding="utf-8") for file in tmp_path.iterdir())
    assert [line for line in lines if line not in written] == []
    assert free_to_another_thread(handler)


@pytest.mark.parametrize("error", [PermissionError(13, "denied"), FileNotFoundError(2, "gone"),
                                   OSError(32, "in use")])
def test_a_plain_file_that_cannot_be_opened_could_not_be_read_and_its_handler_is_let_go(
        tmp_path, monkeypatch, error):
    # Asked, it was a plain file; opened, the system refused: no right to it, gone since, or
    # held by another program.
    path = str(tmp_path / "cc.log")
    asked_of(monkeypatch, path, stat.S_IFREG | 0o644)

    def refused(_name, _flags):
        raise error
    monkeypatch.setattr(diagnostics, "_opened", refused)
    handler = Watched()
    monkeypatch.setattr(diagnostics, "_LOG_FILE", (path, handler))
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(UNREAD) and str(tmp_path) not in text
    assert handler.held and free_to_another_thread(handler)


def test_the_handler_is_let_go_when_the_file_could_not_be_read(tmp_path):
    handler = logging.Handler()
    diagnostics.note_log_file(tmp_path / "gone.log", handler)
    text = diagnostics.build_report("", facts={}, logs="log_file", known=HOST, now=NOW).text
    assert text.endswith(UNREAD)
    assert free_to_another_thread(handler)


class KeptWriter(log_files.KeptLogHandler):
    """The app's own file handler, with files of 600 bytes, which says when a record asks to be
    written and whether the end of the file was still being read when it was."""

    def __init__(self, path, reading: threading.Event) -> None:
        super().__init__(str(path), 600, 5, encoding="utf-8")
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"))
        self.asked = threading.Event()
        self.during_the_read: list[bool] = []
        self._reading = reading

    def handle(self, record):
        self.asked.set()
        return super().handle(record)

    def emit(self, record):
        self.during_the_read.append(self._reading.is_set())
        super().emit(record)


def test_a_line_that_fills_the_apps_log_file_while_its_end_is_read_waits_and_no_file_is_lost(
        tmp_path, monkeypatch):
    path = tmp_path / "cc.log"
    reading = threading.Event()
    handler = KeptWriter(path, reading)
    logger = logging.getLogger("cc.test.reading.kept")
    logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(logging.INFO)
    # About 128 bytes a line, so four to a file: the first eight fill two files, and the current
    # one has no room for the ninth, which sets it aside inside emit.
    lines = [f"line {number:03d} " + "x" * 60 for number in range(9)]
    for line in lines[:8]:
        logger.info(line)
    before = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
    handler.asked.clear()
    diagnostics.note_log_file(path, handler)

    held = []
    meanwhile = threading.Thread(target=logger.info, args=(lines[8],))

    class Read(Opened):
        """The file as the report reads it: while it is read, another thread logs the line that
        fills it."""

        def __enter__(self):
            reading.set()
            return self

        def __exit__(self, *exc) -> None:
            self.file.close()
            reading.clear()

        def read(self, size=-1):
            held.append(not free_to_another_thread(handler))
            meanwhile.start()
            handler.asked.wait()
            return self.file.read(size)

    monkeypatch.setattr(diagnostics, "open", Read, raising=False)
    try:
        section = log_section(diagnostics.build_report(
            "", facts={}, logs="log_file", known=Known(), now=NOW).text)
        # Were one hold kept, the release lets it go, and the thread that logs is not left waiting.
        with pytest.raises(RuntimeError):
            handler.lock.release()
        meanwhile.join()
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
        logger.setLevel(logging.NOTSET)
        handler.close()

    assert held == [True]
    assert handler.during_the_read == [False] * 9
    assert "line 007" in section and "line 008" not in section
    after = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
    assert sorted(before) == ["cc-1.log", "cc.log"]
    assert sorted(after) == ["cc-1.log", "cc-2.log", "cc.log"]
    assert after["cc-1.log"] == before["cc-1.log"] and after["cc-2.log"] == before["cc.log"]
    newest = after["cc.log"].decode("utf-8").splitlines()
    assert len(newest) == 1 and newest[0].endswith(lines[8])
    written = b"".join(after.values()).decode("utf-8")
    assert [line for line in lines if line not in written] == []
    assert (handler.not_written, handler.full) == (0, False)
    assert free_to_another_thread(handler)
