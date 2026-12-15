"""Recorded hub commands and reports keep their key out of stored text."""

from __future__ import annotations

import pytest

from src.core.diagnostics import build_report
from src.core.macro_recorder import MacroRecorder
from src.core.redaction import Known, redact
from tests import test_web_macro_api as web_api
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

    sent = []
    progress = []
    complete = []
    assert not recorder.play(macro, sent.append, progress_callback=lambda *args: progress.append(args),
                             complete_callback=lambda *args: complete.append(args), async_=False)
    assert sent == []
    assert KEY not in repr((progress, complete))
    assert "[removed]" not in repr(sent)

    report = build_report(f"sent {command}", facts={}, logs="none", known=Known())
    assert KEY not in report.text


def test_report_removes_a_password_repeated_before_its_command_value():
    report = redact("sent apcred hunter2 hunter2", Known()).text
    assert "hunter2" not in report


def test_variable_cannot_resolve_to_a_removed_secret_marker(tmp_path):
    from src.core.macro_recorder import Macro, MacroStep

    sent = []
    complete = []
    recorder = MacroRecorder(macros_dir=tmp_path)
    macro = Macro("test", steps=[MacroStep("scan {{WORD}}")])
    assert not recorder.play(macro, sent.append, variables={"WORD": "[removed]"},
                             complete_callback=lambda *args: complete.append(args), async_=False)
    assert sent == []
    assert complete and complete[0][0] is False


def test_recorded_join_keeps_its_password_and_replays(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    recorder.start_recording("COM7")
    command = "join -a 0 -p example-password"
    assert recorder.record_command(command)
    macro = recorder.stop_recording("Join")
    assert macro.steps[0].command == command
    saved = recorder.save_macro(macro, path=tmp_path / "join.json")
    assert command == recorder.load_macro(saved).steps[0].command
    sent = []
    assert recorder.play(macro, sent.append, async_=False)
    assert sent == [command]


def test_play_route_explains_a_removed_step_without_sending_it(web, caplog):
    entry = web_api.create(web, macro_body(name="Hub", commands=("#HUB,6,[removed]",)))

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7"})

    assert response.status_code == 409
    assert response.get_json() == {
        "error": "A recorded step is missing its secret. Record that step again before playback."
    }
    assert web.conns["COM7"].wire == []
    assert "#HUB" not in repr((response.get_json(), web.audit.records, caplog.records))
