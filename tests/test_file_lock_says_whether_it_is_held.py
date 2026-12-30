"""The lock that separate processes share says whether it is held. Where it cannot be taken the
body still runs, and a caller that must not change a file without it can tell."""
from __future__ import annotations

import errno
import importlib
import os
import re
import subprocess
import sys
import warnings

import pytest

from src.security import file_lock, win_acl
from src.security.file_lock import advisory_lock, hold, release, required_lock
from tests.support import win_rights


@pytest.fixture
def lock_path(tmp_path, monkeypatch):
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


@pytest.fixture
def only_to_be_read(tmp_path, request):
    """A lock file whose folder gives this account the right to read and no other."""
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
    return lock_path


def is_taken_at_the_second_try(lock, lock_path):
    if lock is advisory_lock:
        with lock(lock_path) as held:
            assert held is False
    with lock(lock_path) as held:   # a required lock makes its second try itself
        assert held is not False


def is_repaired(lock_path, saved, *children):
    """Only the top folder is protected. Its files and subfolders inherit the two grants."""
    folder = lock_path.parent
    accounts = (win_acl._current_user_sid(), "S-1-5-18")
    for path in (folder, lock_path, *children):
        flags = "OICI" if path.is_dir() else ""
        if path != folder:
            flags += "ID"
        rules = win_rights.access_list(path, saved)
        entries = re.findall(r"\(([^;]*);([^;]*);([^;]*);[^;]*;[^;]*;([^;)]*)", rules)
        assert sorted((*entry, win_rights.full_sid(who)) for *entry, who in entries) == sorted(
            ("A", flags, "FA", who) for who in accounts), rules
        # Not protected, the folder would take on what the one above it allows.
        assert ("D:P" in rules) == (path == folder), rules


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS permissions are Windows-only")
@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
@pytest.mark.parametrize("everyone", [False, True], ids=["startup", "everyone-read"])
def test_the_first_lock_repairs_files_without_auto_inheritance(tmp_path, lock, everyone):
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    if everyone:
        win_rights.allow_everyone_to_read(folder)
    instance = folder / ".instance.lock"
    sub = folder / "sub"
    sub.mkdir()
    deep = sub / "deep.json"
    deep.touch()
    saved = tmp_path / "rules.txt"
    path = folder / "audit.lock"
    with instance.open("a+b"):
        if everyone:
            before = win_rights.access_list(instance, saved)
            assert "D:AI" not in before and "S-1-1-0" in win_rights.allowed(before)
        with lock(path) as held:
            assert held is not False
        is_repaired(path, saved, instance, sub, deep)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS permissions are Windows-only")
@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_a_lock_file_that_may_only_be_read_gets_its_folder_repaired(
        tmp_path, only_to_be_read, lock):
    saved = tmp_path / "rules.txt"
    restore_was_on = win_rights.privilege_is_on(win_rights.RESTORE)
    with win_rights.privilege(win_rights.RESTORE, on=False):
        try:
            only_to_be_read.open("a+b").close()
        except PermissionError:
            is_taken_at_the_second_try(lock, only_to_be_read)
        else:
            # Some administrator accounts are let in all the same. The lock is then theirs at
            # once, and the folder is still to be repaired.
            rules = win_rights.access_list(only_to_be_read, saved)
            warnings.warn(f"the lock file opened for writing, {restore_was_on=}: {rules}",
                          stacklevel=1)
            with lock(only_to_be_read) as held:
                assert held is not False
    is_repaired(only_to_be_read, saved)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS permissions are Windows-only")
@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_the_first_lock_removes_extra_grants_inherited_by_the_file(
        tmp_path, only_to_be_read, lock):
    path = only_to_be_read
    subprocess.run([
        win_acl._icacls_program(), str(path.parent),
        "/grant:r", "*S-1-5-18:(OI)(CI)F",
        "/grant:r", "*S-1-5-32-544:(OI)(CI)F",
        "/grant:r", "*S-1-3-4:(OI)(CI)F",
    ], check=True, capture_output=True)
    saved = tmp_path / "rules.txt"
    assert {"S-1-5-32-544", "S-1-3-4"} <= win_rights.allowed(win_rights.access_list(path, saved))

    with lock(path) as held:
        assert held is not False
    is_repaired(path, saved)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows tells a hold from a permission")
@pytest.mark.parametrize("lock", [advisory_lock, required_lock])
def test_a_refusal_to_write_gets_the_folder_repaired_whatever_the_account(
        tmp_path, only_to_be_read, monkeypatch, lock):
    """No folder permission keeps every account out, so Windows' refusal is played here."""
    import _winapi

    repaired = []
    create_file, secure_dir = _winapi.CreateFile, file_lock.secure_dir

    def opened(path, mode):
        if not repaired:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return open(path, mode)

    def created(path, access, *rest):
        if not repaired and access & _winapi.GENERIC_WRITE:
            raise OSError(errno.EACCES, "Access is denied", path, 5)
        return create_file(path, access, *rest)

    def secured(folder):
        assert secure_dir(folder).applied
        repaired.append(folder)

    monkeypatch.setattr(file_lock, "open", opened, raising=False)
    monkeypatch.setattr(_winapi, "CreateFile", created)
    monkeypatch.setattr(file_lock, "secure_dir", secured)
    is_taken_at_the_second_try(lock, only_to_be_read)
    assert set(repaired) == {only_to_be_read.parent}
    is_repaired(only_to_be_read, tmp_path / "rules.txt")


def test_a_lock_that_could_not_secure_its_folder_is_given_back(lock_path, monkeypatch):
    def refuse(_folder):
        raise OSError("no permissions here")

    monkeypatch.setattr(file_lock, "secure_dir", refuse)
    with advisory_lock(lock_path) as held:
        assert held is False
    release(hold(lock_path))
