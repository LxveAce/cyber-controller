"""A macro reports its end once, even if the callback fails. Before propagating Ctrl+C or an
exit, report which step may have reached the board or how many were sent.
"""
from __future__ import annotations

import json
import logging
import threading

import pytest

from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from src.core.serial_handler import nothing_written
from tests import test_web_macro_api as macro_api
from tests.test_a_macro_step_that_may_have_gone import JOIN_MAY_HAVE_GONE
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
            **kwargs,
        )


@pytest.mark.parametrize("send, end", [
    (None, (True, "Playback complete")),
    (_stops_the_run, (False, "Stopped at step 2/2")),
    (_drops_the_link, (False, (
        "Step 1 of 2 may have reached the board: scanall. Sending it failed, so the app cannot "
        "tell whether the board got it. Step 2 was not sent. Check the board before you play "
        "the macro again."))),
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
    assert player.ends == [(False, JOIN_MAY_HAVE_GONE)]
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
    assert player.ends == [(False, JOIN_MAY_HAVE_GONE)]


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
    assert conn.wire == ["scanall\n", f"join -a 0 -p {SECRET}\n"]
    assert done == [{"macro": "Join", "success": False, "message": JOIN_MAY_HAVE_GONE}]
    assert escaped == [raised]
    published = [*progress, *done, *(details for _action, details in web.audit.records)]
    assert [item for item in published if SECRET in json.dumps(item)] == []
    assert [text for text in logged(caplog) if SECRET in text] == []
