"""If a write may have reached the board, report its outcome as unknown and stop the run. Only a
refusal or a confirmed zero-byte write counts as failure.
"""
from __future__ import annotations

import pytest

from src.core.device_manager import SendRefused
from src.core.mission_planner import plan_mission
from src.core.mission_runner import MissionRunner, StepStatus
from src.models.mission import Mission, MissionStep
from tests.test_target_action_run import flush_failed, not_written

STEPS = ("scan", "stopscan", "list")
AFTER_BREAK = "A step before it failed or may have reached its board, so this step was not sent."


def _run(failure: Exception):
    """Run three steps on COM3 with a sender whose write of the second raises *failure*."""
    tried: list[str] = []

    def send(_port: str, command: str) -> None:
        tried.append(command)
        if command == STEPS[1]:
            raise failure

    mission = Mission("m", devices=["COM3"], steps=[MissionStep("COM3", c) for c in STEPS])
    run = MissionRunner(send, classify=lambda _c: "", sleep=lambda _s: None).run(
        plan_mission(mission))
    return run, tried


@pytest.mark.parametrize(("failure", "words"), [
    (flush_failed("stopscan"), "Serial write did not complete (serial_flush_error)"),
    # A failure that says nothing of its bytes.
    (RuntimeError("the port went away"), "the port went away"),
    # Words of the system's own, which end with a period.
    (OSError(22, "The device does not recognize the command."),
     "[Errno 22] The device does not recognize the command"),
])
def test_a_write_that_may_have_reached_the_board_is_not_known_and_ends_the_run(failure, words):
    run, tried = _run(failure)

    assert tried == ["scan", "stopscan"]
    assert [r.status for r in run.results] == [
        StepStatus.SENT, StepStatus.NOT_KNOWN, StepStatus.NOT_RUN]
    assert run.results[1].detail == (
        f"The app cannot tell whether this reached COM3: {words}. Nothing after it was sent.")
    assert run.results[2].detail == AFTER_BREAK
    assert not run.ok


@pytest.mark.parametrize(("failure", "detail"), [
    (not_written("stopscan"),
     "IncompleteSerialWrite: Serial write did not complete (serial_zero_write)"),
    (SendRefused("The board went away. Nothing was sent."),
     "SendRefused: The board went away. Nothing was sent."),
])
def test_a_write_that_put_nothing_on_the_port_failed_and_ends_the_run(failure, detail):
    run, tried = _run(failure)

    assert tried == ["scan", "stopscan"]
    assert [r.status for r in run.results] == [
        StepStatus.SENT, StepStatus.FAILED, StepStatus.NOT_RUN]
    assert run.results[1].detail == detail
    assert run.results[2].detail == AFTER_BREAK
    assert not run.ok
