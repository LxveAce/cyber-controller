"""The workspace and activity log must distinguish an uncertain write from a confirmed
zero-byte failure. The fake connection records the bytes received without opening a port.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import logging
import random
from types import SimpleNamespace

import pytest
import serial

from src.core import action_resolver, device_manager
from src.core.action_resolver import FailedWrite, _not_written, failed_write
from src.core.device_manager import PortGated, SendRefused
from src.core.serial_handler import (
    WriteDisposition,
    WriteErrorCode,
    WriteReceipt,
    nothing_written,
)
from tests.ports import PERSON
from tests.test_serial_write_receipt import _FakeSerial, _make_conn
from tests.test_web_send_gate import (  # noqa: F401
    PROMPT_LINE,
    _creds,
    rig,
    settings,
    socket_handlers,
)
from tests.test_web_target_actions import run_body, safety_settings, ws  # noqa: F401

MAY_HAVE_REACHED = ("The command may have reached COM7. The write began and then failed, so the "
                    "app cannot tell. Check what the board printed in the Terminal. Do not send "
                    "the command again until you know the board's state.")
NOTHING_SENT = ("The app failed while sending to COM7, before any of the command reached the "
                "port. The command was not sent. You can send it again.")


def _interrupted(conn):
    """The connection takes the line, then the transport fails."""
    def write(text):
        conn.wire.append(text + conn.line_ending)
        raise OSError("transport lost after write")
    return write


def _refused_before_a_byte(conn):
    """The port is gone before any byte of the line was handed to it."""
    def write(text):
        raise nothing_written(OSError("port gone"), len(text) + len(conn.line_ending))
    return write


def _records(rig, action):
    return [details for name, details in rig.audit.records if name == action]


def test_an_ordinary_command_from_the_page_reaches_the_wire_and_is_recorded_as_sent(rig):
    conn = rig.open()
    rig.start()

    response = rig.post("/api/command", {"port": "COM7", "command": "help"})

    assert response.status_code == 200
    assert response.get_json()["status"] == "sent"
    assert conn.wire == ["help\n"]
    assert [(d["command"], "not_known" in d) for d in _records(rig, "serial_command")] == [
        ("help", False)]


def test_a_command_whose_write_failed_after_it_began_may_have_reached_the_board_and_is_recorded(
        rig, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    response = rig.post("/api/command", {"port": "COM7", "command": "help"})

    assert response.status_code == 502
    assert response.get_json() == {"status": "unknown", "port": "COM7",
                                   "error": MAY_HAVE_REACHED,
                                   "disposition": "delivery_uncertain"}
    assert conn.wire == ["help\n"]
    (record,) = _records(rig, "serial_command")
    assert (record["port"], record["command"], record["not_known"]) == ("COM7", "", "help")


def test_a_password_in_a_command_that_may_have_gone_is_left_out_of_its_record(
        rig, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    response = rig.post("/api/command", {
        "port": "COM7", "command": "join -a 3 -p hunter2", "confirm": True})

    assert response.status_code == 502
    (record,) = _records(rig, "serial_command")
    assert (record["command"], record["not_known"]) == ("", "join -a 3 -p [removed]")
    assert record["secret_removed"] is True
    assert "hunter2" not in str(rig.audit.records)


def test_a_terminal_line_that_may_have_gone_says_so_and_is_recorded(
        rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    emitted = rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "help"},
                         monkeypatch)

    assert conn.wire == ["help\n"]
    assert emitted == [("serial_output",
                        {"port": "COM7", "app": True, "line": f"[{MAY_HAVE_REACHED}]"})]
    (record,) = _records(rig, "serial_command_ws")
    assert (record["port"], record["command"], record["not_known"]) == ("COM7", "", "help")


def test_an_ordinary_terminal_line_is_echoed_and_recorded_as_sent(
        rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()

    emitted = rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "help"},
                         monkeypatch)

    assert conn.wire == ["help\n"]
    assert emitted == [("serial_output", {"port": "COM7", "app": True, "line": "> help"})]
    assert [(d["command"], "not_known" in d) for d in _records(rig, "serial_command_ws")] == [
        ("help", False)]


def test_a_terminal_line_the_port_took_none_of_is_an_error_with_no_record(
        rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _refused_before_a_byte(conn))

    emitted = rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "help"},
                         monkeypatch)

    assert conn.wire == []
    assert emitted == [("serial_output",
                        {"port": "COM7", "app": True, "line": f"[{NOTHING_SENT}]"})]
    assert _records(rig, "serial_command_ws") == []


def test_a_broadcast_keeps_a_board_whose_write_may_have_gone_apart_from_sent_and_failed(
        rig, monkeypatch):
    uncertain = rig.open("COM7")
    plain = rig.open("COM8")
    rig.start()
    monkeypatch.setattr(uncertain, "write", _interrupted(uncertain))

    response = rig.post("/api/broadcast", {"ports": ["COM7", "COM8"], "command": "help"})

    body = response.get_json()
    assert response.status_code == 200
    assert (body["sent"], body["unknown"], body["failed"]) == (1, 1, 0)
    assert body["results"] == [
        {"port": "COM7", "status": "unknown", "error": MAY_HAVE_REACHED},
        {"port": "COM8", "status": "sent"}]
    assert uncertain.wire == ["help\n"] and plain.wire == ["help\n"]
    assert [(d["port"], d["command"], d.get("not_known"), d["offensive"])
            for d in _records(rig, "serial_broadcast")] == [
        ("COM7", "", "help", False), ("COM8", "help", None, False)]


def test_a_broadcast_still_counts_a_board_the_port_took_none_of_as_failed(rig, monkeypatch):
    refused = rig.open("COM7")
    rig.open("COM8")
    rig.start()
    monkeypatch.setattr(refused, "write", _refused_before_a_byte(refused))

    body = rig.post("/api/broadcast", {"ports": ["COM7", "COM8"], "command": "help"}).get_json()

    assert (body["sent"], body["unknown"], body["failed"]) == (1, 0, 1)
    assert body["results"][0] == {"port": "COM7", "error": NOTHING_SENT}
    assert [d["port"] for d in _records(rig, "serial_broadcast")] == ["COM8"]


def test_a_disarm_that_may_have_gone_is_recorded(rig, monkeypatch):
    conn = rig.open(firmware="lxveos")
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    response = rig.post("/api/arm", {"port": "COM7", "step": "disarm"})

    assert response.status_code == 500
    assert response.get_json() == {"error": "The app failed while sending to COM7. It cannot "
                                            "tell whether the line reached the board."}
    assert conn.wire == ["disarm\n"]
    assert _records(rig, "arm_step") == [{"ip": "127.0.0.1", "user": None, "port": "COM7",
                                          "step": "disarm", "answered": False,
                                          "not_known": True}]


def test_a_command_the_port_took_none_of_is_still_an_error_with_no_record(rig, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _refused_before_a_byte(conn))

    response = rig.post("/api/command", {"port": "COM7", "command": "help"})

    assert response.status_code == 500
    assert response.get_json() == {"error": NOTHING_SENT,
                                   "disposition": "definitely_not_written"}
    assert conn.wire == []
    assert _records(rig, "serial_command") == []


NONE_WRITTEN = WriteReceipt(
    WriteDisposition.DEFINITELY_NOT_WRITTEN, 5, 0, WriteErrorCode.ZERO_WRITE)
UNCERTAIN = WriteReceipt(WriteDisposition.DELIVERY_UNCERTAIN, 5, None, WriteErrorCode.WRITE_ERROR)
WHOLE = WriteReceipt(WriteDisposition.HOST_WRITE_COMPLETE, 5, 5)


class _DispositionRaises:
    """Something in the place of a receipt whose disposition raises when it is read."""

    @property
    def disposition(self):
        raise RuntimeError("no disposition here")


class _ReceiptRaises(OSError):
    """A failure whose receipt raises when it is read."""

    @property
    def receipt(self):
        raise RuntimeError("no receipt here")


class _ValueErrorReceiptRaises(ValueError):
    """A ValueError whose receipt raises when it is read."""

    receipt = _ReceiptRaises.receipt


def _carrying(receipt, kind=OSError):
    """A failure of the transport that carries *receipt* where the serial layer puts its own."""
    failure = kind("the port went away")
    failure.receipt = receipt
    return failure


RECEIPTS = {
    "a receipt of no byte": (NONE_WRITTEN, True),
    "a receipt of a write that may have gone": (UNCERTAIN, False),
    "a receipt of a whole write": (WHOLE, False),
    "None": (None, False),
    "an object that is no receipt": (object(), False),
    "a disposition that raises": (_DispositionRaises(), False),
    "a disposition that is a word": (SimpleNamespace(disposition="definitely_not_written"), False),
    "the member of no byte on something that is no receipt": (
        SimpleNamespace(disposition=WriteDisposition.DEFINITELY_NOT_WRITTEN), False),
}


def _never_raising(read, failure):
    """What *read* makes of *failure*, or the name of what it raised: a reading of a failed
    write never raises."""
    try:
        return read(failure)
    except Exception as error:
        return f"raised {type(error).__name__}"


@pytest.mark.parametrize("name", RECEIPTS)
def test_only_a_receipt_of_the_serial_layer_proves_that_no_byte_was_written(name):
    receipt, proves = RECEIPTS[name]

    assert _never_raising(_not_written, _carrying(receipt)) is proves


def test_a_failure_with_no_receipt_or_one_that_raises_proves_nothing():
    assert _never_raising(_not_written, OSError("the port went away")) is False
    assert _never_raising(_not_written, _ReceiptRaises("the port went away")) is False


def test_a_refusal_before_the_port_is_no_receipt_of_a_write_of_no_byte():
    assert _never_raising(_not_written, ValueError(CONTROL)) is False
    assert _never_raising(_not_written, SendRefused(NO_CHANNEL)) is False


def test_an_inherited_receipt_does_not_classify_this_write():
    class Failure(ValueError):
        receipt = NONE_WRITTEN

    refusal = Failure(CONTROL)
    assert failed_write(refusal) is FailedWrite.REFUSED

    refusal.receipt = UNCERTAIN
    assert failed_write(refusal) is FailedWrite.MAY_HAVE_GONE


LINE = "join -a 3 -p hunter2"
SECRET = "hunter2"
MASKED = "join -a 3 -p [removed]"
NO_CHANNEL = "The device on COM7 has no text command channel."
GATED = "COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock the board first."
BROADCAST_GATED = ("COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent to any "
                   "device. Unlock it or leave it out.")
NOT_SURE = MAY_HAVE_REACHED
CONTROL = ("Refusing to send command with embedded control character(s) ['0x1'] — possible "
           "command injection")


class _Port(_FakeSerial):
    """A stand-in port under the real serial layer. It takes the first *takes* bytes of a write
    (all of them for None), then raises *write_exc* if it was given one."""

    def __init__(self, takes=None, **given):
        super().__init__(**given)
        self.takes = takes

    def write(self, payload):
        return super().write(payload[:self.takes])


def _through_the_serial_layer(port):
    """The connection's writes go through the real serial layer onto the port *port* makes.
    What the port took is what reaches the wire."""
    def install(_rig, conn, monkeypatch):
        layer, _ = _make_conn(line_ending=conn.line_ending)
        layer._serial = taker = port()

        def write(text):
            try:
                layer.write(text)
            finally:
                conn.wire.extend(taken.decode() for taken in taker.writes)
        monkeypatch.setattr(conn, "write", write)
    return install


def _raising(failure, took=0):
    """The write puts the first *took* characters of the line on the wire, then raises what
    *failure* makes of the line as it goes to the port."""
    def install(_rig, conn, monkeypatch):
        def write(text):
            line = text + conn.line_ending
            conn.wire.extend([line[:took]] if took else [])
            raise failure(line)
        monkeypatch.setattr(conn, "write", write)
    return install


def _refused_by_the_device_layer(rig, _conn, monkeypatch):
    def send_text(*_args, **_kwargs):
        raise SendRefused(NO_CHANNEL)
    monkeypatch.setattr(rig.dm, "send_text", send_text)


def _at_the_gate(_rig, conn, _monkeypatch):
    conn.emit(PROMPT_LINE)


def _gate_shows_as_the_line_goes(rig, conn, monkeypatch):
    """The board shows its gate after the send looked for one and before the device layer
    admits the line: the device layer refuses it before the port."""
    conn.emit(PROMPT_LINE)
    looked = rig.dm.gate
    first = [True]

    def gate(port):
        if first[0]:
            first[0] = False
            return None
        return looked(port)
    monkeypatch.setattr(rig.dm, "gate", gate)


class End:
    """One way a write can end: *kind* is what the app must make of it (sent, refused, gated,
    not_written or may_have_gone), *install* sets it up, *words* are a refusal's own."""

    def __init__(self, kind, install=None, line=LINE, words=""):
        self.kind, self.install, self.line, self.words = kind, install, line, words


ENDS = {
    "the port took the whole line": End("sent"),
    "the device layer refused it": End("refused", _refused_by_the_device_layer, words=NO_CHANNEL),
    "the board waits at its gate": End("gated", _at_the_gate),
    "an OSError with a receipt of no byte": End("not_written", _raising(
        lambda line: nothing_written(OSError("the port went away"), len(line)))),
    "an OSError after two bytes": End("may_have_gone", _through_the_serial_layer(
        lambda: _Port(2, write_exc=OSError("the port went away")))),
    "a timeout after one byte": End("may_have_gone", _through_the_serial_layer(
        lambda: _Port(1, write_exc=TimeoutError("the write timed out")))),
    "a receipt that is no receipt": End("may_have_gone", _raising(
        lambda _line: _carrying(object()), took=1)),
    "a receipt whose disposition raises": End("may_have_gone", _raising(
        lambda _line: _carrying(_DispositionRaises()), took=1)),
    "a receipt whose disposition is a word": End("may_have_gone", _raising(
        lambda _line: _carrying(SimpleNamespace(disposition="definitely_not_written")), took=1)),
    "a receipt that raises when it is read": End("may_have_gone", _raising(
        lambda _line: _ReceiptRaises("the port went away"), took=1)),
    "a control character the serial layer refuses": End(
        "refused", _through_the_serial_layer(_Port), line=LINE + "\x01", words=CONTROL),
    "a ValueError after two bytes": End("may_have_gone", _through_the_serial_layer(
        lambda: _Port(2, write_exc=ValueError("I/O operation on closed file")))),
    "a ValueError whose receipt raises when it is read": End("may_have_gone", _raising(
        lambda _line: _ValueErrorReceiptRaises("the port went away"), took=1)),
    "a gate raised after two bytes": End("may_have_gone", _through_the_serial_layer(
        lambda: _Port(2, write_exc=PortGated("COM7")))),
}


def _start(rig, monkeypatch, end):
    conn = rig.open()
    rig.start()
    if end.install is not None:
        end.install(rig, conn, monkeypatch)
    return conn


def _kept(rig, action):
    """What the records of *action* hold of the line: (command, not_known, secret_removed)."""
    return [(d.get("command"), d.get("not_known"), d.get("secret_removed"))
            for d in _records(rig, action)]


#: What each kind of end leaves in the record of its route.
KEPT = {"sent": [(MASKED, None, True)], "may_have_gone": [("", MASKED, True)]}


@pytest.mark.parametrize("name", ENDS)
def test_each_end_of_a_console_command(rig, monkeypatch, caplog, name):
    end = ENDS[name]
    _start(rig, monkeypatch, end)

    with caplog.at_level(logging.DEBUG):
        response = rig.post("/api/command", {"port": "COM7", "command": end.line,
                                             "confirm": True})

    body = response.get_json(silent=True) or {}
    assert (response.status_code, body.get("status"), body.get("error")) == {
        "sent": (200, "sent", None),
        "refused": (400, None, end.words),
        "gated": (409, None, GATED),
        "not_written": (500, None, NOTHING_SENT),
        "may_have_gone": (502, "unknown", NOT_SURE),
    }[end.kind]
    assert _kept(rig, "serial_command") == KEPT.get(end.kind, [])
    assert SECRET not in str(rig.audit.records) + caplog.text
    assert end.kind == "sent" or SECRET not in response.get_data(as_text=True)


#: How much of its line each kind of end put on the wire, as the send's answer says it.
WENT = {"sent": WriteDisposition.HOST_WRITE_COMPLETE,
        "refused": WriteDisposition.DEFINITELY_NOT_WRITTEN,
        "gated": WriteDisposition.DEFINITELY_NOT_WRITTEN,
        "not_written": WriteDisposition.DEFINITELY_NOT_WRITTEN,
        "may_have_gone": WriteDisposition.DELIVERY_UNCERTAIN}


@pytest.mark.parametrize("name", ENDS)
def test_each_end_of_a_console_command_says_how_much_of_its_line_went(rig, monkeypatch, name):
    end = ENDS[name]
    _start(rig, monkeypatch, end)

    body = rig.post("/api/command", {"port": "COM7", "command": end.line,
                                             "confirm": True}).get_json()

    assert body.get("disposition") == WENT[end.kind]


def test_a_command_that_waits_for_its_confirmation_says_that_none_of_it_went(rig):
    conn = rig.open()
    rig.start()

    response = rig.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})

    assert (response.status_code, response.get_json().get("disposition")) == (
        403, WriteDisposition.DEFINITELY_NOT_WRITTEN)
    assert conn.wire == []


@pytest.mark.parametrize("name", ENDS)
def test_each_end_of_a_terminal_line(rig, socket_handlers, monkeypatch, caplog, name):
    end = ENDS[name]
    _start(rig, monkeypatch, end)

    with caplog.at_level(logging.DEBUG):
        emitted = rig.socket(socket_handlers["send_command"],
                             {"port": "COM7", "command": end.line, "confirm": True}, monkeypatch)

    assert emitted == [("serial_output", {"port": "COM7", "app": True, "line": {
        "sent": f"> {end.line}",
        "refused": f"[{end.words}]",
        "gated": f"[{GATED}]",
        "not_written": f"[{NOTHING_SENT}]",
        "may_have_gone": f"[{NOT_SURE}]",
    }[end.kind]})]
    assert _kept(rig, "serial_command_ws") == KEPT.get(end.kind, [])
    assert SECRET not in str(rig.audit.records) + caplog.text
    assert end.kind == "sent" or SECRET not in str(emitted)


@pytest.mark.parametrize("name", ENDS)
def test_each_end_of_a_broadcast_board(rig, monkeypatch, caplog, name):
    end = ENDS[name]
    _start(rig, monkeypatch, end)

    with caplog.at_level(logging.DEBUG):
        response = rig.post("/api/broadcast", {"ports": ["COM7"], "command": end.line})

    body = response.get_json(silent=True) or {}
    row = {"port": "COM7"}
    assert (response.status_code, body.get("error"), body.get("sent"), body.get("unknown"),
            body.get("failed"), body.get("results")) == {
        "sent": (200, None, 1, 0, 0, [{**row, "status": "sent"}]),
        "refused": (200, None, 0, 0, 1, [{**row, "error": end.words}]),
        "gated": (409, BROADCAST_GATED, None, None, None, None),
        "not_written": (200, None, 0, 0, 1, [{**row, "error": NOTHING_SENT}]),
        "may_have_gone": (200, None, 0, 1, 0, [{**row, "status": "unknown", "error": NOT_SURE}]),
    }[end.kind]
    assert _kept(rig, "serial_broadcast") == KEPT.get(end.kind, [])
    assert SECRET not in str(rig.audit.records) + caplog.text
    assert SECRET not in str(body.get("results"))


#: Each way a transport can fail once the port was handed the write, under the real serial layer.
AFTER_THE_PORT_TOOK_IT = {
    "an OSError": lambda: _Port(write_exc=OSError("the port went away")),
    "a TimeoutError": lambda: _Port(1, write_exc=TimeoutError("the write timed out")),
    "a ValueError": lambda: _Port(2, write_exc=ValueError("I/O operation on closed file")),
    "the serial library's own": lambda: _Port(write_exc=serial.SerialException("WriteFile failed")),
    "the serial library's timeout": lambda: _Port(
        2, write_exc=serial.SerialTimeoutException("Write timeout")),
    "an error of another kind": lambda: _Port(write_exc=KeyError("handle")),
    "a short count": lambda: _Port(2),
    "a count that is no count": lambda: _Port(reported=None),
    "a failed flush": lambda: _Port(flush_exc=OSError("the flush failed")),
    "a ValueError in the flush": lambda: _Port(
        flush_exc=ValueError("I/O operation on closed file")),
}


@pytest.mark.parametrize("name", AFTER_THE_PORT_TOOK_IT)
def test_every_failure_after_the_port_took_the_write_carries_its_receipt(name):
    layer, _ = _make_conn()
    layer._serial = port = AFTER_THE_PORT_TOOK_IT[name]()

    with pytest.raises(Exception) as raised:
        layer.write("help")

    assert port.writes, "the port was handed the write"
    assert type(raised.value.receipt) is WriteReceipt
    assert raised.value.receipt.disposition is WriteDisposition.DELIVERY_UNCERTAIN
    assert failed_write(raised.value) is FailedWrite.MAY_HAVE_GONE


def test_a_port_that_took_no_byte_of_the_write_says_so_in_its_receipt():
    layer, _ = _make_conn()
    layer._serial = _Port(0)

    with pytest.raises(Exception) as raised:
        layer.write("help")

    assert raised.value.receipt == WriteReceipt(
        WriteDisposition.DEFINITELY_NOT_WRITTEN, 5, 0, WriteErrorCode.ZERO_WRITE)
    assert failed_write(raised.value) is FailedWrite.NOT_WRITTEN


def test_a_port_that_is_not_open_is_handed_nothing_and_says_so_in_its_receipt():
    layer, port = _make_conn()
    port.is_open = False

    with pytest.raises(RuntimeError) as raised:
        layer.write("help")

    assert port.writes == []
    assert failed_write(raised.value) is FailedWrite.NOT_WRITTEN


#: The lines the serial layer refuses before the port, with the encoding of the connection.
BEFORE_THE_PORT = {
    "a control character": ("help\x01", "utf-8"),
    "a character its encoding has not": ("café", "ascii"),
}


@pytest.mark.parametrize("name", BEFORE_THE_PORT)
def test_a_line_the_serial_layer_cannot_send_is_refused_before_the_port_with_no_receipt(name):
    line, encoding = BEFORE_THE_PORT[name]
    layer, port = _make_conn(encoding=encoding)

    with pytest.raises(ValueError) as raised:
        layer.write(line)

    assert port.writes == []
    assert not hasattr(raised.value, "receipt")
    assert failed_write(raised.value) is FailedWrite.REFUSED


#: A failure, by its receipt first and its kind only when it has none.
FAILURES = {
    "a refusal of the device layer": (lambda: SendRefused(NO_CHANNEL), FailedWrite.REFUSED),
    "a ValueError with no receipt": (lambda: ValueError(CONTROL), FailedWrite.REFUSED),
    "a UnicodeEncodeError with no receipt": (
        lambda: UnicodeEncodeError("ascii", "café", 3, 4, "ordinal not in range(128)"),
        FailedWrite.REFUSED),
    "an OSError with no receipt": (lambda: OSError("lost"), FailedWrite.MAY_HAVE_GONE),
    "a RuntimeError with no receipt": (lambda: RuntimeError("lost"), FailedWrite.MAY_HAVE_GONE),
    "an OSError with a receipt of no byte": (
        lambda: _carrying(NONE_WRITTEN), FailedWrite.NOT_WRITTEN),
    "a ValueError with a receipt of no byte": (
        lambda: _carrying(NONE_WRITTEN, ValueError), FailedWrite.NOT_WRITTEN),
    "a refusal with a receipt of no byte": (
        lambda: _carrying(NONE_WRITTEN, SendRefused), FailedWrite.NOT_WRITTEN),
    "a ValueError with a receipt of a write that may have gone": (
        lambda: _carrying(UNCERTAIN, ValueError), FailedWrite.MAY_HAVE_GONE),
    "a refusal with a receipt of a write that may have gone": (
        lambda: _carrying(UNCERTAIN, SendRefused), FailedWrite.MAY_HAVE_GONE),
    "a ValueError with a receipt of a whole write": (
        lambda: _carrying(WHOLE, ValueError), FailedWrite.MAY_HAVE_GONE),
    "a ValueError with None for a receipt": (
        lambda: _carrying(None, ValueError), FailedWrite.MAY_HAVE_GONE),
    "a ValueError with an object for a receipt": (
        lambda: _carrying(object(), ValueError), FailedWrite.MAY_HAVE_GONE),
    "a ValueError whose receipt's disposition raises": (
        lambda: _carrying(_DispositionRaises(), ValueError), FailedWrite.MAY_HAVE_GONE),
    "a ValueError whose receipt's disposition is a word": (
        lambda: _carrying(SimpleNamespace(disposition="definitely_not_written"), ValueError),
        FailedWrite.MAY_HAVE_GONE),
    "a ValueError whose receipt raises when it is read": (
        lambda: _ValueErrorReceiptRaises("lost"), FailedWrite.MAY_HAVE_GONE),
}


@pytest.mark.parametrize("name", FAILURES)
def test_a_failed_write_is_read_by_its_receipt_before_its_kind(name):
    failure, reading = FAILURES[name]

    assert _never_raising(failed_write, failure()) is reading


KINDS = (OSError, TimeoutError, ValueError, serial.SerialException, RuntimeError, KeyError)
UNREADABLE = (object(), _DispositionRaises(), SimpleNamespace(disposition="definitely_not_written"))


class _Drawn:
    """One end of a write drawn by chance, and what happened at its stand-in port."""

    def __init__(self, chance, rig, conn, patch):
        self.port = None
        self.raised = False
        if chance.random() < 0.1:
            self.line = LINE
            _refused_by_the_device_layer(rig, conn, patch)
            return
        self.line = LINE + ("\x01" if chance.random() < 0.15 else "")
        given = {}
        where = chance.choice(["nowhere", "nowhere", "write", "flush", "count"])
        if where == "count":
            given["reported"] = chance.choice([None, -1, "2"])
        elif where != "nowhere":
            given[f"{where}_exc"] = chance.choice(KINDS)("the port failed")
        self.port = _Port(chance.choice([None, None, 0, 1, 2, len(LINE)]), **given)
        unreadable = chance.choice(UNREADABLE) if chance.random() < 0.25 else None
        layer, _ = _make_conn(line_ending=conn.line_ending)
        layer._serial = self.port

        def write(text):
            try:
                layer.write(text)
            except Exception as failure:
                self.raised = True
                if unreadable is not None and self.port.writes:
                    failure.receipt = unreadable
                raise
        patch.setattr(conn, "write", write)

    def truth(self):
        """The answers that are true of this end, by what the port was handed and took alone."""
        if self.port is None or not self.port.writes:
            return {"refused"}
        if not self.raised:
            return {"sent"}
        if sum(map(len, self.port.writes)):
            return {"may_have_gone"}
        return {"not_written", "may_have_gone"}


def _console_kind(rig, line, _patch, _handlers):
    response = rig.post("/api/command", {"port": "COM7", "command": line, "confirm": True})
    body = response.get_json(silent=True)
    if body is None:
        return "outside"
    return {(200, "sent"): "sent", (400, None): "refused", (500, None): "not_written",
            (502, "unknown"): "may_have_gone"}.get(
        (response.status_code, body.get("status")), "outside")


def _terminal_kind(rig, line, patch, handlers):
    emitted = rig.socket(handlers["send_command"],
                         {"port": "COM7", "command": line, "confirm": True}, patch)
    (said,) = [data["line"] for event, data in emitted if event == "serial_output"]
    return ("sent" if said == f"> {line}" else "not_written" if said == f"[{NOTHING_SENT}]"
            else "may_have_gone" if said == f"[{NOT_SURE}]" else "refused")


def _broadcast_kind(rig, line, _patch, _handlers):
    (row,) = rig.post("/api/broadcast", {"ports": ["COM7"], "command": line}).get_json()["results"]
    return ("sent" if row.get("status") == "sent" else "may_have_gone"
            if row.get("status") == "unknown" else "not_written"
            if row["error"] == NOTHING_SENT else "refused")


ROUTES = {"serial_command": _console_kind, "serial_command_ws": _terminal_kind,
          "serial_broadcast": _broadcast_kind}


@pytest.mark.parametrize("seed", [9, 81, 2026])
def test_no_drawn_end_of_a_write_is_answered_against_what_the_port_took(
        rig, socket_handlers, monkeypatch, seed):
    chance = random.Random(seed)
    conn = _start(rig, monkeypatch, ENDS["the port took the whole line"])
    seen = set()
    for _ in range(40):
        action = chance.choice(list(ROUTES))
        before = len(_records(rig, action))
        with monkeypatch.context() as patch:
            drawn = _Drawn(chance, rig, conn, patch)
            kind = ROUTES[action](rig, drawn.line, patch, socket_handlers)
        assert kind in drawn.truth(), (action, drawn.line, kind, drawn.truth())
        kept = _records(rig, action)[before:]
        assert len(kept) == (kind in ("sent", "may_have_gone")), (action, kind, kept)
        seen |= drawn.truth()
    assert seen >= {"sent", "refused", "not_written", "may_have_gone"}


CODE = "987654"
NOT_KNOWN_ON_COM3 = ("The app failed while sending to COM3. It cannot tell whether the line "
                     "reached the board.")


def _on_com3(rig, monkeypatch, port, firmware="marauder"):
    """A board on the stand-in port COM3, whose writes go through the real serial layer onto
    *port*."""
    conn = rig.open("COM3", firmware=firmware)
    rig.start()
    _through_the_serial_layer(lambda: port)(rig, conn, monkeypatch)
    return conn


def _taking_back(rig, *take_backs):
    """Return the next undo callback from *take_backs* for each line observed before a
    write.
    """
    for take_back in take_backs:
        rig.dm.on_command_writing(
            lambda _port, line, take_back=take_back: lambda: take_back(line))


def _cannot_take_back(line):
    raise ValueError(f"could not take back {line}")


def test_a_take_back_that_fails_after_a_partial_write_leaves_the_command_may_have_gone(
        rig, monkeypatch):
    conn = _on_com3(rig, monkeypatch, _Port(2, write_exc=OSError("the port went away")))
    _taking_back(rig, _cannot_take_back)

    response = rig.post("/api/command", {"port": "COM3", "command": "help"})

    assert conn.wire == ["he"]
    assert (response.status_code, response.get_json()) == (502, {
        "status": "unknown", "port": "COM3", "error": MAY_HAVE_REACHED.replace("COM7", "COM3"),
        "disposition": "delivery_uncertain"})
    assert [d["not_known"] for d in _records(rig, "serial_command")] == ["help"]


def test_a_take_back_that_fails_after_an_arm_code_went_in_part_gives_no_digit_of_it(
        rig, monkeypatch, caplog):
    conn = _on_com3(rig, monkeypatch, _Port(2, write_exc=OSError("the port went away")),
                    firmware="lxveos")
    _taking_back(rig, _cannot_take_back)

    with caplog.at_level(logging.DEBUG):
        response = rig.post("/api/arm", {"port": "COM3", "step": "confirm", "code": CODE})

    assert conn.wire == ["ar"]
    assert (response.status_code, response.get_json()) == (500, {"error": NOT_KNOWN_ON_COM3})
    assert not any(digit in response.get_data(as_text=True) for digit in CODE)
    assert [(d["step"], d["not_known"]) for d in _records(rig, "arm_step")] == [("confirm", True)]
    assert CODE not in caplog.text + repr(rig.audit.records)


def test_a_take_back_that_fails_stops_no_other_and_is_logged_by_its_kind_alone(
        rig, monkeypatch, caplog):
    conn = _on_com3(rig, monkeypatch, _Port(2, write_exc=OSError("the port went away")))
    taken_back = []
    _taking_back(rig, _cannot_take_back, taken_back.append)

    with caplog.at_level(logging.DEBUG):
        response = rig.post("/api/command", {"port": "COM3", "command": LINE, "confirm": True})

    assert taken_back == [LINE]
    assert "take-back of a line to COM3 failed (ValueError)" in caplog.text
    assert "could not take back" not in caplog.text and SECRET not in caplog.text
    assert conn.wire == [LINE[:2]]
    assert (response.status_code, response.get_json()["status"]) == (502, "unknown")
    assert _kept(rig, "serial_command") == [("", MASKED, True)]


def test_a_take_back_after_a_write_the_port_took_none_of_still_takes_back(rig, monkeypatch):
    conn = _on_com3(rig, monkeypatch, _Port(0))
    noted = []

    def note(_port, line):
        noted.append(line)
        return lambda: noted.remove(line)
    rig.dm.on_command_writing(note)

    response = rig.post("/api/command", {"port": "COM3", "command": "help"})

    assert noted == [] and "".join(conn.wire) == ""
    assert response.status_code == 500
    assert _records(rig, "serial_command") == []


def test_a_whole_write_is_not_taken_back(rig, monkeypatch):
    conn = _on_com3(rig, monkeypatch, _Port())
    taken_back = []
    _taking_back(rig, taken_back.append)

    response = rig.post("/api/command", {"port": "COM3", "command": "help"})

    assert (response.status_code, conn.wire, taken_back) == (200, ["help\n"], [])


class _ConfirmFailed(Exception):
    pass


@pytest.mark.parametrize("delivered", [True, False])
def test_a_delivered_line_is_not_taken_back_when_its_confirmation_fails(
        rig, monkeypatch, delivered):
    rig.open("COM3", firmware="marauder")
    rig.start()
    monkeypatch.setattr(device_manager, "driver_for", lambda _dev: SimpleNamespace(
        deliver_text=lambda _conn, _dev, _line: delivered))
    taken_back, confirmed = [], []
    _taking_back(rig, taken_back.append)

    def confirm():
        confirmed.append(True)
        raise _ConfirmFailed

    if delivered:
        with pytest.raises(_ConfirmFailed):
            rig.dm.send_text("COM3", "help", origin=PERSON, before_write=lambda: confirm)
        assert (taken_back, confirmed) == ([], [True])
    else:
        with pytest.raises(SendRefused):
            rig.dm.send_text("COM3", "help", origin=PERSON, before_write=lambda: confirm)
        assert (taken_back, confirmed) == (["help"], [])


#: What stands where the serial layer puts a receipt, set on the failure as the layer sets it.
SET_RECEIPTS = {"a receipt of no byte": NONE_WRITTEN,
                "a receipt of a write that may have gone": UNCERTAIN,
                "a receipt of a whole write": WHOLE,
                "something that is no receipt": SimpleNamespace(
                    disposition=WriteDisposition.DEFINITELY_NOT_WRITTEN),
                "None": None}


def _read_by_its_class(kind, error):
    """A failure of *kind* whose class reads its receipt and raises *error* doing it."""
    class Unreadable(kind):
        @property
        def receipt(self):
            raise error("the receipt cannot be read")
    return Unreadable("the write broke")


def _with_receipt(kind, state):
    if state == "no receipt":
        return kind("the write broke")
    if state.startswith("a receipt whose reading raises"):
        return _read_by_its_class(kind, AttributeError if "AttributeError" in state
                                  else RuntimeError)
    return _carrying(SET_RECEIPTS[state], kind)


RECEIPT_STATES = ("no receipt", *SET_RECEIPTS, "a receipt whose reading raises AttributeError",
                  "a receipt whose reading raises RuntimeError")
FAILURE_KINDS = {"OSError": OSError, "ValueError": ValueError, "SendRefused": SendRefused,
                 "RuntimeError": RuntimeError}


@pytest.mark.parametrize("state", RECEIPT_STATES)
@pytest.mark.parametrize("kind", FAILURE_KINDS)
def test_each_kind_of_failure_by_each_state_of_its_receipt(kind, state):
    reading = (FailedWrite.NOT_WRITTEN if state == "a receipt of no byte"
               else FailedWrite.REFUSED if state == "no receipt"
               and kind in ("ValueError", "SendRefused")
               else FailedWrite.MAY_HAVE_GONE)

    assert _never_raising(failed_write, _with_receipt(FAILURE_KINDS[kind], state)) is reading


@pytest.mark.parametrize("read", [failed_write, _not_written], ids=["failed_write", "_not_written"])
@pytest.mark.parametrize("state", ["no receipt", "a receipt of no byte",
                                   "a receipt of a write that may have gone"])
def test_a_failed_write_s_receipt_is_read_once(monkeypatch, read, state):
    reads = []
    real = action_resolver._receipt_of
    monkeypatch.setattr(action_resolver, "_receipt_of",
                        lambda failure: reads.append(failure) or real(failure))
    failure = _with_receipt(ValueError, state)

    read(failure)

    assert reads == [failure]


class _HidesItsReceipt(ValueError):
    """Its own attribute code says it has no receipt."""

    def __getattribute__(self, name):
        if name == "receipt":
            raise AttributeError("no receipt here")
        return super().__getattribute__(name)


class _ReceiptChanges(ValueError):
    """Its own attribute code gives the receipt the serial layer put on it, then one of no
    byte."""

    def __getattribute__(self, name):
        if name != "receipt":
            return super().__getattribute__(name)
        reads = vars(self).get("reads", 0) + 1
        vars(self)["reads"] = reads
        return super().__getattribute__(name) if reads == 1 else NONE_WRITTEN


class _HidesItsDictionary(ValueError):
    """Its class puts something of its own where its dictionary is looked for."""

    __dict__ = property(lambda _self: {})


@pytest.mark.parametrize("kind", [_HidesItsReceipt, _ReceiptChanges, _HidesItsDictionary])
def test_a_failure_s_own_code_cannot_take_back_the_receipt_the_serial_layer_gave_it(
        rig, monkeypatch, kind):
    failure = kind("the port went away")
    port = _Port(2, write_exc=failure)
    conn = _on_com3(rig, monkeypatch, port)

    response = rig.post("/api/command", {"port": "COM3", "command": "help"})

    assert conn.wire == ["he"]
    given = BaseException.__dict__["__dict__"].__get__(failure, BaseException)["receipt"]
    assert given.disposition is WriteDisposition.DELIVERY_UNCERTAIN
    assert (response.status_code, response.get_json().get("status")) == (502, "unknown")
    assert [d["not_known"] for d in _records(rig, "serial_command")] == ["help"]


QUESTION = "info -a 3\n"
FIRST_LINE = "select -a 3"


def _target_on_com3(ws, fail):
    """COM3 answers the preflight question, then delegates each action line to *fail*.
    Return the board and target key.
    """
    conn = ws.board("COM3")
    ws.start()
    asked = conn.write

    def write(text):
        if text.startswith("info -a "):
            return asked(text)
        return fail(conn, text)
    conn.write = write
    return conn, ws.found("COM3")


def _target_records(ws):
    return [details for action, details in ws.audit.records if action == "target_action"]


def test_a_refusal_raised_after_the_port_took_an_action_s_line_is_not_known(ws):
    port = _Port(write_exc=SendRefused("the transport failed after the port took it"))
    layer, _ = _make_conn()
    layer._serial = port
    conn, key = _target_on_com3(ws, lambda _conn, text: layer.write(text))

    answer = ws.run(run_body(key, port="COM3"))

    assert conn.wire == [QUESTION] and port.writes == [f"{FIRST_LINE}\n".encode()]
    assert (answer.status_code, answer.get_json().get("status")) == (502, "unknown")
    assert any(record.get("not_known") == FIRST_LINE for record in _target_records(ws))


#: How the write of an action's first line fails: what is raised, and what the action is answered.
TARGET_ENDS = {
    "a refusal with no receipt": (lambda: SendRefused(NO_CHANNEL), 400),
    "a refusal with a receipt of no byte": (lambda: _carrying(NONE_WRITTEN, SendRefused), 400),
    "a refusal with a receipt of a write that may have gone": (
        lambda: _carrying(UNCERTAIN, SendRefused), 502),
    "a ValueError with no receipt": (lambda: ValueError("the port went away"), 502),
    "an OSError with a receipt of no byte": (lambda: _carrying(NONE_WRITTEN), 400),
}


@pytest.mark.parametrize("name", TARGET_ENDS)
def test_each_end_of_an_action_s_write_by_its_receipt_first(ws, name):
    failure, status = TARGET_ENDS[name]

    def fail(_conn, _text):
        raise failure()
    conn, key = _target_on_com3(ws, fail)

    answer = ws.run(run_body(key, port="COM3"))

    assert conn.wire == [QUESTION]
    assert answer.status_code == status
    assert any(record.get("not_known") == FIRST_LINE
               for record in _target_records(ws)) is (status == 502)


NOTHING_SENT_ON_COM3 = NOTHING_SENT.replace("COM7", "COM3")


def _console(rig, _handlers, _monkeypatch):
    response = rig.post("/api/command", {"port": "COM3", "command": "help"})
    return response.status_code, response.get_json()


def _terminal(rig, handlers, monkeypatch):
    return rig.socket(handlers["send_command"], {"port": "COM3", "command": "help"}, monkeypatch)


def _broadcast(rig, _handlers, _monkeypatch):
    body = rig.post("/api/broadcast", {"ports": ["COM3"], "command": "help"}).get_json()
    return body["sent"], body["unknown"], body["failed"], body["results"]


#: Each surface that sends a typed command, and what it says of one the port took no byte of.
SURFACES = {
    "the Console": (_console, (500, {
        "error": NOTHING_SENT_ON_COM3, "disposition": "definitely_not_written"})),
    "the terminal": (_terminal, [("serial_output", {
        "port": "COM3", "app": True, "line": f"[{NOTHING_SENT_ON_COM3}]"})]),
    "Broadcast": (_broadcast, (0, 0, 1, [{"port": "COM3", "error": NOTHING_SENT_ON_COM3}])),
}


@pytest.mark.parametrize("surface", SURFACES)
def test_a_command_the_port_took_no_byte_of_says_so(rig, socket_handlers, monkeypatch, surface):
    send, said = SURFACES[surface]
    port = _Port(0)
    _on_com3(rig, monkeypatch, port)

    assert send(rig, socket_handlers, monkeypatch) == said
    assert port.writes == [b""]


@pytest.mark.parametrize("surface", SURFACES)
def test_a_command_the_port_took_one_byte_of_is_never_said_to_be_unsent(
        rig, socket_handlers, monkeypatch, surface):
    send, _said = SURFACES[surface]
    port = _Port(1, write_exc=OSError("the port went away"))
    _on_com3(rig, monkeypatch, port)

    said = str(send(rig, socket_handlers, monkeypatch))

    assert port.writes == [b"h"]
    assert "may have reached COM3" in said and "before any of the command" not in said


REFUSED_ON_COM3 = ("The app refused the line before it reached COM3. The step was not sent to "
                   "the board, which is as it was before this request.")


def _refused_with(failure):
    def install(rig, _conn, monkeypatch):
        def send_text(_port, line, **_kwargs):
            raise failure(line)
        monkeypatch.setattr(rig.dm, "send_text", send_text)
    return install


#: How an arm step's write is refused before the port, and what the step is answered.
ARM_REFUSALS = {
    "a refusal of the device layer": (
        _refused_with(lambda _line: SendRefused(NO_CHANNEL.replace("COM7", "COM3"))),
        NO_CHANNEL.replace("COM7", "COM3")),
    "a ValueError that holds the line": (
        _refused_with(lambda line: ValueError(f"cannot send {line}")), REFUSED_ON_COM3),
    "a UnicodeEncodeError that holds the line": (
        _refused_with(lambda line: UnicodeEncodeError("ascii", line, 0, len(line), "no")),
        REFUSED_ON_COM3),
}


@pytest.mark.parametrize("name", ["request", "confirm", "disarm"])
@pytest.mark.parametrize("refusal", ARM_REFUSALS)
def test_an_arm_step_refused_before_the_port_is_told_in_the_app_s_own_words(
        rig, monkeypatch, caplog, refusal, name):
    install, words = ARM_REFUSALS[refusal]
    conn = rig.open("COM3", firmware="lxveos")
    rig.start()
    install(rig, conn, monkeypatch)

    with caplog.at_level(logging.DEBUG):
        response = rig.post("/api/arm", {"port": "COM3", "step": name, "code": CODE})

    assert (response.status_code, response.get_json()) == (400, {"error": words})
    assert conn.wire == [] and _records(rig, "arm_step") == []
    assert CODE not in response.get_data(as_text=True) + caplog.text


NOT_SENT_ON_COM3 = ("The app failed while sending to COM3, before any of the line reached the "
                    "port. The step was not sent to the board, which is as it was before this "
                    "request.")
MAY_HAVE_REACHED_COM3 = MAY_HAVE_REACHED.replace("COM7", "COM3")
BROKE = "the write broke"
TOOK_NONE = ("no receipt", "a receipt of no byte")


def _breaking(conn, kind, state, asked=lambda _text: False):
    """Fail each line outside *asked* with the given exception and receipt state. The
    fake port takes two characters unless the receipt rules out a write.
    """
    write = conn.write

    def broken(text):
        if asked(text):
            return write(text)
        if state not in TOOK_NONE:
            conn.wire.append((text + conn.line_ending)[:2])
        raise _with_receipt(kind, state)
    conn.write = broken


def _truth(kind, state):
    return ("not_written" if state == "a receipt of no byte"
            else "refused" if state == "no receipt" and kind in (ValueError, SendRefused)
            else "may_have_gone")


def _typed_told(rig, _handlers, _monkeypatch):
    response = rig.post("/api/command", {"port": "COM3", "command": "help"})
    return {(400, None, BROKE): "refused", (500, None, NOTHING_SENT_ON_COM3): "not_written",
            (502, "unknown", MAY_HAVE_REACHED_COM3): "may_have_gone"}.get(
        (response.status_code, response.get_json().get("status"), response.get_json()["error"]))


def _socket_told(rig, handlers, monkeypatch):
    (said,) = _terminal(rig, handlers, monkeypatch)
    return {f"[{BROKE}]": "refused", f"[{NOTHING_SENT_ON_COM3}]": "not_written",
            f"[{MAY_HAVE_REACHED_COM3}]": "may_have_gone"}.get(said[1]["line"])


def _broadcast_told(rig, handlers, monkeypatch):
    sent, unknown, failed, (row,) = _broadcast(rig, handlers, monkeypatch)
    return {(0, 0, 1, None, BROKE): "refused", (0, 0, 1, None, NOTHING_SENT_ON_COM3): "not_written",
            (0, 1, 0, "unknown", MAY_HAVE_REACHED_COM3): "may_have_gone"}.get(
        (sent, unknown, failed, row.get("status"), row["error"]))


def _arm_told(rig, _handlers, _monkeypatch):
    response = rig.post("/api/arm", {"port": "COM3", "step": "confirm", "code": CODE})
    assert CODE not in response.get_data(as_text=True)
    return {(400, BROKE): "refused", (400, REFUSED_ON_COM3): "refused",
            (500, NOT_SENT_ON_COM3): "not_written", (500, NOT_KNOWN_ON_COM3): "may_have_gone"}.get(
        (response.status_code, response.get_json()["error"]))


#: Each route of a typed line or an arm step: how it is asked, the record it keeps.
ROUTES_TOLD = {"typed": (_typed_told, "serial_command"),
               "socket": (_socket_told, "serial_command_ws"),
               "Broadcast": (_broadcast_told, "serial_broadcast"),
               "arm": (_arm_told, "arm_step")}
AN_UNREADABLE_RECEIPT = "a receipt whose reading raises AttributeError"
ORDINARY_ROWS = ((ValueError, "no receipt"), (SendRefused, "no receipt"),
                 (OSError, "a receipt of no byte"),
                 (OSError, "a receipt of a write that may have gone"))


@pytest.mark.parametrize("kind,state", [
    *((kind, AN_UNREADABLE_RECEIPT) for kind in (ValueError, SendRefused)), *ORDINARY_ROWS],
    ids=lambda value: getattr(value, "__name__", value))
@pytest.mark.parametrize("route", ROUTES_TOLD)
def test_each_route_tells_what_the_port_took(rig, socket_handlers, monkeypatch, route, kind,
                                             state):
    told, action = ROUTES_TOLD[route]
    conn = rig.open("COM3", firmware="lxveos" if route == "arm" else "marauder")
    rig.start()
    _breaking(conn, kind, state)
    truth = _truth(kind, state)

    assert told(rig, socket_handlers, monkeypatch) == truth
    assert conn.wire == ([] if state in TOOK_NONE else ["he" if route != "arm" else "ar"])
    assert [bool(d.get("not_known")) for d in _records(rig, action)] == (
        [True] if truth == "may_have_gone" else [])


@pytest.mark.parametrize("state", [state for state in RECEIPT_STATES if state not in TOOK_NONE]
                         + list(TOOK_NONE))
def test_a_target_action_tells_a_refusal_by_what_the_port_took(ws, state):
    conn = ws.board("COM3")
    ws.start()
    key = ws.found("COM3")
    _breaking(conn, SendRefused, state, asked=lambda text: text.startswith("info -a "))

    answer = ws.run(run_body(key, port="COM3"))

    went = state not in TOOK_NONE
    assert conn.wire == [QUESTION] + (["se"] if went else [])
    assert answer.status_code == (502 if went else 400)
    assert any(record.get("not_known") == FIRST_LINE
               for record in _target_records(ws)) is went
