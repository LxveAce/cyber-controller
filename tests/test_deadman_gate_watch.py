"""Following a connection's lines to know whether the board is waiting at its Dead Man's Switch
prompt, and answering that prompt exactly once."""
from __future__ import annotations

import threading

from src.core.deadman_auth import (
    PROMPT,
    REFUSED,
    UNLOCKED,
    GateWatch,
    attempts_left,
    gate_line,
)

PROMPT_LINE = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."
WRONG_LINE = "suicide-gate: wrong. attempts left: 1"


def test_gate_lines_are_recognised():
    assert gate_line(PROMPT_LINE) == PROMPT
    assert gate_line(WRONG_LINE) == REFUSED
    assert gate_line("suicide-gate: locked for 30s.") == REFUSED
    assert gate_line("SM_AUTH_OK") == UNLOCKED
    assert gate_line('SM>{"cmd":"STATUS","armed":1}') is None
    assert gate_line("ESP32 Marauder v1.9.1") is None


def test_a_scan_result_carrying_the_gate_words_is_not_the_gate():
    assert gate_line("ESSID: suicide-gate: enter") is None
    assert gate_line("[2] SSID: attempts left: 0,") is None
    watch = GateWatch()
    watch.feed("ESSID: suicide-gate: enter")
    assert watch.gated is False


def test_a_bare_attempt_count_from_other_firmware_is_not_the_gate():
    assert gate_line("attempts left: 3") is None
    watch = GateWatch()
    watch.feed("Attempts remaining: 2")
    assert watch.gated is False


def test_attempts_left_is_read_when_the_firmware_reports_it():
    assert attempts_left(WRONG_LINE) == 1
    assert attempts_left("DMS: wrong password, attempts remaining: 3") == 3
    assert attempts_left("suicide-gate: locked for 30s.") is None


def test_a_prompt_gates_the_port_and_ordinary_output_does_not_lift_it():
    watch = GateWatch()
    assert watch.gated is False
    watch.feed(PROMPT_LINE)
    watch.feed("rst:0x1 (POWERON_RESET),boot:0x13")
    assert watch.gated is True
    assert watch.prompt == PROMPT_LINE


def test_a_refusal_alone_gates_the_port():
    watch = GateWatch()
    watch.feed("suicide-gate: locked for 30s.")
    assert watch.gated is True
    assert watch.notice == "suicide-gate: locked for 30s."


def _gated():
    watch = GateWatch()
    watch.feed(PROMPT_LINE)
    return watch


def test_unlock_writes_one_line_and_reports_a_refusal():
    watch, sent = _gated(), []

    def send(line):
        sent.append(line)
        watch.feed(WRONG_LINE)
        watch.feed(PROMPT_LINE)

    assert watch.unlock("hunter2", send, timeout=1) == REFUSED
    assert sent == ["hunter2"]
    assert watch.gated is True
    assert watch.attempts_left == 1
    assert watch.notice == WRONG_LINE


def test_unlock_is_accepted_when_the_firmware_boots():
    watch, sent = _gated(), []

    def send(line):
        sent.append(line)
        watch.feed("ESP32 Marauder v1.9.1")

    assert watch.unlock("hunter2", send, timeout=1) == UNLOCKED
    assert sent == ["hunter2"]
    assert watch.gated is False


def test_an_echo_of_the_password_is_not_a_boot():
    watch = _gated()

    def send(line):
        watch.feed(line)
        watch.feed('SM>{"cmd":"STATUS","armed":1}')

    assert watch.unlock("hunter2", send, timeout=0.05) is None
    assert watch.gated is True


def test_a_board_that_restarts_into_the_prompt_was_not_unlocked():
    # A wrong password can make the board restart: boot text first, then the prompt again.
    watch = _gated()

    def send(_line):
        watch.feed("rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)")
        threading.Timer(0.05, watch.feed, args=(PROMPT_LINE,)).start()

    assert watch.unlock("nope", send, timeout=1, settle=2) == REFUSED
    assert watch.gated is True


def test_an_unlock_is_reported_once_the_prompt_stays_away():
    watch = _gated()
    before = watch.lifted_at
    assert watch.unlock("hunter2", lambda line: watch.feed("ESP32 Marauder v1.9.1"),
                        timeout=1, settle=0.05) == UNLOCKED
    assert watch.lifted_at > before


def test_a_late_answer_still_decides():
    silent = _gated()
    assert silent.unlock("hunter2", lambda line: None, timeout=0.05) is None
    assert silent.gated is True
    silent.feed("ESP32 Marauder v1.9.1")
    assert silent.gated is False

    refused = _gated()
    assert refused.unlock("nope", lambda line: None, timeout=0.05) is None
    refused.feed(WRONG_LINE)
    refused.feed("stray line")
    assert refused.gated is True


def test_the_answer_can_arrive_from_the_reader_thread():
    watch = _gated()

    def send(_line):
        threading.Timer(0.05, watch.feed, args=("ESP32 Marauder v1.9.1",)).start()

    assert watch.unlock("hunter2", send, timeout=2) == UNLOCKED


def test_a_failed_write_sends_nothing_more_and_keeps_the_gate():
    watch = _gated()

    def send(_line):
        raise ValueError("embedded control character")

    try:
        watch.unlock("bad\x00", send, timeout=0.05)
    except ValueError:
        pass
    watch.feed("stray line")
    assert watch.gated is True


def test_a_new_prompt_gates_an_unlocked_port_again():
    watch = _gated()
    watch.unlock("hunter2", lambda line: watch.feed("SM_AUTH_OK"), timeout=1)
    assert watch.gated is False
    watch.feed(PROMPT_LINE)
    assert watch.gated is True


def test_waiting_for_the_prompt_returns_as_soon_as_it_shows():
    watch = GateWatch()
    assert watch.wait_for_prompt(0.02) is False
    threading.Timer(0.05, watch.feed, args=(PROMPT_LINE,)).start()
    assert watch.wait_for_prompt(2) is True
