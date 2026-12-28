"""A file another program holds for a moment does not end a sign-in, is not taken for a damaged
gate and costs nobody their count. No command ends on a character its output cannot hold."""
from __future__ import annotations

import errno
import io
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from support.gate_home import GateHome

from src import app
from src.security import access_gate, file_lock, web_lockout
from src.security import physical_key as pk

IN_USE = ("access denied: the gate's settings are in use by another program; "
          "try again in a moment")
GATE, WEB = "access_gate.json", "web_lockout.json"
OWNER, STRANGER = "192.168.4.10", "192.168.4.66"
ALWAYS = 10 ** 6
ROOT = Path(__file__).resolve().parents[1]
#: The app's command with a key found in a folder whose name ASCII does not hold.
COMMAND = """
import sys
from pathlib import Path
from src import app
from src.security import physical_key as pk
pk._N = 2 ** 4
pk.present_key_drive = lambda *_: pk.KeyDrive(Path("E:/Cl\\u00e9"), True)
sys.exit(app.main(sys.argv[1:]))
"""


def held(winerror: int = 32) -> PermissionError:
    refusal = PermissionError(errno.EACCES, "Access is denied")
    refusal.winerror = winerror
    return refusal


class Refusing:
    """Stands for a call on a file: refuses the one named *name* after *passing* calls on it,
    *times* times, and counts the calls."""

    def __init__(self, real, name, times, *, passing=0, which=0, error=held):
        self.real, self.name, self.times = real, name, times
        self.passing, self.which, self.error = passing, which, error
        self.calls = 0

    def __call__(self, *args):
        if os.path.basename(args[self.which]) == self.name:
            self.calls += 1
            if self.passing < self.calls <= self.passing + self.times:
                raise self.error()
        return self.real(*args)


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


@pytest.fixture
def short_wait(monkeypatch):
    monkeypatch.setattr(file_lock, "_BUSY_WAIT_SECS", 0.1)


@pytest.fixture
def replaces(monkeypatch):
    def refuse(name, times, **how):
        refusing = Refusing(os.replace, name, times, which=1, **how)
        monkeypatch.setattr(os, "replace", refusing)
        return refusing
    return refuse


@pytest.fixture
def reads(monkeypatch):
    def refuse(name, times, **how):
        refusing = Refusing(Path.read_bytes, name, times, **how)
        monkeypatch.setattr(Path, "read_bytes", lambda path: refusing(path))
        return refusing
    return refuse


def kept(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def left_over(home) -> list:
    return list(home.state.glob("*.tmp"))


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_an_answer_is_judged_and_counted_once_the_gate_file_is_free(home, replaces, winerror):
    home.with_password()
    refusing = replaces(GATE, 2, error=lambda: held(winerror))

    granted, why = pk.check_access(password="wrong", drives=[])

    assert not granted and "failed: 1" in why
    assert kept(home.gate_file)["failed_attempts"] == 1
    assert refusing.calls >= 3


def test_an_answer_is_not_judged_while_the_gate_file_stays_held(home, replaces, short_wait):
    home.with_password()
    before = home.gate_file.read_bytes()
    replaces(GATE, ALWAYS)

    assert pk.check_access(password="p0", drives=[]) == (False, IN_USE)

    assert home.gate_file.read_bytes() == before
    assert left_over(home) == []


def test_a_right_password_is_let_in_when_its_count_cannot_be_reset(home, replaces, short_wait):
    home.with_password()
    replaces(GATE, ALWAYS, passing=1)

    granted, _why = pk.check_access(password="p0", drives=[])

    assert granted
    assert kept(home.gate_file)["failed_attempts"] == 1


def test_a_file_that_stays_held_is_named_in_the_log_and_not_to_the_person(
        tmp_path, replaces, short_wait, caplog):
    origin, target = tmp_path / "new", tmp_path / GATE
    origin.write_bytes(b"new")
    replaces(GATE, ALWAYS)

    with caplog.at_level(logging.WARNING), pytest.raises(file_lock.NotReplaced) as refused:
        file_lock.replace_when_free(origin, target)

    assert isinstance(refused.value, file_lock.LockNotHeld)
    assert str(refused.value) == "The file is in use by another program. Try again in a moment."
    assert refused.value.path == target and refused.value.cause.winerror == 32
    assert str(target) in caplog.text and "Access is denied" in caplog.text


@pytest.mark.parametrize("error", [
    lambda: PermissionError(errno.EACCES, "Permission denied"),
    lambda: OSError(errno.ENOSPC, "No space left on device")])
def test_a_refusal_that_waiting_does_not_cure_is_raised_at_once(tmp_path, replaces, error):
    origin = tmp_path / "new"
    origin.write_bytes(b"new")
    refusing = replaces(GATE, ALWAYS, error=error)

    with pytest.raises(OSError) as refused:
        file_lock.replace_when_free(origin, tmp_path / GATE)

    assert type(refused.value) is type(error()) and refused.value.errno == error().errno
    assert refusing.calls == 1


def test_a_web_sign_in_is_counted_once_its_file_is_free(home, replaces):
    replaces(WEB, 2)

    assert web_lockout.take_attempt(STRANGER)["locked"] is False

    assert web_lockout.status(STRANGER)["failed_attempts"] == 1


def test_no_web_sign_in_goes_on_uncounted_while_the_file_stays_held(home, replaces, short_wait):
    web_lockout.take_attempt(STRANGER)
    replaces(WEB, ALWAYS)

    with pytest.raises(file_lock.NotReplaced):
        web_lockout.take_attempt(STRANGER)

    assert web_lockout.status(STRANGER)["failed_attempts"] == 1
    assert left_over(home) == []


def test_a_right_web_password_signs_in_when_its_count_cannot_be_reset(
        home, replaces, short_wait, caplog):
    web_lockout.take_attempt(OWNER)
    replaces(WEB, ALWAYS)

    with caplog.at_level(logging.WARNING):
        web_lockout.record_success(OWNER)

    assert web_lockout.status(OWNER)["failed_attempts"] == 1
    assert "after a sign-in" in caplog.text and "Access is denied" in caplog.text
    assert left_over(home) == []


def test_a_gate_file_held_for_a_moment_is_not_a_damaged_one(home, reads):
    home.with_password()
    refusing = reads(GATE, 1)

    assert pk.config_state() == "configured"
    assert refusing.calls == 2


def test_a_gate_file_that_stays_held_is_closed(home, reads, short_wait):
    home.with_password()
    reads(GATE, ALWAYS)

    assert pk.config_state() == "corrupt"
    assert pk.check_access(password="p0", drives=[])[0] is False


def test_a_refusal_to_read_that_waiting_does_not_cure_is_raised_at_once(tmp_path, reads):
    path = tmp_path / GATE
    path.write_bytes(b"kept")
    refusing = reads(GATE, ALWAYS,
                     error=lambda: PermissionError(errno.EACCES, "Permission denied"))

    with pytest.raises(PermissionError):
        file_lock.read_when_free(path)

    assert refusing.calls == 1


def test_a_new_password_keeps_the_key_and_the_code_of_a_file_held_for_a_moment(home, reads):
    home.with_key()
    pk.stage_recovery(b"r" * 16)
    pk.promote_recovery()
    before = kept(home.gate_file)
    reads(GATE, 1)

    pk.set_admin_password("a new password")

    after = kept(home.gate_file)
    assert before["key"] and after.get("key") == before["key"]
    assert before["recovery"] and after.get("recovery") == before["recovery"]
    assert after["password"]


def test_a_key_file_held_for_a_moment_is_still_the_key(home, reads):
    home.with_key()
    refusing = reads(pk.KEY_FILENAME, 1)

    assert pk.key_present(home.drives) is True
    assert refusing.calls == 2


def test_the_right_key_costs_no_attempt_when_its_file_is_held_for_a_moment(home, reads):
    home.with_key()
    reads(pk.KEY_FILENAME, 1)

    assert pk.check_access(drives=home.drives)[0] is True

    assert kept(home.gate_file)["failed_attempts"] == 0


def test_a_web_lock_and_the_known_addresses_outlast_a_file_held_for_a_moment(
        home, reads, monkeypatch):
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 5)
    web_lockout.take_attempt(OWNER)
    web_lockout.record_success(OWNER)
    for _ in range(5):
        web_lockout.take_attempt(STRANGER)
    before = kept(home.state / WEB)
    reads(WEB, 1)

    assert web_lockout.take_attempt(STRANGER)["locked"] is True

    assert web_lockout.status(STRANGER)["locked"] is True
    assert kept(home.state / WEB) == before and before["known"] == [OWNER]


@pytest.fixture
def ascii_pipe(monkeypatch):
    """Called inside the test: pytest puts its own output back between set-up and the test."""
    def put_in_place():
        pipe = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
        monkeypatch.setattr(sys, "stdout", pipe)

        def written() -> str:
            pipe.flush()
            return pipe.buffer.getvalue().decode("ascii")
        return written
    return put_in_place


def test_the_status_prints_where_the_output_holds_only_ascii(home, ascii_pipe):
    written = ascii_pipe()

    assert access_gate.status_cli() == 0

    assert "=== Cyber Controller: access gate status ===" in written()


def test_a_folder_name_the_output_cannot_hold_is_written_as_an_escape(
        home, ascii_pipe, monkeypatch):
    home.with_key()
    monkeypatch.setattr(pk, "present_key_drive", lambda *_: pk.KeyDrive(Path("E:/Cl\u00e9"), True))
    written = ascii_pipe()
    app._plain_output()

    assert access_gate.status_cli() == 0

    assert "Cl\\xe9" in written()


@pytest.mark.parametrize("stream", [None, io.StringIO()])
def test_an_output_that_is_no_text_stream_of_the_system_is_left_alone(monkeypatch, stream):
    monkeypatch.setattr(sys, "stdout", stream)

    app._plain_output()

    assert sys.stdout is stream


@pytest.mark.parametrize("words, says", [("--gate-status", "Cl\\xe9"), ("--help", "127.0.0.1")])
def test_a_command_ends_well_where_its_output_holds_only_ascii(home, words, says):
    home.with_key()
    done = subprocess.run(
        [sys.executable, "-c", COMMAND, words], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", timeout=120,
        env={**os.environ, "PYTHONIOENCODING": "ascii", "CC_DATA_DIR": str(home.root / "data")})

    assert done.returncode == 0, done.stderr
    assert says in done.stdout
    assert "Traceback" not in done.stderr
