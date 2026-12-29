"""A fake sender keeps commands off the hardware. Most tests inject a classifier to keep results
independent of keyword changes. The safety checks use the default classifier.
"""
from __future__ import annotations

import logging
from dataclasses import asdict

import pytest

from src.core import safety
from src.core.device_manager import ConnectionBinding, SendRefused
from src.core.mission_planner import MissionContext, plan_mission
from src.core.mission_runner import (
    MissionRefused,
    MissionRunner,
    StepStatus,
    _account,
    device_manager_sender,
    format_plan,
    run_mission,
)
from src.models.mission import Mission, MissionStep, StepCondition
from src.protocols import PROTOCOLS, get_protocol


class RecordingSender:
    """Records every (port, command) sent; optionally raises for a chosen command."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self._fail_on = fail_on

    def __call__(self, port: str, command: str) -> None:
        if command == self._fail_on:
            raise SendRefused(f"boom on {command}")
        self.sent.append((port, command))


def _mission(*steps: MissionStep, name: str = "m", devices: list[str] | None = None) -> Mission:
    ports = devices if devices is not None else sorted({s.device_port for s in steps})
    return Mission(name=name, devices=ports, steps=list(steps))


def _run(mission, *, context=None, armed=(), classify=None):
    sends = RecordingSender()
    naps: list[float] = []
    runner = MissionRunner(
        sends,
        classify=classify if classify is not None else (lambda cmd: ""),
        is_armed=lambda p: p in set(armed),
        sleep=naps.append,
    )
    run = runner.run(plan_mission(mission, context))
    return run, sends, naps


def test_sends_active_steps_in_order_and_waits():
    mission = _mission(
        MissionStep("COM3", "scan", delay_after=0.5),
        MissionStep("COM3", "list", delay_after=1.0),
    )
    run, sends, naps = _run(mission)
    assert [r.status for r in run.results] == [StepStatus.SENT, StepStatus.SENT]
    assert sends.sent == [("COM3", "scan"), ("COM3", "list")]
    assert naps == [0.5, 1.0]
    assert run.ok


def test_zero_delay_step_does_not_sleep():
    mission = _mission(MissionStep("COM3", "scan", delay_after=0.0))
    _run_result, _sends, naps = _run(mission)
    assert naps == []


def test_non_runnable_plan_is_refused_and_sends_nothing():
    mission = Mission(name="bad", devices=["COM3"], steps=[MissionStep("COM9", "scan")])
    plan = plan_mission(mission)
    assert not plan.runnable
    sends = RecordingSender()
    runner = MissionRunner(sends)
    with pytest.raises(MissionRefused):
        runner.run(plan)
    assert sends.sent == []


def test_empty_mission_is_refused():
    plan = plan_mission(Mission(name="empty", devices=[], steps=[]))
    with pytest.raises(MissionRefused):
        MissionRunner(RecordingSender()).run(plan)


def test_offensive_verb_refused_on_unarmed_port():
    mission = _mission(
        MissionStep("COM3", "scan"),
        MissionStep("COM3", "deauth 0"),
    )
    run, sends, _naps = _run(
        mission, classify=lambda cmd: "lab-only" if "deauth" in cmd else ""
    )
    assert [r.status for r in run.results] == [StepStatus.SENT, StepStatus.REFUSED_UNSAFE]
    assert sends.sent == [("COM3", "scan")]
    assert run.refused[0].command == "deauth 0"
    # A safety refusal leaves the run successful.
    assert run.ok


def test_a_refused_step_logs_only_its_first_word_even_at_debug(caplog):
    caplog.set_level(logging.DEBUG, logger="src.core.mission_runner")
    mission = _mission(MissionStep("COM3", 'ssid -a -n "Home Net 5G"'))

    _run(mission, classify=lambda cmd: "lab-only")

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
        "mission 'm': refusing lab-only on un-ARMED COM3 (ssid)"]
    assert not any('ssid -a -n "Home Net 5G"' in r.getMessage()
                   for r in caplog.records)
    assert not any('Home Net 5G' in str(r.args) for r in caplog.records)


def test_a_refused_command_password_is_absent_from_debug_log(caplog):
    command = "join -a 3 -p hunter2 and more"
    mission = _mission(MissionStep("COM3", command))
    caplog.set_level(logging.DEBUG, logger="src.core.mission_runner")

    run, sends, _naps = _run(mission, classify=lambda _command: "lab-only")

    assert sends.sent == [] and run.refused[0].command == "join -a 3 -p {{SECRET_1}}"
    assert "hunter2" not in repr(run)
    debug = [record.getMessage() for record in caplog.records if record.levelno == logging.DEBUG]
    assert len(debug) == 1 and "hunter2" not in debug[0]
    assert debug == ["mission 'm': refused command begins: join"]
    assert not any("hunter2" in str(record.args) for record in caplog.records)


@pytest.mark.parametrize("command, begins", [
    ('AT+CWSAP="NET7","hunter2",6,3', 'AT+CWSAP="NET7",[removed]'),
    ('AT+CWJAP="NET7","hunter2 and more"', 'AT+CWJAP="NET7",[removed]'),
    ("psk=hunter2", "psk=[removed]"),
], ids=["an access point's", "a network's, with spaces", "a setting's"])
def test_a_refused_command_with_no_space_before_its_password_is_logged_without_it(
        caplog, command, begins):
    mission = _mission(MissionStep("COM3", command))
    caplog.set_level(logging.DEBUG, logger="src.core.mission_runner")

    run, sends, _naps = _run(mission, classify=lambda _command: "lab-only")

    assert sends.sent == [] and "{{SECRET_1}}" in run.refused[0].command
    assert "hunter2" not in repr(run)
    assert [record.getMessage() for record in caplog.records] == [
        f"mission 'm': refusing lab-only on un-ARMED COM3 ({begins})",
        f"mission 'm': refused command begins: {begins}"]
    assert not any("hunter2" in str(record.args) for record in caplog.records)


def test_offensive_verb_runs_when_port_armed():
    mission = _mission(MissionStep("COM3", "deauth 0"))
    run, sends, _naps = _run(
        mission, armed=["COM3"], classify=lambda cmd: "lab-only"
    )
    assert [r.status for r in run.results] == [StepStatus.SENT]
    assert sends.sent == [("COM3", "deauth 0")]


def test_arm_is_per_port_not_global():
    mission = _mission(
        MissionStep("COM3", "deauth 0"),
        MissionStep("COM7", "deauth 0"),
        devices=["COM3", "COM7"],
    )
    run, sends, _naps = _run(mission, armed=["COM3"], classify=lambda cmd: "lab-only")
    assert sends.sent == [("COM3", "deauth 0")]
    assert run.refused[0].port == "COM7"


def test_default_classifier_is_real_safety_gate():
    # Omitting the classifier exercises the default safety policy.
    mission = _mission(
        MissionStep("COM3", "scan"),
        MissionStep("COM3", "deauth 0"),
    )
    sends = RecordingSender()
    runner = MissionRunner(sends, is_armed=lambda p: False, sleep=lambda _s: None)
    run = runner.run(plan_mission(mission))
    assert sends.sent == [("COM3", "scan")]
    assert run.refused[0].command == "deauth 0"


def test_default_danger_uses_the_selected_port_at_each_step():
    mission = _mission(
        MissionStep("COM3", "START"),
        MissionStep("COM7", "START"),
        MissionStep("COM9", "evilportal stop"),
        MissionStep("COM5", "evilportal stop"),
        devices=["COM3", "COM7", "COM9", "COM5"],
    )
    firmware = {"COM3": ("bluestress", ""), "COM7": ("marauder", ""),
                "COM9": ("lxvenode", "lxveos")}
    sends = RecordingSender()
    run = MissionRunner(sends, firmware_by_port=firmware, sleep=lambda _s: None).run(
        plan_mission(mission))

    assert [(result.status, result.port) for result in run.results] == [
        (StepStatus.REFUSED_UNSAFE, "COM3"), (StepStatus.SENT, "COM7"),
        (StepStatus.SENT, "COM9"), (StepStatus.REFUSED_UNSAFE, "COM5")]
    assert sends.sent == [("COM7", "START"), ("COM9", "evilportal stop")]
    assert "firmware not known" in run.results[-1].detail


def test_a_selected_port_that_is_armed_keeps_the_send_route():
    mission = _mission(MissionStep("COM3", "START"))
    sends = RecordingSender()
    run = run_mission(mission, send=sends, armed_ports=["COM3"],
                      firmware_by_port={"COM3": ("bluestress", "")}, sleep=lambda _s: None)
    assert [result.status for result in run.results] == [StepStatus.SENT]
    assert sends.sent == [("COM3", "START")]


def test_unknown_firmware_uses_the_worst_catalog_for_metadata_only_danger():
    mission = _mission(MissionStep("COM3", "START"))
    sends = RecordingSender()
    run = run_mission(mission, send=sends, sleep=lambda _s: None)

    assert [result.status for result in run.results] == [StepStatus.REFUSED_UNSAFE]
    assert "firmware not known" in run.refused[0].detail
    assert sends.sent == []


def test_firmware_danger_never_lowers_the_old_command_only_reading():
    from src.core.mission_runner import _danger_for

    for firmware in PROTOCOLS:
        for info in get_protocol(firmware).cached_commands():
            old = safety.classify(info.name)
            now, _unknown = _danger_for(info.name, "COM3", {"COM3": (firmware, "")})
            assert safety.worst_of(old, now) == now, (firmware, info.name, old, now)


def test_fail_closed_when_no_armed_source():
    # With no arming callback, dangerous commands must be refused.
    mission = _mission(MissionStep("COM3", "jam"))
    sends = RecordingSender()
    run = MissionRunner(sends, sleep=lambda _s: None).run(plan_mission(mission))
    assert sends.sent == []
    assert run.refused[0].command == "jam"


def test_send_failure_marks_failed_and_stops_chain():
    mission = _mission(
        MissionStep("COM3", "scan"),
        MissionStep("COM3", "boom"),
        MissionStep("COM3", "never"),
    )
    sends = RecordingSender(fail_on="boom")
    runner = MissionRunner(sends, classify=lambda cmd: "", sleep=lambda _s: None)
    run = runner.run(plan_mission(mission))
    assert [r.status for r in run.results] == [
        StepStatus.SENT, StepStatus.FAILED, StepStatus.NOT_RUN]
    assert sends.sent == [("COM3", "scan")]
    assert not run.ok
    assert "boom" in run.failed[0].detail


def test_condition_gated_step_is_not_sent():
    mission = _mission(
        MissionStep("COM3", "scan"),
        MissionStep("COM7", "list", condition=StepCondition.DEVICE_CONNECTED),
        devices=["COM3", "COM7"],
    )
    # The planner excludes disconnected ports before the runner sees the steps.
    run, sends, _naps = _run(mission, context=MissionContext(connected_ports=frozenset({"COM3"})))
    assert sends.sent == [("COM3", "scan")]
    assert len(run.sent) == 1


def test_run_mission_convenience_with_armed_ports():
    mission = _mission(MissionStep("COM3", "deauth 0"))
    sends = RecordingSender()
    run = run_mission(mission, send=sends, armed_ports=["COM3"], sleep=lambda _s: None)
    assert sends.sent == [("COM3", "deauth 0")]
    assert run.ok


def test_repeat_count_expands_sends():
    mission = _mission(MissionStep("COM3", "scan"))
    mission.repeat_count = 2  # 3 passes total
    sends = RecordingSender()
    run_mission(mission, send=sends, sleep=lambda _s: None)
    assert sends.sent == [("COM3", "scan")] * 3


class _FakeConn:
    def __init__(self) -> None:
        self.writes: list[str] = []

    def write(self, data: str) -> None:
        self.writes.append(data)


class _FakeDM:
    def __init__(self, conns: dict[str, _FakeConn]) -> None:
        self._conns = conns
        self.origins: list = []

    def send_text(self, port: str, command: str, *, origin, bound: ConnectionBinding) -> bool:
        assert bound.conn is self._conns[port]
        self.origins.append(origin)
        bound.conn.write(command)
        return True


def test_device_manager_sender_sends_a_step_of_the_mission_a_person_ran():
    from src.core.device_manager import Origin

    conn = _FakeConn()
    manager = _FakeDM({"COM3": conn})
    send = device_manager_sender(manager, {"COM3": ConnectionBinding(conn, None, 0)})
    send("COM3", "scan")
    assert conn.writes == ["scan"]
    assert manager.origins == [Origin.STEP]


def test_device_manager_sender_refuses_a_port_without_connection():
    send = device_manager_sender(_FakeDM({}), {})
    with pytest.raises(SendRefused) as refused:
        send("COM3", "scan")
    assert str(refused.value) == (
        "No connection to COM3 was opened and checked for this mission. Nothing was sent.")


def test_a_step_to_a_port_without_connection_failed_and_sent_nothing():
    manager = _FakeDM({})
    mission = _mission(MissionStep("COM3", "scan"), MissionStep("COM3", "list"))

    run = MissionRunner(device_manager_sender(manager, {}), classify=lambda _c: "",
                        sleep=lambda _s: None).run(plan_mission(mission))

    assert [r.status for r in run.results] == [StepStatus.FAILED, StepStatus.NOT_RUN]
    assert run.results[0].detail == (
        "SendRefused: No connection to COM3 was opened and checked for this mission. "
        "Nothing was sent.")
    assert manager.origins == []


def test_format_plan_marks_refused_and_runnable():
    mission = _mission(
        MissionStep("COM3", "scan", delay_after=1.0),
        MissionStep("COM3", "deauth 0"),
    )
    out = format_plan(plan_mission(mission), armed_ports=[])
    assert "Mission: m" in out
    assert "scan" in out and "deauth 0" in out
    assert "REFUSED" in out  # The default classifier requires an armed port.


@pytest.mark.parametrize(("firmware", "command", "armed", "mark"), [
    (("bluestress", ""), "START", (), "REFUSED (illegal-tx"),
    (("marauder", ""), "START", (), "[send]"),
    (("lxvenode", "lxveos"), "evilportal stop", (), "[send]"),
    (None, "evilportal stop", (), "REFUSED (lab-only, firmware not known"),
    (("bluestress", ""), "START", ("COM3",), "send [illegal-tx, ARMED]"),
])
def test_preview_and_run_agree_for_the_selected_firmware(firmware, command, armed, mark):
    mission = _mission(MissionStep("COM3", command))
    selected = {"COM3": firmware} if firmware else {}
    plan = plan_mission(mission)
    preview = format_plan(plan, armed_ports=armed, firmware_by_port=selected)
    sends = RecordingSender()
    run = run_mission(mission, send=sends, armed_ports=armed,
                      firmware_by_port=selected, sleep=lambda _s: None)

    assert mark in preview
    assert bool(run.refused) == ("REFUSED" in mark)
    assert sends.sent == ([] if run.refused else [("COM3", command)])


def test_preview_without_a_selected_firmware_says_it_is_not_known():
    mission = _mission(MissionStep("COM3", "scan"))
    assert "firmware not known" in format_plan(plan_mission(mission))


def test_format_plan_reports_non_runnable():
    mission = Mission(name="bad", devices=["COM3"], steps=[MissionStep("COM9", "scan")])
    out = format_plan(plan_mission(mission))
    assert "NOT RUNNABLE" in out


@pytest.mark.parametrize("error, status", [
    (SendRefused, StepStatus.FAILED), (OSError, StepStatus.NOT_KNOWN),
    (KeyboardInterrupt, StepStatus.NOT_KNOWN),
])
def test_preview_and_every_result_hide_values_even_when_sender_echoes_them(error, status):
    secret = "synthetic-value"
    command = f"join -a 0 -p {secret}"
    mission = _mission(
        MissionStep("fake", "list"),
        MissionStep("fake", command),
        MissionStep("fake", "token=another-value"),
        MissionStep("fake", "apcred Guest skip-value", condition=StepCondition.TARGET_FOUND),
    )
    plan = plan_mission(mission)
    preview = format_plan(plan)
    assert "-value" not in preview and "skipped" in preview
    sent, classified, ends = [], [], []

    def send(port, text):
        sent.append(text)
        if text == command:
            raise error(f"could not write {secret}")
        return f"echo {secret}"

    runner = MissionRunner(send, classify=classified.append)
    if error is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            runner.run(plan, ends)
    else:
        run = runner.run(plan, ends)
        assert "-value" not in repr(asdict(run))
    assert [step.status for step in ends] == [StepStatus.SENT, status, StepStatus.NOT_RUN]
    assert sent == classified == ["list", command]
    assert ends[1].command == "join -a 0 -p {{SECRET_1}}"
    assert ends[1].command in preview
    assert "-value" not in repr((ends, _account(plan, ends)))
    assert plan.steps[1].step.command == command


def test_invalid_mission_does_not_quote_the_original_secret():
    plan = plan_mission(_mission(MissionStep("fake", "token=sample-value\nextra")))
    assert not plan.runnable
    with pytest.raises(MissionRefused) as exc:
        MissionRunner(pytest.fail).run(plan)
    assert "{{SECRET_1}}" in format_plan(plan) and "{{SECRET_1}}" in str(exc.value)
    assert "sample-value" not in format_plan(plan) + str(exc.value)
