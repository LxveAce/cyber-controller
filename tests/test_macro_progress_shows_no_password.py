"""A macro's progress message shows each step as the activity log records it: a password in it is
taken out. The board still gets every step as it is.
"""
from __future__ import annotations

import json
import logging
import threading

import pytest

from src.core import lifecycle
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from tests import test_web_macro_api as macro_api
from tests.support.macro_runs import NO_BOARD
from tests.test_macro_catalog import macro
from tests.test_web_macro_api import create, events

# The rig's fixtures, which pytest finds here by name.
_creds, rig, settings, folder, recorder, web = (
    macro_api._creds, macro_api.rig, macro_api.settings, macro_api.folder, macro_api.recorder,
    macro_api.web)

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
        async_=False, **NO_BOARD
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


def test_limit_a_harmless_step_after_a_bare_password_flag_is_shown_as_removed(tmp_path):
    # The step after "-p" may be the password itself, so it is hidden whatever it is. A page
    # tells the steps apart by their number, which every progress event carries.
    messages, sent = played(tmp_path, ["join -a 0 -p", "scanall"])

    assert messages == ["Sending: join -a 0 -p", "Sending: [removed]", "Playback complete"]
    assert sent == ["join -a 0 -p", "scanall"]


def test_a_step_with_no_password_is_shown_as_it_is(tmp_path):
    messages, sent = played(tmp_path, ["scanall", "stopscan"])

    assert messages == ["Sending: scanall", "Sending: stopscan", "Playback complete"]
    assert sent == ["scanall", "stopscan"]


def finished_on_its_own_thread(monkeypatch):
    """Playback still runs on a thread of its own, and the request waits until it has ended,
    so the run is over when the answer comes back."""
    real = lifecycle.dispatch_owned

    def start_and_wait(target):
        thread = threading.Thread(target=target, name="macro-playback")
        thread.start()
        thread.join()

    monkeypatch.setattr(lifecycle, "dispatch_owned",
                        lambda _start, work, finalize: real(start_and_wait, work, finalize))


def test_a_run_through_the_workspace_publishes_and_keeps_no_password(
        web, monkeypatch, caplog):
    finished_on_its_own_thread(monkeypatch)
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    caplog.set_level(logging.DEBUG)
    entry = create(web, macro(name="Join", commands=("join -a 0 -p {{PASSWORD}}",)))

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": {"PASSWORD": SECRET}, "confirm": True})

    assert response.status_code == 202
    assert web.conns["COM7"].wire == [f"join -a 0 -p {SECRET}\n"]
    assert [item["message"] for item in progress] == [
        "Sending: join -a 0 -p [removed]", "Playback complete"]
    assert done == [{"macro": "Join", "success": True, "message": "Playback complete"}]
    assert "macro_run" in web.audit.actions()
    published = [*progress, *done, *(details for _action, details in web.audit.records)]
    assert [item for item in published if SECRET in json.dumps(item)] == []
    assert [record for record in caplog.records if SECRET in record.getMessage()] == []
