"""The lock that separate processes share says whether it is held. Where it cannot be taken the
body still runs, and a caller that must not change a file without it can tell."""
from __future__ import annotations

import importlib
import os
import subprocess
import sys

import pytest

from src.security import file_lock
from src.security.file_lock import advisory_lock, hold, release, required_lock


@pytest.fixture
def lock_path(tmp_path, monkeypatch):
    # Making the folder owner-only starts a program each time.
    from src.security import win_acl

    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    return tmp_path / "audit-trail.jsonl.lock"


def test_a_lock_that_was_taken_says_it_is_held(lock_path):
    with advisory_lock(lock_path) as held:
        assert held is True


def test_a_lock_whose_file_cannot_be_made_says_it_is_not_held(lock_path):
    lock_path.mkdir()   # a folder where the lock file should be

    with advisory_lock(lock_path) as held:
        assert held is False


def test_a_lock_another_process_keeps_says_it_is_not_held(lock_path, monkeypatch):
    def kept(*_args):
        raise OSError(36, "Resource deadlock avoided")   # as the system gives up waiting

    module, call = ("msvcrt", "locking") if os.name == "nt" else ("fcntl", "flock")
    monkeypatch.setattr(importlib.import_module(module), call, kept)

    with advisory_lock(lock_path) as held:
        assert held is False


def test_a_lock_kept_open_is_refused_to_a_second_holder_until_it_is_released(lock_path):
    first = hold(lock_path)
    try:
        with pytest.raises(OSError) as refused:
            hold(lock_path)
        assert refused.value.filename is None   # held by another, and not a file that cannot open
    finally:
        release(first)

    release(hold(lock_path))


def test_a_lock_file_that_cannot_be_opened_is_named_in_the_error(lock_path):
    lock_path.mkdir()

    with pytest.raises(OSError) as refused:
        hold(lock_path)
    assert refused.value.filename == str(lock_path)


def test_a_folder_that_is_not_there_is_not_made_for_a_kept_lock(tmp_path):
    with pytest.raises(FileNotFoundError):
        hold(tmp_path / "away" / "survey" / "owner.lock")
    assert list(tmp_path.iterdir()) == []


def test_a_system_without_file_locks_is_an_os_error(lock_path, monkeypatch):
    def none(*_args, **_kwargs):
        raise ImportError("no such module")

    monkeypatch.setattr("src.security.file_lock._lock", none)
    with pytest.raises(OSError):
        hold(lock_path)


@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_the_folder_is_only_secured_by_the_one_who_holds_the_lock(lock_path, monkeypatch, lock):
    """Windows opens every file in a folder to pass its permissions on, which refuses the replace
    another process is making under the same lock."""
    lock_was_free = []

    def secured(folder):
        assert folder == lock_path.parent
        try:
            release(hold(lock_path))
        except OSError:
            lock_was_free.append(False)
        else:
            lock_was_free.append(True)

    monkeypatch.setattr(file_lock, "secure_dir", secured)
    with lock(lock_path):
        assert lock_was_free == [False]


@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_a_folder_that_refuses_the_lock_file_is_secured_for_the_next_try(
        lock_path, monkeypatch, lock):
    folders = []
    monkeypatch.setattr(file_lock, "secure_dir", folders.append)
    monkeypatch.setattr(file_lock, "_REQUIRED_WAIT_SECS", 0)
    lock_path.mkdir()

    if lock is required_lock:
        with pytest.raises(file_lock.LockNotHeld):
            with lock(lock_path):
                pass
    else:
        with lock(lock_path) as held:
            assert held is False
    assert folders == [lock_path.parent]


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to open a held file")
@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_a_lock_file_another_program_has_open_does_not_get_its_folder_secured(
        lock_path, monkeypatch, lock):
    """Whoever has it open may be writing under the lock."""
    import _winapi

    folders = []
    monkeypatch.setattr(file_lock, "secure_dir", folders.append)
    monkeypatch.setattr(file_lock, "_REQUIRED_WAIT_SECS", 0)
    lock_path.touch()
    share_nothing = 0
    other = _winapi.CreateFile(str(lock_path), _winapi.GENERIC_READ, share_nothing, 0,
                               _winapi.OPEN_EXISTING, 0, 0)
    try:
        if lock is required_lock:
            with pytest.raises(file_lock.LockNotHeld):
                with lock(lock_path):
                    pass
        else:
            with lock(lock_path) as held:
                assert held is False
    finally:
        _winapi.CloseHandle(other)
    assert folders == []


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS permissions are Windows-only")
@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_a_lock_file_that_may_only_be_read_gets_its_folder_repaired(tmp_path, request, lock):
    from src.security import win_acl

    folder = tmp_path / "private"
    folder.mkdir()
    lock_path = folder / "gate.lock"
    lock_path.touch()
    icacls = win_acl._icacls_program()
    request.addfinalizer(lambda: subprocess.run(
        [icacls, str(folder), "/reset", "/T"], check=True, capture_output=True))
    subprocess.run([icacls, str(folder), "/inheritance:r", "/grant:r",
                    f"*{win_acl._current_user_sid()}:(OI)(CI)RX"], check=True, capture_output=True)
    assert lock_path.read_bytes() == b""
    with pytest.raises(PermissionError):
        lock_path.open("a+b")

    if lock is advisory_lock:
        with lock(lock_path) as held:
            assert held is False
    with lock(lock_path) as held:
        assert held is not False


def test_a_lock_that_could_not_secure_its_folder_is_given_back(lock_path, monkeypatch):
    def refuse(_folder):
        raise OSError("no permissions here")

    monkeypatch.setattr(file_lock, "secure_dir", refuse)
    with advisory_lock(lock_path) as held:
        assert held is False
    release(hold(lock_path))
