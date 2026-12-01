"""A write of the settings that fails leaves no half-written file beside them.

``settings.save_settings``. The settings are written to a file of their own and moved over the
saved ones. Where the write or the move fails the error goes on, the saved settings stay as
they were, and nothing is left in the folder.
"""
from __future__ import annotations

import errno
import json
import os

import pytest

from src.config import settings as S


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json")
    return tmp_path


def broken(error: Exception):
    def raises(*_how, **_more):
        raise error
    return raises


FAILURES = {
    "the write runs out of room": ("json", "dump", OSError(errno.ENOSPC, "No space left")),
    "the data cannot be flushed": ("os", "fsync", OSError(errno.EIO, "Input/output error")),
    "the move is refused": ("os", "replace", PermissionError(errno.EACCES, "Access is denied")),
    "a setting cannot be written as JSON": ("json", "dump", TypeError("not serializable")),
    "the save is interrupted": ("json", "dump", KeyboardInterrupt()),
}


@pytest.mark.parametrize("why", sorted(FAILURES))
def test_a_save_that_fails_raises_its_error_and_leaves_the_saved_settings_alone(
        folder, monkeypatch, why):
    S.save_settings({"theme": {"mode": "kept"}})
    before = (folder / "settings.json").read_bytes()
    module, name, error = FAILURES[why]
    monkeypatch.setattr(getattr(S, module), name, broken(error))

    with pytest.raises(type(error)) as raised:
        S.save_settings({"theme": {"mode": "new"}})

    assert raised.value is error
    assert (folder / "settings.json").read_bytes() == before
    assert os.listdir(folder) == ["settings.json"], "a half-written file was left"


def test_a_first_save_that_fails_leaves_nothing(folder, monkeypatch):
    monkeypatch.setattr(S.os, "replace", broken(PermissionError(errno.EACCES, "Access is denied")))

    with pytest.raises(PermissionError):
        S.save_settings({"theme": {"mode": "new"}})

    assert os.listdir(folder) == []


def test_a_file_that_cannot_be_removed_does_not_hide_the_error_that_ended_the_save(
        folder, monkeypatch):
    error = OSError(errno.ENOSPC, "No space left")
    monkeypatch.setattr(S.json, "dump", broken(error))
    monkeypatch.setattr(S.os, "remove", broken(PermissionError(errno.EACCES, "in use")))

    with pytest.raises(OSError) as raised:
        S.save_settings({"theme": {"mode": "new"}})

    assert raised.value is error


def test_a_save_that_works_leaves_only_the_settings(folder):
    S.save_settings({"theme": {"mode": "new"}})

    assert os.listdir(folder) == ["settings.json"]
    assert json.loads((folder / "settings.json").read_text(encoding="utf-8"))["theme"] == {
        "mode": "new"}
