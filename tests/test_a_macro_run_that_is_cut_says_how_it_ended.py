"""A macro reports its end once, even if the callback fails. Before propagating Ctrl+C or an
exit, report which step may have reached the board or how many were sent.
"""
from __future__ import annotations

import json
import logging
import threading

import pytest

from src.core.macro_recorder import NO_STOP_KNOWN, Macro, MacroRecorder, MacroStep
from src.core.serial_handler import nothing_written
from tests import test_web_macro_api as macro_api
from tests.support.macro_runs import NO_BOARD
from tests.test_a_macro_step_that_may_have_gone import (
    JOIN_MAY_HAVE_GONE,
    JOIN_MAY_HAVE_GONE_THEN_STOP,
)
from tests.test_macro_catalog import macro
from tests.test_macro_progress_shows_no_password import SECRET, finished_on_its_own_thread
from tests.test_web_macro_api import create, events

# The rig's fixtures, which pytest finds here by name.
_creds, rig, settings, folder, recorder, web = (
    macro_api._creds, macro_api.rig, macro_api.settings, macro_api.folder, macro_api.recorder,
    macro_api.web)


def logged(caplog) -> list[str]:
    """Every log record as the log file would hold it, traceback and all."""
    shape = logging.Formatter()
    return [shape.format(record) for record in caplog.records]


def _stops_the_run(player):
    def send(command):
        player.sent.append(command)
        if len(player.sent) == 1:
            player.recorder.stop_playback()
    return send


def _drops_the_link(player):
    def send(command):
        player.sent.append(command)
        raise OSError("link dropped")
    return send


class Player:
    """One run on the caller's thread, with what the board was sent and each call of the end."""

    def __init__(self, tmp_path):
        self.recorder = MacroRecorder(macros_dir=tmp_path)
        self.sent: list[str] = []
        self.ends: list[tuple[bool, str]] = []

    def keep(self, command):
        self.sent.append(command)

    def play(self, steps, send=None, complete=None, **kwargs):
        def keep_end(ok, message):
            self.ends.append((ok, message))

        return self.recorder.play(
            Macro("run", steps=[step if isinstance(step, MacroStep) else MacroStep(step)
                                for step in steps]),
            send or self.keep,
            complete_callback=complete or keep_end,
            armed=True,
            async_=False,
            **kwargs, **NO_BOARD
        )


@pytest.mark.parametrize("send, end", [
    (None, (True, "Playback complete")),
    (_stops_the_run, (False, f"Stopped at step 2/2 {NO_STOP_KNOWN}")),
    (_drops_the_link, (False, (
        "Step 1 of 2 may have reached the board: scanall. Sending it failed, so the app cannot "
        "tell whether the board got it. Step 2 was not sent. Check the board before you play "
        f"the macro again. {NO_STOP_KNOWN}"))),
], ids=["played through", "stopped", "a step that may have gone"])
def test_an_end_whose_callback_fails_is_said_once_and_the_failure_is_logged_by_its_kind(
        tmp_path, caplog, send, end):
    caplog.set_level(logging.DEBUG)
    player = Player(tmp_path)

    def complete(ok, message):
        player.ends.append((ok, message))
        raise RuntimeError("never shown")

    started = player.play(["scanall", "stopscan"], send and send(player), complete)

    assert started is True
    assert player.ends == [end]
    assert not player.recorder.is_playing
    assert [record for record in caplog.records if record.levelno == logging.ERROR
            and "RuntimeError" in record.getMessage()]
    assert [text for text in logged(caplog) if "never shown" in text] == []


class Cut(BaseException):
    """An interruption outside the Exception hierarchy, like Ctrl+C or SystemExit."""


def cut_at(player, step, raised, *, kept=True):
    """A send that keeps each step and raises *raised* at *step* (from 1), after keeping it
    when *kept*."""
    def send(command):
        if len(player.sent) + 1 == step:
            if kept:
                player.sent.append(command)
            raise raised
        player.sent.append(command)
    return send


@pytest.mark.parametrize("kind", [Cut, KeyboardInterrupt, SystemExit])
def test_a_step_cut_while_it_was_sent_may_have_gone_and_the_cut_goes_on(tmp_path, caplog, kind):
    caplog.set_level(logging.DEBUG)
    player = Player(tmp_path)
    messages: list[str] = []
    commands = ["scanall", f"join -a 0 -p {SECRET}", "stopscan"]
    raised = kind()

    with pytest.raises(kind) as caught:
        player.play(commands, cut_at(player, 2, raised),
                    progress_callback=lambda _index, _total, message: messages.append(message))

    assert caught.value is raised
    assert player.sent == commands[:2]
    assert player.ends == [(False, f"{JOIN_MAY_HAVE_GONE} {NO_STOP_KNOWN}")]
    assert [text for text in [*messages, *(message for _ok, message in player.ends),
                              *logged(caplog)] if SECRET in text] == []
    assert not player.recorder.is_playing


def test_a_step_cut_before_any_of_it_was_written_was_not_sent_and_the_cut_goes_on(tmp_path):
    player = Player(tmp_path)
    raised = nothing_written(Cut(), 7)

    with pytest.raises(Cut) as caught:
        player.play(["scanall", "stopscan"], cut_at(player, 1, raised, kept=False))

    assert caught.value is raised
    assert player.sent == []
    assert player.ends == [(False, "Send error at step 1: nothing was sent.")]


def test_a_cut_step_whose_end_cannot_be_shown_still_lets_the_cut_go_on(tmp_path):
    player = Player(tmp_path)
    raised = Cut()

    def complete(ok, message):
        player.ends.append((ok, message))
        raise RuntimeError("could not show it")

    with pytest.raises(Cut) as caught:
        player.play(["scanall", f"join -a 0 -p {SECRET}", "stopscan"],
                    cut_at(player, 2, raised), complete)

    assert caught.value is raised
    assert player.ends == [(False, f"{JOIN_MAY_HAVE_GONE} {NO_STOP_KNOWN}")]


def test_a_step_cut_while_it_was_sent_through_the_workspace_says_so_and_the_cut_goes_on(
        web, monkeypatch, caplog):
    finished_on_its_own_thread(monkeypatch)
    escaped: list[BaseException] = []
    monkeypatch.setattr(threading, "excepthook", lambda args: escaped.append(args.exc_value))
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    caplog.set_level(logging.DEBUG)
    entry = create(web, macro(name="Join",
                              commands=("scanall", "join -a 0 -p {{PASSWORD}}", "stopscan")))
    conn = web.conns["COM7"]
    takes = conn.write
    raised = Cut()

    def write(text):
        if not text.startswith("join"):
            return takes(text)
        conn.wire.append(text + conn.line_ending)
        raise raised

    monkeypatch.setattr(conn, "write", write)

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": {"PASSWORD": SECRET}, "confirm": True})

    assert response.status_code == 202
    # The cut step may have gone, so the board's stop goes before the cut goes on.
    assert conn.wire == ["scanall\n", f"join -a 0 -p {SECRET}\n", "stopscan\n"]
    assert done == [{"macro": "Join", "success": False,
                     "message": JOIN_MAY_HAVE_GONE_THEN_STOP}]
    assert escaped == [raised]
    published = [*progress, *done, *(details for _action, details in web.audit.records)]
    assert [item for item in published if SECRET in json.dumps(item)] == []
    assert [text for text in logged(caplog) if SECRET in text] == []


def interrupted(sent, total, rest):
    return (f"The macro was interrupted. Steps sent: {sent} of {total}. {rest}Check the board "
            "before you play the macro again.")


class HeldStop:
    """The run's stop signal, never set, whose wait for a step's delay is cut."""

    def __init__(self, raised):
        self.raised = raised

    def clear(self):
        pass

    def set(self):
        pass

    def is_set(self):
        return False

    def wait(self, timeout=None):
        raise self.raised


@pytest.mark.parametrize("where, sent, rest", [
    ("the progress of step 2", 1, "Steps 2 to 3 were not sent. "),
    ("the reply to step 2", 2, "Step 3 was not sent. "),
    ("the progress of the end", 3, ""),
    ("the delay before step 2", 1, "Steps 2 to 3 were not sent. "),
], ids=["the progress of step 2", "the reply to step 2", "the progress of the end",
        "the delay before step 2"])
def test_a_run_cut_between_sends_says_how_many_steps_were_sent_and_the_cut_goes_on(
        tmp_path, caplog, where, sent, rest):
    caplog.set_level(logging.DEBUG)
    player = Player(tmp_path)
    # An exception's text can repeat a step, password and all.
    raised = Cut(f"join -a 0 -p {SECRET}")
    commands = ["scanall", "list -a", "stopscan"]
    steps = [MacroStep("scanall"),
             MacroStep("list -a", delay_ms=1 if where.startswith("the delay") else 0,
                       expected_response="."),
             MacroStep("stopscan")]
    run = player.recorder.admit()
    if where.startswith("the delay"):
        run.stopped = HeldStop(raised)

    def progress(index, total, message):
        if ((where == "the progress of step 2" and index == 1)
                or (where == "the progress of the end" and message == "Playback complete")):
            raise raised

    def read_response(_timeout):
        if where == "the reply to step 2":
            raise raised
        return "ok"

    with pytest.raises(Cut) as caught:
        player.play(steps, progress_callback=progress, read_response=read_response,
                    playback=run)

    assert caught.value is raised
    assert player.sent == commands[:sent]
    # Nothing ran to its end, so the run says its board's stop is not known.
    assert player.ends == [(False, f"{interrupted(sent, 3, rest)} {NO_STOP_KNOWN}"
                            if rest else interrupted(sent, 3, rest))]
    assert not player.recorder.is_playing
    assert [text for text in logged(caplog) if SECRET in text] == []


def test_a_run_cut_at_its_first_step_names_every_step_as_not_sent(tmp_path):
    player = Player(tmp_path)
    raised = Cut()

    def progress(_index, _total, _message):
        raise raised

    with pytest.raises(Cut):
        player.play(["scanall", "stopscan"], progress_callback=progress)

    assert player.sent == []
    assert player.ends == [(False, interrupted(0, 2, "Steps 1 to 2 were not sent. "))]


def test_a_run_whose_end_is_cut_while_it_is_shown_says_no_second_end(tmp_path):
    player = Player(tmp_path)
    raised = Cut()

    def complete(ok, message):
        player.ends.append((ok, message))
        raise raised

    with pytest.raises(Cut) as caught:
        player.play(["scanall", "stopscan"], complete=complete)

    assert caught.value is raised
    assert player.ends == [(True, "Playback complete")]


def test_a_step_that_cannot_be_shown_is_still_sent_and_the_run_goes_on(tmp_path, caplog):
    player = Player(tmp_path)

    def progress(index, _total, _message):
        if index == 1:
            raise RuntimeError("the step could not be shown")

    started = player.play(["scanall", "list -a", "stopscan"], progress_callback=progress)

    assert started is True
    assert player.sent == ["scanall", "list -a", "stopscan"]
    assert player.ends == [(True, "Playback complete")]
    assert not player.recorder.is_playing
    assert [text for text in logged(caplog) if "could not be shown" in text] == []
