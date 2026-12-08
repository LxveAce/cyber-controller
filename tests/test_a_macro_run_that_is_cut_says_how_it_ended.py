"""A macro reports its end once, even if the callback fails. Before propagating Ctrl+C or an
exit, report which step may have reached the board or how many were sent.
"""
from __future__ import annotations

import logging

import pytest

from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from tests import test_web_macro_api as macro_api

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
