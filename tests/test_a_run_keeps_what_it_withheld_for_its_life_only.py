"""Remember passwords only for the current run. Keeping them longer would let a signed-in
client test guesses by watching what disappears.

While recording, mask later lines using earlier passwords without rewriting prior records.
Playback masks all resolved steps before reporting progress. The board receives the original
text.
"""
from __future__ import annotations

import logging

import pytest

from src.core import macro_recorder
from src.core.command_secrets import Run, lines_without_secrets, without_secrets
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from tests import test_macro_recording as recording
from tests.support.macro_runs import NO_BOARD

# The recorder's fixtures, which pytest finds here by name.
clock, recorder = recording.clock, recording.recorder

PASSWORD = "ZXMACRO93A7"


@pytest.mark.parametrize("lines, shown", [
    (["join -a 0 -p Home", "ssid -a -n HOME"],
     [("join -a 0 -p [removed]", True), ("ssid -a -n [removed]", True)]),
    (["join -a 0 -p", "Home"], [("join -a 0 -p", False), ("[removed]", True)]),
    (["scanall", "stopscan"], [("scanall", False), ("stopscan", False)]),
], ids=["a password met before", "a password on the next line", "no password"])
def test_a_run_masks_each_line_by_what_it_met_before(lines, shown):
    run = Run()

    assert [run.without_secrets(line) for line in lines] == shown


def test_a_limit_a_line_met_before_its_password_is_not_rewritten():
    run = Run()

    assert run.without_secrets("ssid -a -n Home") == ("ssid -a -n Home", False)
    assert run.without_secrets("join -a 0 -p Home") == ("join -a 0 -p [removed]", True)


def test_a_line_that_lost_only_a_word_says_it_lost_something():
    run = Run()
    run.without_secrets("join -a 0 -p Home")

    assert run.without_secrets("apcred Home") == ("apcred [removed]", True)


@pytest.mark.parametrize("mask", [
    lambda line: lines_without_secrets([line])[0][0], lambda line: without_secrets(line)[0],
    lambda line: Run().without_secrets(line)[0]],
    ids=["lines_without_secrets", "without_secrets", "a run each"])
def test_two_runs_share_nothing(mask):
    assert mask("join -a 0 -p Home") == "join -a 0 -p [removed]"
    assert mask("ssid -a -n Home") == "ssid -a -n Home"
    assert without_secrets("ssid -a -n Home") == ("ssid -a -n Home", False)


def debug_records(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records
            if record.name == macro_recorder.__name__ and record.levelno == logging.DEBUG]


def test_a_recorded_step_is_logged_without_a_password_of_an_earlier_step(
        recorder, clock, caplog):
    recorder.start_recording("COM7")

    with caplog.at_level(logging.DEBUG, logger=macro_recorder.__name__):
        assert recorder.record_command(f"join -a 0 -p {PASSWORD}")
        clock(1.5)
        assert recorder.record_command(f"ssid -a -n {PASSWORD}")

    assert debug_records(caplog) == [
        "Macro recorded: join -a 0 -p [removed] (delay=0ms)",
        "Macro recorded: ssid -a -n [removed] (delay=1500ms)",
    ]
    assert [step.command for step in recorder.stop_recording().steps] == [
        "join -a 0 -p {{SECRET_1}}", "ssid -a -n {{SECRET_1}}"]


def test_a_recorded_step_after_a_bare_password_flag_is_logged_as_removed(
        recorder, clock, caplog):
    recorder.start_recording("COM7")

    with caplog.at_level(logging.DEBUG, logger=macro_recorder.__name__):
        assert recorder.record_command("join -a 0 -p")
        clock(2.0)
        assert recorder.record_command(PASSWORD)

    assert debug_records(caplog) == [
        "Macro recorded: join -a 0 -p (delay=0ms)",
        "Macro recorded: [removed] (delay=2000ms)",
    ]
    assert [step.command for step in recorder.stop_recording().steps] == [
        "join -a 0 -p", "{{SECRET_1}}"]


def test_a_recording_that_ended_takes_nothing_into_the_next(recorder, clock, caplog):
    recorder.start_recording("COM7")
    assert recorder.record_command(f"join -a 0 -p {PASSWORD}")
    recorder.stop_recording()
    recorder.start_recording("COM7")

    with caplog.at_level(logging.DEBUG, logger=macro_recorder.__name__):
        assert recorder.record_command(f"ssid -a -n {PASSWORD}")

    assert debug_records(caplog) == [f"Macro recorded: ssid -a -n {PASSWORD} (delay=0ms)"]
    assert [step.command for step in recorder.stop_recording().steps] == [
        f"ssid -a -n {PASSWORD}"]


@pytest.mark.parametrize("commands, progress", [
    ([f"join -a 0 -p {PASSWORD}", f"ssid -a -n {PASSWORD}"],
     ["Sending: join -a 0 -p [removed]", "Sending: ssid -a -n [removed]"]),
    ([f"ssid -a -n {PASSWORD}", f"join -a 0 -p {PASSWORD}"],
     ["Sending: ssid -a -n [removed]", "Sending: join -a 0 -p [removed]"]),
], ids=["the password first", "the password in a later step"])
def test_a_macro_s_progress_is_masked_as_one_run_before_its_first_step(
        tmp_path, commands, progress):
    sent: list[str] = []
    messages: list[str] = []
    MacroRecorder(macros_dir=tmp_path).play(
        Macro("Steps", steps=[MacroStep(command) for command in commands]),
        sent.append, armed=True, async_=False,
        progress_callback=lambda _index, _total, message: messages.append(message), **NO_BOARD)

    assert sent == commands
    assert messages == [*progress, "Playback complete"]
