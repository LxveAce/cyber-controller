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


def test_an_ordinary_error_out_of_the_run_tells_no_step_as_stopped():
    raised = RuntimeError("the delay could not be kept")
    ends: list = []

    _wire, _calls, left = _cut_at("delay", raised, ends)

    assert left is raised
    assert [end.status.value for end in ends] == ["sent"]


def test_the_dry_run_names_each_step_the_plan_left_out(tmp_path, capsys):
    path = mission_file(tmp_path, ("COM3", "scan"), ("COM4", "stopscan", "device_connected"))

    code = mr.main([path, "--connected", "COM3"])

    out = capsys.readouterr().out.splitlines()
    assert out[-4:] == ["  1 skipped:", "    - COM4 'stopscan': device 'COM4' not connected", "",
                        "(dry-run; no command was sent)"]
    assert code == 0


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


class Manager:
    """A fake DeviceManager can interrupt setup or a write. A stop before sending gives no byte
    count. A stop after sending means the line went out. Ports can also fail to open or
    disconnect before binding.
    """

    def __init__(self, names, *, at=None, stop: BaseException | None = None, fail_open=(),
                 states=None, unbound=()):
        self.names, self.at, self.stop, self.fail_open = names, at, stop, fail_open
        self.states, self.unbound = states or {}, unbound
        self.events: list = []
        self.writes: list = []
        self.closed = False

    def _point(self, *where) -> None:
        if where == self.at:
            raise self.stop

    def scan_ports(self):
        self.events.append(("scan",))
        self._point("scan", None)
        return [type("Found", (), {"port": name})() for name in self.names]

    def add_device(self, device):
        self.events.append(("add", device.port))

    def open_connection(self, port, baud):
        self.events.append(("open", port))
        self._point("open", port)
        if port in self.fail_open:
            raise OSError("Access is denied.")

    def listen(self, port):
        self.events.append(("listen", port))
        self._point("listen", port)
        from src.core.device_manager import PortState

        return self.states.get(port, PortState.UNKNOWN)

    def bind(self, port):
        self.events.append(("bind", port))
        return None if port in self.unbound else port

    def wait_for_answer(self, bound):
        self.events.append(("wait", bound))
        self._point("wait", bound)

    def send_text(self, port, command, *, origin, bound):
        assert bound == port
        self._point("send-before", command)
        self.writes.append((port, command))
        self._point("send-after", command)
        return True

    def shutdown(self):
        self.events.append(("shutdown",))
        self.closed = True


def run_command(monkeypatch, tmp_path, manager, *steps: MissionStep, slept=None):
    """Run the CLI with a fake device manager and record the requested delays."""
    import time

    monkeypatch.setattr(mr, "DeviceManager", lambda: manager)
    monkeypatch.setattr(time, "sleep", slept or (lambda _s: None))
    path = tmp_path / "mission.json"
    mission = Mission("m", devices=sorted({s.device_port for s in steps}), steps=list(steps))
    path.write_text(json.dumps(mission.to_dict()), encoding="utf-8")
    return mr.main([str(path), "--execute"])


STOPPED_EARLY = "The mission was stopped before its first line."
OPENED_STOPPED = ("{port} was opened, or was being opened, and is closed again. Opening a port "
                  "can restart its board.")
NOTHING_SENT = "Nothing was sent to any board."
STOPPED_IN_RUN = "The mission was stopped part way. "
MAY_RUN = ("Lines went, or may have gone, to {}. A board may still be running what it was sent. "
           "This command does not stop it: unplug the board, or connect it in the workspace and "
           "stop it there.")
FIND_OUT = ("To learn whether a line that may have gone reached its board, connect the board in "
            "the workspace and read what it prints, or look at the board's own screen, before "
            "running the mission again: a second run sends the line a second time.")
#: A line to PORT1, a second one to it after a delay, and one to PORT2.
COMMAND_STEPS = (MissionStep("PORT1", "scan", delay_after=1.0), MissionStep("PORT1", "list"),
                 MissionStep("PORT2", "scan"))


def _ran(*ends: tuple[str, str, str, str]) -> list[str]:
    return [f"  {status:14} {port} <- {command!r}" + (f"  ({words})" if words else "")
            for status, port, command, words in ends]


STOPS = {
    ("scan", None): ([], [STOPPED_EARLY, NOTHING_SENT]),
    ("open", "PORT1"): ([], [STOPPED_EARLY, OPENED_STOPPED.format(port="PORT1"), NOTHING_SENT]),
    ("open", "PORT2"): ([], [STOPPED_EARLY, OPENED_STOPPED.format(port="PORT1"),
                             OPENED_STOPPED.format(port="PORT2"), NOTHING_SENT]),
    ("listen", "PORT1"): ([], [STOPPED_EARLY, OPENED_STOPPED.format(port="PORT1"), NOTHING_SENT]),
    ("listen", "PORT2"): ([], [STOPPED_EARLY, OPENED_STOPPED.format(port="PORT1"),
                               OPENED_STOPPED.format(port="PORT2"), NOTHING_SENT]),
    ("wait", "PORT1"): ([("PORT1", "scan")], [
        *_ran(("sent", "PORT1", "scan", ""), ("not-run", "PORT1", "list", STOPPED_BEFORE),
              ("not-run", "PORT2", "scan", STOPPED_BEFORE)),
        STOPPED_IN_RUN + MAY_RUN.format("PORT1")]),
    ("send-before", "list"): ([("PORT1", "scan")], [
        *_ran(("sent", "PORT1", "scan", ""),
              ("not-known", "PORT1", "list", STOPPED_SENDING.format(port="PORT1")),
              ("not-run", "PORT2", "scan", STOPPED_BEFORE)),
        STOPPED_IN_RUN + MAY_RUN.format("PORT1"), FIND_OUT]),
    ("send-after", "list"): ([("PORT1", "scan"), ("PORT1", "list")], [
        *_ran(("sent", "PORT1", "scan", ""),
              ("not-known", "PORT1", "list", STOPPED_SENDING.format(port="PORT1")),
              ("not-run", "PORT2", "scan", STOPPED_BEFORE)),
        STOPPED_IN_RUN + MAY_RUN.format("PORT1"), FIND_OUT]),
    ("delay", None): ([("PORT1", "scan")], [
        *_ran(("sent", "PORT1", "scan", ""), ("not-run", "PORT1", "list", STOPPED_BEFORE),
              ("not-run", "PORT2", "scan", STOPPED_BEFORE)),
        STOPPED_IN_RUN + MAY_RUN.format("PORT1")]),
}


@pytest.mark.parametrize("at", list(STOPS), ids=[f"{a}-{b}" for a, b in STOPS])
def test_ctrl_c_anywhere_in_the_command_says_how_it_ended_and_closes_every_port(
        tmp_path, monkeypatch, capsys, at):
    manager = Manager(["PORT1", "PORT2"], at=at, stop=KeyboardInterrupt())

    def slept(_seconds: float) -> None:
        if at == ("delay", None):
            raise KeyboardInterrupt()

    try:
        code = run_command(monkeypatch, tmp_path, manager, *COMMAND_STEPS, slept=slept)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C left the command with no word of how it ended")

    written, words = STOPS[at]
    assert code == 130
    assert manager.writes == written
    assert capsys.readouterr().out.splitlines() == words
    assert manager.closed and manager.events[-1] == ("shutdown",)


@pytest.mark.parametrize("at", list(STOPS), ids=[f"{a}-{b}" for a, b in STOPS])
def test_an_exit_anywhere_in_the_command_goes_on_and_closes_every_port(tmp_path, monkeypatch,
                                                                       capsys, at):
    raised = SystemExit(3)
    manager = Manager(["PORT1", "PORT2"], at=at, stop=raised)

    def slept(_seconds: float) -> None:
        if at == ("delay", None):
            raise raised

    with pytest.raises(SystemExit) as left:
        run_command(monkeypatch, tmp_path, manager, *COMMAND_STEPS, slept=slept)

    assert left.value is raised
    assert manager.writes == STOPS[at][0]
    assert manager.closed and manager.events[-1] == ("shutdown",)
    assert capsys.readouterr().out == ""


def test_ctrl_c_in_the_run_before_any_line_names_no_port(tmp_path, monkeypatch, capsys):
    stop = rig_nothing_written(KeyboardInterrupt(), "scan")
    manager = Manager(["PORT1", "PORT2"], at=("send-before", "scan"), stop=stop)

    code = run_command(monkeypatch, tmp_path, manager, MissionStep("PORT1", "scan"),
                       MissionStep("PORT2", "list"))

    assert code == 130 and manager.writes == [] and manager.closed
    assert capsys.readouterr().out.splitlines() == [
        *_ran(("not-run", "PORT1", "scan", STOPPED_BEFORE),
              ("not-run", "PORT2", "list", STOPPED_BEFORE)),
        STOPPED_IN_RUN + NOTHING_SENT]


def test_where_a_line_may_have_gone_the_last_words_say_how_to_find_out(tmp_path, monkeypatch,
                                                                     capsys):
    class Partial(Manager):
        def send_text(self, port, command, *, origin, bound):
            self.writes.append((port, command))
            raise OSError("write stopped after some bytes")

    manager = Partial(["PORT1"])

    code = run_command(monkeypatch, tmp_path, manager, MissionStep("PORT1", "scan"))

    assert code == 1 and manager.closed and manager.writes == [("PORT1", "scan")]
    out = capsys.readouterr().out
    assert out.splitlines()[-2:] == [MAY_RUN.format("PORT1"), FIND_OUT]
    assert "run the mission again" not in out


def test_where_every_line_went_the_last_words_do_not_ask_to_find_out(tmp_path, monkeypatch,
                                                                     capsys):
    manager = Manager(["PORT1"])

    code = run_command(monkeypatch, tmp_path, manager, MissionStep("PORT1", "scan"))

    assert code == 0
    assert capsys.readouterr().out.splitlines()[-1] == MAY_RUN.format("PORT1")


MISSING = "{port} is not among this computer's serial ports."
NOT_OPENED = ("{port} could not be opened: Access is denied. Another program, the app among "
              "them, may be using it.")
REOPENED = "{port} was opened and closed again. Its board may have restarted."
NOT_TRIED = "{port} was not tried."
FOUR = tuple(MissionStep(f"PORT{n}", "scan") for n in range(1, 5))


def _opened(manager: Manager) -> list[str]:
    return [event[1] for event in manager.events if event[0] == "open"]


def _listened(manager: Manager) -> list[str]:
    return [event[1] for event in manager.events if event[0] == "listen"]


def test_a_port_that_is_not_there_is_named_and_no_port_is_opened(tmp_path, monkeypatch, capsys):
    manager = Manager(["PORT1", "PORT3"])

    code = run_command(monkeypatch, tmp_path, manager, *FOUR)

    assert _opened(manager) == [] and manager.writes == []
    assert capsys.readouterr().out.splitlines() == [
        MISSING.format(port="PORT2"), MISSING.format(port="PORT4"), NOTHING_SENT]
    assert code == 1 and manager.closed


@pytest.mark.parametrize("failed", [1, 2, 4])
def test_an_open_that_fails_stops_the_opens_after_it(tmp_path, monkeypatch, capsys, failed):
    names = [f"PORT{n}" for n in range(1, 5)]
    manager = Manager(names, fail_open=(f"PORT{failed}",))

    code = run_command(monkeypatch, tmp_path, manager, *FOUR)

    assert _opened(manager) == names[:failed] and manager.writes == []
    assert _listened(manager) == names[:failed - 1]
    assert capsys.readouterr().out.splitlines() == [
        *(REOPENED.format(port=name) for name in names[:failed - 1]),
        NOT_OPENED.format(port=f"PORT{failed}"),
        *(NOT_TRIED.format(port=name) for name in names[failed:]),
        NOTHING_SENT]
    assert code == 1 and manager.closed


AT_GATE = ("{port} shows its Dead Man's Switch prompt. Unlock it in the workspace, then run the "
           "mission again.")
CLOSED = "The connection to {port} closed before the mission could send a line."
#: What a port can do when its turn comes, and what is said of it then.
FAULTS = {"missing": MISSING, "not opening": NOT_OPENED, "at its gate": AT_GATE,
          "closed in its settle time": CLOSED, "closed when bound": CLOSED}
POSITIONS = {2: ("first", "last"), 3: ("first", "middle", "last")}
TABLE = [(count, index, fault) for count in POSITIONS for index in range(count)
         for fault in FAULTS]


def _manager_with(names: list[str], port: str, fault: str) -> Manager:
    from src.core.device_manager import PortState

    if fault == "missing":
        return Manager([name for name in names if name != port])
    if fault == "not opening":
        return Manager(names, fail_open=(port,))
    if fault == "at its gate":
        return Manager(names, states={port: PortState.GATED})
    if fault == "closed in its settle time":
        return Manager(names, states={port: None})
    return Manager(names, unbound=(port,))


@pytest.mark.parametrize(("count", "index", "fault"), TABLE, ids=[
    f"{count}-ports-{POSITIONS[count][index]}-{fault}" for count, index, fault in TABLE])
def test_the_first_port_that_cannot_go_ends_the_opening(tmp_path, monkeypatch, capsys, count,
                                                        index, fault):
    names = [f"PORT{n}" for n in range(1, count + 1)]
    port = names[index]
    manager = _manager_with(names, port, fault)

    code = run_command(monkeypatch, tmp_path, manager, *(MissionStep(name, "scan")
                                                         for name in names))

    out = capsys.readouterr().out.splitlines()
    assert code == 1 and manager.writes == [] and manager.closed
    if fault == "missing":
        assert _opened(manager) == []
        assert out == [MISSING.format(port=port), NOTHING_SENT]
        return
    assert _opened(manager) == names[:index + 1]
    assert _listened(manager) == names[:index + (fault != "not opening")]
    assert out == [*(REOPENED.format(port=name) for name in names[:index]),
                   FAULTS[fault].format(port=port),
                   *(NOT_TRIED.format(port=name) for name in names[index + 1:]), NOTHING_SENT]


def test_each_port_is_given_its_settle_time_and_bound_before_the_next_is_opened(
        tmp_path, monkeypatch, capsys):
    manager = Manager(["PORT1", "PORT2"])

    code = run_command(monkeypatch, tmp_path, manager, MissionStep("PORT1", "scan"),
                       MissionStep("PORT2", "list"))

    assert manager.events[:9] == [
        ("scan",), ("add", "PORT1"), ("open", "PORT1"), ("listen", "PORT1"), ("bind", "PORT1"),
        ("add", "PORT2"), ("open", "PORT2"), ("listen", "PORT2"), ("bind", "PORT2")]
    assert manager.writes == [("PORT1", "scan"), ("PORT2", "list")]
    assert capsys.readouterr().out.splitlines() == [
        *_ran(("sent", "PORT1", "scan", ""), ("sent", "PORT2", "list", "")),
        MAY_RUN.format("PORT1, PORT2")]
    assert code == 0
