"""A macro never sends an unfilled placeholder, is classified for the firmware it will run on,
and says truthfully whether playback started."""
from __future__ import annotations

import json

from src.core import safety
from src.core.macro_recorder import (
    Macro,
    MacroRecorder,
    MacroRun,
    MacroStep,
    Playback,
    _builtin_macros_dir,
    is_offensive_macro,
    macro_danger,
    missing_variables,
)
from tests.support.macro_runs import NO_BOARD


def _macro(*commands, name="plain", protocol=""):
    return Macro(name=name, device_protocol=protocol,
                 steps=[MacroStep(command=c) for c in commands])


def test_missing_variables_are_listed_once_in_first_use_order():
    macro = _macro("channel -s {{CHANNEL}}", "select -a {{TARGET_INDEX}}", "sniff {{CHANNEL}}")
    assert missing_variables(macro, None) == ["CHANNEL", "TARGET_INDEX"]
    assert missing_variables(macro, {"CHANNEL": "6"}) == ["TARGET_INDEX"]
    assert missing_variables(macro, {"CHANNEL": "6", "TARGET_INDEX": 0}) == []


def test_a_blank_value_is_no_value():
    macro = _macro("select -a {{TARGET_INDEX}}")
    assert missing_variables(macro, {"TARGET_INDEX": "  "}) == ["TARGET_INDEX"]


def test_the_seeded_targeted_deauth_template_needs_its_index():
    path = _builtin_macros_dir() / "cc_marauder_targeted_deauth_template.json"
    macro = Macro.from_dict(json.loads(path.read_text(encoding="utf-8")))
    assert missing_variables(macro, {}) == ["TARGET_INDEX"]


def test_playback_with_an_unfilled_placeholder_sends_nothing(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    sent, done = [], []
    started = recorder.play(
        _macro("scanall", "select -a {{TARGET_INDEX}}", "attack -t deauth"),
        send_command=sent.append, armed=True, async_=False,
        complete_callback=lambda ok, message: done.append((ok, message)), **NO_BOARD)

    assert started is False
    assert sent == []
    assert done == [(False, "This macro needs a value for TARGET_INDEX before it can run.")]
    assert recorder.is_playing is False


def test_play_reports_whether_playback_started(tmp_path):
    recorder = MacroRecorder(macros_dir=tmp_path)
    sent = []
    assert recorder.play(_macro("scanall"), send_command=sent.append, async_=False, **NO_BOARD) is True
    assert sent == ["scanall"]

    assert recorder.play(_macro("attack -t deauth"), send_command=sent.append,
                         async_=False, **NO_BOARD) is False
    recorder._runs[""] = MacroRun("", Playback(0), "Held", 0.0, 1)
    assert recorder.play(_macro("scanall"), send_command=sent.append, async_=False, **NO_BOARD) is False
    assert sent == ["scanall"]


def test_danger_is_read_for_the_firmware_the_macro_runs_on():
    recorded = _macro("START")
    assert macro_danger(recorded, "bluestress") == safety.ILLEGAL_TX
    assert macro_danger(recorded, "marauder") == safety.SAFE
    assert macro_danger(_macro("scanall", "spoofat -t 2"), "marauder") == safety.LAB_ONLY


def test_a_macro_that_declares_itself_an_attack_is_dangerous_on_any_firmware():
    assert macro_danger(_macro("scanall", protocol="marauder-attack"), "marauder")
    assert macro_danger(_macro("scanall", name="[TEMPLATE] anything"), "")


def test_is_offensive_macro_still_reads_the_macro_s_own_protocol():
    assert is_offensive_macro(_macro("START", protocol="bluestress")) is True
    assert is_offensive_macro(_macro("START", protocol="marauder")) is False
    assert is_offensive_macro(_macro("scanall", protocol="marauder")) is False
