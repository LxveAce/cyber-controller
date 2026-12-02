"""Recording commands into steps, and reading a board's reply for a step that checks it."""
from __future__ import annotations

import logging
import threading
import time

import pytest

from src.core import macro_recorder
from src.core.macro_recorder import MAX_DELAY_MS, MAX_STEPS, MacroRecorder, ReplyReader


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(macro_recorder.time, "monotonic", lambda: now[0])

    def advance(seconds):
        now[0] += seconds
    return advance


@pytest.fixture
def recorder(tmp_path):
    return MacroRecorder(macros_dir=tmp_path)


def test_the_first_step_has_no_delay_and_the_rest_have_the_time_since_the_one_before(
        recorder, clock):
    recorder.start_recording("COM7", protocol="marauder")
    clock(12.0)
    assert recorder.record_command("scanall") is True
    clock(1.5)
    assert recorder.record_command("stopscan") is True
    clock(0.25)
    assert recorder.record_command("list -a") is True

    macro = recorder.stop_recording(name="")

    assert [(step.command, step.delay_ms) for step in macro.steps] == [
        ("scanall", 0), ("stopscan", 1500), ("list -a", 250)]
    assert macro.device_protocol == "marauder" and macro.name == ""


def test_a_recorded_password_stays_in_the_macro_but_not_the_debug_log(recorder, clock,
                                                                      caplog):
    command = "join -a 3 -p hunter2 and more"
    recorder.start_recording("COM7")

    with caplog.at_level(logging.DEBUG, logger=macro_recorder.__name__):
        assert recorder.record_command(command)

    assert recorder.stop_recording().steps[0].command == command
    assert [record.getMessage() for record in caplog.records
            if record.name == macro_recorder.__name__ and record.levelno == logging.DEBUG] == [
        "Macro recorded: join -a 3 -p [removed] (delay=0ms)",
    ]


def test_a_command_sent_to_another_port_is_left_out(recorder):
    recorder.start_recording("COM7")
    assert recorder.record_command("scanall", port="COM8") is False
    assert recorder.record_command("stopscan", port="COM7") is True
    assert recorder.record_command("reboot") is True  # a caller that names no port

    assert [s.command for s in recorder.stop_recording().steps] == ["stopscan", "reboot"]


def test_nothing_is_recorded_when_no_recording_is_running(recorder):
    assert recorder.recording_status() is None
    assert recorder.record_command("scanall", port="COM7") is False
    with pytest.raises(RuntimeError):
        recorder.stop_recording()


def test_a_delay_longer_than_a_step_may_hold_is_recorded_as_the_longest(recorder, clock):
    recorder.start_recording("COM7")
    recorder.record_command("scanall")
    clock(2 * 3600)
    recorder.record_command("stopscan")

    assert recorder.stop_recording().steps[1].delay_ms == MAX_DELAY_MS


def test_a_full_recording_takes_no_more_steps_and_counts_what_it_left_out(recorder):
    recorder.start_recording("COM7")
    for number in range(MAX_STEPS):
        assert recorder.record_command(f"step {number}") is True
    assert recorder.record_command("one too many") is False
    assert recorder.record_command("two too many") is False

    assert recorder.recording_status() == {"port": "COM7", "steps": MAX_STEPS, "dropped": 2}
    macro = recorder.stop_recording()
    assert len(macro.steps) == MAX_STEPS and macro.steps[-1].command == f"step {MAX_STEPS - 1}"
    assert recorder.recording_dropped == 2

    recorder.start_recording("COM7")
    assert recorder.recording_status() == {"port": "COM7", "steps": 0, "dropped": 0}
    with pytest.raises(RuntimeError):
        recorder.start_recording("COM8")


# ── the reply a step checks ───────────────────────────────────────────

def test_the_reply_is_what_arrived_since_the_step_was_sent():
    replies = ReplyReader()
    replies.feed("left over from the step before")
    replies.clear()
    replies.feed("Starting AP scan")
    replies.feed("Stop with stopscan")

    started = time.monotonic()
    text = replies.read(5.0)

    assert text == "Starting AP scan\nStop with stopscan"
    assert time.monotonic() - started < 2.0  # the board went quiet, so it did not wait it out


def test_a_board_that_says_nothing_is_waited_for_and_then_read_as_empty():
    replies = ReplyReader()
    started = time.monotonic()

    assert replies.read(0.2) == ""
    assert 0.15 <= time.monotonic() - started < 2.0


def test_a_reply_that_arrives_while_waiting_is_read():
    replies = ReplyReader()
    threading.Timer(0.1, replies.feed, args=("late answer",)).start()

    assert replies.read(5.0) == "late answer"


def test_a_board_that_keeps_printing_is_read_until_the_time_is_up(monkeypatch):
    monkeypatch.setattr(ReplyReader, "QUIET_SECONDS", 0.2)
    replies = ReplyReader()
    stop = threading.Event()

    def chatter():
        number = 0
        while not stop.is_set():
            replies.feed(f"line {number}")
            number += 1
            time.sleep(0.02)

    thread = threading.Thread(target=chatter, daemon=True)
    thread.start()
    try:
        started = time.monotonic()
        text = replies.read(0.6)
        assert 0.5 <= time.monotonic() - started < 3.0
        assert text.startswith("line 0\nline 1")
    finally:
        stop.set()
        thread.join(2)


def test_one_step_keeps_a_bounded_amount_of_text():
    replies = ReplyReader()
    for _ in range(1000):
        replies.feed("x" * 100)

    assert len(replies.read(0.0)) == ReplyReader.MAX_CHARS
