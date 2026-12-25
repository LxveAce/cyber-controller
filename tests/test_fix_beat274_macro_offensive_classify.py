"""Any dangerous step requires arming, even when the first step is harmless. Metadata can
also require confirmation.
"""
from __future__ import annotations

import pytest

from src.core import safety
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep, is_offensive_macro
from tests.support.macro_runs import NO_BOARD


def _macro(*cmds: str, name: str = "M", protocol: str = "marauder") -> Macro:
    return Macro(name=name, device_protocol=protocol,
                 steps=[MacroStep(command=c) for c in cmds])


@pytest.mark.parametrize("cmd", ["flood 2400", "run attack", "wifi deauth 5", "rf_jam", "brute"])
def test_nonleading_offensive_verbs_now_gated(cmd):
    assert safety.classify(cmd), f"precondition: safety must flag {cmd!r} offensive"
    assert is_offensive_macro(_macro(cmd)) is True, f"{cmd!r} must be arm-gated"


def test_offensive_step_refuses_play_without_arm(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    done: list = []
    rec.play(_macro("flood 2400"), send_command=sent.append,
             complete_callback=lambda ok, msg: done.append((ok, msg)), async_=False, **NO_BOARD)
    assert sent == [], "an un-armed offensive macro must NOT transmit"
    assert done and done[0][0] is False and "not armed" in done[0][1].lower()


def test_offensive_step_plays_when_armed(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    rec.play(_macro("flood 2400"), send_command=sent.append, armed=True, async_=False, **NO_BOARD)
    assert sent == ["flood 2400"], "an armed offensive macro plays after the arm prompt"


@pytest.mark.parametrize("cmd", [
    "flood 2400", "run attack", "wifi deauth 5", "rf_jam", "brute", "deauth", "jam", "beacon spam",
])
def test_is_offensive_agrees_with_safety_classify(cmd):
    if safety.classify(cmd):
        assert is_offensive_macro(_macro(cmd)) is True, f"gate must not disagree-low on {cmd!r}"


def test_benign_macro_not_offensive():
    assert is_offensive_macro(_macro("scanap", "scan -t ap")) is False


@pytest.mark.parametrize("cmd", ["probe", "startportal", "evilportal", "nfc emulate"])
def test_metadata_only_verbs_still_gated(cmd):
    assert is_offensive_macro(_macro(cmd)) is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
