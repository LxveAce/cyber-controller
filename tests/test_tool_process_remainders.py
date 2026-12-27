"""When the parent exits, its last reader can still be working."""
import os
import threading

import pytest

from src.core import tool_process
from src.core.diagnostics import LogLineFormatter
from src.core.firmware import toolrun
from src.core.firmware.backend import Commit, Stages, Verdict, by_exit_code
from src.core.firmware.outcome import Failed, Unknown, Written
from src.core.firmware.pipeline import _conclude
from src.core.firmware.toolrun import Ended, NotStarted
from tests.test_firmware_toolrun import SEND, STAGES, Work, by_write, child, ended

_READER = """
import sys, time
from pathlib import Path
marker = Path(sys.argv[1])
marker.write_text('part')
time.sleep(float(sys.argv[2]))
marker.write_text('done')
"""
_PARENT = """
import subprocess, sys, time
from pathlib import Path
script, marker, mode, line, code = sys.argv[1:]
stream = sys.stdout if mode == 'inherited' else subprocess.DEVNULL
pause = {'wait': '.01', 'brief': '.08'}.get(mode, '5')
reader = subprocess.Popen([sys.executable, '-c', script, marker, pause],
                          stdout=stream, stderr=stream)
until = time.monotonic() + 10
while not Path(marker).exists() and time.monotonic() < until:
    time.sleep(.01)
if mode == 'wait':
    reader.wait(timeout=10)
sys.stdout.write(line)
sys.exit(int(code))
"""


@pytest.mark.parametrize("mode,line,code,expected", [
    ("closed", "Writing\n", 0, Failed),
    ("closed", "Stop\n", 2, Unknown),
    ("closed", "", 0, Unknown),
    ("inherited", "Writing\n", 0, Failed),
    ("wait", "Writing\n", 0, Written),
    ("brief", "Writing\n", 0, Written),
    ("closed", "Writing\nDone\n", 0, Written),
    ("closed", "Writing\nDone", 0, Failed),
    ("inherited", "Writing\nDone\n", 0, Written),
])
def test_a_parent_cannot_finish_the_write_of_a_program_the_app_stopped(
        mode, line, code, expected, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_process, "LEFT_OPEN", .2)
    marker = tmp_path / "progress"
    shown = []
    end = by_write(child(_PARENT, _READER, marker, mode, line, code), shown.append)
    finished = mode in ("wait", "brief")
    assert marker.read_text() == ("done" if finished else "part")
    stages = Stages(writing=("Writing",), stopped_before=("Stop",))
    if "Done" in line:
        stages = Stages(writing=("Writing",), completed=("Done",))
    outcome, notes = _conclude("flash", end, ended=by_exit_code,
                               stages={"put": stages} if line else None, command=("put",))
    assert isinstance(outcome, expected)
    if finished:
        assert isinstance(end, Ended) and not end.stopped_child
        assert not any("program" in text and "stopped" in text for text in (*shown, *notes))
    else:
        assert any("program" in text and "stopped" in text for text in (*shown, *notes,
                                                                        outcome.message))


@pytest.mark.parametrize("cut", ["silent", "cancelled", "timed out"])
def test_an_exit_between_the_poll_and_the_limit_wins(monkeypatch, cut):
    read = tool_process.bytes_from
    with monkeypatch.context() as patch:
        tree = tool_process.OwnedTree(child("import time; time.sleep(.3)"), None)
        try:
            def finish():
                tree.process.wait(timeout=5)
                return cut == "cancelled"

            def at_eof(fd):
                finish()
                return read(fd)

            if cut == "silent":
                patch.setattr(tool_process, "bytes_from", at_eof)
            else:
                patch.setattr(tool_process, "stop_asked", finish)
            result = tool_process._pass_on(tree, pytest.fail, 0, whole=0 if cut == "timed out" else None)
            assert result == (None, True)
        finally:
            tree.end()
            tree.close()


@pytest.mark.parametrize("where", ["end", "close"])
def test_an_interrupt_in_cleanup_leaves_no_open_job_or_stream(monkeypatch, where):
    trees = []
    original = getattr(tool_process.OwnedTree, where)

    def interrupt(tree):
        if not trees:
            trees.append(tree)
            raise KeyboardInterrupt
        return original(tree)

    def page(line, error):
        if where == "end":
            raise RuntimeError("page closed")

    monkeypatch.setattr(tool_process.OwnedTree, where, interrupt)
    command = tool_process.Command(child("import time; print('ready', flush=True); "
                                         f"time.sleep({2 if where == 'end' else 0})"),
                                   tool_process.Touch.COMPUTER)
    try:
        with pytest.raises(KeyboardInterrupt):
            tool_process.capture(command, whole=5, on_line=page)
        tree, = trees
        assert tree.process.poll() is not None
        assert tree._job is None and tree.process.stdout.closed and tree.process.stderr.closed
    finally:
        for tree in trees:
            tree.process.wait(timeout=5)
            tree.close()


def test_work_owns_the_tree_before_launch_and_until_gone(monkeypatch, tmp_path):
    work = Work(tmp_path / "work")
    held, owners = [], []
    start = tool_process.subprocess.Popen

    def observe(*args, **kwargs):
        owners.extend(held)
        return start(*args, **kwargs)

    monkeypatch.setattr(tool_process.subprocess, "Popen", observe)
    with tool_process.for_work(threading.Event(), held):
        assert work.write(child("pass")) == Ended(0, ())
    assert len(owners) == 1 and owners[0].gone() and not held


@pytest.mark.skipif(os.name != "nt", reason="only Windows starts suspended")
def test_a_failure_after_resume_cannot_mean_not_started(monkeypatch, tmp_path):
    resume = tool_process._resume_process
    marker = tmp_path / "written"

    def fail(process):
        resume(process)
        process.wait(timeout=5)
        raise OSError("after resume")

    monkeypatch.setattr(tool_process, "_resume_process", fail)
    end = by_write(child("import sys; open(sys.argv[1], 'w').close()", marker), print)
    assert marker.exists() and not isinstance(end, NotStarted)


def test_the_log_keeps_places_and_kinds_of_errors_without_their_paths(tmp_path, caplog):
    path = str(tmp_path / "app.bin")

    def page(line):
        if line == "ready":
            try:
                raise OSError(28, "No space", path)
            except OSError as cause:
                raise RuntimeError(path) from cause

    by_write(child("print('ready')", path), page)
    text = LogLineFormatter("%(message)s").format(caplog.records[-1])
    assert "RuntimeError" in text and "OSError" in text and "in page" in text
    assert "app.bin" in text
    assert str(tmp_path) not in text and repr(str(tmp_path))[1:-1] not in text


@pytest.mark.parametrize("message", [
    "read/write failed",
    "https://example.invalid/file/name",
    "https://example.invalid/file?next=/board/new",
    "1/2",
    "read/write failed at https://example.invalid/a/b on try 1/2",
])
def test_slashes_in_error_messages_are_not_paths(message, caplog):
    try:
        try:
            raise OSError(28, message, r"C:\private folder\app.bin", None, "/private folder/new.bin")
        except OSError as cause:
            raise RuntimeError(message) from cause
    except RuntimeError:
        toolrun.log.exception("could not finish")
    text = LogLineFormatter("%(message)s").format(caplog.records[-1])
    assert text.count(message) == 2
    assert "private folder" not in text
    assert "app.bin" in text and "new.bin" in text


@pytest.mark.parametrize("path", ["/private folder/board/app.bin", r"C:\private folder\board\app.bin"])
def test_a_path_with_spaces_in_an_unquoted_exception_is_shortened(path, caplog):
    try:
        raise RuntimeError(path)
    except RuntimeError:
        toolrun.log.exception("could not finish")
    text = LogLineFormatter("%(message)s").format(caplog.records[-1])
    assert "RuntimeError: app.bin" in text and "private folder" not in text


def test_a_stop_must_match_the_case_of_its_pattern():
    assert toolrun.commit_of(ended(2, ("wrong chip",)), STAGES, SEND) is Commit.NOT_TOLD


def test_the_third_input_is_checked_after_the_run(tmp_path):
    work = Work(tmp_path / "work")
    work.add("third").write_bytes(b"changed")
    assert toolrun._changed(work.protection, work.files, {}) == (("third",), False)


def test_an_unsure_input_check_does_not_turn_a_backup_into_a_write():
    assert _conclude("backup", Ended(0, (), unsure=True), ended=by_exit_code,
                     stages=STAGES, command=SEND) == (Written(False), ())


def test_each_waiting_owner_is_told_once():
    tree = object.__new__(tool_process.OwnedTree)
    done = []
    tree.once_gone(lambda: done.append("first"))
    tree.once_gone(lambda: done.append("second"))
    assert tree.gone() and tree.gone()
    assert done == ["first", "second"]


def test_a_backend_that_saw_a_write_cannot_report_success_by_code_after_a_stop():
    outcome, _ = _conclude("flash", Ended(0, (), stopped_child=True),
                           ended=lambda end: Verdict(True, wrote=True),
                           stages=None, command=("put",))
    assert isinstance(outcome, Failed)


def test_an_exit_seen_while_checking_the_tree_precedes_a_cancel(monkeypatch):
    tree = tool_process.OwnedTree(child("import time; time.sleep(.3)"), None)
    gone = tree.gone

    def after_exit():
        tree.process.wait(timeout=5)
        return gone()

    try:
        monkeypatch.setattr(tree, "gone", after_exit)
        monkeypatch.setattr(tool_process, "stop_asked", lambda: True)
        assert tool_process._pass_on(tree, pytest.fail, 5) == (None, True)
    finally:
        tree.close()


@pytest.mark.skipif(os.name != "nt", reason="only Windows holds staged files open")
def test_interrupt_as_input_files_are_released_still_closes_each(tmp_path, monkeypatch):
    work = Work(tmp_path / "work")
    release = toolrun._let_go
    files = []

    def interrupt(held, seen):
        if not files:
            files.extend(held)
            raise KeyboardInterrupt
        release(held, seen)

    monkeypatch.setattr(toolrun, "_let_go", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            work.write(child("pass"))
        assert len(files) == 2 and all(file.closed for file in files)
    finally:
        for file in files:
            file.close()
