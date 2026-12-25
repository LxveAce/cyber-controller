"""Recorded hub commands and reports keep their key out of stored text."""

from __future__ import annotations

import json

import pytest

from src.core.diagnostics import build_report
from src.core.macro_catalog import MacroCatalog
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep, missing_variables
from src.core.redaction import Known, redact
from tests import test_web_macro_api as web_api
from tests.support.macro_runs import NO_BOARD
from tests.test_macro_catalog import macro as macro_body

_creds, rig, settings, folder, recorder, web = (
    web_api._creds, web_api.rig, web_api.settings, web_api.folder, web_api.recorder, web_api.web
)


KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f9"


@pytest.mark.parametrize("command", [
    f"#HUB,6,{KEY}",
    f"#TO,a1b2c3d4e5f6,HUB,6,{KEY}",
])
def test_recorded_hub_key_is_absent_from_step_file_progress_and_report(tmp_path, command):
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.start_recording("COM7")
    assert recorder.record_command(command)
    macro = recorder.stop_recording("Hub")
    assert KEY not in macro.steps[0].command

    saved = recorder.save_macro(macro, path=tmp_path / "hub.json")
    assert KEY.encode() not in saved.read_bytes()
    reopened = recorder.load_macro(saved)
    assert missing_variables(reopened, None) == ["SECRET_1"]

    sent = []
    progress = []
    complete = []
    assert not recorder.play(macro, sent.append, progress_callback=lambda *args: progress.append(args),
                             complete_callback=lambda *args: complete.append(args), async_=False, **NO_BOARD)
    assert sent == []
    assert KEY not in repr((progress, complete))
    assert "[removed]" not in repr(sent)
    assert recorder.play(reopened, sent.append, variables={"SECRET_1": KEY}, async_=False, **NO_BOARD)
    assert sent == [command]

    report = build_report(f"sent {command}", facts={}, logs="none", known=Known())
    assert KEY not in report.text


def test_report_removes_a_password_repeated_before_its_command_value():
    report = redact("sent apcred hunter2 hunter2", Known()).text
    assert "hunter2" not in report


def test_variable_cannot_resolve_to_a_removed_secret_marker(tmp_path):
    sent = []
    complete = []
    recorder = MacroRecorder(macros_dir=tmp_path)
    macro = Macro("test", steps=[MacroStep("scan {{WORD}}")])
    assert not recorder.play(macro, sent.append, variables={"WORD": "[removed]"},
                             complete_callback=lambda *args: complete.append(args), async_=False, **NO_BOARD)
    assert sent == []
    assert complete and complete[0][0] is False


def test_recorded_join_requires_a_fresh_input_before_any_step(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.start_recording("COM7")
    assert recorder.record_command("list")
    command = "join -a 0 -p example-password"
    assert recorder.record_command(command)
    macro = recorder.stop_recording("Join")
    assert macro.steps[1].command == "join -a 0 -p {{SECRET_1}}"
    saved = recorder.save_macro(macro, path=tmp_path / "join.json")
    assert b"example-password" not in saved.read_bytes()
    reopened = recorder.load_macro(saved)
    assert reopened == macro
    reopened.steps[1].delay_ms = 0
    sent = []
    complete = []
    for value in (None, "", "  "):
        assert not recorder.play(
            reopened, sent.append, variables={"SECRET_1": value},
            complete_callback=lambda *args: complete.append(args), async_=False, **NO_BOARD)
    assert sent == [] and "SECRET_1" in repr(complete)
    assert recorder.play(reopened, sent.append, variables={"SECRET_1": "fresh"}, async_=False, **NO_BOARD)
    assert not recorder.play(reopened, sent.append, async_=False, **NO_BOARD)
    assert sent == ["list", "join -a 0 -p fresh"]
    assert "fresh" not in repr(reopened)


def test_catalog_save_edit_and_replay_use_the_same_inputs(web, folder):
    body = macro_body(name="Join", commands=("list {{SECRET_1}}", "join -a 0 -p sample-one"))
    entry = web_api.create(web, body)
    assert entry["variables"] == ["SECRET_1", "SECRET_2"]
    assert "warning" not in entry
    path = folder / "join.json"
    assert b"sample-one" not in path.read_bytes()
    body["steps"][1]["command"] = 'AT+CWJAP="Guest","sample-two"'
    changed = web_api.put(web, entry["id"], body, entry["revision"]).get_json()["entry"]
    assert changed["variables"] == entry["variables"]
    assert b"sample-two" not in path.read_bytes()
    preview = web.client.get("/api/macros/" + entry["id"]).get_json()
    assert preview["macro"]["steps"][1]["command"] == 'AT+CWJAP="Guest","{{SECRET_2}}"'
    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7"})
    assert response.get_json()["missing"] == entry["variables"]
    assert web.conns["COM7"].wire == []


def test_legacy_read_warns_and_keeps_original_bytes(recorder, folder, caplog):
    path = folder / "legacy.json"
    original = json.dumps(macro_body(name="Legacy", commands=("apcred Guest sample-old",))).encode()
    path.write_bytes(original)
    loaded = recorder.load_macro(path)
    catalog = MacroCatalog(recorder)
    entry, preview = catalog.get("plain:legacy")
    assert entry.warning and entry.warning in caplog.text
    assert entry.to_json()["warning"] == entry.warning
    assert catalog.listing()[0] == [entry]
    assert entry.variables == ("SECRET_1",)
    assert "sample-old" not in repr((loaded, entry, preview, caplog.text))
    assert not recorder.play(loaded, pytest.fail, async_=False, **NO_BOARD)
    assert path.read_bytes() == original
    preview.pop("created_at")
    assert not catalog.update(entry.id, preview, entry.revision).warning
    assert b"sample-old" not in path.read_bytes()


def test_direct_export_protects_echoes_split_values_and_existing_inputs(tmp_path):
    recorder = MacroRecorder(tmp_path)
    steps = [MacroStep(command) for command in (
        "echo sample-first", "set token=sample-first", "join -a 0 -p", "sample-next",
        "apcred {{NETWORK}} {{PASSWORD}}", "echo sample-next")]
    exported = recorder.save_macro(Macro("Demo", steps=steps), tmp_path / "demo.json")
    assert b"sample-" not in exported.read_bytes()
    loaded = recorder.load_macro(exported)
    assert loaded.steps[4] == steps[4]
    assert loaded.to_dict() == json.loads(exported.read_bytes())
    assert missing_variables(loaded, None) == ["SECRET_1", "SECRET_2", "NETWORK", "PASSWORD"]


def test_only_commands_in_one_macro_share_a_pending_input():
    macro = Macro("Demo", steps=[
        MacroStep("join -a 0 -p", expected_response="ready"),
        MacroStep("example-value", expected_response="token="),
        MacroStep("echo example-value", expected_response="ready"),
        MacroStep("join -a 1 -p"),
    ])
    saved = macro.to_dict()["steps"]
    assert [step["command"] for step in saved] == [
        "join -a 0 -p", "{{SECRET_1}}", "echo {{SECRET_1}}", "join -a 1 -p"]
    assert [step["expected_response"] for step in saved] == ["ready", "token=", "ready", ""]

    other = Macro("Other", steps=[MacroStep("echo example-value")])
    assert other.to_dict()["steps"][0]["command"] == "echo example-value"


@pytest.mark.parametrize("command, template", [
    ("apcred apcred apcred", "apcred {{SECRET_1}} {{SECRET_1}}"),
    ("token=token", "token={{SECRET_1}}"),
])
def test_a_value_matching_the_command_or_setting_only_replaces_arguments(command, template):
    macro = Macro("Demo", steps=[MacroStep(command)])
    assert macro.to_dict()["steps"][0]["command"] == template


def test_echo_step_does_not_expose_a_fresh_input_on_failure(tmp_path, caplog):
    from src.core.device_manager import SendRefused

    recorder = MacroRecorder(tmp_path)
    recorder.start_recording("fake")
    recorder.record_command("echo sample-value")
    recorder.record_command("token=sample-value")
    macro = recorder.stop_recording()
    messages = []

    def refuse(command):
        raise SendRefused(command)

    assert recorder.play(macro, refuse, variables={"SECRET_1": "fresh"},
                         progress_callback=lambda *args: messages.append(args),
                         complete_callback=lambda *args: messages.append(args), async_=False, **NO_BOARD)
    assert messages[-1][0] is False
    assert "fresh" not in repr((messages, caplog.text))


def test_a_reply_check_that_quotes_the_value_uses_the_same_input(recorder, folder):
    catalog = MacroCatalog(recorder)
    body = macro_body(name="Check", commands=("token=sample-value",))
    body["steps"][0]["expected_response"] = "^ok sample-value$"
    entry = catalog.create(body)
    assert b"sample-value" not in (folder / "check.json").read_bytes()
    assert entry.variables == ("SECRET_1",)
    loaded = recorder.load_macro(folder / "check.json")
    outcomes = []
    for reply in ("ok x.y", "ok xay"):
        recorder.play(loaded, lambda _: None, variables={"SECRET_1": "x.y"},
                      read_response=lambda _: reply,
                      complete_callback=lambda ok, _: outcomes.append(ok), async_=False, **NO_BOARD)
    assert outcomes == [True, False]


def test_a_secret_only_in_a_reply_check_is_also_an_input(recorder, folder):
    body = macro_body(name="Reply", commands=("list",))
    body["steps"][0]["expected_response"] = "token=sample-reply"
    entry = MacroCatalog(recorder).create(body)
    path = folder / "reply.json"
    assert b"sample-reply" not in path.read_bytes()
    assert entry.variables == ("SECRET_1",)
    assert not recorder.play(recorder.load_macro(path), pytest.fail, async_=False, **NO_BOARD)


def test_play_route_explains_a_removed_step_without_sending_it(web, caplog):
    entry = web_api.create(web, macro_body(name="Hub", commands=("#HUB,6,[removed]",)))

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7"})

    assert response.status_code == 409
    assert response.get_json() == {
        "error": "A recorded step is missing its secret. Record that step again before playback."
    }
    assert web.conns["COM7"].wire == []
    assert "#HUB" not in repr((response.get_json(), web.audit.records, caplog.records))
