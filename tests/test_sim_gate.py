"""The gate model, property by property. Each test names the firmware lines it follows:
GI is ``GateInput_serial.cpp`` and BG is ``BootGate.cpp`` in deadmans-switch 1.0.0,
``firmware/bootgate/``.
"""
from __future__ import annotations

import json

import pytest

from tests.support.sim_gate import (
    ARM_ERROR,
    CONFIRM,
    DISARM_ERROR,
    PROMPT,
    SET_PASSWORD_ERROR,
    WIPE_REDIRECT,
    BootLog,
    Gate,
    Printed,
    Silent,
    wrong_line,
)

PASSWORD = "hunter2"


class Behind:
    """Stands for the firmware the gate lets through: it says it booted and keeps what it gets."""

    def __init__(self):
        self.got = b""

    def power_on(self, now):
        return [Printed(now, "firmware booted")]

    def write(self, data, now):
        self.got += data
        return []

    def due(self, now):
        return []


def gate(**options):
    board = Gate(PASSWORD, **options)
    board.power_on(0.0)
    return board


def say(board, text, now=100.0):
    """Write one line with LF and return what the board printed."""
    return [printed.line for printed in board.write(text.encode() + b"\n", now)]


# ── the prompt ────────────────────────────────────────────────────────

def test_the_prompt_is_printed_once_at_boot_and_never_again():
    """GI:127-132 prints it. BG:210 calls that once, before the loop."""
    board = Gate(PASSWORD)

    assert [p.line for p in board.power_on(0.0)] == ["", PROMPT]

    said = []
    for line in ("wrong one", "", "SM_STATUS", "   ", "wrong two", "wipe", ""):
        said += say(board, line)
    assert PROMPT not in said and "" not in said
    assert [p.line for p in board.power_on(500.0)] == ["", PROMPT], "a restart prints it again"


# ── what a line costs ─────────────────────────────────────────────────

@pytest.mark.parametrize("line", ["scanall", "help", "hunter3", "HUNTER2", "unlock", "wiped",
                                  "sm", "#scanall", "unlock hunter3", "hunter2 "])
def test_any_other_line_that_is_not_empty_is_a_password_attempt(line):
    """GI:355-364 takes the line as the password. BG:256-263 counts a wrong one."""
    board = gate()

    assert say(board, line) == [wrong_line(4)]
    assert board.attempts_spent == 1 and board.attempt_count == 1


@pytest.mark.parametrize("line", ["", " ", "\t  ", "unlock ", "unlock   \t"])
def test_an_empty_line_costs_nothing(line):
    """GI:299-300 trims. GI:358-362: no secret, no attempt. GI:108-113: `unlock` and nothing."""
    board = gate()

    assert say(board, line) == []
    assert board.attempts_spent == 0


@pytest.mark.parametrize("line", [PASSWORD, "unlock " + PASSWORD, "UNLOCK " + PASSWORD,
                                  "unlock \t  " + PASSWORD, "  " + PASSWORD,
                                  "\tunlock " + PASSWORD])
def test_the_right_password_boots_the_firmware_and_resets_the_count(line):
    """GI:104-119 takes the password bare or after `unlock`. BG:249-254 boots."""
    behind = Behind()
    board = gate(behind=behind, attempts_before=3)

    assert say(board, line) == ["firmware booted"]
    assert board.unlocked and board.attempt_count == 0 and board.attempts_spent == 0
    board.write(b"scanall\n", 101.0)
    assert behind.got == b"scanall\n", "what follows goes to the firmware"


def test_a_wrong_attempt_is_answered_with_what_is_left_and_then_silence():
    """BG:303-308 prints the refusal (GI:367-371) and waits. BG:168-175: half a second for each
    attempt so far, three seconds at most. What arrives meanwhile is read afterwards."""
    board = gate(max_attempts=9)

    first = board.write(b"wrong\n", 10.0)
    assert first == [Printed(10.0, wrong_line(8))]
    during = board.write(b"again\n", 10.1)
    assert during == [Printed(10.5, wrong_line(7))], "read when the half second was over"
    waits = []
    now = 100.0
    for _ in range(6):
        board.write(b"x\n", now)
        waits.append(board.write(b"SM_STATUS\n", now)[0].at - now)
        now += 100.0
    assert waits == [1.5, 2.0, 2.5, 3.0, 3.0, 3.0]


def test_at_the_limit_the_board_erases_itself_and_says_nothing_first():
    """BG:281-300: "Do NOT telegraph it". Nothing is printed before or after."""
    board = gate(max_attempts=3)

    assert say(board, "one") == [wrong_line(2)]
    assert say(board, "two") == [wrong_line(1)]
    assert say(board, "three") == []
    assert board.erased and board.erased_by == "ATTEMPTS" and board.attempts_spent == 3
    assert say(board, PASSWORD) == [] and say(board, "SM_STATUS") == []
    assert board.power_on(900.0) == [], "nothing is left to boot"


def test_the_count_survives_a_restart():
    """BG:259-263 saves the count before it answers, so a power cycle does not rewind it."""
    board = gate(max_attempts=3)
    say(board, "one")
    say(board, "two")

    board.power_on(500.0)

    assert board.attempt_count == 2
    assert say(board, "three", now=600.0) == []
    assert board.erased_by == "ATTEMPTS"


# ── how a line is made ────────────────────────────────────────────────

def test_a_partial_line_waits_and_the_next_line_end_submits_it():
    """GI:72-99 reads to a line end. Nothing ends a line but CR or LF."""
    board = gate()

    assert board.write(b"scan", 10.0) == []
    assert board.attempts_spent == 0
    assert [p.line for p in board.write(b"\n", 11.0)] == [wrong_line(4)]
    assert board.attempts_spent == 1


def test_a_line_end_sent_on_its_own_submits_what_was_left_in_the_buffer():
    """The same lines of GI. This is why even an empty line is not free on a real board:
    it submits whatever was typed, or arrived as noise, before it."""
    board = gate(behind=Behind())
    board.write(PASSWORD.encode(), 10.0)

    assert [p.line for p in board.write(b"\r", 11.0)] == ["firmware booted"]


@pytest.mark.parametrize("ending", [b"\n", b"\r", b"\r\n", b"\n\r"])
def test_cr_lf_or_both_end_one_line(ending):
    """GI:81-88: either ends it, and a second one already waiting is swallowed."""
    board = gate()

    board.write(b"wrong" + ending, 10.0)

    assert board.attempts_spent == 1


def test_backspace_and_delete_edit_the_line_and_print_nothing():
    """GI:90-93."""
    behind = Behind()
    board = gate(behind=behind)

    out = board.write(b"\x08\x7fhunterXY\x08\x7f2\n", 10.0)

    assert [p.line for p in out] == ["firmware booted"] and board.attempts_spent == 0


def test_a_long_line_keeps_95_characters_and_a_long_secret_63():
    """GI:44 and 94: the buffer. GI:114: the secret."""
    long_password = "p" * 63
    board = Gate(long_password, behind=Behind())
    board.power_on(0.0)
    assert say(board, "p" * 80) == ["firmware booted"], "the secret is the first 63"

    other = Gate("q" * 60, behind=Behind())
    other.power_on(0.0)
    # 40 spaces are trimmed after the buffer was filled, so only 55 of the 60 were kept.
    assert say(other, " " * 40 + "q" * 60) == [wrong_line(4)]


def test_two_minutes_without_a_line_end_loses_what_was_typed_and_costs_nothing():
    """GI:76: a read ends two minutes after it began. GI:290-296: no attempt, and the buffer
    of that read is gone."""
    board = gate(behind=Behind())

    board.write(b"hunt", 10.0)
    assert [p.line for p in board.write(b"er2\n", 131.0)] == [wrong_line(4)], "only er2 was left"

    fresh = gate(behind=Behind())
    fresh.write(b"hunt", 10.0)
    assert [p.line for p in fresh.write(b"er2\n", 119.0)] == ["firmware booted"]


# ── the dashboard commands ────────────────────────────────────────────

def test_sm_status_answers_with_the_count_and_costs_nothing():
    """GI:243-247 and 152-171. It is answered at the password prompt."""
    board = gate()
    say(board, "wrong")

    answer, = say(board, "sm_status")
    upper, = say(board, "  SM_STATUS extra words")

    assert answer == upper and answer.startswith("SM>")
    assert json.loads(answer[3:]) == {"cmd": "STATUS", "provisioned": True, "armed": 1,
                                      "deadman": 1, "max_att": 5, "att_ct": 1, "wipe_armed": 0,
                                      "resume_count": 0}
    assert board.attempts_spent == 1


def test_the_other_dashboard_commands_answer_and_cost_nothing():
    """GI:248-274."""
    board = gate()

    info, = say(board, "SM_INFO")
    assert json.loads(info[3:])["fw_version"] == "1.0.0"
    assert say(board, "SM_ARM") == [ARM_ERROR]
    assert say(board, "sm_disarm " + PASSWORD) == [DISARM_ERROR]
    assert say(board, "SM_SET_PASSWORD old new") == [SET_PASSWORD_ERROR]
    for line in (ARM_ERROR, DISARM_ERROR, SET_PASSWORD_ERROR):
        assert json.loads(line[3:])["error"]
    assert board.attempts_spent == 0 and not board.confirming_erase


# ── erasing on request ────────────────────────────────────────────────

@pytest.mark.parametrize("line", ["wipe", "WIPE", "  wipe", "wipe now", "Wipe\tplease"])
def test_wipe_asks_for_the_password_and_an_empty_line_backs_out(line):
    """GI:320-328 asks. GI:342-346: an empty answer aborts with no attempt."""
    board = gate()

    assert say(board, line) == [CONFIRM]
    assert board.confirming_erase and board.attempts_spent == 0
    assert say(board, "") == []
    assert not board.confirming_erase and board.attempts_spent == 0 and not board.erased


def test_a_wrong_password_at_the_confirmation_is_an_attempt_and_no_erase():
    """GI:348-352 hands it over with the erase flag. BG:257: a wrong one is a failed attempt."""
    board = gate()
    say(board, "wipe")

    assert say(board, "not it") == [wrong_line(4)]
    assert board.attempts_spent == 1 and not board.erased and not board.confirming_erase


@pytest.mark.parametrize("answer", [PASSWORD, "unlock " + PASSWORD])
def test_the_right_password_at_the_confirmation_erases_the_board(answer):
    """BG:236-240. GI:340: the `unlock` prefix is stripped at the confirmation too, so an
    unlock sent to a board that is asking this erases it."""
    board = gate(behind=Behind())
    say(board, "wipe")

    assert say(board, answer) == []
    assert board.erased_by == "HOST_WIPE" and not board.unlocked


def test_at_the_confirmation_sm_status_is_read_as_the_password():
    """GI:331-352 reads one line and checks no command in it."""
    board = gate()
    say(board, "wipe")

    assert say(board, "SM_STATUS") == [wrong_line(4)]
    assert board.attempts_spent == 1


def test_the_confirmation_is_dropped_after_two_minutes_with_no_line():
    """GI:332-335: a timeout backs out. Nothing is printed when it does."""
    board = gate(behind=Behind())
    board.write(b"wipe\n", 10.0)
    assert board.confirming_erase

    out = board.write(PASSWORD.encode() + b"\n", 131.0)

    assert [p.line for p in out] == ["firmware booted"], "it was read as an unlock again"
    assert not board.erased


def test_sm_wipe_says_it_redirects_and_then_asks_like_wipe():
    """GI:275-282, then GI:311-313."""
    board = gate()

    assert say(board, "SM_WIPE") == [WIPE_REDIRECT, CONFIRM]
    assert board.confirming_erase and board.attempts_spent == 0


@pytest.mark.parametrize("line", ["sm_hello", "SM_", "sm_statusx", "Sm_Info2 a b", "sm_secret"])
def test_any_other_line_that_begins_with_sm_opens_the_erase_confirmation(line):
    """GI:305-314. The comment there is about SM_WIPE. The code rewrites every sm_ line that
    was not handled to `wipe`."""
    board = gate()

    assert say(board, line) == [CONFIRM]
    assert board.confirming_erase and board.attempts_spent == 0


@pytest.mark.parametrize("password", ["sm_secret", "SM_Secret1", "wipe me now", "wipe"])
def test_a_password_that_looks_like_a_command_erases_the_board_when_typed_bare_twice(password):
    """The two lines above, together. The first bare entry opens the confirmation and the
    second, the same right password, confirms it. `unlock <password>` is not affected."""
    board = Gate(password, behind=Behind())
    board.power_on(0.0)

    assert say(board, password) == [CONFIRM]
    assert say(board, password) == []
    assert board.erased_by == "HOST_WIPE" and board.attempts_spent == 0

    safe = Gate(password, behind=Behind())
    safe.power_on(0.0)
    assert say(safe, "unlock " + password) == ["firmware booted"]
    assert safe.unlocked and not safe.erased


# ── boards around the gate ────────────────────────────────────────────

def test_a_board_that_is_starting_prints_its_log_and_then_the_prompt():
    board = BootLog(["ets Jul 29 2019 12:21:46", "rst:0x1 (POWERON_RESET)", "entry 0x400805e4"],
                    Gate(PASSWORD, behind=Behind()), seconds=1.5)

    out = board.power_on(10.0)

    assert [p.line for p in out] == ["ets Jul 29 2019 12:21:46", "rst:0x1 (POWERON_RESET)",
                                     "entry 0x400805e4", "", PROMPT]
    assert [p.at for p in out] == [10.0, 10.5, 11.0, 11.5, 11.5]


def test_a_line_written_while_the_board_is_starting_is_an_attempt_once_the_gate_reads():
    """The UART holds it. This is the connect-too-early case: the app has not seen the prompt
    yet, and whatever it sends is typed into the gate."""
    gate_ = Gate(PASSWORD, behind=Behind())
    board = BootLog(["boot"], gate_, seconds=2.0)
    board.power_on(10.0)

    out = board.write(b"help\n", 10.2)

    assert out == [Printed(12.0, wrong_line(4))]
    assert gate_.attempts_spent == 1


def test_a_silent_board_prints_nothing_and_ignores_everything():
    board = Silent()

    assert board.power_on(0.0) == [] and board.write(b"help\n", 1.0) == []
