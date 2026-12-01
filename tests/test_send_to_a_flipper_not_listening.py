"""A line a person types to a Flipper whose command line is not open on this connection.

A Flipper reads its command line only while the port's DTR line is high, and the app raises it
only on a person's word or the Flipper's own answer to identify. A line typed while it is low is
written as before, and the answer says that the Flipper will not have heard it and what opens
its command line. The routes go through the real app over the stand-in ports of the send gate.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.device_manager import FLIPPER_NOT_LISTENING  # noqa: E402
from tests.test_web_send_gate import _creds, rig, settings, socket_handlers  # noqa: E402,F401

NOT_HEARD = FLIPPER_NOT_LISTENING.format(port="COM8")


def words():
    return (
        "The Flipper's command line is not open on COM8 on this connection, because its DTR "
        "line is low, so the Flipper will not have heard this. Press Identify while the Flipper "
        "is idle, or mark the board as a Flipper Zero, to open it, and send it again.")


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
    assert NOT_HEARD == words()


def test_a_typed_line_to_a_flipper_whose_line_is_low_goes_and_says_it_was_not_heard(
        rig):  # noqa: F811
    flipper = a_flipper(rig, marked=False)

    response = rig.post("/api/command", {"port": "COM8", "command": "subghz rx"})

    assert response.status_code == 200
    assert response.get_json() == {"status": "sent", "port": "COM8", "command": "subghz rx",
                                   "note": NOT_HEARD}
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
        {"port": "COM8", "line": "> subghz rx"}, {"port": "COM8", "line": f"[{NOT_HEARD}]"}]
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
        {"port": "COM7", "status": "sent"}, {"port": "COM8", "status": "sent", "note": NOT_HEARD}]
    assert (marauder_wire.wire, flipper.wire) == (["help\n"], ["help\r"])
