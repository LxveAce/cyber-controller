"""All signed-in tabs see the failure notice. Report the step number, total and failure kind
only. Patterns, board replies and exception text can all leak secrets into the notice or
logs.
"""
from __future__ import annotations

import json
import logging

from src.core.macro_recorder import CHECK_MET_NOT_SURE, Macro, MacroRecorder, MacroStep
from tests import test_web_macro_api as macro_api
from tests.test_macro_catalog import macro
from tests.test_macro_progress_shows_no_password import finished_on_its_own_thread
from tests.test_web_macro_api import create, events

# The rig's fixtures, which pytest finds here by name.
_creds, rig, settings, folder, recorder, web = (
    macro_api._creds, macro_api.rig, macro_api.settings, macro_api.folder, macro_api.recorder,
    macro_api.web)

SECRET = "Qv7Zr4Kx9Wm2Jp"
JOIN = f"join -a 0 -p {SECRET}"
NOT_MET = ("Step 1 of 1: the reply did not match what this step expects. "
           "The macro stopped here.")


def pieces(*published, secret=SECRET):
    """Every four characters in a row of *secret* that show in *published*."""
    seen = json.dumps(published, ensure_ascii=False, default=str)
    return sorted({secret[i:i + 4] for i in range(len(secret) - 3)} & {
        seen[i:i + 4] for i in range(len(seen) - 3)})


def logged(caplog):
    """Every log record as it is written, with any traceback, and as its message alone."""
    return [caplog.text, [record.getMessage() for record in caplog.records]]


def played(tmp_path, steps, send=None, read_response=None):
    """One run of *steps* on the caller's thread. Gives what the board was sent, the progress
    messages and how the run ended."""
    sent: list[str] = []
    messages: list[str] = []
    ended: list[tuple[bool, str]] = []
    MacroRecorder(macros_dir=tmp_path).play(
        Macro("join", steps=steps), send or sent.append,
        progress_callback=lambda _index, _total, message: messages.append(message),
        complete_callback=lambda ok, message: ended.append((ok, message)),
        read_response=read_response, armed=True, async_=False,
    )
    return sent, messages, ended


def test_a_reply_that_does_not_match_ends_the_run_without_the_pattern(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    sent, messages, ended = played(tmp_path, [MacroStep(JOIN, expected_response=SECRET)],
                                   read_response=lambda _timeout: "something else")

    assert sent == [JOIN]
    assert ended == [(False, NOT_MET)]
    assert [record.getMessage() for record in caplog.records
            if "did not match" in record.getMessage()] == ["Macro step 1 response did not match"]
    assert pieces(messages, ended, logged(caplog)) == []


def test_a_reply_that_matches_goes_on_and_the_met_checks_are_said_as_before(tmp_path):
    steps = [MacroStep(JOIN, expected_response=SECRET), MacroStep("scanall", expected_response="AP")]
    replies = iter([f"joined {SECRET}", "AP list"])

    sent, _messages, ended = played(tmp_path, steps, read_response=lambda _timeout: next(replies))

    assert sent == [JOIN, "scanall"]
    assert ended == [(True, CHECK_MET_NOT_SURE)]


def test_a_reply_that_does_not_match_through_the_workspace_shows_no_pattern(
        web, monkeypatch, caplog):
    finished_on_its_own_thread(monkeypatch)
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    caplog.set_level(logging.DEBUG)
    body = macro(name="Join", commands=("join -a 0 -p {{PASSWORD}}",))
    body["steps"][0]["expected_response"] = SECRET
    entry = create(web, body)
    monkeypatch.setattr(macro_api.recorder_module.ReplyReader, "read",
                        lambda self, timeout: "something else")

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": {"PASSWORD": SECRET}, "confirm": True})

    assert response.status_code == 202
    assert web.conns["COM7"].wire == [JOIN + "\n"]
    assert done == [{"macro": "Join", "success": False, "message": NOT_MET}]
    assert pieces(progress, done, web.audit.records, logged(caplog)) == []
