"""Before sending anything, the runner must open every required port at its saved baud rate and
check each for a Dead Man's Switch prompt. Simulated boards reply on the writing thread. The
waits fixture controls timing without listing or opening real ports.
"""
from __future__ import annotations

import copy
import errno
import json
from types import SimpleNamespace

import pytest
import serial
import serial.tools.list_ports

from src.config import settings as app_settings
from src.core import device_manager
from src.core.deadman_auth import GateWatch
from src.core.device_manager import GATE_SETTLE_SECONDS, STEPS_WAIT
from src.core.mission_runner import main
from src.models.device import Device
from tests import test_target_action_run as rig
from tests.held_clock import HeldClock
from tests.support.sim_devices import plug
from tests.support.sim_gate import PROMPT, Gate
from tests.support.sim_marauder import Marauder
from tests.test_marauder_number_asked_through_the_reader import feed
from tests.test_target_action_run import flush_failed, not_written

NOTHING_SENT = "Nothing was sent to any board."

#: How long each wait for a gate to show asked for. Nothing shows, and no time passes.
waits = rig.waits


@pytest.fixture(autouse=True)
def saved(monkeypatch) -> dict:
    values = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: values)
    return values


@pytest.fixture
def boards(monkeypatch):
    return lambda **on: plug(on, monkeypatch.setattr)


def mission(tmp_path, *steps: tuple, devices: list[str] | None = None) -> str:
    """A mission file of *steps*, each (port, command) or (port, command, condition)."""
    data = {
        "name": "m",
        "devices": devices if devices is not None else sorted({s[0] for s in steps}),
        "steps": [{"device_port": s[0], "command": s[1],
                   "condition": s[2] if len(s) > 2 else "always"} for s in steps],
    }
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def boots_as_it_opens(conn) -> None:
    """Opening a port can pull the reset line and make the board print its boot messages."""
    connect = conn.connect

    def opened() -> None:
        connect()
        conn.power_on()

    conn.connect = opened


def prints_as_it_opens(conn, data: bytes) -> None:
    """The serial reader splits the simulated board's output into lines during the settling
    interval.
    """
    connect = conn.connect

    def opened() -> None:
        connect()
        feed(SimpleNamespace(port=conn.port, prints=conn._hand), data)

    conn.connect = opened


def scan_row(name: str) -> bytes:
    """A Marauder scan row of a network named *name* byte for byte (WiFiScan.cpp:7580-7678)."""
    return f"-61 Ch: 6 02:00:00:aa:bb:05 ESSID: {name} 11 04 \r\n".encode()


def test_a_mission_is_sent_on_the_port_the_command_opened(tmp_path, capsys, boards, waits):
    conns = boards(COM3=Marauder())

    code = main([mission(tmp_path, ("COM3", "scan")), "--execute"])

    assert conns["COM3"].written == ["scan\n"]
    out = capsys.readouterr().out
    assert "sent           COM3 <- 'scan'" in out
    assert code == 0
    assert not conns["COM3"].is_connected


def test_the_port_is_opened_at_the_saved_serial_baud(tmp_path, boards, waits, saved):
    saved["serial"]["default_baud"] = 9600
    conns = boards(COM3=Marauder())

    main([mission(tmp_path, ("COM3", "scan")), "--execute"])

    assert conns["COM3"].baud == 9600
    assert conns["COM3"].written == ["scan\n"]


def test_the_port_of_a_skipped_step_is_not_opened(tmp_path, boards, waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())
    opened = []
    for conn in conns.values():
        connect = conn.connect
        conn.connect = lambda conn=conn, connect=connect: (opened.append(conn.port), connect())

    code = main([mission(tmp_path, ("COM3", "scan"),
                         ("COM4", "scan", "device_connected")), "--execute"])

    assert opened == ["COM3"]
    assert conns["COM3"].written == ["scan\n"] and conns["COM4"].written == []
    assert code == 0


def test_a_port_that_is_not_there_stops_every_line(tmp_path, capsys, boards, waits):
    conns = boards(COM3=Marauder())
    opened = []
    connect = conns["COM3"].connect
    conns["COM3"].connect = lambda: (opened.append("COM3"), connect())

    code = main([mission(tmp_path, ("COM3", "scan"), ("COM9", "scan")), "--execute"])

    assert conns["COM3"].written == [] and opened == []
    assert capsys.readouterr().out.splitlines() == [
        "COM9 is not among this computer's serial ports.", NOTHING_SENT]
    assert code == 1
    assert not conns["COM3"].is_connected


def test_a_port_that_cannot_be_opened_stops_every_line(tmp_path, capsys, boards, waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())

    def refused() -> None:
        raise serial.SerialException("Access is denied.")

    conns["COM4"].connect = refused

    code = main([mission(tmp_path, ("COM3", "scan"), ("COM4", "scan")), "--execute"])

    assert conns["COM3"].written == [] and conns["COM4"].written == []
    assert capsys.readouterr().out.splitlines() == [
        "COM3 was opened and closed again. Its board may have restarted.",
        "COM4 could not be opened: Access is denied. Another program, the app among them, may "
        "be using it.", NOTHING_SENT]
    assert code == 1
    assert not conns["COM3"].is_connected


def test_a_lock_conflict_stops_the_mission_and_names_the_port(tmp_path, capsys, monkeypatch):
    def refuse(handle):
        raise serial.SerialException(errno.EAGAIN, "private detail")

    monkeypatch.setattr(device_manager.DeviceManager, "scan_ports",
                        lambda self: [Device(port="SIM7")])
    monkeypatch.setattr(serial.Serial, "open", refuse)

    code = main([mission(tmp_path, ("SIM7", "status")), "--execute"])

    assert code == 1
    assert capsys.readouterr().out.splitlines() == [
        "SIM7 could not be opened. Another program holds the port. Close it there and try again.",
        NOTHING_SENT]


def test_a_board_at_its_gate_gets_no_line_and_neither_does_any_other(tmp_path, capsys, boards,
                                                                    waits):
    gate = Gate("hunter2", max_attempts=5, attempts_before=3)
    conns = boards(COM3=gate, COM4=Marauder())
    boots_as_it_opens(conns["COM3"])
    opened = []
    connect = conns["COM4"].connect
    conns["COM4"].connect = lambda: (opened.append("COM4"), connect())

    code = main([mission(tmp_path, ("COM3", "attack -t deauth"), ("COM4", "scan")),
                 "--execute", "--arm", "COM3"])

    # No unlock, no probe, no password, no line of the mission, and no open of a board after it.
    assert conns["COM3"].written == [] and conns["COM4"].written == [] and opened == []
    assert gate.attempts_spent == 0 and not gate.unlocked
    assert capsys.readouterr().out.splitlines() == [
        "COM3 shows its Dead Man's Switch prompt. Unlock it in the workspace, then run the "
        "mission again.", "COM4 was not tried.", NOTHING_SENT]
    assert code == 1
    assert not conns["COM3"].is_connected and not conns["COM4"].is_connected


@pytest.mark.parametrize("ending", ["\r\n", "\n", "\r"])
def test_a_name_that_writes_the_gate_s_prompt_as_the_port_opens_stops_every_line(
        tmp_path, capsys, boards, waits, ending):
    conns = boards(COM3=Marauder(), COM4=Marauder())
    # The row's own end comes after the name: the prompt is the last line the port printed.
    prints_as_it_opens(conns["COM3"], scan_row(ending + PROMPT))

    code = main([mission(tmp_path, ("COM4", "scan"), ("COM3", "scan")), "--execute"])

    assert conns["COM3"].written == [] and conns["COM4"].written == []
    assert capsys.readouterr().out.splitlines() == [
        "COM4 was opened and closed again. Its board may have restarted.",
        "COM3 shows its Dead Man's Switch prompt. Unlock it in the workspace, then run the "
        "mission again.", NOTHING_SENT]
    assert code == 1


@pytest.mark.parametrize("name", [
    # The rest of the row is ordinary output after the prompt, with nothing typed.
    "\r\n" + PROMPT + "\r\n",
    # A line the gate's watch reads as the gate saying it unlocked, with nothing typed.
    "\r\n" + PROMPT + "\r\nSM_AUTH_OK",
], ids=["rest-of-row", "unlocked"])
def test_a_name_that_writes_the_prompt_and_then_more_gets_no_line(tmp_path, capsys, boards,
                                                                  waits, name):
    conns = boards(COM3=Marauder())
    prints_as_it_opens(conns["COM3"], scan_row(name))

    code = main([mission(tmp_path, ("COM3", "scan")), "--execute"])

    assert conns["COM3"].written == []
    assert STEPS_WAIT.format(port="COM3") in capsys.readouterr().out
    assert code == 1


@pytest.mark.parametrize("name", [PROMPT, "\r\nSM_AUTH_OK"], ids=["prompt-inside", "unlocked"])
def test_a_name_that_holds_the_gate_s_prompt_inside_its_row_stops_nothing(tmp_path, capsys,
                                                                         boards, waits, name):
    conns = boards(COM3=Marauder())
    prints_as_it_opens(conns["COM3"], scan_row(name))

    code = main([mission(tmp_path, ("COM3", "scan")), "--execute"])

    assert conns["COM3"].written == ["scan\n"]
    assert code == 0


def test_a_mission_that_does_not_validate_opens_nothing(tmp_path, capsys, boards, waits,
                                                        monkeypatch):
    boards(COM3=Marauder())
    listed = []
    comports = serial.tools.list_ports.comports
    monkeypatch.setattr(serial.tools.list_ports, "comports",
                        lambda *a, **k: listed.append(1) or comports(*a, **k))

    code = main([mission(tmp_path, devices=["COM3"]), "--execute"])

    assert "NOT RUNNABLE" in capsys.readouterr().out
    assert code == 1
    assert listed == []


def test_a_port_whose_connection_closed_while_it_was_listened_to_stops_every_line(
        tmp_path, capsys, boards, waits, monkeypatch):
    conns = boards(COM3=Marauder())
    wait = GateWatch.wait_for_prompt

    def closes(watch, timeout: float) -> bool:
        conns["COM3"].disconnect()
        return wait(watch, timeout)

    monkeypatch.setattr(GateWatch, "wait_for_prompt", closes)

    code = main([mission(tmp_path, ("COM3", "scan")), "--execute"])

    assert conns["COM3"].written == []
    assert capsys.readouterr().out.splitlines() == [
        "The connection to COM3 closed before the mission could send a line.", NOTHING_SENT]
    assert code == 1


def test_the_help_says_what_execute_opens_and_when_it_sends(capsys):
    with pytest.raises(SystemExit) as ended:
        main(["--help"])

    assert ended.value.code == 0
    assert " ".join(capsys.readouterr().out.split()).endswith(
        "--execute Open the port of each step that will run, at the saved serial baud, and "
        "send. Nothing is sent unless every one of them opens and shows no Dead Man's Switch "
        "prompt. Close the port in the app first.")


@pytest.mark.parametrize("arm", [[], ["--arm", "COM3"]], ids=["unarmed", "armed"])
def test_an_armed_port_alone_gets_its_dangerous_line_and_the_step_after_it(tmp_path, capsys,
                                                                          boards, waits, arm):
    conns = boards(COM3=Marauder())

    code = main([mission(tmp_path, ("COM3", "attack -t deauth"),
                         ("COM3", "scan", "previous_success")), "--execute", *arm])

    out = capsys.readouterr().out.splitlines()
    if arm:
        assert conns["COM3"].written == ["attack -t deauth\n", "scan\n"]
        assert [line.split()[0] for line in out[:2]] == ["sent", "sent"]
    else:
        assert conns["COM3"].written == []
        assert out[0].startswith("  refused-unsafe COM3 <- 'attack -t deauth'  (")
        assert out[1:] == ["  not-run        COM3 <- 'scan'  (The step before it was refused, "
                           "so this step was not sent.)"]
    assert code == 0


def answers_while_waited_for(monkeypatch, conn) -> None:
    """Delay the board's reply until the runner waits for the gate."""
    held: list[str] = []
    hand = conn._hand
    conn._hand = held.append
    wait = GateWatch.wait_for_prompt

    def waited(watch, timeout: float) -> bool:
        while held:
            hand(held.pop(0))
        return wait(watch, timeout)

    monkeypatch.setattr(GateWatch, "wait_for_prompt", waited)


def after_line(conn, number: int, then) -> None:
    write = conn.write
    lines = []

    def written(text: str) -> None:
        write(text)
        lines.append(text)
        if len(lines) == number:
            then()

    conn.write = written


LINES = (("COM3", "scan"), ("COM3", "stopscan"), ("COM3", "list"))


def test_a_silent_gate_answers_the_first_line_before_the_second_is_written(
        tmp_path, capsys, boards, waits, monkeypatch):
    gate = Gate("hunter2", max_attempts=5, attempts_before=3)
    conns = boards(COM3=gate)
    answers_while_waited_for(monkeypatch, conns["COM3"])

    code = main([mission(tmp_path, *LINES), "--execute"])

    # The gate took the first line for a wrong password. The second would have been another.
    assert conns["COM3"].written == ["scan\n"]
    assert gate.attempts_spent == 1 and not gate.erased
    out = capsys.readouterr().out.splitlines()
    assert out[:2] == [
        "  sent           COM3 <- 'scan'",
        "  failed         COM3 <- 'stopscan'  (PortGated: COM3 is waiting at its Dead Man's "
        "Switch prompt. Nothing was sent. Unlock the board first.)"]
    assert code == 1
    # One wait as the port opened, its length read from the clock, and one for the answer.
    assert len(waits) == 2 and waits[1] == GATE_SETTLE_SECONDS


@pytest.mark.parametrize(("after", "written"), [(1, ["scan\n"]),
                                                (3, ["scan\n", "stopscan\n", "list\n"])],
                         ids=["middle", "last"])
def test_a_name_that_writes_the_gate_s_prompt_after_a_line_stops_only_the_rest(
        tmp_path, capsys, boards, waits, after, written):
    conns = boards(COM3=Marauder())
    conn = conns["COM3"]
    after_line(conn, after, lambda: feed(SimpleNamespace(port="COM3", prints=conn._hand),
                                         scan_row("\r\n" + PROMPT)))

    code = main([mission(tmp_path, *LINES), "--execute"])

    assert conn.written == written
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in out[:len(written) + (after < 3)]] == (
        ["sent"] * len(written) + ["failed"] * (after < 3))
    assert code == (1 if after < 3 else 0)


def test_a_line_is_not_sent_once_the_link_it_was_checked_on_changed(tmp_path, capsys, boards,
                                                                    waits):
    conns = boards(COM3=Marauder())
    conn = conns["COM3"]
    # The link drops and comes back, as a board that restarts its USB does.
    after_line(conn, 1, lambda: (conn.disconnect(), conn.connect()))

    code = main([mission(tmp_path, *LINES[:2]), "--execute"])

    assert conn.written == ["scan\n"]
    out = capsys.readouterr().out.splitlines()
    assert out[1] == ("  failed         COM3 <- 'stopscan'  (SendRefused: COM3 is not the "
                      "connection this was started on. Nothing was sent.)")
    assert code == 1


def test_a_line_waits_only_for_the_answer_of_its_own_board(tmp_path, boards, waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())

    main([mission(tmp_path, ("COM4", "scan"), ("COM3", "scan"), ("COM4", "stopscan")),
          "--execute"])

    assert conns["COM4"].written == ["scan\n", "stopscan\n"]
    assert conns["COM3"].written == ["scan\n"]
    # A wait as each port opened, then one for COM4's answer before its second line.
    assert len(waits) == 3 and waits[2] == GATE_SETTLE_SECONDS


def test_each_port_s_settle_time_runs_after_the_one_before_it(tmp_path, boards, monkeypatch):
    clock = HeldClock()
    monkeypatch.setattr(device_manager, "time", SimpleNamespace(monotonic=clock))
    asked: list[float] = []

    def wait_for_prompt(_watch, timeout: float) -> bool:
        # No prompt shows, so the wait lasts as long as it was asked to.
        asked.append(timeout)
        clock.now += max(timeout, 0.0)
        return False

    monkeypatch.setattr(GateWatch, "wait_for_prompt", wait_for_prompt)
    conns = boards(COM3=Marauder(), COM4=Marauder())
    first_line: list[float] = []
    write = conns["COM3"].write
    conns["COM3"].write = lambda text: (first_line.append(clock.now), write(text))

    code = main([mission(tmp_path, ("COM3", "scan"), ("COM4", "scan")), "--execute"])

    # The second port opens once the first was given its whole settle time, so its own settle
    # time is not spent while the first is listened to.
    assert asked == [GATE_SETTLE_SECONDS, GATE_SETTLE_SECONDS]
    assert first_line == [1000.0 + 2 * GATE_SETTLE_SECONDS]
    assert code == 0


MAY_RUN = ("Lines went, or may have gone, to {}. A board may still be running what it was sent. "
           "This command does not stop it: unplug the board, or connect it in the workspace and "
           "stop it there.")


def raises_at_write(conn, failure: BaseException) -> None:
    """The port raises after the board has received the line."""
    write = conn.write

    def written(text: str) -> None:
        write(text)
        raise failure

    conn.write = written


def test_the_command_ends_by_naming_the_ports_lines_went_to(tmp_path, capsys, boards, waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())

    code = main([mission(tmp_path, ("COM4", "scan"), ("COM3", "scan")), "--execute"])

    assert conns["COM4"].written == ["scan\n"] and conns["COM3"].written == ["scan\n"]
    assert capsys.readouterr().out.splitlines()[-1] == MAY_RUN.format("COM4, COM3")
    assert code == 0


def test_a_port_whose_line_may_have_gone_is_named_too(tmp_path, capsys, boards, waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())
    raises_at_write(conns["COM3"], flush_failed("list"))

    code = main([mission(tmp_path, ("COM4", "scan"), ("COM3", "list"), ("COM4", "stopscan")),
                 "--execute"])

    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("  not-known      COM3 <- 'list'  (The app cannot tell whether")
    assert out[-2] == MAY_RUN.format("COM4, COM3")
    assert out[-1].startswith("To learn whether a line that may have gone reached its board,")
    assert conns["COM4"].written == ["scan\n"]
    assert code == 1


@pytest.mark.parametrize("failure", [None, not_written("scan")], ids=["refused", "not-written"])
def test_a_run_that_sent_nothing_names_no_port(tmp_path, capsys, boards, waits, failure):
    conns = boards(COM3=Marauder())
    if failure is not None:
        def took_none(_text: str) -> None:
            raise failure

        conns["COM3"].write = took_none

    main([mission(tmp_path, ("COM3", "attack -t deauth" if failure is None else "scan")),
          "--execute"])

    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and "Lines went" not in out[0]
    assert conns["COM3"].written == []


def test_ctrl_c_during_the_run_names_each_step_and_the_ports_lines_went_to(tmp_path, capsys,
                                                                          boards, waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())
    raises_at_write(conns["COM4"], KeyboardInterrupt())

    try:
        code = main([mission(tmp_path, ("COM3", "scan"), ("COM4", "scan"), ("COM3", "list")),
                     "--execute"])
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C left the command with no word of what may still run")

    assert capsys.readouterr().out.splitlines() == [
        "  sent           COM3 <- 'scan'",
        "  not-known      COM4 <- 'scan'  (The mission was stopped while this line was being "
        "sent. The app cannot tell whether it reached COM4.)",
        "  not-run        COM3 <- 'list'  (The mission was stopped before this step was sent.)",
        "The mission was stopped part way. " + MAY_RUN.format("COM3, COM4"),
        "To learn whether a line that may have gone reached its board, connect the board in the "
        "workspace and read what it prints, or look at the board's own screen, before running "
        "the mission again: a second run sends the line a second time."]
    assert code == 130
    assert conns["COM3"].written == ["scan\n"]
    assert not conns["COM3"].is_connected and not conns["COM4"].is_connected


def test_ctrl_c_during_the_run_names_no_port_that_was_sent_nothing(tmp_path, capsys, boards,
                                                                  waits):
    conns = boards(COM3=Marauder(), COM4=Marauder())
    raises_at_write(conns["COM3"], KeyboardInterrupt())

    code = main([mission(tmp_path, ("COM3", "scan"), ("COM4", "scan")), "--execute"])

    assert capsys.readouterr().out.splitlines()[-2] == (
        "The mission was stopped part way. " + MAY_RUN.format("COM3"))
    assert code == 130
    assert conns["COM3"].written == ["scan\n"] and conns["COM4"].written == []
    assert not conns["COM3"].is_connected and not conns["COM4"].is_connected
