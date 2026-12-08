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
        assert [r.detail for r, (_, words) in zip(run.results, statuses) if words] == [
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
