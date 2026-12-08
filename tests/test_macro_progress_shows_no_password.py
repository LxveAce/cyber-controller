"""A macro's progress message shows each step as the activity log records it: a password in it is
taken out. The board still gets every step as it is.
"""
from __future__ import annotations

import pytest

from src.core.macro_recorder import Macro, MacroRecorder, MacroStep

SECRET = "hunter2-on-the-air"


def played(tmp_path, commands, variables=None):
    """The progress messages of one run of *commands*, and what the board was sent."""
    messages: list[str] = []
    sent: list[str] = []
    MacroRecorder(macros_dir=tmp_path).play(
        Macro("join", steps=[MacroStep(command) for command in commands]),
        sent.append,
        variables=variables,
        progress_callback=lambda _index, _total, message: messages.append(message),
        armed=True,
        async_=False,
    )
    return messages, sent


@pytest.mark.parametrize("command, variables", [
    (f"join -a 0 -p {SECRET}", None),
    ("join -a 0 -p {{PASSWORD}}", {"PASSWORD": SECRET}),
], ids=["typed into the macro", "given when it runs"])
def test_a_step_s_progress_shows_the_step_without_its_password(tmp_path, command, variables):
    messages, sent = played(tmp_path, [command], variables)

    assert messages == ["Sending: join -a 0 -p [removed]", "Playback complete"]
    assert sent == [f"join -a 0 -p {SECRET}"]


def test_a_step_that_holds_the_password_of_the_step_before_is_shown_as_removed(tmp_path):
    messages, sent = played(tmp_path, ["join -a 0 -p", SECRET])

    assert messages == ["Sending: join -a 0 -p", "Sending: [removed]", "Playback complete"]
    assert sent == ["join -a 0 -p", SECRET]


def test_a_step_with_no_password_is_shown_as_it_is(tmp_path):
    messages, sent = played(tmp_path, ["scanall", "stopscan"])

    assert messages == ["Sending: scanall", "Sending: stopscan", "Playback complete"]
    assert sent == ["scanall", "stopscan"]
