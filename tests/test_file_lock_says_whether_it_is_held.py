"""The lock that separate processes share says whether it is held. Where it cannot be taken the
body still runs, and a caller that must not change a file without it can tell."""
from __future__ import annotations

import importlib
import os

import pytest

from src.security.file_lock import advisory_lock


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
