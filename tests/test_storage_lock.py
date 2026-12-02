"""The lock that every writer of the vault and the secure container takes.

These run the real lock of the platform: on Windows a named mutex. The test run has a home
folder of its own, and the lock is named after the home folder, so nothing here can wait on
the real app or on another test process.
"""
from __future__ import annotations

import contextlib
import functools
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from src.security import macro_storage_owner as owner
from src.security.macro_storage_owner import (
    StorageBusy,
    StorageUnavailable,
    require_storage_owner,
    storage_fence,
)


def _in_thread(body):
    """Run *body* in another thread and return what it returned or raised."""
    box = {}

    def run():
        try:
            box["value"] = body()
        except BaseException as error:  # noqa: BLE001 -- handed back to the test thread
            box["error"] = error

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(10)
    assert not thread.is_alive(), "the other thread never finished"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _try_without_waiting():
    with storage_fence(wait=False):
        return "held"


@functools.cache
def _kernel():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessHandleCount.restype = wintypes.BOOL
    return kernel


@contextlib.contextmanager
def _a_second_handle_to_the_lock():
    """Keep a handle of this test's own to the lock's named mutex, and hand it over. On Windows
    the system deletes a mutex with its last handle, even one that a thread still owns, so
    without this a lock that was never given up, or one whose holder ended, cannot be seen."""
    if os.name != "nt":
        yield None
        return
    kernel = _kernel()
    handle = kernel.CreateMutexW(None, False, owner._mutex_name(owner._current_user_sid()))
    assert handle
    try:
        yield handle
    finally:
        kernel.CloseHandle(handle)


#: How often a test asks again for a lock whose last holder has ended. The system does not say
#: when it lets go of what a dead holder held, so the first ask can still be refused.
_ASKS = 500
_PAUSE = 0.01


def _ask_for_the_lock():
    with storage_fence(wait=False):
        require_storage_owner()


def _taken_once_the_holder_has_gone(ask=_ask_for_the_lock, pause=_PAUSE):
    """Ask for the lock without waiting, again and again while it is refused as busy, and say how
    many asks it took. Fails with the number of asks when the lock is never given. Any other
    refusal comes out at once."""
    for asked in range(1, _ASKS + 1):
        try:
            ask()
            return asked
        except StorageBusy:
            time.sleep(pause)
    pytest.fail(f"the lock was still refused after {_ASKS} asks")


def test_a_lock_that_stays_busy_fails_the_test_after_its_number_of_asks():
    asked = []

    def always_busy():
        asked.append(1)
        raise StorageBusy("storage owner busy")

    with pytest.raises(pytest.fail.Exception, match=f"still refused after {_ASKS} asks"):
        _taken_once_the_holder_has_gone(always_busy, 0)
    assert len(asked) == _ASKS


def test_a_lock_that_is_given_on_a_later_ask_says_which_ask():
    refusals = [StorageBusy("storage owner busy")] * 3

    def busy_three_times():
        if refusals:
            raise refusals.pop()

    assert _taken_once_the_holder_has_gone(busy_three_times, 0) == 4


def test_a_refusal_that_is_not_busy_ends_the_asking_at_the_first_ask():
    asked = []

    def unavailable():
        asked.append(1)
        raise StorageUnavailable("storage owner unavailable")

    with pytest.raises(StorageUnavailable) as raised:
        _taken_once_the_holder_has_gone(unavailable, 0)
    assert not isinstance(raised.value, StorageBusy)
    assert len(asked) == 1


def _handles_open():
    import ctypes
    from ctypes import wintypes

    kernel = _kernel()
    count = wintypes.DWORD()
    assert kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count))
    return count.value


def _fifty_asks_from_another_thread():
    """How many of fifty asks without waiting were refused as busy."""
    def ask_fifty_times():
        refused = 0
        for _ in range(50):
            try:
                _try_without_waiting()
            except StorageBusy:
                refused += 1
        return refused
    return _in_thread(ask_fifty_times)


@pytest.mark.skipif(os.name != "nt", reason="a count of handles is a Windows measure")
def test_asking_again_and_again_leaves_no_handle_open():
    def one_round():
        with storage_fence():
            refused = _fifty_asks_from_another_thread()
        return refused, 50 - _fifty_asks_from_another_thread()

    one_round()
    before = _handles_open()
    assert one_round() == (50, 50), "fifty asks were refused and fifty were granted"
    assert _handles_open() <= before, "every ask must close the handle it opened"


def test_the_lock_is_free_again_after_the_body():
    with _a_second_handle_to_the_lock():
        with storage_fence():
            pass
        assert _in_thread(_try_without_waiting) == "held"


def test_the_lock_is_free_again_after_the_body_raises():
    with _a_second_handle_to_the_lock():
        with pytest.raises(RuntimeError, match="body failed"):
            with storage_fence():
                raise RuntimeError("body failed")
        assert _in_thread(_try_without_waiting) == "held"


def test_the_holding_thread_can_take_it_again():
    with _a_second_handle_to_the_lock():
        with storage_fence():
            with storage_fence():
                with storage_fence(wait=False):
                    require_storage_owner()
            # Leaving the inner uses must not give the lock up.
            with pytest.raises(StorageBusy):
                _in_thread(_try_without_waiting)
        assert _in_thread(_try_without_waiting) == "held"


def test_without_waiting_a_held_lock_is_busy():
    with storage_fence():
        with pytest.raises(StorageBusy):
            _in_thread(_try_without_waiting)


def test_a_second_thread_waits_and_then_proceeds():
    holding, release, order = threading.Event(), threading.Event(), []

    def first():
        with storage_fence():
            holding.set()
            assert release.wait(10)
            order.append("first leaves")

    def second():
        assert holding.wait(10)
        with storage_fence():
            order.append("second enters")

    a, b = threading.Thread(target=first), threading.Thread(target=second)
    a.start()
    b.start()
    assert holding.wait(10)
    b.join(0.3)
    assert b.is_alive() and order == [], "the second thread did not wait for the lock"
    release.set()
    a.join(10)
    b.join(10)
    assert not a.is_alive() and not b.is_alive()
    assert order == ["first leaves", "second enters"]


def test_work_that_needs_the_lock_is_refused_outside_it():
    with pytest.raises(StorageUnavailable):
        require_storage_owner()
    with storage_fence():
        require_storage_owner()
        # Holding it on one thread says nothing about another.
        with pytest.raises(StorageUnavailable):
            _in_thread(require_storage_owner)
    with pytest.raises(StorageUnavailable):
        require_storage_owner()


def test_busy_is_a_kind_of_unavailable():
    assert issubclass(StorageBusy, StorageUnavailable)


def test_the_windows_lock_is_named_after_the_account_and_the_home_folder(tmp_path, monkeypatch):
    here = owner._mutex_name("S-1-5-21-1")
    assert here.startswith("Global\\CyberController.Storage.v1.S-1-5-21-1.")
    assert owner._mutex_name("S-1-5-21-1") == here
    assert owner._mutex_name("S-1-5-21-2") != here

    other = tmp_path / "other-home"
    other.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: other))
    elsewhere = owner._mutex_name("S-1-5-21-1")
    assert elsewhere != here, "two home folders are two stores and need two locks"
    if os.name == "nt":
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path(str(other).upper())))
        assert owner._mutex_name("S-1-5-21-1") == elsewhere, "one folder, spelled in capitals"


def test_a_wait_for_the_lock_ends_as_busy(monkeypatch):
    """A holder that never lets go must not hang everyone else for good."""
    monkeypatch.setattr(owner, "WAIT_SECONDS", 0.3)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with storage_fence():
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(10)
        started = time.monotonic()
        with pytest.raises(StorageBusy):
            with storage_fence():
                pass
        waited = time.monotonic() - started
        # A wait may end a tick short of its time-out, and the clock read here is a tick wide.
        # A busy machine only makes a wait longer, so there is no upper bound.
        assert waited >= 0.3 - 2 * time.get_clock_info("monotonic").resolution, waited
    finally:
        release.set()
        holder.join(10)
    with storage_fence(wait=False):
        pass


@pytest.mark.skipif(os.name != "nt", reason="an abandoned mutex is a Windows state")
def test_a_lock_whose_holder_died_is_taken(caplog):
    """Windows hands over a mutex whose owning thread ended, and says so. That is the lock,
    not a failure: the next operation must go ahead."""
    kernel = _kernel()
    with _a_second_handle_to_the_lock() as keep:
        took = []
        dying = threading.Thread(target=lambda: took.append(kernel.WaitForSingleObject(keep, 0)))
        dying.start()
        dying.join(10)
        assert took == [0], "the helper thread did not get the mutex"

        with caplog.at_level("WARNING", logger=owner.log.name):
            _taken_once_the_holder_has_gone()
        assert "previous holder ended without releasing it" in caplog.text, (
            "the lock was given, but not as the lock of a holder that ended")
        assert _in_thread(_try_without_waiting) == "held", "and it is released as usual afterwards"


# ── between two processes ────────────────────────────────────────────

_HOLDER = """
import sys
from src.security.macro_storage_owner import storage_fence
with storage_fence():
    print("held", flush=True)
    sys.stdin.readline()
"""
FIRST_LINE_TIMEOUT = 60.0


def _holder_process():
    """A second interpreter that takes the lock, says so, and holds it until told to stop.
    It inherits this run's home folder, so it works on the same store and the same lock."""
    child = subprocess.Popen(
        [sys.executable, "-c", _HOLDER], cwd=Path(__file__).resolve().parent.parent,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    lines = []
    reader = threading.Thread(target=lambda: lines.append(child.stdout.readline()), daemon=True)
    reader.start()
    try:
        reader.join(FIRST_LINE_TIMEOUT)
        assert not reader.is_alive(), "the lock holder did not print its first line"
        assert lines and lines[0].strip() == "held", "the lock holder did not print held"
        return child
    except BaseException:
        if child.poll() is None:
            child.kill()
        child.wait(10)
        reader.join(10)
        child.stdout.close()
        child.stdin.close()
        raise


def test_a_silent_lock_holder_fails_before_its_first_line(monkeypatch):
    monkeypatch.setattr("tests.test_storage_lock._HOLDER", "import sys; sys.stdin.readline()")
    monkeypatch.setattr("tests.test_storage_lock.FIRST_LINE_TIMEOUT", 0.1, raising=False)
    with pytest.raises(AssertionError, match="did not print"):
        _holder_process()


def test_a_second_process_holding_the_lock_makes_this_one_busy():
    child = _holder_process()
    try:
        with pytest.raises(StorageBusy):
            with storage_fence(wait=False):
                pass
    finally:
        child.stdin.write("\n")
        child.stdin.close()
        child.wait(10)
    _taken_once_the_holder_has_gone()


def test_the_lock_of_a_process_that_was_killed_is_taken(caplog):
    """The case behind the abandoned-lock fix: a crash in the middle of a storage operation."""
    child = _holder_process()
    with _a_second_handle_to_the_lock():
        child.kill()
        child.wait(10)
        child.stdout.close()
        child.stdin.close()
        with caplog.at_level("WARNING", logger=owner.log.name):
            with storage_fence():
                require_storage_owner()
        if os.name == "nt":
            assert "previous holder ended without releasing it" in caplog.text, (
                "the lock was given, but not as the lock of a holder that ended")
    assert _in_thread(_try_without_waiting) == "held"
