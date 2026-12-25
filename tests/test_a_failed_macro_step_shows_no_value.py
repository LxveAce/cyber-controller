"""All signed-in tabs see the failure notice. Report the step number, total and failure kind
only. Patterns, board replies and exception text can all leak secrets into the notice or
logs.
"""
from __future__ import annotations

import json
import logging

import pytest

from src.core.macro_recorder import (
    CHECK_MET_NOT_SURE,
    NO_STOP_KNOWN,
    Macro,
    MacroRecorder,
    MacroStep,
)
from src.core.serial_handler import nothing_written
from tests import test_web_macro_api as macro_api
from tests.support.macro_runs import NO_BOARD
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
        read_response=read_response, armed=True, async_=False, **NO_BOARD
    )
    return sent, messages, ended


def test_a_reply_that_does_not_match_ends_the_run_without_the_pattern(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    sent, messages, ended = played(tmp_path, [MacroStep(JOIN, expected_response=SECRET)],
                                   read_response=lambda _timeout: "something else")

    assert sent == [JOIN]
    assert ended == [(False, f"{NOT_MET} {NO_STOP_KNOWN}")]
    assert [record.getMessage() for record in caplog.records
            if "did not match" in record.getMessage()] == ["Macro step 1 response did not match"]
    assert pieces(messages, ended, logged(caplog)) == []


def test_a_reply_that_matches_goes_on_and_the_met_checks_are_said_as_before(tmp_path):
    steps = [MacroStep(JOIN, expected_response=SECRET),
             MacroStep("scanall", expected_response="AP")]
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


MAY_HAVE_GONE = (
    "Step 1 of 1 may have reached the board: join -a 0 -p [removed]. Sending it failed, so the "
    "app cannot tell whether the board got it. Check the board before you play the macro again.")
NOT_READ = "Step 1 of 1: the reply could not be read. The macro stopped here."


def errors(caplog):
    """The ERROR records, as their message and whether a traceback came with it."""
    return [(record.getMessage(), record.exc_info is not None) for record in caplog.records
            if record.levelno >= logging.ERROR]


@pytest.mark.parametrize("failure, words", [
    (lambda text: RuntimeError(f"transport refused {text}"), f"{MAY_HAVE_GONE} {NO_STOP_KNOWN}"),
    (lambda text: nothing_written(RuntimeError(f"port refused {text}"), len(text) + 1),
     "Send error at step 1: nothing was sent."),
], ids=["a write that may have gone", "a write that took none of its bytes"])
def test_a_send_error_that_repeats_the_step_says_its_kind_and_not_its_text(
        tmp_path, caplog, failure, words):
    caplog.set_level(logging.DEBUG)
    sent: list[str] = []

    def send(text):
        sent.append(text)
        raise failure(text)

    _sent, messages, ended = played(tmp_path, [MacroStep(JOIN)], send=send)

    assert sent == [JOIN]
    assert ended == [(False, words)]
    assert errors(caplog) == [("Macro playback send error at step 1: RuntimeError", False)]
    assert pieces(messages, ended, logged(caplog)) == []


def test_a_read_error_that_repeats_the_step_says_its_kind_and_not_its_text(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    def read(_timeout):
        raise RuntimeError(f"reader failed after {JOIN}")

    sent, messages, ended = played(tmp_path, [MacroStep(JOIN, expected_response="OK")],
                                   read_response=read)

    assert sent == [JOIN]
    assert ended == [(False, f"{NOT_READ} {NO_STOP_KNOWN}")]
    assert errors(caplog) == [("Macro playback read error at step 1: RuntimeError", False)]
    assert pieces(messages, ended, logged(caplog)) == []


@pytest.mark.parametrize("reply, words", [
    (lambda _timeout: "something else", "the reply did not match what this step expects"),
    (lambda _timeout: 1 / 0, "the reply could not be read"),
], ids=["a reply that does not match", "a reply that cannot be read"])
def test_a_failed_check_names_its_step_and_the_count_of_steps(tmp_path, reply, words):
    steps = [MacroStep("scanall"), MacroStep(JOIN, expected_response=SECRET),
             MacroStep("stopscan")]

    sent, _messages, ended = played(tmp_path, steps, read_response=reply)

    assert sent == ["scanall", JOIN]
    assert ended == [(False, f"Step 2 of 3: {words}. The macro stopped here. {NO_STOP_KNOWN}")]


@pytest.mark.parametrize("failure", ["send", "read"])
def test_an_error_that_repeats_the_step_through_the_workspace_shows_no_password(
        web, monkeypatch, caplog, failure):
    finished_on_its_own_thread(monkeypatch)
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    caplog.set_level(logging.DEBUG)
    body = macro(name="Join", commands=("join -a 0 -p {{PASSWORD}}",))
    body["steps"][0]["expected_response"] = "OK"
    entry = create(web, body)
    conn = web.conns["COM7"]
    takes = conn.write

    def write(text):
        if failure == "read":
            return takes(text)
        conn.wire.append(text + conn.line_ending)
        raise OSError(f"transport refused {text}")

    def read(_self, _timeout):
        raise RuntimeError(f"reader failed after {JOIN}")

    monkeypatch.setattr(conn, "write", write)
    monkeypatch.setattr(macro_api.recorder_module.ReplyReader, "read", read)

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": {"PASSWORD": SECRET}, "confirm": True})

    assert response.status_code == 202
    assert conn.wire == [JOIN + "\n"]
    assert done == [{"macro": "Join", "success": False,
                     "message": MAY_HAVE_GONE if failure == "send" else NOT_READ}]
    assert pieces(progress, done, web.audit.records, logged(caplog)) == []
