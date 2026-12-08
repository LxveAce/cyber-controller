"""A mission sender must wait for each board reply. A gate may first appear in the reply to
line one and must prevent line two. Fake managers never list or open ports.
"""
from __future__ import annotations

import copy
import json

import pytest

from src.config import settings as app_settings
from src.core import mission_runner as mr
from src.core.device_manager import PortGated, PortState, SendRefused
from src.core.mission_planner import plan_mission
from src.models.mission import Mission, MissionStep

TWO_LINES = Mission("gate", devices=["PORT1"],
                    steps=[MissionStep("PORT1", "scan"), MissionStep("PORT1", "stopscan")])


class DelayedGate:
    """PORT1 reveals its gate only when the sender waits for a reply."""

    def __init__(self) -> None:
        self.writes: list[str] = []
        self.calls: list[tuple] = []
        self.gated = False

    def scan_ports(self):
        return [type("Found", (), {"port": "PORT1"})()]

    def add_device(self, _device) -> None:
        pass

    def open_connection(self, port, _baud) -> None:
        self.calls.append(("open", port))

    def listen(self, _port):
        return PortState.UNKNOWN

    def get_connection(self, port):
        return object()

    def bind(self, port):
        return f"bound {port}"

    def wait_for_answer(self, bound) -> None:
        self.calls.append(("wait", bound))
        self.gated = True

    def send_text(self, port, command, *, origin, bound=None):
        self.calls.append(("send", port, bound))
        if self.gated:
            raise PortGated(port)
        self.writes.append(command)
        return True

    def shutdown(self) -> None:
        pass


def _gated_second(run: mr.MissionRun) -> None:
    assert [r.status for r in run.results] == [mr.StepStatus.SENT, mr.StepStatus.FAILED]
    assert run.results[1].detail.startswith("PortGated: PORT1 is waiting at its Dead Man's Switch")


@pytest.mark.parametrize("bindings", [{"PORT1": "bound PORT1"}, None], ids=["bound", "unbound"])
def test_run_mission_through_the_sender_waits_for_the_board_s_answer(bindings):
    dm = DelayedGate()

    run = mr.run_mission(TWO_LINES, send=mr.device_manager_sender(dm, bindings),
                         classify=lambda _c: "", sleep=lambda _s: None)

    assert dm.writes == ["scan"]
    _gated_second(run)
    assert ("wait", "bound PORT1") in dm.calls


def test_a_runner_made_with_the_sender_alone_waits_for_the_board_s_answer():
    dm = DelayedGate()

    run = mr.MissionRunner(mr.device_manager_sender(dm, {"PORT1": "bound PORT1"}),
                           classify=lambda _c: "", sleep=lambda _s: None).run(
        plan_mission(TWO_LINES))

    assert dm.writes == ["scan"]
    _gated_second(run)
    assert dm.calls == [("send", "PORT1", "bound PORT1"), ("wait", "bound PORT1"),
                        ("send", "PORT1", "bound PORT1")]


def test_the_command_waits_for_the_board_s_answer_through_its_sender(tmp_path, monkeypatch,
                                                                    capsys):
    dm = DelayedGate()
    monkeypatch.setattr(app_settings, "load_settings",
                        lambda: copy.deepcopy(app_settings.DEFAULTS))
    monkeypatch.setattr(mr, "DeviceManager", lambda: dm)
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(TWO_LINES.to_dict()), encoding="utf-8")

    code = mr.main([str(path), "--execute"])

    assert dm.writes == ["scan"]
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in out[:2]] == ["sent", "failed"]
    assert code == 1


def test_a_wait_handed_to_the_runner_is_the_one_called():
    dm = DelayedGate()
    mine: list[str] = []

    run = mr.MissionRunner(mr.device_manager_sender(dm, {"PORT1": "bound PORT1"}),
                           wait_for_answer=mine.append, classify=lambda _c: "",
                           sleep=lambda _s: None).run(plan_mission(TWO_LINES))

    assert mine == ["PORT1"]
    assert not any(call[0] == "wait" for call in dm.calls)
    assert dm.writes == ["scan", "stopscan"]
    assert [r.status for r in run.results] == [mr.StepStatus.SENT, mr.StepStatus.SENT]


def test_a_plain_function_as_sender_waits_for_nothing():
    sent: list[str] = []

    run = mr.MissionRunner(lambda _port, command: sent.append(command), classify=lambda _c: "",
                           sleep=lambda _s: None).run(plan_mission(TWO_LINES))

    assert sent == ["scan", "stopscan"]
    assert [r.status for r in run.results] == [mr.StepStatus.SENT, mr.StepStatus.SENT]


NOT_BOUND = "No connection to PORT1 was opened and checked for this mission. Nothing was sent."


def _refusal(call, *args) -> Exception:
    """What *call* raised. Any exception is taken, so that one of another type fails the
    caller's assertion on it."""
    with pytest.raises(Exception) as raised:
        call(*args)
    return raised.value


def test_a_line_to_a_port_with_no_checked_connection_is_refused_before_the_manager():
    dm = DelayedGate()
    send = mr.device_manager_sender(dm, {})

    refused = _refusal(send, "PORT1", "scan")

    assert type(refused) is SendRefused and str(refused) == NOT_BOUND
    assert dm.calls == []


def test_the_wait_on_a_port_with_no_checked_connection_is_refused_the_same_way():
    dm = DelayedGate()
    send = mr.device_manager_sender(dm, {})

    refused = _refusal(send.wait_for_answer, "PORT1")

    assert type(refused) is SendRefused and str(refused) == NOT_BOUND
    assert dm.calls == []


def test_the_wait_of_a_sender_with_no_bindings_on_a_port_with_no_connection_is_refused():
    class NoConnection(DelayedGate):
        def bind(self, _port):
            return None

    dm = NoConnection()
    send = mr.device_manager_sender(dm)

    refused = _refusal(send.wait_for_answer, "PORT1")

    assert type(refused) is SendRefused
    assert str(refused) == "No open connection to PORT1. Nothing was sent."
    assert dm.calls == []


def test_a_step_to_a_port_with_no_checked_connection_failed_and_names_no_port():
    dm = DelayedGate()

    run = mr.MissionRunner(mr.device_manager_sender(dm, {}), classify=lambda _c: "",
                           sleep=lambda _s: None).run(plan_mission(TWO_LINES))

    assert [r.status for r in run.results] == [mr.StepStatus.FAILED, mr.StepStatus.NOT_RUN]
    assert run.results[0].detail == "SendRefused: " + NOT_BOUND
    assert mr._last_words(run.results) == []
    assert dm.calls == []
