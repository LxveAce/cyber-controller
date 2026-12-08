"""Report one outcome per step in plan order, including skipped steps and those left after a
failure, uncertain write or stop. All senders and serial ports are simulated.
"""
from __future__ import annotations

import copy
import json
import random

import pytest

from src.config import settings as app_settings
from src.core import mission_runner as mr
from src.core.device_manager import FLIPPER_LINE_LOW, PortGated, PortRunning, SendRefused
from src.core.mission_planner import MissionContext, plan_mission
from src.models.mission import Mission, MissionStep, StepCondition
from tests import test_target_action_run as rig
from tests.support.sim_devices import plug
from tests.support.sim_marauder import Marauder
from tests.test_target_action_run import flush_failed, not_written

#: Every wait for a gate to show is handed in: nothing shows, and no time passes.
waits = rig.waits

AFTER = StepCondition.PREVIOUS_SUCCESS
#: Every end a send can have, by the name the stand-in sender gives it.
ENDS = ("sent", "line-low", "unsafe", "refused", "gated", "held", "zero", "partial", "timeout")
WENT_NOT = ("refused", "gated", "held", "zero")
MAY_HAVE_GONE = ("partial", "timeout")
AFTER_BREAK = "A step before it failed or may have reached its board, so this step was not sent."


@pytest.fixture(autouse=True)
def saved(monkeypatch) -> dict:
    values = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: values)
    return values


def mission_file(tmp_path, *steps: tuple) -> str:
    """A mission file of *steps*, each (port, command) or (port, command, condition)."""
    data = {"name": "m", "devices": sorted({s[0] for s in steps}),
            "steps": [{"device_port": s[0], "command": s[1],
                       "condition": s[2] if len(s) > 2 else "always"} for s in steps]}
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def _generated(rng: random.Random):
    """Cases span up to four ports with dependent steps, unmet conditions and a planned outcome for
    each send.
    """
    ports = [f"PORT{n}" for n in range(1, rng.randint(1, 4) + 1)]
    count = rng.randint(1, 8)
    conditions = [rng.choice((StepCondition.ALWAYS, AFTER, AFTER, StepCondition.TARGET_FOUND))
                  for _ in range(count)]
    steps = [MissionStep(rng.choice(ports), f"c{i}", condition=conditions[i])
             for i in range(count)]
    mission = Mission("generated", devices=ports, steps=steps,
                      repeat_count=rng.choice((0, 0, 1)))
    return mission, [rng.choice(ENDS) for _ in range(count)]


def _sender(ends: list[str], wire: list):
    def send(port: str, command: str):
        end = ends[int(command[1:])]
        if end == "refused":
            raise SendRefused("No line was written.")
        if end == "gated":
            raise PortGated(port)
        if end == "held":
            raise PortRunning(port)
        if end == "zero":
            raise not_written(command)
        wire.append((port, command))
        if end == "partial":
            raise OSError("the port went away after some bytes")
        if end == "timeout":
            raise TimeoutError("the write timed out")
        return FLIPPER_LINE_LOW.format(port=port) if end == "line-low" else None

    return send


def _judged(plan, ends: list[str]):
    """Derive expected outcomes and writes independently of the runner."""
    statuses, wire, broken = [], [], False
    for index, pstep in enumerate(plan.active_steps):
        step = pstep.step
        end = ends[int(step.command[1:])]
        before = ends[int(plan.active_steps[index - 1].step.command[1:])] if index else ""
        if broken:
            statuses.append((mr.StepStatus.NOT_RUN, AFTER_BREAK))
        elif step.condition is AFTER and (statuses[-1][0] is not mr.StepStatus.SENT
                                          or before == "line-low"):
            statuses.append((mr.StepStatus.NOT_RUN, None))
        elif end == "unsafe":
            statuses.append((mr.StepStatus.REFUSED_UNSAFE, None))
        elif end in WENT_NOT:
            statuses.append((mr.StepStatus.FAILED, None))
            broken = True
        elif end in MAY_HAVE_GONE:
            statuses.append((mr.StepStatus.NOT_KNOWN, None))
            wire.append((step.device_port, step.command))
            broken = True
        else:
            statuses.append((mr.StepStatus.SENT, None))
            wire.append((step.device_port, step.command))
    return statuses, wire


def test_every_step_that_was_to_run_has_one_end_in_the_plan_s_order():
    rng = random.Random(9019)
    broke = 0
    for case in range(200):
        mission, ends = _generated(rng)
        plan = plan_mission(mission, MissionContext())
        wire: list = []
        runner = mr.MissionRunner(
            _sender(ends, wire), sleep=lambda _s: None,
            classify=lambda c, ends=ends: "lab-only" if ends[int(c[1:])] == "unsafe" else "")

        run = runner.run(plan)

        statuses, written = _judged(plan, ends)
        assert [r.planned for r in run.results] == list(plan.active_steps), case
        assert [r.status for r in run.results] == [s for s, _ in statuses], case
        assert wire == written, case
        assert [r.detail for r, (_, words) in zip(run.results, statuses, strict=True) if words] == [
            words for _, words in statuses if words], case
        broke += any(words for _, words in statuses)
    assert broke > 40


def test_the_steps_after_a_break_are_named_not_run_by_the_command(tmp_path, capsys, waits,
                                                                  monkeypatch):
    conns = plug({"COM3": Marauder()}, monkeypatch.setattr)
    write = conns["COM3"].write

    def list_fails(text: str) -> None:
        if text == "list":
            raise not_written("list")
        write(text)

    conns["COM3"].write = list_fails

    code = mr.main([mission_file(tmp_path, ("COM3", "scan"), ("COM3", "list"),
                                 ("COM3", "stopscan"), ("COM3", "info", "previous_success")),
                    "--execute"])

    assert conns["COM3"].written == ["scan\n"]
    assert capsys.readouterr().out.splitlines()[:4] == [
        "  sent           COM3 <- 'scan'",
        "  failed         COM3 <- 'list'  (IncompleteSerialWrite: Serial write did not complete "
        "(serial_zero_write))",
        f"  not-run        COM3 <- 'stopscan'  ({AFTER_BREAK})",
        f"  not-run        COM3 <- 'info'  ({AFTER_BREAK})"]
    assert code == 1


def test_a_step_the_plan_left_out_is_named_by_the_command(tmp_path, capsys, waits, monkeypatch):
    conns = plug({"COM3": Marauder()}, monkeypatch.setattr)

    code = mr.main([mission_file(tmp_path, ("COM3", "scan", "device_connected")), "--execute"])

    assert conns["COM3"].written == []
    assert capsys.readouterr().out.splitlines() == [
        "  1 skipped:", "    - COM3 'scan': device 'COM3' not connected"]
    assert code == 0


def test_a_clean_run_says_and_sends_what_it_did_before_and_names_its_skipped_step(
        tmp_path, capsys, waits, monkeypatch):
    conns = plug({"COM3": Marauder(), "PORT2": Marauder()}, monkeypatch.setattr)

    code = mr.main([mission_file(tmp_path, ("COM3", "scan"), ("PORT2", "scan"),
                                 ("COM3", "attack -t deauth"), ("COM3", "list", "previous_success"),
                                 ("PORT2", "info", "device_connected"), ("PORT2", "stopscan")),
                    "--execute"])

    out = capsys.readouterr().out.splitlines()
    # Include the step skipped by its condition, as the dry run does.
    added = ["  1 skipped:", "    - PORT2 'info': device 'PORT2' not connected"]
    assert [line for line in out if line not in added] == [
        "  sent           COM3 <- 'scan'",
        "  sent           PORT2 <- 'scan'",
        "  refused-unsafe COM3 <- 'attack -t deauth'  ('attack -t deauth' is lab-only; firmware "
        "not known; COM3 is not ARMED)",
        "  not-run        COM3 <- 'list'  (The step before it was refused, so this step was not "
        "sent.)",
        "  sent           PORT2 <- 'stopscan'",
        "Lines went, or may have gone, to COM3, PORT2. A board may still be running what it was "
        "sent. This command does not stop it: unplug the board, or connect it in the workspace "
        "and stop it there."]
    assert out[5:7] == added
    assert conns["COM3"].written == ["scan\n"]
    assert conns["PORT2"].written == ["scan\n", "stopscan\n"]
    assert code == 0


class Cut(BaseException):
    """A stop outside Exception, like Ctrl+C or an exit."""


STOPPED_BEFORE = "The mission was stopped before this step was sent."
STOPPED_SENDING = ("The mission was stopped while this line was being sent. The app cannot tell "
                   "whether it reached {port}.")
#: Steps a, b and d to PORT1 and c to PORT2. A line to a board waits for its answer to the one
#: before, so b waits after a, and d waits after b.
CUT_STEPS = (MissionStep("PORT1", "a", delay_after=1.0), MissionStep("PORT1", "b"),
             MissionStep("PORT2", "c"), MissionStep("PORT1", "d"))


def _cut_at(where: str, stop: BaseException, ends: list | None):
    """Record writes, calls and the exception that escapes at the chosen interruption point."""
    wire: list = []
    calls: list = []

    def send(port: str, command: str):
        calls.append(("send", command))
        if command == "b":
            if where == "write, before any byte, as the port says":
                raise rig_nothing_written(stop, command)
            if where == "write, with nothing said of its bytes":
                raise stop
        wire.append((port, command))
        if command == "b" and where == "write, after its bytes":
            raise stop

    def wait(port: str):
        calls.append(("wait", port))
        if where == "wait for the answer" and len(wire) == 1:
            raise stop

    def sleep(seconds: float):
        calls.append(("sleep", seconds))
        if where == "delay":
            raise stop

    mission = Mission("cut", devices=["PORT1", "PORT2"], steps=list(CUT_STEPS))
    runner = mr.MissionRunner(send, wait_for_answer=wait, classify=lambda _c: "", sleep=sleep)
    with pytest.raises(BaseException) as left:
        runner.run(plan_mission(mission), ends)
    return wire, calls, left.value


def rig_nothing_written(stop: BaseException, command: str) -> BaseException:
    """*stop*, carrying the serial layer's receipt of a write the port took none of."""
    from src.core.serial_handler import nothing_written

    return nothing_written(stop, len(command) + 1)


CUT_ENDS = {
    "wait for the answer": (["a"], ["sent", "not-run", "not-run", "not-run"], None),
    "write, before any byte, as the port says": (
        ["a"], ["sent", "not-run", "not-run", "not-run"], None),
    "write, with nothing said of its bytes": (
        ["a"], ["sent", "not-known", "not-run", "not-run"], "PORT1"),
    "write, after its bytes": (["a", "b"], ["sent", "not-known", "not-run", "not-run"], "PORT1"),
    "delay": (["a"], ["sent", "not-run", "not-run", "not-run"], None),
}


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit, Cut])
@pytest.mark.parametrize("where", list(CUT_ENDS))
def test_a_cut_run_hands_the_caller_one_end_for_each_step_and_goes_on(where, stop):
    raised = stop()
    ends: list = []

    wire, calls, left = _cut_at(where, raised, ends)

    sent, statuses, uncertain = CUT_ENDS[where]
    assert left is raised
    assert [command for _port, command in wire] == sent
    assert [end.status.value for end in ends] == statuses
    assert [end.planned.step for end in ends] == list(CUT_STEPS)
    assert ends[0].detail == ""
    if uncertain:
        assert ends[1].detail == STOPPED_SENDING.format(port=uncertain)
    assert [end.detail for end in ends if end.status is mr.StepStatus.NOT_RUN] == [
        STOPPED_BEFORE] * statuses.count("not-run")
    # Nothing is called after the cut: no later wait, write or delay.
    assert calls[-1][0] == {"wait for the answer": "wait", "delay": "sleep"}.get(where, "send")


@pytest.mark.parametrize("where", list(CUT_ENDS))
def test_a_cut_run_with_no_list_goes_on_as_it_did(where):
    raised = Cut()

    _wire, _calls, left = _cut_at(where, raised, None)

    assert left is raised


def test_a_line_after_another_to_its_board_waits_for_the_answer_first():
    calls: list = []
    mission = Mission("waits", devices=["PORT1", "PORT2"], steps=list(CUT_STEPS))

    mr.MissionRunner(lambda port, command: calls.append(("send", command)),
                     wait_for_answer=lambda port: calls.append(("wait", port)),
                     classify=lambda _c: "", sleep=lambda _s: None).run(plan_mission(mission))

    assert calls == [("send", "a"), ("wait", "PORT1"), ("send", "b"), ("send", "c"),
                     ("wait", "PORT1"), ("send", "d")]


def test_a_wait_that_fails_before_its_line_is_a_step_that_failed():
    def wait(_port: str):
        raise RuntimeError("the board's answer could not be read")

    tried: list = []
    mission = Mission("waits", devices=["PORT1", "PORT2"], steps=list(CUT_STEPS))
    run = mr.MissionRunner(lambda _port, command: tried.append(command), wait_for_answer=wait,
                           classify=lambda _c: "", sleep=lambda _s: None).run(plan_mission(mission))

    assert tried == ["a"]
    assert [r.status.value for r in run.results] == ["sent", "failed", "not-run", "not-run"]
    assert run.results[1].detail == "RuntimeError: the board's answer could not be read"


def test_a_write_cut_with_an_uncertain_receipt_may_have_gone():
    stop = KeyboardInterrupt()
    stop.receipt = flush_failed("b").receipt
    ends: list = []

    def send(_port: str, command: str):
        if command == "b":
            raise stop

    mission = Mission("cut", devices=["PORT1", "PORT2"], steps=list(CUT_STEPS))
    with pytest.raises(KeyboardInterrupt):
        mr.MissionRunner(send, classify=lambda _c: "", sleep=lambda _s: None).run(
            plan_mission(mission), ends)

    assert [end.status.value for end in ends] == ["sent", "not-known", "not-run", "not-run"]
