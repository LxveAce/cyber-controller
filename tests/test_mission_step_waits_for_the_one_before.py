"""PREVIOUS_SUCCESS requires a sent step. The dry run must agree."""
from __future__ import annotations

import pytest

from src.core.device_manager import FLIPPER_LINE_LOW
from src.core.mission_planner import plan_mission
from src.core.mission_runner import MissionRunner, StepStatus, format_plan
from src.models.mission import Mission, MissionStep, StepCondition

AFTER = StepCondition.PREVIOUS_SUCCESS


def _mission(*steps: MissionStep) -> Mission:
    return Mission("dependent steps", devices=sorted({s.device_port for s in steps}),
                   steps=list(steps))


def _run(mission: Mission, *, refused=(), said=None):
    """Run *mission* with every command in *refused* judged lab-only and no port armed. *said*
    gives what the sender returns for a command."""
    sent: list[str] = []
    naps: list[float] = []

    def send(_port: str, command: str):
        sent.append(command)
        return (said or {}).get(command)

    runner = MissionRunner(send, classify=lambda c: "lab-only" if c in refused else "",
                           sleep=naps.append)
    return runner.run(plan_mission(mission)), sent, naps


def test_a_step_after_a_refused_one_is_not_sent():
    mission = _mission(MissionStep("COM3", "first"),
                       MissionStep("COM3", "second", condition=AFTER))

    run, sent, _naps = _run(mission, refused={"first"})

    assert sent == []
    assert [r.status for r in run.results] == [StepStatus.REFUSED_UNSAFE, StepStatus.NOT_RUN]
    assert run.results[1].detail == (
        "The step before it was refused, so this step was not sent.")


def test_a_chain_after_a_refused_step_is_not_sent_and_the_run_goes_on():
    mission = _mission(MissionStep("COM3", "a", delay_after=1.0),
                       MissionStep("COM3", "b", condition=AFTER, delay_after=2.0),
                       MissionStep("COM3", "c", condition=AFTER, delay_after=3.0),
                       MissionStep("COM3", "d", delay_after=4.0))

    run, sent, naps = _run(mission, refused={"a"})

    assert sent == ["d"]
    assert [r.status for r in run.results] == [
        StepStatus.REFUSED_UNSAFE, StepStatus.NOT_RUN, StepStatus.NOT_RUN, StepStatus.SENT]
    assert [r.detail for r in run.results[1:3]] == [
        "The step before it was refused, so this step was not sent.",
        "The step before it was not run, so this step was not sent."]
    # A step that was not sent does not wait after itself.
    assert naps == [4.0]
    assert run.ok


def test_a_step_after_one_that_was_sent_is_sent():
    mission = _mission(MissionStep("COM3", "a"), MissionStep("COM3", "b", condition=AFTER))

    run, sent, _naps = _run(mission)

    assert sent == ["a", "b"]
    assert [r.status for r in run.results] == [StepStatus.SENT, StepStatus.SENT]


def test_a_step_after_one_that_went_while_a_flipper_s_line_was_low_is_not_sent():
    mission = _mission(MissionStep("COM3", "a"), MissionStep("COM3", "b", condition=AFTER))

    run, sent, _naps = _run(mission, said={"a": FLIPPER_LINE_LOW.format(port="COM3")})

    assert sent == ["a"]
    assert [r.status for r in run.results] == [StepStatus.SENT, StepStatus.NOT_RUN]
    assert run.results[1].detail == (
        "The step before it went while that board's command line was not open, so this step "
        "was not sent.")
    assert run.ok


@pytest.mark.parametrize("said", [
    "The board acknowledged the line.",
    # The warning made for another board is no word of this one.
    FLIPPER_LINE_LOW.format(port="COM4"),
], ids=["other-words", "another-port"])
def test_a_step_after_one_whose_sender_said_other_words_is_sent(said):
    mission = _mission(MissionStep("COM3", "a"), MissionStep("COM3", "b", condition=AFTER))

    run, sent, _naps = _run(mission, said={"a": said})

    assert sent == ["a", "b"]
    assert [r.status for r in run.results] == [StepStatus.SENT, StepStatus.SENT]


def test_the_dry_run_shows_a_step_after_a_refused_one_as_not_run():
    mission = _mission(MissionStep("COM3", "deauth 0"),
                       MissionStep("COM3", "scan", condition=AFTER),
                       MissionStep("COM3", "list", condition=AFTER),
                       MissionStep("COM3", "stopscan"),
                       MissionStep("COM3", "info", condition=AFTER))

    lines = format_plan(plan_mission(mission), firmware_by_port={
        "COM3": ("marauder", "")}).splitlines()

    assert "REFUSED (" in lines[2]
    assert lines[3].endswith("'scan'  [NOT RUN (the step before it will be refused)]")
    assert lines[4].endswith("'list'  [NOT RUN (the step before it will not run)]")
    assert lines[5].endswith("'stopscan'  [send]")
    assert lines[6].endswith("'info'  [send]")


def test_the_dry_run_sends_a_step_after_an_armed_one_that_follows_a_refusal():
    mission = _mission(MissionStep("COM3", "deauth 0"), MissionStep("COM7", "deauth 0"),
                       MissionStep("COM7", "scan", condition=AFTER))

    lines = format_plan(plan_mission(mission), armed_ports=["COM7"], firmware_by_port={
        "COM3": ("marauder", ""), "COM7": ("marauder", "")}).splitlines()

    assert "REFUSED (" in lines[2]
    assert ", ARMED]" in lines[3]
    assert lines[4].endswith("'scan'  [send]")
