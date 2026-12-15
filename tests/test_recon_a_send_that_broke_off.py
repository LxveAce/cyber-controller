"""The disposition field records how much of the command reached the port. Only a complete write
with HTTP 200 confirms delivery to the port. An explicit refusal means nothing was written.
Treat partial or missing evidence as unknown. No port opens.
"""
from __future__ import annotations

import pytest

from src.core.device_manager import PortGated, SendRefused
from src.core.recon import radio
from src.core.recon.radio import MODES, SEND_NOT_KNOWN, BoardInfo, RadioRefused, SendNotKnown
from src.core.serial_handler import WriteDisposition, nothing_written
from src.ui.web.recon_boards import NOT_SENT, AppBoards
from tests.recon_fakes import Clock, FakeBoards
from tests.test_a_send_that_may_have_gone_says_so import (
    GATED,
    MAY_HAVE_REACHED,
    NO_CHANNEL,
    _gate_shows_as_the_line_goes,
    _Port,
    _raising,
    _through_the_serial_layer,
)
from tests.test_recon_radio import Survey
from tests.test_web_send_gate import PROMPT_LINE, _creds, rig, settings  # noqa: F401

NOT_WRITTEN = "internal error sending command"


class _Recon:
    """Stands in for the Recon service and keeps the boards the app hands it."""

    def __init__(self) -> None:
        self.boards = None

    def attach_boards(self, boards) -> None:
        self.boards = boards

    def cancel_all(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture
def app_boards(rig):  # noqa: F811
    conn = rig.open()
    recon = _Recon()
    rig.start(recon=lambda _start_thread: recon)
    return conn, recon.boards


def test_a_port_at_its_gate_refuses_the_command_with_its_own_reason(app_boards):
    conn, boards = app_boards
    conn.emit(PROMPT_LINE)

    with pytest.raises(RadioRefused) as caught:
        boards.send("COM7", "scanall")

    assert type(caught.value) is RadioRefused
    assert "Dead Man's Switch" in str(caught.value)
    assert conn.wire == []


def test_a_closed_connection_refuses_the_command_with_its_own_reason(app_boards):
    conn, boards = app_boards
    conn.disconnect()

    with pytest.raises(RadioRefused) as caught:
        boards.send("COM7", "scanall")

    assert type(caught.value) is RadioRefused
    assert str(caught.value) == "No active connection on COM7"
    assert conn.wire == []


def _refused_by_the_device_layer(app_rig, _conn, monkeypatch):
    def send_text(*_args, **_kwargs):
        raise SendRefused(NO_CHANNEL)
    monkeypatch.setattr(app_rig.dm, "send_text", send_text)


def _at_the_gate(_app_rig, conn, _monkeypatch):
    conn.emit(PROMPT_LINE)


def _taken_then_lost(_app_rig, conn, monkeypatch):
    """The connection takes the whole line, then the port fails."""
    def write(text):
        conn.wire.append(text + conn.line_ending)
        raise OSError("transport lost after write")
    monkeypatch.setattr(conn, "write", write)


#: One way the send of a survey's command can end: what the app must make of it, what sets it
#: up (put in place just before that command goes), and how much of the line reaches the wire
#: (None for all of it).
ENDS = {
    "the port took the whole line": ("sent", None, None),
    "the device layer refused it before the port": ("refused", _refused_by_the_device_layer, 0),
    "the board waits at its gate": ("gated", _at_the_gate, 0),
    "a receipt of no byte": ("not_written", _raising(
        lambda line: nothing_written(OSError("the port went away"), len(line))), 0),
    "an OSError after two bytes": ("may_have_gone", _through_the_serial_layer(
        lambda: _Port(2, write_exc=OSError("the port went away"))), 2),
    "a timeout after one byte": ("may_have_gone", _through_the_serial_layer(
        lambda: _Port(1, write_exc=TimeoutError("the write timed out"))), 1),
    "the whole line, then an OSError": ("may_have_gone", _taken_then_lost, None),
    "the device layer found the gate before the port": (
        "gated", _gate_shows_as_the_line_goes, 0),
    "a gate raised after two bytes": ("may_have_gone", _through_the_serial_layer(
        lambda: _Port(2, write_exc=PortGated("COM7"))), 2),
}
#: What the send's answer says for each end that sent nothing for sure, and for one that may
#: have gone.
SAID = {"refused": NO_CHANNEL, "gated": GATED, "not_written": NOT_WRITTEN,
        "may_have_gone": MAY_HAVE_REACHED}


class ThroughTheApp(FakeBoards):
    """Boards whose send is the app's own behind :class:`AppBoards`: the route, the device
    manager and a stand-in connection on COM7. A command the route took is answered as the
    stand-in boards answer it. *ending* is put in place just before *command* goes."""

    def __init__(self, app, command: str, ending) -> None:
        super().__init__(BoardInfo("COM7"))
        self.app, self.command, self.ending = app, command, ending
        self.asked: list[str] = []
        self.raised: list[type] = []

    def send(self, port: str, command: str) -> None:
        self.asked.append(command)
        if command == self.command and self.ending is not None:
            self.ending()
        try:
            self.app.send(port, command)
        except RadioRefused as refused:
            self.raised.append(type(refused))
            raise
        super().send(port, command)


def _survey(app_rig, monkeypatch, conn, boards, command, name):
    _kind, install, _took = ENDS[name]
    ending = None if install is None else lambda: install(app_rig, conn, monkeypatch)
    through = ThroughTheApp(boards, command, ending)
    result = radio.run_survey(
        through, BoardInfo("COM7"), MODES["wifi"], None, take=lambda *_: False,
        on_output=lambda _: None, should_cancel=lambda: True, clock=Clock(), poll_s=0)
    return through, result


def _wire(command: str, took) -> list[str]:
    line = command + "\n"
    return [line] if took is None else [line[:took]] if took else []


@pytest.mark.parametrize("name", ENDS)
def test_each_end_of_a_survey_s_start_through_the_app(
        rig, app_boards, monkeypatch, name):  # noqa: F811
    conn, boards = app_boards
    kind, _install, took = ENDS[name]

    through, result = _survey(rig, monkeypatch, conn, boards, "scanall", name)

    if kind == "sent":
        assert (through.raised, result.state, result.message, result.warnings) == (
            [], "done", "", [])
        assert through.asked == ["scanall", "stopscan"]
        assert conn.wire == ["scanall\n", "stopscan\n"]
        return
    raised = SendNotKnown if kind == "may_have_gone" else RadioRefused
    assert (through.raised, result.state, result.message, result.warnings) == (
        [raised], "failed", SAID[kind], [])
    # The app stops no scan that its command may or may not have started.
    assert through.asked == ["scanall"]
    assert conn.wire == _wire("scanall", took)


@pytest.mark.parametrize("name", ENDS)
def test_each_end_of_a_survey_s_stop_through_the_app(
        rig, app_boards, monkeypatch, name):  # noqa: F811
    conn, boards = app_boards
    kind, _install, took = ENDS[name]

    through, result = _survey(rig, monkeypatch, conn, boards, "stopscan", name)

    assert (result.state, result.message) == ("done", "")
    assert through.asked == ["scanall", "stopscan"]
    assert conn.wire == ["scanall\n", *_wire("stopscan", took)]
    if kind == "sent":
        assert (through.raised, result.warnings) == ([], [])
    elif kind == "may_have_gone":
        # A stop that may have gone is not said as one the board could not be told.
        assert (through.raised, result.warnings) == ([SendNotKnown], [MAY_HAVE_REACHED])
    else:
        assert (through.raised, result.warnings) == (
            [RadioRefused], [f"The board could not be told to stop: {SAID[kind]}"])


def test_a_command_that_waits_for_its_confirmation_is_refused_with_the_send_s_words(
        app_boards):
    conn, boards = app_boards

    with pytest.raises(RadioRefused) as caught:
        boards.send("COM7", "attack -t deauth")

    assert (type(caught.value), str(caught.value)) == (
        RadioRefused, "This command is dangerous. Confirm it to send it.")
    assert conn.wire == []


def _answered(status, body):
    """What AppBoards makes of a send that answers *status* and *body*: None for a command
    sent, else the kind and the words of what it raises."""
    boards = AppBoards(None, lambda _port, _command: (status, body), lambda: None)
    try:
        boards.send("COM3", "scanall")
    except RadioRefused as raised:
        return type(raised), str(raised)
    return None


OWN = SEND_NOT_KNOWN.format(command="scanall", port="COM3")
HELD = NOT_SENT.format(command="scanall", port="COM3")
NONE = WriteDisposition.DEFINITELY_NOT_WRITTEN
SOME = WriteDisposition.DELIVERY_UNCERTAIN
ALL = WriteDisposition.HOST_WRITE_COMPLETE

ANSWERS = {
    "sent": (200, {"status": "sent", "port": "COM3", "command": "scanall", "disposition": ALL},
             None),
    "sent, with a note": (200, {"status": "sent", "note": "The line was low.",
                                "disposition": ALL}, None),
    "may have gone": (502, {"status": "unknown", "port": "COM3", "error": "It may have gone.",
                            "disposition": SOME}, (SendNotKnown, "It may have gone.")),
    "no byte went": (500, {"error": NOT_WRITTEN, "disposition": NONE},
                     (RadioRefused, NOT_WRITTEN)),
    "refused before the port": (400, {"error": "No active connection on COM3",
                                      "disposition": NONE},
                                (RadioRefused, "No active connection on COM3")),
    "at the gate": (409, {"error": "At its gate.", "gated": True, "disposition": NONE},
                    (RadioRefused, "At its gate.")),
    "waiting for its confirmation": (403, {"error": "Confirm it.", "needs_confirm": True,
                                           "disposition": NONE}, (RadioRefused, "Confirm it.")),
    # Each value means what it says, whatever the status and the words beside it.
    "none of it, with no words": (500, {"disposition": NONE}, (RadioRefused, HELD)),
    "none of it, on a 200": (200, {"status": "sent", "error": "Held back.", "disposition": NONE},
                             (RadioRefused, "Held back.")),
    "maybe some, with no words": (502, {"status": "unknown", "disposition": SOME},
                                  (SendNotKnown, OWN)),
    "maybe some, on a 200": (200, {"status": "sent", "disposition": SOME}, (SendNotKnown, OWN)),
    "maybe some, on a 400": (400, {"error": "It may have gone.", "disposition": SOME},
                             (SendNotKnown, "It may have gone.")),
    "all of it, on a 500": (500, {"error": "It failed.", "disposition": ALL},
                            (SendNotKnown, OWN)),
    "all of it, on a 500 with no words": (500, {"disposition": ALL}, (SendNotKnown, OWN)),
    "all of it, as a word and not the send's value": (
        200, {"status": "sent", "disposition": "host_write_complete"}, (SendNotKnown, OWN)),
    "a value the send does not have": (200, {"status": "sent", "disposition": True},
                                       (SendNotKnown, OWN)),
}


@pytest.mark.parametrize("name", ANSWERS)
def test_each_answer_of_the_send_is_read_by_its_disposition_alone(name):
    status, body, expected = ANSWERS[name]

    assert _answered(status, body) == expected


def test_a_command_held_back_with_no_words_of_the_send_names_the_command_and_the_port():
    assert _answered(500, {"disposition": NONE}) == (
        RadioRefused, "scanall was not sent to the board on COM3.")


#: Words of an answer that are no text a person can read.
NO_TEXT = {"a dict": {"bad": True}, "a list": ["bad"], "a number": 17, "a truth": True,
           "an empty text": "", "a text of spaces": " \t "}


@pytest.mark.parametrize("words", NO_TEXT)
def test_words_of_the_send_that_are_no_text_give_way_to_the_survey_s_own(words):
    error = NO_TEXT[words]

    assert [_answered(status, {"error": error, "disposition": went}) for status, went in (
        (500, NONE), (502, SOME), (200, ALL))] == [
        (RadioRefused, HELD), (SendNotKnown, OWN), (SendNotKnown, OWN)]


@pytest.mark.parametrize("error", ["It went.", ""])
def test_a_200_that_says_all_of_it_went_and_holds_an_error_is_not_known(error):
    assert _answered(200, {"status": "sent", "error": error, "disposition": ALL}) == (
        SendNotKnown, OWN)


#: Answers no send gives, none of which says how much of the line went.
WITHOUT_A_DISPOSITION = {
    "a 500 with no body": (500, None),
    "a 500 with a body that is text": (500, "not JSON"),
    "a 500 that says unknown": (500, {"status": "unknown", "error": "It may have gone."}),
    "a 502 that does not say unknown": (502, {"error": "Bad gateway."}),
    "a 503": (503, {"error": "Not there."}),
    "a 504": (504, {"error": "Timed out."}),
    "a redirect": (302, {"error": "Moved."}),
    "a 502 whose body is a list": (502, ["another body"]),
    "a 200 that is not ok": (200, {"ok": False}),
    "a 200 that says unknown": (200, {"status": "unknown", "error": "It may have gone."}),
    "a 500 with words of its own": (500, {"error": "A new failure."}),
}


@pytest.mark.parametrize("name", WITHOUT_A_DISPOSITION)
def test_an_answer_that_does_not_say_how_much_went_is_not_known(name):
    assert _answered(*WITHOUT_A_DISPOSITION[name]) == (SendNotKnown, OWN)


def test_an_answer_the_send_does_not_give_says_the_app_cannot_tell_and_where_to_stop_a_scan():
    assert _answered(503, {"error": "Not there."}) == (SendNotKnown, (
        "Sending scanall to the board on COM3 broke off with an error, so this app cannot tell "
        "whether the board took it. If the board is scanning, send stopscan from the Console."))


class BrokenOff(FakeBoards):
    """Boards whose send of *command* breaks off after the line may have gone."""

    def __init__(self, command: str) -> None:
        super().__init__()
        self.broken = command

    def send(self, port: str, command: str) -> None:
        if command != self.broken:
            return super().send(port, command)
        self.sent.append((port, command))
        raise SendNotKnown(SEND_NOT_KNOWN.format(command=command, port=port))


def test_a_survey_whose_start_broke_off_fails_with_those_words_and_sends_nothing_more():
    boards = BrokenOff("scanall")

    ran = Survey(boards)

    assert (ran.result.state, ran.result.message) == (
        "failed", SEND_NOT_KNOWN.format(command="scanall", port="SIM7"))
    assert boards.sent == [("SIM7", "scanall")] and boards.watched() == 0


def test_a_stop_that_broke_off_is_said_as_not_known_and_not_as_a_board_not_told():
    boards = BrokenOff("stopscan")

    ran = Survey(boards, stop_after=0)

    assert ran.result.state == "done"
    assert ran.result.warnings == [SEND_NOT_KNOWN.format(command="stopscan", port="SIM7")]
    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]


class Answering(FakeBoards):
    """Boards behind :class:`AppBoards` whose send answers *command* with *status* and *body*,
    and every other command as the stand-in boards do. *tried* is each command a survey tried
    to send."""

    def __init__(self, command: str, status, body) -> None:
        super().__init__()
        self.command = command
        self.app = AppBoards(None, lambda _port, _command: (status, body), lambda: None)
        self.tried: list[str] = []

    def send(self, port: str, command: str) -> None:
        self.tried.append(command)
        if command == self.command:
            self.app.send(port, command)
        super().send(port, command)


# Responses whose status and text alone would give false certainty about delivery.
MISREAD = {
    "a 200 that is not ok": (200, {"ok": False}),
    "a 200 that says unknown": (200, {"status": "unknown", "error": "It may have gone."}),
    "a 500 with words of its own": (500, {"error": "A new failure."}),
    "maybe some, with words that are no text": (
        502, {"status": "unknown", "error": {"bad": True}, "disposition": SOME}),
    "all of it in a 200 that holds an error": (
        200, {"status": "sent", "error": "It went.", "disposition": ALL}),
}


@pytest.mark.parametrize("name", MISREAD)
def test_a_start_whose_answer_does_not_say_how_much_went_fails_as_not_known(name):
    boards = Answering("scanall", *MISREAD[name])

    ran = Survey(boards, stop_after=0)

    assert (ran.result.state, ran.result.message, ran.result.warnings, boards.tried) == (
        "failed", SEND_NOT_KNOWN.format(command="scanall", port="SIM7"), [], ["scanall"])


@pytest.mark.parametrize("name", MISREAD)
def test_a_stop_whose_answer_does_not_say_how_much_went_is_warned_of_as_not_known(name):
    boards = Answering("stopscan", *MISREAD[name])

    ran = Survey(boards, stop_after=0)

    assert (ran.result.state, ran.result.message, ran.result.warnings, boards.tried) == (
        "done", "", [SEND_NOT_KNOWN.format(command="stopscan", port="SIM7")],
        ["scanall", "stopscan"])


def test_a_stop_the_app_refused_still_says_the_board_could_not_be_told():
    boards = FakeBoards()
    boards.refuse["stopscan"] = "No active connection on SIM7"

    ran = Survey(boards, stop_after=0)

    assert ran.result.warnings == [
        "The board could not be told to stop: No active connection on SIM7"]
    assert radio.SEND_NOT_KNOWN not in ran.result.warnings


def test_a_survey_held_back_by_words_that_are_no_text_names_its_command_and_its_port():
    held = (500, {"error": {"bad": True}, "disposition": NONE})

    start = Survey(Answering("scanall", *held), stop_after=0).result
    stop = Survey(Answering("stopscan", *held), stop_after=0).result

    assert (start.state, start.message) == (
        "failed", NOT_SENT.format(command="scanall", port="SIM7"))
    assert stop.warnings == ["The board could not be told to stop: "
                             + NOT_SENT.format(command="stopscan", port="SIM7")]
