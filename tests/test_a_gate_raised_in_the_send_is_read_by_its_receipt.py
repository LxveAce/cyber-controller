"""A gate raised before the port gets the line returns 409 with the gate's message. If any
bytes may have gone out, the result is unknown (502). COM7 is a fake port.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import pytest

from src.core.device_manager import PortGated
from src.core.serial_handler import WriteDisposition
from tests.test_a_send_that_may_have_gone_says_so import (
    GATED,
    MAY_HAVE_REACHED,
    NONE_WRITTEN,
    UNCERTAIN,
    WHOLE,
    _gate_shows_as_the_line_goes,
    _Port,
    _raising,
    _records,
    _through_the_serial_layer,
)
from tests.test_recon_a_send_that_broke_off import app_boards  # noqa: F401
from tests.test_web_send_gate import PROMPT_LINE, _creds, rig, settings  # noqa: F401


def _gated_with(receipt, took):
    """The write puts *took* characters of the line on the wire, then a gate is raised that
    carries *receipt* where the serial layer puts its own."""
    def failure(_line):
        gated = PortGated("COM7")
        gated.receipt = receipt
        return gated
    return _raising(failure, took=took)


NONE = WriteDisposition.DEFINITELY_NOT_WRITTEN
SOME = WriteDisposition.DELIVERY_UNCERTAIN

#: Each way a gate can be raised in the send: what sets it up, and the status, the words, how
#: much went by the answer, and what reached the wire.
GATES = {
    "the device layer found the gate before the port": (
        _gate_shows_as_the_line_goes, 409, GATED, NONE, []),
    "a gate with no receipt": (
        _raising(lambda _line: PortGated("COM7")), 409, GATED, NONE, []),
    "a gate with a receipt of no byte": (_gated_with(NONE_WRITTEN, 0), 409, GATED, NONE, []),
    "a port that takes two bytes and then raises a gate": (_through_the_serial_layer(
        lambda: _Port(2, write_exc=PortGated("COM7"))), 502, MAY_HAVE_REACHED, SOME, ["sc"]),
    "a gate with a receipt of some bytes": (
        _gated_with(UNCERTAIN, 2), 502, MAY_HAVE_REACHED, SOME, ["sc"]),
    # Even a full receipt leaves the outcome uncertain after an exception. Only a zero-byte
    # receipt rules out a send.
    "a gate with a receipt of the whole line": (
        _gated_with(WHOLE, 8), 502, MAY_HAVE_REACHED, SOME, ["scanall\n"]),
}


@pytest.mark.parametrize("name", GATES)
def test_a_gate_raised_in_the_send_is_answered_by_the_write_s_receipt(rig, monkeypatch, name):
    install, status, words, went, wire = GATES[name]
    conn = rig.open()
    rig.start()
    install(rig, conn, monkeypatch)

    response = rig.post("/api/command", {"port": "COM7", "command": "scanall"})

    body = response.get_json()
    assert (response.status_code, body["error"], body["disposition"], conn.wire) == (
        status, words, went, wire)
    if status == 502:
        assert (body["status"], "gated" in body) == ("unknown", False)
        (record,) = _records(rig, "serial_command")
        assert (record["command"], record["not_known"]) == ("", "scanall")
    else:
        assert body["gated"] is True
        assert _records(rig, "serial_command") == []


#: The gate response when the device layer refuses the line before the write.
GATE_BEFORE_THE_PORT = (
    '{"disposition":"definitely_not_written","error":"COM7 is waiting at its Dead Man\'s Switch '
    'prompt. Nothing was sent. Unlock the board first.","gate":{"attempts_left":null,'
    '"erase_asked":false,"notice":"","port":"COM7","prompt":"' + PROMPT_LINE + '","sure":true,'
    '"why":""},"gated":true}\n')


def test_a_gate_found_before_the_port_is_answered_as_it_always_was(rig, monkeypatch):
    conn = rig.open()
    rig.start()
    _gate_shows_as_the_line_goes(rig, conn, monkeypatch)

    response = rig.post("/api/command", {"port": "COM7", "command": "scanall"})

    assert (response.status_code, response.get_data(as_text=True)) == (409, GATE_BEFORE_THE_PORT)
    assert conn.wire == []


def test_the_send_itself_answers_a_gate_raised_after_two_bytes_as_not_known(
        rig, app_boards, monkeypatch):
    conn, boards = app_boards
    _through_the_serial_layer(lambda: _Port(2, write_exc=PortGated("COM7")))(
        rig, conn, monkeypatch)

    # The app's send, as the survey is handed it, with no confirmation for the command.
    status, body = boards._send("COM7", "scanall", False)

    assert (status, body) == (502, {"status": "unknown", "port": "COM7",
                                    "error": MAY_HAVE_REACHED, "disposition": SOME})
    assert conn.wire == ["sc"]
