"""What the app sends to a Dead Man's Switch gate, checked against a model of the firmware.

The gate reads a bare password that begins with ``sm_`` or ``wipe`` as a command, and both ask
to erase the board. So the app answers the gate with ``unlock <password>``, and while a board
asks to confirm an erase it writes nothing to it at all.
"""
from __future__ import annotations

import threading
import time

import pytest

from src.core import device_manager as dm_module
from src.core.deadman_auth import (
    ERASE_ASKED,
    LIFTED_UNTYPED,
    REFUSED,
    UNLOCKED,
    DeadManAuth,
    EraseAsked,
    GateNotShowing,
    GateWatch,
    gate_line,
    unlock_line,
)
from src.core.device_manager import DeviceManager, Origin, PortGated, PortState, SendRefused
from src.models.device import Device
from tests.support.sim_devices import SimConnection
from tests.support.sim_gate import CONFIRM, PROMPT, Gate, Printed, wrong_line

PERSON = Origin.PERSON

#: Passwords the gate reads as a command when they are typed bare.
COMMAND_LIKE = ["sm_secret", "SM_Secret1", "sm_status", "wipe me now", "wipe"]
ORDINARY = ["hunter2", "unlock", "unlock me", "correct horse battery staple", "p" * 63]


class Booted:
    """The firmware behind the gate: it says it booted and keeps what it is sent."""

    def __init__(self):
        self.got = b""

    def power_on(self, now):
        return [Printed(now, "ESP32 Marauder v1.20.0")]

    def write(self, data, now):
        self.got += data
        if data == b"help\n":
            return [Printed(now, line) for line in ("ESP32 Marauder v1.20.0", "  scanall")]
        return []

    def due(self, now):
        return []


class Typist:
    """A gate and a watch joined the way a serial port joins them: what is sent reaches the
    board as one line, and what the board prints is fed back at once."""

    def __init__(self, password, **options):
        self.behind = Booted()
        self.board = Gate(password, behind=self.behind, **options)
        self.watch = GateWatch()
        self.sent: list[str] = []
        self.restart()

    def restart(self):
        self._hear(self.board.power_on(time.monotonic()))

    def type(self, line):
        """A line from somewhere else: a terminal, another program."""
        self._hear(self.board.write(line.encode() + b"\n", time.monotonic()))

    def send(self, line):
        self.sent.append(line)
        self.type(line)

    def unlock(self, password):
        return self.watch.unlock(password, self.send, timeout=0.2)

    def _hear(self, printed):
        for item in printed:
            self.watch.feed(item.line)


@pytest.mark.parametrize("password", COMMAND_LIKE + ORDINARY)
def test_the_right_password_unlocks_whatever_it_looks_like(password):
    board = Typist(password)

    assert board.unlock(password) == UNLOCKED

    assert board.sent == ["unlock " + password]
    assert board.board.unlocked and not board.board.erased
    assert board.board.attempts_spent == 0
    assert board.watch.gated is False


@pytest.mark.parametrize("typed", ["sm_guess", "SM_WIPE", "sm_status", "wipe", "wipe it all",
                                   "nope", "unlock"])
def test_a_wrong_password_is_one_attempt_and_never_a_request_to_erase(typed):
    board = Typist("hunter2")

    assert board.unlock(typed) == REFUSED

    assert board.board.attempts_spent == 1 and board.watch.attempts_left == 4
    assert not board.board.confirming_erase and not board.board.erased
    assert board.watch.gated is True and board.watch.erase_asked is False


def test_the_attempts_spent_are_the_wrong_passwords_typed():
    board = Typist("sm_secret", max_attempts=9)

    for guess in ("sm_one", "wipe", "sm_two", "three"):
        assert board.unlock(guess) == REFUSED
    assert board.unlock("sm_secret") == UNLOCKED

    assert board.board.attempts_spent == 4 and not board.board.erased
    assert board.board.attempt_count == 0, "the right password reset the count"


def test_a_port_gated_by_a_refusal_alone_cannot_unlock_without_a_prompt():
    # The prompt went by before the port opened. A line typed since was refused.
    board = Gate("sm_secret", behind=Booted())
    board.power_on(0.0)
    watch, sent = GateWatch(), []
    for printed in board.write(b"help\n", 1.0):
        watch.feed(printed.line)
    assert watch.gated is True and watch.prompt == ""

    def send(line):
        sent.append(line)
        for printed in board.write(line.encode() + b"\n", 10.0):
            watch.feed(printed.line)

    with pytest.raises(GateNotShowing):
        watch.unlock("sm_secret", send, timeout=0.2)
    assert sent == [] and not board.erased


def test_unlock_line_follows_the_gate_that_spoke():
    assert unlock_line("sm_x", PROMPT) == "unlock sm_x"
    assert unlock_line("sm_x", wrong_line(2)) == "unlock sm_x"
    assert unlock_line("sm_x", "  Suicide-Gate : locked for 30s.") == "unlock sm_x"
    # No firmware is known to print these. They keep the bare password.
    for other in ("BOOTGATE: enter password", "SM_AUTH_REQ", "[LOCKED] Enter password", ""):
        assert unlock_line("sm_x", other) == "sm_x"


def test_another_prompt_is_still_answered_with_the_bare_password():
    watch, sent = GateWatch(), []
    watch.feed("BOOTGATE: enter password")

    def send(line):
        sent.append(line)
        watch.feed("BOOTGATE: unlocked")

    assert watch.unlock("hunter2", send, timeout=0.2) == UNLOCKED
    assert sent == ["hunter2"]


def test_the_qt_helper_answers_the_real_prompt_with_unlock_too():
    auth, sent = DeadManAuth(), []
    auth.set_auth_handler(lambda: "sm_secret")

    assert auth.check_line(PROMPT, sent.append) is True
    assert auth.check_line("BOOTGATE: enter password", sent.append) is True

    assert sent == ["unlock sm_secret", "sm_secret"]


def test_the_erase_question_is_recognised():
    assert gate_line(CONFIRM) == ERASE_ASKED
    assert gate_line("  " + CONFIRM.upper()) == ERASE_ASKED
    assert gate_line("SSID: " + CONFIRM) is None, "a network can be named anything"
    assert gate_line(PROMPT) != ERASE_ASKED, "the prompt mentions `wipe` too"


def test_the_erase_question_gates_the_port_and_refuses_the_unlock():
    board = Typist("hunter2")
    gatings = board.watch.gatings

    board.type("wipe")

    assert board.board.confirming_erase
    assert board.watch.gated is True and board.watch.erase_asked is True
    assert board.watch.notice == CONFIRM and board.watch.gatings == gatings
    with pytest.raises(EraseAsked):
        board.unlock("hunter2")
    assert board.sent == [], "the password would have erased the board"
    assert not board.board.erased and board.board.attempts_spent == 0


def test_the_question_alone_gates_a_port_that_never_showed_its_prompt():
    watch = GateWatch()

    watch.feed(CONFIRM)

    assert watch.gated is True and watch.erase_asked is True and watch.gatings == 1
    with pytest.raises(EraseAsked):
        watch.unlock("hunter2", lambda line: pytest.fail("nothing may be written"), timeout=0)


def test_the_qt_helper_sends_nothing_at_the_erase_question():
    auth, sent, results = DeadManAuth(), [], []
    auth.set_auth_handler(lambda: "hunter2")
    auth.set_result_handler(lambda ok, text: results.append((ok, text)))

    assert auth.check_line(CONFIRM, sent.append) is True

    assert sent == [] and results == [(False, CONFIRM)]


@pytest.mark.parametrize("line", ["", 'SM>{"cmd":"STATUS","armed":1}',
                                  "suicide-gate: something new"])
def test_the_question_stands_until_the_board_proves_it_is_over(line):
    # The firmware drops the question after two minutes or on an empty line, and prints
    # nothing when it does. Its own chatter and an empty line show nothing.
    watch = GateWatch()
    watch.feed(PROMPT)
    watch.feed(CONFIRM)

    watch.feed(line)

    assert watch.gated is True and watch.erase_asked is True


@pytest.mark.parametrize("line", ["rst:0x1 (POWERON_RESET),boot:0x13", "ESP32 Marauder v1.20.0",
                                  "hunter2", "unlock hunter2"])
def test_ordinary_output_after_the_question_ends_it(line):
    # The gate prints nothing after the question until a line is typed (GateInput_serial.cpp,
    # 327 to 331): a board that prints on is not asking it.
    watch = GateWatch("COM7")
    watch.feed(PROMPT)
    watch.feed(CONFIRM)

    watch.feed(line)

    assert (watch.gated, watch.erase_asked) == (False, False)
    assert watch.notice == LIFTED_UNTYPED.format(port="COM7")


def test_a_restart_ends_the_question_and_the_unlock_works_again():
    board = Typist("sm_secret")
    board.type("wipe")
    assert board.watch.erase_asked is True

    board.restart()

    assert board.watch.erase_asked is False and board.watch.gated is True
    assert board.watch.notice == "" and board.watch.prompt == PROMPT
    assert board.unlock("sm_secret") == UNLOCKED
    assert not board.board.erased and board.board.attempts_spent == 0


def test_a_refusal_ends_the_question():
    # Someone answered the question with a wrong password. The firmware counted it and is
    # reading passwords again (BootGate.cpp, 256 to 308).
    board = Typist("hunter2")
    board.type("wipe")
    board.type("not it")

    assert board.watch.erase_asked is False and board.watch.attempts_left == 4
    assert board.watch.notice == wrong_line(4)
    assert board.unlock("hunter2") == UNLOCKED
    assert not board.board.erased


def test_an_unlock_the_board_takes_for_a_request_to_erase_is_reported_as_that():
    # A line already in the board's buffer can turn the app's line into a command.
    board = Typist("hunter2")
    board.board.write(b"sm_", time.monotonic())

    assert board.unlock("hunter2") == ERASE_ASKED

    assert board.board.confirming_erase and board.watch.erase_asked is True
    with pytest.raises(EraseAsked):
        board.unlock("hunter2")
    assert board.sent == ["unlock hunter2"] and not board.board.erased


def test_a_late_erase_question_answers_the_unlock_and_drops_the_password():
    watch = GateWatch()
    watch.feed(PROMPT)
    assert watch.unlock("hunter2", lambda line: None, timeout=0) is None

    watch.feed(CONFIRM)

    assert watch.erase_asked is True and "hunter2" not in repr(vars(watch))
    watch.feed("ESP32 Marauder v1.20.0")
    assert watch.gated is False, "a board that prints on after the question is not asking it"
    assert watch.notice == LIFTED_UNTYPED.format(port="")


def test_the_watch_waits_for_writes_under_way_when_the_question_shows():
    lock = threading.RLock()
    watch = GateWatch(barrier=lock)
    fed = threading.Event()

    def feed():
        watch.feed(CONFIRM)
        fed.set()

    with lock:                               # a write is on its way out
        threading.Thread(target=feed).start()
        assert not fed.wait(0.1), "feed returned while a write was still under way"
    assert fed.wait(5)


@pytest.fixture
def plug(monkeypatch):
    def plug_(password="hunter2", **options):
        behind = Booted()
        conn = SimConnection("SIM1", Gate(password, behind=behind, **options))
        monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: conn)
        manager = DeviceManager(identify_on_connect=lambda: False)
        manager.add_device(Device(port=conn.port))
        manager.open_connection(conn.port)
        conn.power_on()
        return manager, conn, behind
    return plug_


def unlock(manager, password):
    return manager.unlock_gate("SIM1", password, timeout=0.2, settle=0)


@pytest.mark.parametrize("password", ["sm_secret", "wipe me now", "hunter2"])
def test_the_manager_unlocks_a_board_whose_password_looks_like_a_command(plug, password):
    manager, conn, behind = plug(password)
    assert manager.port_state("SIM1") is PortState.GATED

    assert unlock(manager, password) == UNLOCKED

    assert conn.written == [f"unlock {password}\n"]
    assert conn.board.unlocked and not conn.board.erased and conn.board.attempts_spent == 0
    manager.send_text("SIM1", "scanall", origin=PERSON)
    assert behind.got == b"scanall\n"


def test_an_unlocked_board_is_identified_by_its_own_firmware(plug):
    manager, conn, behind = plug("sm_secret")
    assert unlock(manager, "sm_secret") == UNLOCKED

    result = manager.identify("SIM1", origin=PERSON, timeout=0.2, settle=0)

    assert result.identified and not result.gated
    assert manager.port_state("SIM1") is PortState.IDENTIFIED
    assert conn.written[0] == "unlock sm_secret\n" and behind.got.startswith(b"help\n")
    assert conn.board.attempts_spent == 0


def test_the_manager_writes_nothing_to_a_board_that_asks_to_confirm_an_erase(plug):
    manager, conn, _behind = plug("hunter2")
    conn.typed(b"wipe\n")                      # in another program

    with pytest.raises(SendRefused) as refused:
        unlock(manager, "hunter2")
    assert "confirm an erase" in str(refused.value) and "Restart the board" in str(refused.value)
    assert "hunter2" not in str(refused.value)
    with pytest.raises(PortGated) as gated:
        manager.send_text("SIM1", "help", origin=PERSON)
    assert "confirm an erase" in str(gated.value) and "Unlock the board" not in str(gated.value)

    assert conn.written == []
    assert conn.board.confirming_erase and not conn.board.erased
    assert conn.board.attempts_spent == 0
    assert manager.gate("SIM1").erase_asked is True


def test_a_gate_known_from_a_refusal_alone_is_not_said_to_be_away(plug):
    manager, conn, _behind = plug("hunter2")
    conn.typed(b"help\n")
    manager._wires["SIM1"].watch.prompt = ""

    with pytest.raises(SendRefused) as refused:
        unlock(manager, "hunter2")

    assert str(refused.value) == (
        "SIM1 refused a line as a wrong password, but the app has not seen its prompt, so the "
        "password was not sent. Press the board's reset button: its prompt comes back and no try "
        "is used. If it has an arming switch, leave that armed, or the board erases itself as it "
        "starts.")
    assert conn.written == [] and conn.board.attempts_spent == 1


def test_an_unlock_goes_only_to_the_gate_it_was_reviewed_on(plug):
    manager, conn, _behind = plug("hunter2", max_attempts=9)
    reviewed = manager.gate_standing("SIM1")
    assert manager.unlock_gate("SIM1", "one", timeout=0.2, settle=0, reviewed=reviewed) == REFUSED

    for change in (lambda: None, lambda: conn.typed(b"two\n"), conn.power_on):
        change()
        with pytest.raises(SendRefused, match="changed after it was reviewed. Nothing was sent."):
            manager.unlock_gate("SIM1", "hunter2", timeout=0.2, settle=0, reviewed=reviewed)
    assert conn.written == ["unlock one\n"]
    now = manager.gate_standing("SIM1")
    assert manager.unlock_gate("SIM1", "hunter2", timeout=0.2, settle=0, reviewed=now) == UNLOCKED


def test_a_wipe_typed_in_the_terminal_before_the_gate_was_known_stops_at_the_question(plug):
    # The board booted before the port opened, so the app never saw the prompt and the port is
    # not gated. A person can type anything into it.
    behind = Booted()
    conn = SimConnection("SIM1", Gate("hunter2", behind=behind))
    conn.board.power_on(0.0)
    manager = DeviceManager(identify_on_connect=lambda: False)
    manager.add_device(Device(port=conn.port))
    from unittest import mock
    with mock.patch.object(dm_module, "SerialConnection", lambda *args, **kwargs: conn):
        manager.open_connection(conn.port)
    assert manager.port_state("SIM1") is PortState.UNKNOWN

    manager.send_text("SIM1", "wipe", origin=PERSON)

    assert manager.port_state("SIM1") is PortState.GATED
    for line in ("hunter2", "unlock hunter2", ""):
        with pytest.raises(PortGated):
            manager.send_text("SIM1", line, origin=PERSON)
    with pytest.raises(SendRefused):
        unlock(manager, "hunter2")
    assert conn.written == ["wipe\n"] and not conn.board.erased


def test_an_erase_question_that_arrives_while_an_unlock_waits_to_write_stops_it(plug):
    manager, conn, _behind = plug("hunter2")
    wire = manager._wires["SIM1"]
    outcome = []

    def waiting_unlock():
        try:
            outcome.append(unlock(manager, "hunter2"))
        except SendRefused as refusal:
            outcome.append(refusal)

    with wire.lock:                          # the port is busy, so the unlock waits to write
        thread = threading.Thread(target=waiting_unlock)
        thread.start()
        time.sleep(0.1)
        conn.typed(b"wipe\n")
    thread.join(5)

    assert isinstance(outcome[0], SendRefused) and "confirm an erase" in str(outcome[0])
    assert conn.written == [] and not conn.board.erased


def test_after_a_restart_the_manager_unlocks_again(plug):
    manager, conn, _behind = plug("sm_secret")
    conn.typed(b"wipe\n")
    with pytest.raises(SendRefused):
        unlock(manager, "sm_secret")

    conn.power_on()

    assert manager.gate("SIM1").erase_asked is False
    assert unlock(manager, "sm_secret") == UNLOCKED
    assert not conn.board.erased and conn.board.attempts_spent == 0
