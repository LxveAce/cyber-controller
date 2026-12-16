"""The planner uses the serial writer's check so a single invalid line stops the entire mission
before any bytes go out. It must identify the step and explain the refusal. All ports are
simulated.
"""
from __future__ import annotations

import copy
import json
import random

import pytest

from src.config import settings as app_settings
from src.core.mission_planner import MissionContext, plan_mission
from src.core.mission_runner import main
from src.models.mission import Mission, MissionStep, StepCondition
from tests import test_target_action_run as rig
from tests.support.sim_devices import plug
from tests.support.sim_marauder import Marauder
from tests.test_serial_handler import _make_conn

#: Every wait for a gate to show is handed in: nothing shows, and no time passes.
waits = rig.waits

CONTROL = ("Step {index}: command {command!r} holds a control character, which a line to a board "
           "cannot carry.")
NOT_UTF8 = "Step {index}: command {command!r} cannot be written as UTF-8."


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


@pytest.mark.parametrize(("command", "why"), [
    ("scan\nreboot", CONTROL), ("scan\x00", CONTROL), ("led\x7f", CONTROL),
    ("join -p caf\udce9", NOT_UTF8)], ids=["newline", "nul", "del", "lone-surrogate"])
def test_a_mission_with_a_line_the_writer_refuses_sends_nothing_and_names_the_step(
        tmp_path, capsys, monkeypatch, waits, command, why):
    conns = plug({"COM3": Marauder()}, monkeypatch.setattr)
    opened = []
    connect = conns["COM3"].connect
    conns["COM3"].connect = lambda: (opened.append("COM3"), connect())
    path = mission_file(tmp_path, ("COM3", "scan"), ("COM3", "stopscan"), ("COM3", command))

    code = main([path, "--execute"])

    assert conns["COM3"].written == [] and opened == []
    assert code == 1
    out = capsys.readouterr().out
    assert "NOT RUNNABLE" in out
    if why == NOT_UTF8:
        assert "caf" not in out
        command = "join -p {{SECRET_1}}"
    assert f"    - {why.format(index=2, command=command)}" in out.splitlines()


def test_a_mission_with_a_blank_step_opens_no_port(tmp_path, capsys, monkeypatch, waits):
    # The writer would send a line of blanks: the mission's own check refuses it first.
    conns = plug({"COM3": Marauder()}, monkeypatch.setattr)
    opened = []
    connect = conns["COM3"].connect
    conns["COM3"].connect = lambda: (opened.append("COM3"), connect())
    path = mission_file(tmp_path, ("COM3", "scan"), ("COM3", " \r\n"))

    code = main([path, "--execute"])

    assert conns["COM3"].written == [] and opened == []
    assert "    - Step 1: command is empty." in capsys.readouterr().out.splitlines()
    assert code == 1


def test_the_dry_plan_of_such_a_file_names_the_step(tmp_path, capsys):
    path = mission_file(tmp_path, ("COM3", "scan"), ("COM3", "a\rb"))

    code = main([path])

    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ["Mission: m", "  NOT RUNNABLE:",
                       "    - " + CONTROL.format(index=1, command="a\rb")]
    assert out[-1] == "(dry-run; no command was sent)"
    assert code == 1


def test_a_step_the_plan_leaves_out_does_not_stop_the_plan():
    mission = Mission("m", devices=["COM3"], steps=[
        MissionStep("COM3", "scan"),
        MissionStep("COM3", "a\nb", condition=StepCondition.TARGET_FOUND)])

    assert plan_mission(mission, MissionContext()).runnable
    assert plan_mission(mission, MissionContext(targets_found=True)).errors == (
        CONTROL.format(index=1, command="a\nb"),)


def test_a_step_run_more_than_once_is_named_once():
    mission = Mission("m", devices=["COM3"], steps=[MissionStep("COM3", "a\tb")], repeat_count=2)

    assert plan_mission(mission).errors == (CONTROL.format(index=0, command="a\tb"),)


def test_a_mission_with_another_error_still_names_the_line_the_writer_refuses():
    mission = Mission("", devices=["COM3"], steps=[MissionStep("COM3", "scan"),
                                                   MissionStep("COM3", "a\x00b")])

    assert plan_mission(mission).errors == ("Mission name is required.",
                                             CONTROL.format(index=1, command="a\x00b"))


def test_a_line_ending_at_the_end_of_a_command_is_taken_as_the_writer_takes_it():
    mission = Mission("m", devices=["COM3"], steps=[MissionStep("COM3", "scan\r\n")])

    assert plan_mission(mission).runnable


#: Characters a generated command is made of: letters, a control and a space past ASCII, and
#: less often the C0 controls, the line ends among them, DEL and lone surrogates.
PLAIN = ("a", "b", " ", "-", "é", " ", "\x85")
ODD = ("\x7f", "\ud800", "\udfff", *(chr(n) for n in range(0x20)))


def _writer_refuses(command: str) -> bool:
    """Whether the serial writer refuses *command* before any byte reaches its port."""
    conn, port = _make_conn()
    try:
        conn.write(command)
    except ValueError:
        assert port.written == []
        return True
    assert port.written
    return False


def test_the_plan_and_the_writer_agree_on_every_command():
    rng = random.Random(2000)
    refused = 0
    for _ in range(2000):
        command = "".join(rng.choice(ODD if rng.random() < 0.15 else PLAIN)
                          for _ in range(rng.randint(1, 6)))
        if rng.random() < 0.3:
            command += rng.choice(("\n", "\r\n", "\r"))
        if not command.strip():
            continue  # an empty command is refused by the mission's own check
        mission = Mission("m", devices=["COM3"], steps=[MissionStep("COM3", command)])

        writer = _writer_refuses(command)

        assert (not plan_mission(mission).runnable) == writer, repr(command)
        refused += writer
    assert 400 < refused < 1300
