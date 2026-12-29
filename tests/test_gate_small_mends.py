"""A file another program holds for a moment does not end a sign-in, is not taken for a damaged
gate and costs nobody their count. No command ends on a character its output cannot hold."""
from __future__ import annotations

import base64
import errno
import io
import json
import logging
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
from support.gate_home import NOTE, GateHome

from src import app
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import access_gate, duress_wipe, file_lock, vault, web_lockout
from src.security import physical_key as pk
from src.ui.web.app import create_app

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
def test_a_refusal_that_waiting_does_not_cure_is_raised_at_once(
        tmp_path, replaces, monkeypatch, error):
    origin = tmp_path / "new"
    origin.write_bytes(b"new")
    monkeypatch.setattr(sys, "platform", "linux")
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


on_windows = pytest.mark.skipif(sys.platform != "win32",
                                reason="only Windows refuses a file another program has open")


class Holder:
    """Another program's handle on a file, shared with nobody unless *share* says so."""

    def __init__(self, path, share=0):
        import ctypes
        from ctypes import wintypes
        self._system = ctypes.WinDLL("kernel32", use_last_error=True)
        self._system.CreateFileW.restype = wintypes.HANDLE
        self._system.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
            wintypes.DWORD, wintypes.HANDLE]
        self._system.CloseHandle.argtypes = [wintypes.HANDLE]
        read, open_existing = 0x80000000, 3
        self._handle = self._system.CreateFileW(str(path), read, share, None, open_existing, 0,
                                                None)
        assert self._handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()

    def let_go(self, *_args):
        if self._handle is not None:
            self._system.CloseHandle(self._handle)
            self._handle = None


@pytest.fixture
def hold():
    holders = []

    def take(path, share=0):
        holders.append(Holder(path, share))
        return holders[-1]
    yield take
    for holder in holders:
        holder.let_go()


@pytest.fixture
def hold_until_waited_for(hold, monkeypatch):
    """A real handle that is let go at the first wait, so that no test depends on a clock."""
    def take(path, share=0):
        holder = hold(path, share)
        monkeypatch.setattr(file_lock.time, "sleep", holder.let_go)
        return holder
    return take


def with_key_and_code(home) -> dict:
    home.with_key()
    pk.stage_recovery(b"r" * 16)
    pk.promote_recovery()
    before = kept(home.gate_file)
    assert before["key"] and before["recovery"]
    return before


@on_windows
def test_an_answer_is_counted_after_a_real_program_lets_the_gate_file_go(
        home, hold_until_waited_for):
    home.with_password()
    hold_until_waited_for(home.gate_file, share=1)

    assert "failed: 1" in pk.check_access(password="wrong", drives=[])[1]

    assert kept(home.gate_file)["failed_attempts"] == 1


@on_windows
def test_a_gate_file_held_for_a_moment_is_not_a_damaged_one(home, hold_until_waited_for):
    home.with_password()
    hold_until_waited_for(home.gate_file)

    assert pk.config_state() == "configured"


@on_windows
def test_a_gate_file_that_stays_held_is_closed(home, hold, short_wait):
    home.with_password()
    hold(home.gate_file)

    assert pk.config_state() == "corrupt"
    assert pk.check_access(password="p0", drives=[])[0] is False


def test_a_refusal_to_read_is_raised_at_once_where_files_are_not_held(
        tmp_path, reads, monkeypatch):
    path = tmp_path / GATE
    path.write_bytes(b"kept")
    refusing = reads(GATE, ALWAYS,
                     error=lambda: PermissionError(errno.EACCES, "Permission denied"))
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(PermissionError):
        file_lock.read_when_free(path)

    assert refusing.calls == 1


@on_windows
def test_a_new_password_keeps_the_key_and_the_code_of_a_file_held_for_a_moment(
        home, hold_until_waited_for):
    before = with_key_and_code(home)
    hold_until_waited_for(home.gate_file)

    pk.set_admin_password("a new password")

    after = kept(home.gate_file)
    assert after["key"] == before["key"] and after["recovery"] == before["recovery"]
    assert after["password"]


CHANGES = {
    "password": lambda: pk.set_admin_password("a new password"),
    "policy": lambda: pk.set_policy("either"),
    "wipe number": lambda: pk.set_wipe_on_failures(20),
}


@on_windows
@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_a_change_of_a_gate_file_that_stays_held_is_refused_and_writes_nothing(
        home, hold, short_wait, monkeypatch, change):
    with_key_and_code(home)
    before = home.gate_file.read_bytes()
    holder, save = hold(home.gate_file), pk.save_config

    def free_by_the_time_it_is_written(cfg):
        holder.let_go()
        save(cfg)
    monkeypatch.setattr(pk, "save_config", free_by_the_time_it_is_written)

    with pytest.raises(file_lock.LockNotHeld) as refused:
        change()

    holder.let_go()
    assert home.gate_file.read_bytes() == before
    assert str(home.state) not in str(refused.value)


def test_a_change_of_a_gate_file_the_disk_fails_to_read_is_refused(home, reads):
    with_key_and_code(home)
    before = home.gate_file.read_text(encoding="utf-8")
    reads(GATE, ALWAYS, error=lambda: OSError(errno.EIO, "Input/output error"))

    with pytest.raises(file_lock.NotRead):
        pk.set_admin_password("a new password")

    assert home.gate_file.read_text(encoding="utf-8") == before


def test_a_gate_file_that_was_read_and_is_damaged_is_still_written_over(home):
    home.with_password()
    home.gate_file.write_bytes(b'{"version": 1, "pol')

    pk.set_admin_password("a new password")

    assert pk.config_state() == "configured"


def test_the_mark_of_a_wipe_is_put_over_a_gate_file_that_cannot_be_read(home, reads):
    home.with_password()
    reads(GATE, ALWAYS, error=lambda: OSError(errno.EIO, "Input/output error"))

    pk.mark_wiped()

    assert "wiped" in kept(home.gate_file)


@pytest.fixture
def unreadable(home):
    """The gate file, or the one named, as a broken permission leaves it: this account may
    replace it and not read it."""
    def deny(path=None):
        path = path or home.gate_file
        if sys.platform == "win32":
            subprocess.run(["icacls", str(path), "/deny", "*S-1-1-0:(RD)"], check=True,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            path.chmod(0)
        try:
            path.read_bytes()
        except PermissionError:
            return
        pytest.skip("this account reads a file whatever its permissions say")
    return deny


def clear_gate(monkeypatch, *typed) -> int:
    answers = iter(typed)
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: True)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(answers))
    access_gate.revoke_current_vault()
    return app.main(["--clear-gate"])


def test_a_person_clears_a_gate_that_cannot_be_read_and_has_no_vault(
        home, unreadable, short_wait, monkeypatch, capsys, caplog):
    pk.set_admin_password("p0")
    assert not vault.exists()
    unreadable()

    assert clear_gate(monkeypatch) == 0

    assert pk.config_state() == "unconfigured"
    printed = capsys.readouterr()
    assert "could not be read" in caplog.text
    assert "not changed" not in caplog.text + printed.out + printed.err


def test_a_person_clears_a_gate_that_cannot_be_read_with_what_opens_the_vault(
        home, unreadable, short_wait, monkeypatch):
    home.with_password("p0")
    unreadable()

    assert clear_gate(monkeypatch, "p0") == 0

    assert pk.config_state() == "unconfigured"
    assert vault.open_vault({"open": pk.open_secret()}).get("note") == NOTE


def test_a_gate_that_cannot_be_read_is_not_cleared_on_a_wrong_password(
        home, unreadable, short_wait, monkeypatch):
    home.with_password("p0")
    unreadable()

    assert clear_gate(monkeypatch, "wrong") == 2

    assert pk.config_state() == "corrupt" and vault.factors() == ["password"]


def test_a_gate_that_cannot_be_read_is_recovered_from_what_opens_the_vault(
        home, unreadable, short_wait, monkeypatch):
    home.with_password("p0")
    unreadable()
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": "p0")

    assert access_gate.recover_cli() == 0

    assert pk.config_state() == "configured" and home.unlock("p0")[0]


@on_windows
def test_clearing_a_gate_file_that_stays_held_says_so_and_changes_nothing(
        home, hold, short_wait, monkeypatch, capsys):
    home.with_password("p0")
    before = home.gate_file.read_bytes()
    holder = hold(home.gate_file)

    assert clear_gate(monkeypatch, "p0") == 2

    holder.let_go()
    assert home.gate_file.read_bytes() == before and vault.factors() == ["password"]
    assert ("The access gate was NOT removed. The file is in use by another program. Try again "
            "in a moment.") in capsys.readouterr().err


@pytest.fixture
def hold_for(hold, monkeypatch):
    """A real handle that is let go after some seconds of waiting, on a clock that only the
    waiting moves."""
    def take(path, seconds):
        holder, clock = hold(path), [0.0]

        def sleep(for_seconds):
            clock[0] += for_seconds
            if clock[0] >= seconds:
                holder.let_go()
        monkeypatch.setattr(file_lock, "time",
                            types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
        return holder
    return take


def wiped_with_a_container_left(home, monkeypatch):
    pk.set_admin_password("p0")
    container = home.state / "secure" / "macros" / "a.enc"
    container.parent.mkdir(parents=True)
    container.write_bytes(b"what the wipe could not remove")
    pk.mark_wiped()
    assert duress_wipe.left() and not vault.exists()


def wiped_with_a_vault_left(home, monkeypatch):
    home.with_password("p0")
    pk.mark_wiped()
    assert duress_wipe.left() and vault.exists()


def a_password_and_no_vault(home, monkeypatch):
    pk.set_admin_password("another password")
    assert not vault.exists()


@on_windows
@pytest.mark.parametrize("seconds", [n / 4 for n in range(1, 21)])
@pytest.mark.parametrize("copy", [
    wiped_with_a_container_left, wiped_with_a_vault_left, a_password_and_no_vault])
def test_a_gate_file_let_go_at_any_moment_is_not_cleared_unasked(
        home, hold_for, monkeypatch, capsys, copy, seconds):
    copy(home, monkeypatch)
    before = pk.config_state()
    holder = hold_for(home.gate_file, seconds)

    assert clear_gate(monkeypatch, *["p0"] * 9) in (1, 2)

    holder.let_go()
    assert pk.config_state() == before
    said = capsys.readouterr().err
    assert ("The access gate was NOT removed. The file is in use by another program." in said
            or access_gate.WIPED_NO_CHANGE in said or "Access denied" in said)


@on_windows
def test_a_key_file_held_for_a_moment_is_still_the_key(home, hold_until_waited_for):
    home.with_key()
    hold_until_waited_for(home.stick / pk.KEY_FILENAME)

    assert pk.key_present(home.drives) is True


@on_windows
def test_the_right_key_costs_no_attempt_when_its_file_is_held_for_a_moment(
        home, hold_until_waited_for):
    home.with_key()
    hold_until_waited_for(home.stick / pk.KEY_FILENAME)

    assert pk.check_access(drives=home.drives)[0] is True

    assert kept(home.gate_file)["failed_attempts"] == 0


@pytest.fixture
def web_locked(home, monkeypatch):
    """The web count with one known address and the shared count locked."""
    monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 5)
    web_lockout.take_attempt(OWNER)
    web_lockout.record_success(OWNER)
    for _ in range(5):
        web_lockout.take_attempt(STRANGER)
    path = home.state / WEB
    assert kept(path)["known"] == [OWNER] and web_lockout.status(STRANGER)["locked"]
    return path


@on_windows
def test_a_web_lock_and_the_known_addresses_outlast_a_file_held_for_a_moment(
        web_locked, hold_until_waited_for):
    before = web_locked.read_bytes()
    hold_until_waited_for(web_locked)

    assert web_lockout.take_attempt(STRANGER)["locked"] is True

    assert web_locked.read_bytes() == before


@on_windows
def test_a_web_count_that_stays_held_is_not_written_over(
        web_locked, hold, short_wait, monkeypatch, caplog):
    before = web_locked.read_bytes()
    holder, write = hold(web_locked), web_lockout._write

    def free_by_the_time_it_is_written(table, known):
        holder.let_go()
        write(table, known)
    monkeypatch.setattr(web_lockout, "_write", free_by_the_time_it_is_written)

    assert web_lockout.status(STRANGER)["failed_attempts"] == 0
    with pytest.raises(file_lock.LockNotHeld):
        web_lockout.take_attempt(STRANGER)
    with caplog.at_level(logging.WARNING):
        web_lockout.record_success(OWNER)

    holder.let_go()
    assert web_locked.read_bytes() == before
    assert "after a sign-in" in caplog.text


PASS = "test-pass-123"


def test_a_web_count_closed_to_the_account_starts_from_nothing(
        web_locked, unreadable, short_wait):
    unreadable(web_locked)

    assert web_lockout.take_attempt(STRANGER)["locked"] is False

    assert [count["failed_attempts"] for count in kept(web_locked)["counts"].values()] == [1]


@pytest.mark.parametrize("short_of", [errno.EMFILE, errno.ENFILE, errno.ENOMEM])
def test_a_web_lock_outlasts_a_shortage_that_passes(web_locked, reads, short_of):
    before = web_locked.read_bytes()
    reads(WEB, 1, error=lambda: OSError(short_of, os.strerror(short_of)))

    with pytest.raises(file_lock.NotRead):
        web_lockout.take_attempt(STRANGER)

    assert web_locked.read_bytes() == before and web_lockout.status(STRANGER)["locked"]


@pytest.fixture
def web(home, monkeypatch):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", PASS)
    bus = EventBus()
    made, _io = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus),
                           host_shell_loopback=True)
    yield made
    made.extensions["cc_begin_close"]()


def sign_in(web, password=PASS):
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    client = web.test_client()
    return client, client.get("/", headers={"Authorization": "Basic " + token})


def signed_in(web):
    client = web.test_client()
    with client.session_transaction() as kept_here:
        kept_here.update(authenticated=True, user="admin", csrf="tok",
                         cred_gen=web.extensions["cc_web_credentials"].generation)
    return client


@on_windows
@pytest.mark.parametrize("share", [0, 1], ids=["not readable", "not replaceable"])
@pytest.mark.parametrize("password", [PASS, "wrong"])
def test_a_web_sign_in_is_told_to_try_again_while_its_count_stays_held(
        home, web, hold, short_wait, share, password):
    web_lockout.take_attempt("127.0.0.1")
    path = home.state / WEB
    before = path.read_bytes()
    holder = hold(path, share)

    client, refused = sign_in(web, password)

    assert refused.status_code == 503 and refused.headers["Retry-After"] == "1"
    assert "in use by another program" in refused.text and "Try again" in refused.text
    with client.session_transaction() as kept_here:
        assert not kept_here.get("authenticated")
    holder.let_go()
    assert path.read_bytes() == before
    assert sign_in(web)[1].status_code == 302


@pytest.mark.parametrize("password, answer", [(PASS, 302), ("wrong", 401)])
def test_a_web_sign_in_is_judged_when_its_count_is_closed_to_the_account(
        home, web, unreadable, short_wait, password, answer):
    web_lockout.take_attempt("127.0.0.1")
    unreadable(home.state / WEB)

    assert sign_in(web, password)[1].status_code == answer


@on_windows
def test_the_web_password_is_not_changed_while_the_count_stays_held(home, web, hold, short_wait):
    web_lockout.take_attempt("127.0.0.1")
    path = home.state / WEB
    before = path.read_bytes()
    holder = hold(path)

    refused = signed_in(web).post(
        "/api/web-password", headers={"X-CSRF-Token": "tok"},
        json={"current_password": PASS, "new_password": "a-new-pass-456"})

    assert refused.status_code == 503
    assert "in use by another program" in refused.get_json()["error"]
    assert refused.get_json()["error"].endswith("Nothing was changed.")
    holder.let_go()
    assert path.read_bytes() == before
    assert web.extensions["cc_web_credentials"].verify("admin", PASS)


@on_windows
def test_a_gate_change_in_the_workspace_says_that_the_file_is_in_use(
        home, web, hold, short_wait, monkeypatch):
    home.with_password("p0")
    prove, holders = access_gate.prove, []

    def held_after_the_proof(current=None):
        proven = prove(current)
        holders.append(hold(home.gate_file, share=1))
        return proven
    monkeypatch.setattr(access_gate, "prove", held_after_the_proof)

    refused = signed_in(web).post("/api/gate/password", headers={"X-CSRF-Token": "tok"},
                                  json={"new": "p-new", "current": "p0"})

    assert refused.status_code == 409 and refused.get_json()["error"] == "in_use"
    assert "in use by another program" in refused.get_json()["message"]
    for holder in holders:
        holder.let_go()
    assert pk.verify_admin_password("p0") and vault.factors() == ["password"]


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
