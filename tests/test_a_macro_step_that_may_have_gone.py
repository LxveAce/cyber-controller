"""A failed write may have reached the board. Withhold its password and mark later steps
unsent. A refusal or a confirmed zero-byte write is a send error.
"""
from __future__ import annotations

import json
import logging

import pytest

from src.core.device_manager import SendRefused
from src.core.macro_recorder import NO_STOP_KNOWN, Macro, MacroRecorder, MacroStep
from src.core.serial_handler import nothing_written
from tests import test_web_macro_api as macro_api
from tests.support.macro_runs import NO_BOARD
from tests.test_macro_catalog import macro
from tests.test_macro_progress_shows_no_password import SECRET, finished_on_its_own_thread
from tests.test_web_macro_api import create, events

# The rig's fixtures, which pytest finds here by name.
_creds, rig, settings, folder, recorder, web = (
    macro_api._creds, macro_api.rig, macro_api.settings, macro_api.folder, macro_api.recorder,
    macro_api.web)

JOIN_MAY_HAVE_GONE = (
    "Step 2 of 3 may have reached the board: join -a 0 -p [removed]. Sending it failed, so the "
    "app cannot tell whether the board got it. Step 3 was not sent. Check the board before you "
    "play the macro again.")

JOIN_MAY_HAVE_GONE_THEN_STOP = (
    "Step 2 of 3 may have reached the board: join -a 0 -p [removed]. Sending it failed, so the "
    "app cannot tell whether the board got it. Check the board before you play the macro again. "
    "Stop step 3 was sent.")


def played(tmp_path, commands, fails_at, failure, *, kept=True):
    """Run synchronously and fail at the one-based step *fails_at*. If *kept*, the board
    records that step before the failure. Return progress, recorded steps and the final
    status.
    """
    messages: list[str] = []
    sent: list[str] = []
    ended: list[tuple[bool, str]] = []

    def send(command):
        if len(sent) + 1 == fails_at:
            if kept:
                sent.append(command)
            raise failure
        sent.append(command)

    MacroRecorder(macros_dir=tmp_path).play(
        Macro("join", steps=[MacroStep(command) for command in commands]),
        send,
        progress_callback=lambda _index, _total, message: messages.append(message),
        complete_callback=lambda ok, message: ended.append((ok, message)),
        armed=True,
        async_=False, **NO_BOARD
    )
    return messages, sent, ended


def test_a_step_that_may_have_gone_says_so_and_stops_the_macro_there(tmp_path):
    commands = ["scanall", f"join -a 0 -p {SECRET}", "stopscan"]

    messages, sent, ended = played(tmp_path, commands, 2, OSError("transport lost after write"))

    assert sent == commands[:2]
    assert ended == [(False, f"{JOIN_MAY_HAVE_GONE} {NO_STOP_KNOWN}")]
    assert [message for message in messages if SECRET in message] == []


@pytest.mark.parametrize("fails_at, rest", [
    (1, "Steps 2 to 3 were not sent. "),
    (3, ""),
], ids=["the first of three", "the last"])
def test_the_steps_after_one_that_may_have_gone_are_named_as_not_sent(tmp_path, fails_at, rest):
    commands = ["scanall", "list -a", "stopscan"]

    _messages, sent, ended = played(tmp_path, commands, fails_at, OSError("link dropped"))

    assert sent == commands[:fails_at]
    assert ended == [(False, (
        f"Step {fails_at} of 3 may have reached the board: {commands[fails_at - 1]}. Sending it "
        f"failed, so the app cannot tell whether the board got it. {rest}Check the board before "
        f"you play the macro again.{'' if fails_at == 3 else ' ' + NO_STOP_KNOWN}"))]


@pytest.mark.parametrize("failure, words", [
    (nothing_written(OSError("port gone"), 7), "Send error at step 1: nothing was sent."),
    (SendRefused("The board went away. Nothing was sent."),
     "Send error at step 1: The board went away. Nothing was sent."),
], ids=["a write that took none of its bytes", "a refusal"])
def test_a_step_that_did_not_go_is_told_as_a_send_error_as_before(tmp_path, failure, words):
    _messages, sent, ended = played(tmp_path, ["scanall", "stopscan"], 1, failure, kept=False)

    assert sent == []
    assert ended == [(False, words)]


def test_a_step_that_may_have_gone_through_the_workspace_says_so_and_shows_no_password(
        web, monkeypatch, caplog):
    finished_on_its_own_thread(monkeypatch)
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    caplog.set_level(logging.DEBUG)
    entry = create(web, macro(name="Join",
                              commands=("scanall", "join -a 0 -p {{PASSWORD}}", "stopscan")))
    conn = web.conns["COM7"]
    takes = conn.write

    def write(text):
        if not text.startswith("join"):
            return takes(text)
        conn.wire.append(text + conn.line_ending)
        raise OSError("transport lost after write")

    monkeypatch.setattr(conn, "write", write)

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": {"PASSWORD": SECRET}, "confirm": True})

    assert response.status_code == 202
    # The macro was recorded on a Marauder, so its stop step still goes after the doubt.
    assert conn.wire == ["scanall\n", f"join -a 0 -p {SECRET}\n", "stopscan\n"]
    assert done == [{"macro": "Join", "success": False, "message": JOIN_MAY_HAVE_GONE_THEN_STOP}]
    published = [*progress, *done, *(details for _action, details in web.audit.records)]
    assert [item for item in published if SECRET in json.dumps(item)] == []
    assert [record for record in caplog.records if SECRET in record.getMessage()] == []
