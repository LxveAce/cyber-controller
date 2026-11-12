"""The lock that every writer of the vault and the secure container takes.

These run the real lock of the platform: on Windows a named mutex. The test run has a home
folder of its own, and the lock is named after the home folder, so nothing here can wait on
the real app or on another test process.
"""
from __future__ import annotations

import os
import threading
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


def test_the_lock_is_free_again_after_the_body():
    with storage_fence():
        pass
    assert _in_thread(_try_without_waiting) == "held"


def test_the_lock_is_free_again_after_the_body_raises():
    with pytest.raises(RuntimeError, match="body failed"):
        with storage_fence():
            raise RuntimeError("body failed")
    assert _in_thread(_try_without_waiting) == "held"


def test_the_holding_thread_can_take_it_again():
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
