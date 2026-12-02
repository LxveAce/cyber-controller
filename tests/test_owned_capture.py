"""Owned tool capture uses inert Python programs and no external utility."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import psutil
import pytest

from src.core import tool_process


def test_owned_capture_keeps_stdout_and_stderr_apart():
    result = tool_process.capture(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"],
        whole=8)

    assert result.code == 0
    assert result.seen_gone
    assert result.stdout == "out\n"
    assert result.stderr == "err\n"


@pytest.mark.parametrize("held_stream", ["stdout", "stderr"])
def test_child_holding_either_pipe_is_ended(held_stream, monkeypatch):
    pids = []
    script = ("import os, subprocess, sys\n"
              "child = subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(600)'], stdout=sys.stdout if "
              f"{held_stream!r} == 'stdout' else subprocess.DEVNULL, "
              "stderr=sys.stderr if "
              f"{held_stream!r} == 'stderr' else subprocess.DEVNULL)\n"
              "print(child.pid, flush=True)\n")
    def saw_pid(line, is_error):
        if not is_error:
            pids.append(int(line.strip()))
            monkeypatch.setattr(tool_process, "LEFT_OPEN", 0)

    result = tool_process.capture([sys.executable, "-c", script], whole=8,
                                  on_line=saw_pid)

    assert result.code is tool_process.OUTPUT_HELD
    assert result.seen_gone
    assert pids == [int(result.stdout.strip())]
    assert_ended(pids[0])


def assert_ended(pid):
    try:
        child = psutil.Process(pid)
        child.wait(timeout=10)
        assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass


def test_callback_failure_ends_tool_and_child():
    pids = []
    script = ("import os, subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(600)'])\n"
              "print(os.getpid(), child.pid, flush=True)\n"
              "time.sleep(600)\n")

    def reject(line, is_error):
        if not is_error:
            pids.extend(map(int, line.split()))
            raise RuntimeError("reader closed")

    with pytest.raises(RuntimeError, match="reader closed"):
        tool_process.capture([sys.executable, "-c", script], whole=8, on_line=reject)

    assert len(pids) == 2
    for pid in pids:
        assert_ended(pid)


def test_cancellation_handle_stops_tool_and_next_stage():
    handle = tool_process.CaptureHandle()
    pids = []
    script = ("import os, subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(600)'])\n"
              "print(os.getpid(), child.pid, flush=True)\n"
              "time.sleep(600)\n")

    def stop(line, is_error):
        if not is_error:
            pids.extend(map(int, line.split()))
            handle.cancel()

    result = tool_process.capture([sys.executable, "-c", script], whole=8,
                                  handle=handle, on_line=stop)
    next_result = tool_process.capture([sys.executable, "-c", "print('next')"], whole=8,
                                       handle=handle)

    assert result.code is tool_process.CANCELLED
    assert result.seen_gone
    assert next_result.code is tool_process.CANCELLED and next_result.stdout == ""
    assert len(pids) == 2
    for pid in pids:
        assert_ended(pid)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job admission")
def test_delayed_admission_keeps_first_child_inside_the_job(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    handle = tool_process.CaptureHandle()
    job_holding = tool_process._job_holding
    parent = []
    result = {}
    pids = []

    def delayed(pid):
        parent.append(pid)
        entered.set()
        assert release.wait(30)
        return job_holding(pid)

    def record(line, is_error):
        if not is_error:
            pids.extend(map(int, line.split()))
            handle.cancel()

    script = ("import os, subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(600)'])\n"
              "print(os.getpid(), child.pid, flush=True)\n"
              "time.sleep(600)\n")
    monkeypatch.setattr(tool_process, "_job_holding", delayed)
    thread = threading.Thread(target=lambda: result.setdefault(
        "run", tool_process.capture([sys.executable, "-c", script], whole=8,
                                    handle=handle, on_line=record)), daemon=True)
    thread.start()
    try:
        assert entered.wait(30)
        assert psutil.Process(parent[0]).children() == []
    finally:
        release.set()
    thread.join(30)
    assert not thread.is_alive()
    assert result["run"].code is tool_process.CANCELLED
    assert pids[0] == parent[0]
    for pid in pids:
        assert_ended(pid)


def test_printing_child_reaches_whole_run_limit(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(tool_process, "time", SimpleNamespace(
        monotonic=lambda: clock.now, sleep=time.sleep))
    pids = []
    child_script = "import time\nfor _ in range(10): print('row', flush=True)\ntime.sleep(600)"
    script = ("import os, subprocess, sys, time\n"
              f"child = subprocess.Popen([sys.executable, '-u', '-c', {child_script!r}], "
              "stdout=sys.stdout)\n"
              "print('started', os.getpid(), child.pid, flush=True)\n"
              "time.sleep(600)\n")

    def read(line, is_error):
        if line.startswith("started "):
            pids.extend(map(int, line.split()[1:]))
        elif line == "row\n":
            clock.now += 1

    result = tool_process.capture([sys.executable, "-c", script], whole=3,
                                  on_line=read)

    assert result.code is tool_process.TIMED_OUT
    assert result.seen_gone
    assert clock.now >= 3
    assert len(pids) == 2
    for pid in pids:
        assert_ended(pid)


def test_unseen_tree_is_kept_in_capture_result(monkeypatch):
    monkeypatch.setattr(tool_process._Tree, "gone", lambda _tree: False)
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)

    result = tool_process.capture([sys.executable, "-c", "print('done')"], whole=8)

    assert result.code == 0
    assert not result.seen_gone


def test_a_cancelled_capture_never_constructs_a_tree(monkeypatch):
    handle = tool_process.CaptureHandle()
    handle.cancel()
    started = []
    tree = tool_process._Tree

    def record(*args, **kwargs):
        started.append(args)
        return tree(*args, **kwargs)

    monkeypatch.setattr(tool_process, "_Tree", record)
    result = tool_process.capture([sys.executable, "-c", "print('ran')"], whole=8,
                                  handle=handle)

    assert result.code is tool_process.CANCELLED
    assert started == []
