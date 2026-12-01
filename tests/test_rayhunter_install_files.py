"""The files of a manual Rayhunter install are its own, and are gone when it ends.

``adb_backend.install_manual`` writes a config and an init script to be pushed. Two installs at
once, to two devices, must not write over each other's file. adb is stood in for: nothing is
pushed and no device is asked.
"""
from __future__ import annotations

import os

import pytest

from src.core.backends import adb_backend as adb


class Pushes:
    """A stand-in for ``adb_push`` that notes where each push came from and what the file held
    at that moment."""

    def __init__(self, during=None, rc=lambda remote: 0):
        self.seen: list = []
        self.serials: list = []
        self.during, self.rc = during, rc

    def __call__(self, local, remote, on_line, serial=None):
        if self.during is not None:
            self.during(local, remote)
        held = None
        if os.path.isfile(local):
            with open(local, "rb") as stream:
                held = stream.read()
        self.seen.append((remote, local, held))
        self.serials.append(serial)
        return self.rc(remote)


def install(monkeypatch, tmp_path, push, serial="A"):
    daemon = tmp_path / "rayhunter-daemon"
    daemon.write_bytes(b"\x7fELF fake daemon")
    monkeypatch.setattr(adb, "adb_shell",
                        lambda command, on_line, serial=None: (0, "MISSING"))
    monkeypatch.setattr(adb, "adb_push", push)
    return adb.install_manual(str(daemon), lambda _line: None, serial=serial)


def written(pushes: Pushes) -> list:
    """The files the install wrote to be pushed: not the daemon, which is the person's own."""
    return [local for to, local, _held in pushes.seen
            if to in (adb._DEVICE_CONFIG, adb._DEVICE_INIT)]


def of(pushes: Pushes, remote: str):
    (found,) = [(local, held) for to, local, held in pushes.seen if to == remote]
    return found


def test_every_push_goes_to_the_device_the_install_was_for(monkeypatch, tmp_path):
    pushes = Pushes()

    install(monkeypatch, tmp_path, pushes, serial="A")

    assert [to for to, _local, _held in pushes.seen] == [
        adb._DEVICE_DAEMON, adb._DEVICE_CONFIG, adb._DEVICE_INIT]
    assert pushes.serials == ["A", "A", "A"]


def test_a_file_that_cannot_be_removed_does_not_end_the_install(monkeypatch, tmp_path):
    pushes = Pushes()
    real_unlink = os.unlink

    def held(path):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(adb.os, "unlink", held)

    try:
        assert install(monkeypatch, tmp_path, pushes) == 0
    finally:
        for local in written(pushes):
            real_unlink(local)


def test_two_installs_at_once_push_each_its_own_files(monkeypatch, tmp_path):
    inner = Pushes()
    nested = []

    def while_the_first_config_waits(local, remote):
        if remote == adb._DEVICE_CONFIG and not nested:
            nested.append(install(monkeypatch, tmp_path, inner, serial="B"))
            monkeypatch.setattr(adb, "adb_push", outer)

    outer = Pushes(during=while_the_first_config_waits)

    assert install(monkeypatch, tmp_path, outer) == 0 and nested == [0]

    for remote, content in ((adb._DEVICE_CONFIG, adb._DEFAULT_CONFIG),
                            (adb._DEVICE_INIT, adb._INIT_SCRIPT)):
        mine, held = of(outer, remote)
        theirs, _held = of(inner, remote)
        assert mine != theirs, "the two installs write to one file"
        assert held == content.encode("utf-8"), "the file was written over or taken away"


@pytest.mark.parametrize("fails_at", [None, "config", "init"])
def test_the_files_are_removed_when_the_install_ends_or_fails(monkeypatch, tmp_path, fails_at):
    wanted = {"config": adb._DEVICE_CONFIG, "init": adb._DEVICE_INIT}
    pushes = Pushes(rc=lambda remote: 5 if remote == wanted.get(fails_at) else 0)

    rc = install(monkeypatch, tmp_path, pushes)

    assert (rc == 5) is (fails_at is not None)
    assert written(pushes), "nothing was pushed"
    assert [local for local in written(pushes) if os.path.exists(local)] == []


@pytest.mark.parametrize("raises_at", [adb._DEVICE_CONFIG, adb._DEVICE_INIT])
def test_the_files_are_removed_when_a_push_raises(monkeypatch, tmp_path, raises_at):
    pushes = Pushes()

    def push(local, remote, on_line, serial=None):
        pushes(local, remote, on_line, serial)
        if remote == raises_at:
            raise OSError("adb went away")
        return 0

    with pytest.raises(OSError, match="adb went away"):
        install(monkeypatch, tmp_path, push)

    assert [local for local in written(pushes) if os.path.exists(local)] == []


@pytest.mark.parametrize("remote", [adb._DEVICE_CONFIG, adb._DEVICE_INIT])
def test_what_is_pushed_has_unix_line_ends(monkeypatch, tmp_path, remote):
    pushes = Pushes()

    install(monkeypatch, tmp_path, pushes)

    _local, held = of(pushes, remote)
    assert b"\r" not in held
