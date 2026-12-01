"""A line a person types to a Flipper whose command line is not open on this connection.

A Flipper reads its command line only while the port's DTR line is high, and the app raises it
only on a person's word or the Flipper's own answer to identify. A line typed while it is low is
written as before, and the answer says that the command line was not open, what that means
for each firmware, and what opens it. The routes go through the real app over the stand-in ports
of the send gate. Every route that sends a person's line says it where its answer has a place
for words a person is shown.
"""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from src.core.device_manager import FLIPPER_LINE_LOW  # noqa: E402
from src.core.mission_runner import device_manager_sender, run_mission  # noqa: E402
from src.models.action import ActionCategory, TargetAction  # noqa: E402
from src.models.mission import Mission, MissionStep  # noqa: E402
from tests.test_broadcast import bench  # noqa: E402,F401
from tests.test_stop_all_reaches_a_flipper import FlipperBoard  # noqa: E402
from tests.test_web_send_gate import (  # noqa: E402,F401
    _creds,
    _macros,
    _steps,
    rig,
    settings,
    socket_handlers,
)
from tests.test_web_target_actions import safety_settings, with_table, ws  # noqa: E402,F401

LINE_LOW = FLIPPER_LINE_LOW.format(port="COM8")


def words():
    return (
        "The Flipper's command line was not open on COM8 when this was sent, because the "
        "port's DTR line is low. A Flipper on firmware 1.3 or later has not run it, and whether "
        "it runs it once the command line opens is not known. A Flipper on older firmware may "
        "have run it without answering. Press Identify while the Flipper is idle, or mark the "
        "board as a Flipper Zero, to open the command line. Before you send this again, check on "
        "the Flipper whether it already ran.")


def a_flipper(rig, *, marked: bool):  # noqa: F811
    """A Flipper on COM8 and a Marauder on COM7. *marked*: a person said COM8 is a Flipper
    Zero, so its DTR line is high. Gives the Flipper's port."""
    rig.open("COM7", firmware="marauder")
    flipper = rig.open("COM8", firmware="flipper")
    if marked:
        rig.dm.set_firmware("COM8", "flipper", forced=True)
    assert flipper.dtr is marked
    rig.start()
    return flipper


def test_the_words_say_what_is_wrong_and_what_opens_it():
    assert LINE_LOW == words()


def test_a_typed_line_to_a_flipper_whose_line_is_low_goes_and_says_the_line_was_low(
        rig):  # noqa: F811
    flipper = a_flipper(rig, marked=False)

    response = rig.post("/api/command", {"port": "COM8", "command": "subghz rx"})

    assert response.status_code == 200
    assert response.get_json() == {"status": "sent", "port": "COM8", "command": "subghz rx",
                                   "note": LINE_LOW}
    assert flipper.wire == ["subghz rx\r"]
    assert [details["command"] for action, details in rig.audit.records
            if action == "serial_command"] == ["subghz rx"]


@pytest.mark.parametrize("port, firmware", [("COM8", "flipper"), ("COM7", "marauder")])
def test_a_typed_line_to_a_board_that_listens_says_nothing_more(rig, port, firmware):  # noqa: F811
    a_flipper(rig, marked=True)

    response = rig.post("/api/command", {"port": port, "command": "help"})

    assert response.status_code == 200
    assert response.get_json() == {"status": "sent", "port": port, "command": "help"}


def test_a_line_from_the_terminal_shows_the_words_after_it(
        rig, socket_handlers, monkeypatch):  # noqa: F811
    flipper = a_flipper(rig, marked=False)

    emitted = rig.socket(socket_handlers["send_command"],
                         {"port": "COM8", "command": "subghz rx"}, monkeypatch)

    assert [data for event, data in emitted if event == "serial_output"] == [
        {"port": "COM8", "line": "> subghz rx"}, {"port": "COM8", "line": f"[{LINE_LOW}]"}]
    assert flipper.wire == ["subghz rx\r"]


def test_a_line_from_the_terminal_to_a_flipper_that_listens_shows_only_the_line(
        rig, socket_handlers, monkeypatch):  # noqa: F811
    a_flipper(rig, marked=True)

    emitted = rig.socket(socket_handlers["send_command"],
                         {"port": "COM8", "command": "subghz rx"}, monkeypatch)

    assert [data for event, data in emitted if event == "serial_output"] == [
        {"port": "COM8", "line": "> subghz rx"}]


def test_one_line_to_several_boards_says_it_of_the_flipper_alone(rig):  # noqa: F811
    marauder_wire = rig.open("COM7", firmware="marauder")
    flipper = rig.open("COM8", firmware="flipper")
    rig.start()

    response = rig.post("/api/broadcast", {"command": "help", "ports": ["COM7", "COM8"]})

    assert response.status_code == 200
    assert response.get_json()["results"] == [
        {"port": "COM7", "status": "sent"}, {"port": "COM8", "status": "sent", "note": LINE_LOW}]
    assert (marauder_wire.wire, flipper.wire) == (["help\n"], ["help\r"])


# -- the other routes of a person's line ------------------------------------------------------

LISTEN = TargetAction("Listen", "subghz rx", "Listen on Sub-GHz", ActionCategory.CAPTURE)


@pytest.mark.parametrize("marked", [False, True], ids=["line low", "marked a Flipper"])
def test_a_target_action_to_a_flipper_says_whether_its_line_was_low(
        ws, monkeypatch, marked):  # noqa: F811
    with_table(monkeypatch, LISTEN)
    flipper = ws.board("COM8", firmware="flipper")
    if marked:
        ws.dm.set_firmware("COM8", "flipper", forced=True)
    ws.start()

    answer = ws.post("/api/targets/action", {
        "target": ws.found("COM8"), "port": "COM8", "action": "Listen", "lines": ["subghz rx"]})

    sent = {"status": "sent", "port": "COM8", "action": "Listen", "lines": ["subghz rx"]}
    assert (answer.status_code, answer.get_json()) == (
        200, sent if marked else {**sent, "note": LINE_LOW})
    assert flipper.wire == ["subghz rx\r"]


@pytest.mark.parametrize("marked", [False, True], ids=["line low", "marked a Flipper"])
def test_a_macro_to_a_flipper_says_at_its_end_whether_its_line_was_low(
        rig, tmp_path, monkeypatch, marked):  # noqa: F811
    flipper = rig.open("COM8", firmware="flipper")
    if marked:
        rig.dm.set_firmware("COM8", "flipper", forced=True)
    _recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("device_info", "info power"))
    emit, ended = rig.sio.emit, threading.Event()

    def noted(event, data=None, **kwargs):
        said = emit(event, data, **kwargs)
        if event == "macro_done":
            ended.set()
        return said
    monkeypatch.setattr(rig.sio, "emit", noted)

    assert rig.post("/api/macros/run", {"name": "Recorded", "port": "COM8"}).status_code == 202
    assert ended.wait(60), "playback did not finish"

    assert done == [{"macro": "Recorded", "success": True, "message": "Playback complete" + (
        "" if marked else f". {LINE_LOW}")}]
    assert flipper.wire == ["device_info\r", "info power\r"]


@pytest.mark.parametrize("marked", [False, True], ids=["line low", "marked a Flipper"])
def test_a_mission_step_to_a_flipper_says_whether_its_line_was_low(bench, marked):  # noqa: F811
    board = bench.plug("COM4", "flipper", board=FlipperBoard("COM4"), known=False)
    if marked:
        bench.dm.set_firmware("COM4", "flipper", forced=True)
    mission = Mission(name="m", devices=["COM4"], steps=[MissionStep("COM4", "device_info")])

    run = run_mission(mission, send=device_manager_sender(bench.dm), sleep=lambda _s: None)

    assert [(result.status.value, result.detail) for result in run.results] == [
        ("sent", "" if marked else FLIPPER_LINE_LOW.format(port="COM4"))]
    assert board.wire == ["device_info"]
