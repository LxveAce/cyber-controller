"""A write to a board has one door, ``DeviceManager.send``, and one result: refused, delivered
or uncertain, never a yes or a no. The three older doors are callers of it and keep what they
always gave. Fake ports stand in for every board; nothing is opened.
"""
from __future__ import annotations

import logging
import threading

import pytest

from src.core.device_manager import (
    CANNOT_CARRY,
    NOT_BEGUN,
    PORT_TOOK_NONE,
    Delivered,
    DeviceManager,
    NotIdentified,
    Origin,
    PortGated,
    Presses,
    Refusal,
    Refused,
    SendRefused,
    Stop,
    Uncertain,
    WriteResult,
    _receipt_on,
    _what_failed,
)
from src.core.node_crypto import NonceExhaustedError
from src.core.node_link import NodeLink
from src.core.port_arbitration import PortArbiter
from src.core.serial_handler import (
    ConnectionState,
    IncompleteSerialWrite,
    NotSentReason,
    SerialConnection,
    WriteDisposition,
    WriteErrorCode,
    WriteReceipt,
    _WriteAttempt,
    not_sent,
)
from src.models.device import Device
from tests.ports import AUTOMATIC, PERSON, identified
from tests.support.sim_gate import PROMPT
from tests.test_target_action_run import Bench, Board

PORTAL = "the evil portal"


class Port:
    """Stands in for ``serial.Serial``: takes *takes* bytes of each write, or all of them, and
    then raises what *raises* makes, when it is given."""

    def __init__(self, takes: int | None = None, raises=None) -> None:
        self.is_open = True
        self.takes = takes
        self.raises = raises
        self.written: list[bytes] = []

    def write(self, payload: bytes) -> int:
        taken = payload if self.takes is None else payload[:self.takes]
        if taken:
            self.written.append(taken)
        if self.raises is not None:
            raise self.raises()
        return len(taken)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False


class Env:
    """One board on COM3 and the manager that writes to it, and what reached the board."""

    def __init__(self, dm: DeviceManager, conn, wire) -> None:
        self.dm, self.conn, self._wire = dm, conn, wire
        self.port = "COM3"

    def wire(self) -> list:
        return list(self._wire())


def on_a_port_that_takes(takes: int | None, *, set_aside: bool = False,
                         encoding: str = "utf-8", raises=None):
    """A real serial connection over a stand-in port that takes *takes* bytes of a write and
    then raises what *raises* makes, set aside after a failed write when *set_aside*."""
    def make(_monkeypatch) -> Env:
        conn = SerialConnection("COM3")
        conn._serial = Port(takes, raises)
        conn._state = ConnectionState.CONNECTED
        conn._write_quarantined = set_aside
        conn.encoding = encoding
        dm = DeviceManager(identify_on_connect=lambda: False, arbiter=PortArbiter())
        dm.attach_connection(Device(port="COM3", firmware="marauder"), conn)
        identified(dm, "COM3")
        return Env(dm, conn, lambda: conn._serial.written)
    return make


def on_a_bench(*, known: bool = True, firmware: str = "marauder", air: tuple[str, ...] = (),
               gated: bool = False, board: Board | None = None):
    """A board plugged in on a bench, identified unless *known* is false, at its gate when
    *gated*, while the port is said to run *air*."""
    def make(monkeypatch) -> Env:
        bench = Bench(monkeypatch)
        if air:
            bench.dm.set_air_rule(lambda _port: air)
        plugged = bench.plug(firmware=firmware, known=known,
                             board=board() if board is not None else None)
        if gated:
            plugged.prints(PROMPT)
        return Env(bench.dm, plugged, lambda: plugged.wire)
    return make


def on_a_node(*, takes: int | None = None, spent: bool = False, open_: bool = True):
    """A node on COM3 behind its link, over a real serial gateway on COM9 whose port takes
    *takes* bytes of a write. With *spent* the link has used every message number its key
    allows. The epoch is fixed so that two benches seal the same frames."""
    def make(_monkeypatch) -> Env:
        gateway = SerialConnection("COM9")
        gateway._serial = Port(takes)
        gateway._state = ConnectionState.CONNECTED
        link = NodeLink(gateway, bytes(32), 7, port="COM3", epoch=0)
        if spent:
            link._sealer._epoch, link._sealer._counter = (1 << 32) - 1, 1 << 64
        dm = DeviceManager(identify_on_connect=lambda: False, arbiter=PortArbiter())
        dm.attach_connection(Device(port="COM3", firmware="marauder"), link)
        identified(dm, "COM3")
        if not open_:
            gateway._serial = None
        written = gateway._serial.written if open_ else []
        return Env(dm, link, lambda: written)
    return make


def breaks_mid_write(failure: Exception):
    """A bench board whose first write raises *failure*, as its port's own write would."""
    def board() -> Board:
        made = Board("COM3")
        made.fails(1, failure)
        return made
    return board


def refused_once_before():
    """A failure a connection already raised once for a write it refused before the port, which
    an adapter raises again from a later write."""
    return not_sent(OSError("the port went away"), NotSentReason.NOT_OPEN,
                    "COM3 is not connected. Nothing was sent.", 5)


class NoByteChannel(Board):
    write_bytes = None


@pytest.fixture
def at_its_gate(monkeypatch):
    return on_a_bench(gated=True)(monkeypatch)


GATE_WORDS = ("COM3 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock the "
              "board first.")


@pytest.mark.parametrize("what", ["help", Presses(2), b"\x94\xc3"],
                         ids=["line", "presses", "frame"])
def test_a_gated_port_refuses_at_the_gate_and_the_board_sees_no_byte(at_its_gate, what):
    sent = at_its_gate.dm.send("COM3", what, origin=PERSON)

    assert type(sent) is Refused
    assert (sent.refusal, sent.words, sent.doubt) == (Refusal.GATE, GATE_WORDS, ())
    assert (sent.refused, sent.delivered, sent.uncertain) == (True, False, False)
    assert sent.disposition is WriteDisposition.DEFINITELY_NOT_WRITTEN
    assert at_its_gate.wire() == []


def test_a_gate_in_doubt_gives_what_its_doubt_named(monkeypatch):
    env = on_a_bench(air=(PORTAL,), gated=True)(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert (sent.refusal, sent.doubt) == (Refusal.GATE, (PORTAL,))
    assert PORTAL not in sent.words and PORTAL in str(sent.cause) and env.wire() == []


@pytest.mark.parametrize("air", [(), (PORTAL,)], ids=["sure", "in doubt"])
def test_a_stop_line_at_a_gate_is_refused_the_same_way(monkeypatch, air):
    env = on_a_bench(air=air, gated=True)(monkeypatch)

    line = env.dm.send("COM3", "stopscan", origin=PERSON)
    stop = env.dm.send("COM3", "stopscan", origin=PERSON, stop=True)

    assert stop == Refused(Refusal.GATE, line.words, air, stop.cause)
    assert type(stop.cause) is PortGated and env.wire() == []


def test_an_unidentified_port_refuses_the_apps_own_line(monkeypatch):
    env = on_a_bench(known=False)(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=AUTOMATIC)

    assert (sent.refusal, sent.doubt) == (Refusal.DECLINED, ())
    assert sent.words == str(NotIdentified("COM3")) and env.wire() == []


def test_identify_on_connect_refused_by_the_setting_is_declined(monkeypatch):
    env = on_a_bench()(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=Origin.IDENTIFY_ON_CONNECT)

    assert sent.refusal is Refusal.DECLINED and env.wire() == []


def test_a_run_stopped_first_is_declined_and_the_port_untouched(monkeypatch):
    env = on_a_bench()(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON, unless=lambda: True)

    assert (sent.refusal, sent.words) == (
        Refusal.DECLINED, "The run was stopped before its line to COM3. Nothing was sent.")
    assert env.wire() == []


def test_a_declining_check_before_the_write_is_declined_and_the_port_untouched(monkeypatch):
    env = on_a_bench()(monkeypatch)

    def decline():
        raise SendRefused("The macro was edited. Nothing was sent.")

    sent = env.dm.send("COM3", "help", origin=PERSON, before_write=decline)

    assert (sent.refusal, sent.words) == (Refusal.DECLINED,
                                          "The macro was edited. Nothing was sent.")
    assert env.wire() == []


def test_a_control_character_is_declined_in_words_that_do_not_hold_it(monkeypatch):
    env = on_a_port_that_takes(None)(monkeypatch)

    sent = env.dm.send("COM3", "scanap\rreboot", origin=PERSON)

    assert sent.refusal is Refusal.DECLINED and type(sent.cause) is ValueError
    assert (sent.words, sent.reason) == (CANNOT_CARRY, NotSentReason.CANNOT_CARRY)
    assert env.wire() == []


def test_a_device_with_no_channel_for_the_message_is_declined(monkeypatch):
    env = on_a_bench(firmware="meshtastic")(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert (sent.refusal, sent.words) == (Refusal.DECLINED,
                                          "The device on COM3 has no text command channel.")
    assert env.wire() == []


def test_a_port_that_takes_no_byte_and_fails_is_refused_with_the_cause(monkeypatch):
    env = on_a_port_that_takes(0)(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert type(sent) is Refused and sent.refusal is Refusal.FAILED
    assert (sent.words, sent.reason) == (PORT_TOOK_NONE, None)
    assert type(sent.cause) is IncompleteSerialWrite
    assert sent.cause.receipt.disposition is WriteDisposition.DEFINITELY_NOT_WRITTEN
    assert "help" not in sent.words and env.wire() == []


def test_a_port_that_takes_some_bytes_and_fails_is_uncertain(monkeypatch):
    env = on_a_port_that_takes(2)(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert type(sent) is Uncertain
    assert (sent.refused, sent.delivered, sent.uncertain) == (False, False, True)
    assert sent.disposition is WriteDisposition.DELIVERY_UNCERTAIN
    assert type(sent.cause) is IncompleteSerialWrite and "help" not in sent.words
    assert env.wire() == [b"he"]


@pytest.mark.parametrize("what, wire", [("help", [b"help\n"]), (Presses(3), [b"\x03" * 3]),
                                        (b"\x94\xc3", [b"\x94\xc3"])],
                         ids=["line", "presses", "frame"])
def test_a_port_that_takes_every_byte_gives_delivered(monkeypatch, what, wire):
    env = on_a_port_that_takes(None)(monkeypatch)

    sent = env.dm.send("COM3", what, origin=PERSON)

    assert sent == Delivered(True)
    assert (sent.refused, sent.delivered, sent.uncertain) == (False, True, False)
    assert sent.disposition is WriteDisposition.HOST_WRITE_COMPLETE
    assert env.wire() == wire


def test_no_result_is_a_yes_or_a_no():
    for result in (Refused(Refusal.DECLINED, "No."), Delivered(True), Uncertain("Maybe.")):
        with pytest.raises(TypeError):
            bool(result)
        with pytest.raises(TypeError):
            if not result:
                pass


def test_a_field_of_another_outcome_is_not_there():
    with pytest.raises(AttributeError):
        Refused(Refusal.DECLINED, "No.").line_open
    with pytest.raises(AttributeError):
        Delivered(True).doubt
    with pytest.raises(AttributeError):
        Uncertain("Maybe.").refusal


@pytest.mark.parametrize("refusal", [Refusal.DECLINED, Refusal.FAILED, Refusal.APP_FAILED])
def test_only_a_gates_refusal_carries_a_doubt(refusal):
    with pytest.raises(ValueError):
        Refused(refusal, "No.", (PORTAL,))
    assert Refused(Refusal.GATE, "No.", (PORTAL,)).doubt == (PORTAL,)


def test_the_base_of_the_three_is_never_made():
    with pytest.raises(TypeError):
        WriteResult()


@pytest.mark.parametrize("count", [0, 4, True, -1, 2.0, "2"])
def test_a_count_of_presses_outside_one_to_three_is_refused_where_it_is_made(count):
    with pytest.raises(ValueError):
        Presses(count)


class ListenerBroke(Exception):
    pass


def _breaks(*_args):
    raise ListenerBroke("scanap secret was not noted")


def _says_once_by_type(caplog):
    said = [record for record in caplog.records if record.name == "src.core.device_manager"]
    assert len(said) == 1
    [record] = said
    assert "ListenerBroke" in record.getMessage() and record.exc_info is None
    assert "scanap" not in record.getMessage()


def test_a_sent_listener_that_fails_leaves_the_write_delivered(monkeypatch, caplog):
    env = on_a_bench()(monkeypatch)
    env.dm.on_command_sent(_breaks)

    with caplog.at_level(logging.DEBUG, logger="src.core.device_manager"):
        sent = env.dm.send("COM3", "scanap secret", origin=PERSON)

    assert sent == Delivered(True) and env.wire() == ["scanap secret"]
    _says_once_by_type(caplog)


def test_a_confirmation_that_fails_leaves_the_write_delivered(monkeypatch, caplog):
    env = on_a_bench()(monkeypatch)

    with caplog.at_level(logging.DEBUG, logger="src.core.device_manager"):
        sent = env.dm.send("COM3", "scanap secret", origin=PERSON, before_write=lambda: _breaks)

    assert sent == Delivered(True) and env.wire() == ["scanap secret"]
    _says_once_by_type(caplog)


@pytest.mark.parametrize("what", ["help", Presses(1), b"\x94\xc3"],
                         ids=["line", "presses", "frame"])
def test_only_on_another_connection_is_declined(monkeypatch, what):
    env = on_a_bench()(monkeypatch)

    sent = env.dm.send("COM3", what, origin=PERSON, only_on=Board("COM3"))

    assert (sent.refusal, sent.words) == (Refusal.DECLINED, "No active connection on COM3")
    assert env.wire() == []


def test_only_on_the_live_connection_goes(monkeypatch):
    env = on_a_bench()(monkeypatch)

    sent = env.dm.send("COM3", b"\x94\xc3", origin=PERSON, only_on=env.conn)

    assert sent.delivered and env.wire() == [b"\x94\xc3"]


@pytest.mark.parametrize("what", [3, bytearray(b"\x03"), ["help"], None])
def test_a_message_of_another_kind_is_a_type_error(monkeypatch, what):
    env = on_a_bench()(monkeypatch)

    with pytest.raises(TypeError):
        env.dm.send("COM3", what, origin=PERSON)
    assert env.wire() == []


def test_an_origin_that_is_not_an_origin_is_a_type_error(monkeypatch):
    env = on_a_bench()(monkeypatch)

    with pytest.raises(TypeError):
        env.dm.send("COM3", "help", origin="person")
    assert env.wire() == []


# Each old door against the door, case by case: what the old door gave or raised, and what
# reached the board, on two fresh benches.

def _bound_elsewhere(env: Env) -> dict:
    """A binding to the connection the port had before it was replaced."""
    bound = env.dm.bind("COM3")
    env.dm.close_connection("COM3")
    return {"bound": bound}


def _declines(_env: Env) -> dict:
    def decline():
        raise SendRefused("The macro was edited. Nothing was sent.")
    return {"before_write": decline}


def _confirm_fails(_env: Env) -> dict:
    return {"before_write": lambda: _breaks}


class CheckBroke(Exception):
    pass


def _check_breaks(*_args):
    raise CheckBroke("scanap secret was not checked")


def _before_write_breaks(_env: Env) -> dict:
    return {"before_write": _check_breaks}


#: name: (the board, the origin, the extra arguments each door is handed, and what the old door
#: raises today, or None where it returns)
CASES = {
    "delivered": (on_a_bench(), PERSON, None, None),
    "at its gate": (on_a_bench(gated=True), PERSON, None, PortGated),
    "at a gate in doubt": (on_a_bench(air=(PORTAL,), gated=True), PERSON, None, PortGated),
    "not identified": (on_a_bench(known=False), AUTOMATIC, None, NotIdentified),
    "closed after the run began": (on_a_bench(), PERSON, _bound_elsewhere, SendRefused),
    "declined before the write": (on_a_bench(), PERSON, _declines, SendRefused),
    "confirmation failed": (on_a_bench(), PERSON, _confirm_fails, ListenerBroke),
    "check before the write failed": (on_a_bench(), PERSON, _before_write_breaks, CheckBroke),
    "no channel": (on_a_bench(firmware="bluejammer"), PERSON, None, SendRefused),
    "port took none": (on_a_port_that_takes(0), PERSON, None, IncompleteSerialWrite),
    "port took some": (on_a_port_that_takes(1), PERSON, None, IncompleteSerialWrite),
    "port took all": (on_a_port_that_takes(None), PERSON, None, None),
    "port set aside": (on_a_port_that_takes(None, set_aside=True), PERSON, None, RuntimeError),
    "a refusal raised again mid-write": (on_a_port_that_takes(None, raises=refused_once_before),
                                         PERSON, None, OSError),
    "a ValueError mid-write": (on_a_bench(board=breaks_mid_write(ValueError("closed file"))),
                               PERSON, None, ValueError),
    "node delivered": (on_a_node(), PERSON, None, None),
    "node key spent": (on_a_node(spent=True), PERSON, None, NonceExhaustedError),
    "node gateway not open": (on_a_node(open_=False), PERSON, None, RuntimeError),
    "node gateway took some": (on_a_node(takes=3), PERSON, None, IncompleteSerialWrite),
    "too long for a node frame": (on_a_node(), PERSON, None, ValueError),
}
LINE_ONLY = {
    "control character": (on_a_port_that_takes(None), PERSON, None, ValueError),
    "node control character": (on_a_node(), PERSON, None, ValueError),
    "beyond the port's encoding": (on_a_port_that_takes(None, encoding="ascii"), PERSON, None,
                                   UnicodeEncodeError),
    "stopped first": (on_a_bench(), PERSON, lambda _env: {"unless": lambda: True}, SendRefused),
    "stop check failed": (on_a_bench(), PERSON, lambda _env: {"unless": _check_breaks},
                          CheckBroke),
}
BYTES = {name: case for name, case in CASES.items()
         if name not in ("closed after the run began", "declined before the write",
                         "confirmation failed", "check before the write failed",
                         "no channel")}
BYTES["no byte channel"] = (on_a_bench(board=lambda: NoByteChannel("COM3")), PERSON, None,
                            SendRefused)
BYTES["replaced connection"] = (on_a_bench(), PERSON, None, SendRefused)

#: The message a case sends in place of each door's own, by door.
MESSAGES = {
    "control character": {"send_text": "help\rreboot"},
    "node control character": {"send_text": "help\rreboot"},
    "beyond the port's encoding": {"send_text": "caf\u00e9"},
    "too long for a node frame": {"send_text": "x" * 230, "send_bytes": b"x" * 220},
}

DOORS = {
    "send_text": ({**CASES, **LINE_ONLY},
                  lambda env, line, kw: env.dm.send_text("COM3", line, **kw),
                  lambda env, line, kw: env.dm.send("COM3", line, **kw), "help"),
    "send_interrupt": ({name: case for name, case in CASES.items()
                        if name != "too long for a node frame"},
                       lambda env, n, kw: env.dm.send_interrupt("COM3", n, **kw),
                       lambda env, n, kw: env.dm.send("COM3", Presses(n), **kw), 2),
}


def _what_the_old_door_did(call):
    try:
        return ("returned", call())
    except Exception as failure:
        return ("raised", type(failure), str(failure), _receipt_on(failure))


def _what_the_door_says_the_old_door_did(result: WriteResult, confirm_failed: bool,
                                         gives: bool):
    if result.delivered and not confirm_failed:
        return ("returned", result.line_open if gives else None)
    cause = ListenerBroke("scanap secret was not noted") if confirm_failed else result.cause
    return ("raised", type(cause), str(cause), _receipt_on(cause))


TABLE = [*((door, name) for door, (cases, *_rest) in DOORS.items() for name in cases),
         *(("send_bytes", name) for name in BYTES)]


@pytest.mark.parametrize("door, name", TABLE)
def test_each_old_door_gives_what_the_door_says_and_writes_the_same(monkeypatch, door, name):
    if door == "send_bytes":
        cases = BYTES
        message = b"\x94\xc3"

        def old(env, payload, kw):
            conn = Board("COM3") if name == "replaced connection" else env.conn
            return env.dm.send_bytes("COM3", conn, payload, **kw)

        def new(env, payload, kw):
            conn = Board("COM3") if name == "replaced connection" else env.conn
            return env.dm.send("COM3", payload, only_on=conn, **kw)
    else:
        cases, old, new, message = DOORS[door]
    message = MESSAGES.get(name, {}).get(door, message)
    make, origin, extra, raised = cases[name]

    before = make(monkeypatch)
    did = _what_the_old_door_did(lambda: old(
        before, message, {"origin": origin, **(extra(before) if extra else {})}))
    wire_before = before.wire()
    # Both benches plug COM3, which one manager on this computer holds at a time.
    before.dm.shutdown()
    after = make(monkeypatch)
    result = new(after, message, {"origin": origin, **(extra(after) if extra else {})})

    assert did == _what_the_door_says_the_old_door_did(
        result, name == "confirmation failed", door != "send_bytes")
    assert wire_before == after.wire()
    assert did[0] == "returned" if raised is None else did[1] is raised


@pytest.mark.parametrize("air", [(), (PORTAL,)], ids=["sure", "in doubt"])
@pytest.mark.parametrize("door", ["send_text", "send_interrupt"])
def test_a_stop_held_at_a_gate_keeps_the_gates_doubt(monkeypatch, air, door):
    env = on_a_bench(air=air, gated=True)(monkeypatch)
    stopping = Stop(held=("left from before",))

    with pytest.raises(PortGated):
        if door == "send_text":
            env.dm.send_text("COM3", "stopscan", origin=PERSON, stop=stopping)
        else:
            env.dm.send_interrupt("COM3", 3, origin=PERSON, stop=stopping)

    assert stopping.held == air and env.wire() == []


@pytest.mark.parametrize("check", ["before_write", "unless"])
def test_a_check_that_fails_before_the_write_is_refused_and_nothing_went(monkeypatch, check):
    env = on_a_bench()(monkeypatch)

    sent = env.dm.send("COM3", "scanap secret", origin=PERSON, **{check: _check_breaks})

    assert type(sent) is Refused
    assert (sent.refusal, sent.words, sent.reason) == (Refusal.APP_FAILED, NOT_BEGUN, None)
    assert type(sent.cause) is CheckBroke and env.wire() == []


def test_a_frame_handed_no_connection_is_refused_as_it_always_was(monkeypatch):
    env = on_a_bench()(monkeypatch)

    with pytest.raises(SendRefused) as refused:
        env.dm.send_bytes("COM3", None, b"\x94\xc3", origin=PERSON)

    assert type(refused.value) is SendRefused
    assert str(refused.value) == "The device on COM3 has no byte channel."
    assert env.wire() == []


KEY_SPENT = ("The link to COM3 has sealed every message its key allows, and it never uses a "
             "message number twice. A new key for the node starts them again. Nothing was "
             "sent.")


@pytest.mark.parametrize("what", ["help", Presses(2), b"\x94\xc3"],
                         ids=["line", "presses", "frame"])
def test_a_node_whose_key_is_spent_is_refused_before_its_gateway(monkeypatch, what):
    env = on_a_node(spent=True)(monkeypatch)

    sent = env.dm.send("COM3", what, origin=PERSON)

    assert type(sent) is Refused and type(sent.cause) is NonceExhaustedError
    assert (sent.refusal, sent.words, sent.reason) == (
        Refusal.FAILED, KEY_SPENT, NotSentReason.KEY_SPENT)
    assert env.wire() == []


def test_the_old_door_raises_what_it_always_raised_for_a_spent_key(monkeypatch):
    env = on_a_node(spent=True)(monkeypatch)

    with pytest.raises(NonceExhaustedError) as raised:
        env.dm.send_text("COM3", "help", origin=PERSON)

    assert type(raised.value) is NonceExhaustedError
    assert str(raised.value) == "nonce space exhausted for this key \u2014 rotate the key"
    assert env.wire() == []


@pytest.mark.parametrize("what, size", [("x" * 230, 231), (b"x" * 220, 220)],
                         ids=["line", "frame"])
def test_a_message_too_long_for_a_node_frame_is_refused_by_the_link_not_the_port(monkeypatch,
                                                                                 what, size):
    env = on_a_node()(monkeypatch)

    sent = env.dm.send("COM3", what, origin=PERSON)

    assert (sent.refusal, sent.reason) == (Refusal.FAILED, NotSentReason.TOO_LONG)
    assert sent.words == (f"This is {size} bytes, and one frame to a node carries at most 219. "
                          "The link does not split a message, so nothing was sent.")
    assert "port" not in sent.words and env.wire() == []
    assert str(sent.cause) == (f"payload {size}B exceeds the node MTU budget (219B); "
                               "fragmentation is not implemented yet")


@pytest.mark.parametrize("make, line", [
    (on_a_port_that_takes(None), "help\rreboot"),
    (on_a_node(), "help\rreboot"),
    (on_a_port_that_takes(None, encoding="ascii"), "caf\u00e9"),
],
                         ids=["serial control", "node control", "serial encoding"])
def test_a_line_neither_transport_can_carry_is_declined_as_such(monkeypatch, make, line):
    env = make(monkeypatch)

    sent = env.dm.send("COM3", line, origin=PERSON)

    assert (sent.refusal, sent.words, sent.reason) == (
        Refusal.DECLINED, CANNOT_CARRY, NotSentReason.CANNOT_CARRY)
    assert isinstance(sent.cause, ValueError) and env.wire() == []


@pytest.mark.parametrize("make, words, reason", [
    (on_a_port_that_takes(None, set_aside=True),
     "A write to COM3 failed before this one, so it takes no other until it is connected "
     "again. Nothing was sent.", NotSentReason.SET_ASIDE),
    (on_a_node(open_=False), "COM9 is not connected. Nothing was sent.",
     NotSentReason.NOT_OPEN),
], ids=["serial set aside", "node gateway not open"])
def test_a_port_never_tried_is_refused_in_words_that_say_why(monkeypatch, make, words, reason):
    env = make(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert (sent.refusal, sent.words, sent.reason) == (Refusal.FAILED, words, reason)
    assert "failed before it took" not in sent.words and env.wire() == []


@pytest.mark.parametrize("make, wire", [
    (on_a_port_that_takes(2), [b"he"]),
    (on_a_node(takes=3), None),
    (on_a_bench(board=breaks_mid_write(ValueError("closed file"))), []),
    (on_a_bench(board=breaks_mid_write(RuntimeError("closed file"))), []),
], ids=["serial took some", "node gateway took some", "a ValueError", "a RuntimeError"])
def test_a_failure_once_the_transport_was_entered_is_uncertain_unless_it_says(monkeypatch,
                                                                               make, wire):
    env = make(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert type(sent) is Uncertain and sent.words == (
        "The write failed after it began. Some or all of it may have reached the board.")
    if wire is not None:
        assert env.wire() == wire
    else:
        assert len(env.wire()) == 1 and len(env.wire()[0]) == 3


def test_a_refusal_s_reason_goes_only_with_its_own_kind():
    with pytest.raises(ValueError):
        Refused(Refusal.GATE, "No.", reason=NotSentReason.TOO_LONG)
    with pytest.raises(ValueError):
        Refused(Refusal.DECLINED, "No.", reason=NotSentReason.TOO_LONG)
    with pytest.raises(ValueError):
        Refused(Refusal.FAILED, "No.", reason=NotSentReason.CANNOT_CARRY)
    with pytest.raises(ValueError):
        Refused(Refusal.APP_FAILED, "No.", reason=NotSentReason.NOT_OPEN)


def test_a_refusal_raised_again_from_a_write_that_reached_the_port_is_uncertain(monkeypatch):
    env = on_a_port_that_takes(None, raises=refused_once_before)(monkeypatch)

    sent = env.dm.send("COM3", "help", origin=PERSON)

    assert type(sent) is Uncertain and type(sent.cause) is OSError
    assert sent.cause.receipt.disposition is WriteDisposition.DELIVERY_UNCERTAIN
    assert env.wire() == [b"help\n"]


def test_the_old_door_raises_a_refusal_raised_again_as_it_always_did(monkeypatch):
    env = on_a_port_that_takes(None, raises=refused_once_before)(monkeypatch)

    with pytest.raises(OSError) as raised:
        env.dm.send_text("COM3", "help", origin=PERSON)

    assert (type(raised.value), str(raised.value)) == (OSError, "the port went away")
    assert raised.value.receipt.disposition is WriteDisposition.DELIVERY_UNCERTAIN


UNCERTAIN = WriteReceipt(WriteDisposition.DELIVERY_UNCERTAIN, 5, None,
                         WriteErrorCode.WRITE_ERROR)


@pytest.mark.parametrize("entered", [False, True], ids=["not entered", "entered"])
def test_a_receipt_that_says_bytes_may_have_gone_wins_over_a_refusal_s_account(entered):
    failure = refused_once_before()
    failure.receipt = UNCERTAIN

    went = _what_failed(failure, _receipt_on(failure), entered=entered)

    assert type(went) is Uncertain and went.cause is failure


def test_a_refusal_s_account_decides_with_no_receipt_or_one_that_says_none_went():
    for failure in (refused_once_before(),
                    not_sent(OSError("x"), NotSentReason.NOT_OPEN, "Not open.")):
        went = _what_failed(failure, _receipt_on(failure), entered=True)
        assert (went.refusal, went.reason) == (Refusal.FAILED, NotSentReason.NOT_OPEN)


def test_a_refusal_made_of_a_failure_that_may_have_gone_says_what_it_is_now():
    failure = OSError("the port went away")
    failure.receipt = UNCERTAIN

    not_sent(failure, NotSentReason.NOT_OPEN, "COM3 is not connected. Nothing was sent.", 5)

    went = _what_failed(failure, _receipt_on(failure), entered=True)
    assert (went.refusal, went.reason) == (Refusal.FAILED, NotSentReason.NOT_OPEN)
    assert failure.receipt.disposition is WriteDisposition.DEFINITELY_NOT_WRITTEN


NONE_TAKEN = WriteReceipt(WriteDisposition.DEFINITELY_NOT_WRITTEN, 5, 0,
                          WriteErrorCode.ZERO_WRITE)


def test_a_refusal_raised_again_from_a_write_the_port_took_none_of_says_what_this_one_did():
    stale = refused_once_before()

    with pytest.raises(OSError) as raised:
        SerialConnection._raise_legacy_failure(_WriteAttempt(NONE_TAKEN, stale))

    assert raised.value is stale and stale.receipt is NONE_TAKEN
    went = _what_failed(stale, _receipt_on(stale), entered=True)
    assert (went.refusal, went.words, went.reason) == (Refusal.FAILED, PORT_TOOK_NONE, None)


@pytest.mark.parametrize("receipt", [UNCERTAIN, NONE_TAKEN], ids=["may have gone", "none taken"])
def test_a_receipt_for_a_write_the_port_was_handed_drops_an_older_refusal(receipt):
    stale = refused_once_before()

    assert SerialConnection._attach_receipt_to_exception(stale, receipt)

    assert stale.receipt is receipt
    assert "not_sent" not in vars(stale)


class _Changing(Port):
    """A port whose connection changes as the write asks whether it is open."""

    def __init__(self, conn) -> None:
        self.conn = conn
        super().__init__()

    @property
    def is_open(self) -> bool:
        self.conn._state_generation += 1
        return True

    @is_open.setter
    def is_open(self, _value: bool) -> None:
        pass


@pytest.mark.parametrize("state", ["set aside", "changed as it was looked at"])
def test_a_refusal_before_the_port_keeps_its_account_and_its_receipt(state):
    conn = SerialConnection("COM3")
    conn._serial = Port()
    conn._state = ConnectionState.CONNECTED
    if state == "set aside":
        conn._write_quarantined = True
        reason = NotSentReason.SET_ASIDE
    else:
        conn._serial = _Changing(conn)
        reason = NotSentReason.CHANGED

    with pytest.raises(RuntimeError) as raised:
        conn.write("help")

    assert raised.value.not_sent.reason is reason
    assert raised.value.receipt == WriteReceipt(WriteDisposition.DEFINITELY_NOT_WRITTEN, 5, 0,
                                                WriteErrorCode.ZERO_WRITE)
    assert conn._serial.written == []


class _Waits:
    """The port's write lock, which says when a thread other than the one that made it asks
    for it."""

    def __init__(self, lock) -> None:
        self.lock = lock
        self.owner = threading.get_ident()
        self.asked = threading.Event()

    def __enter__(self):
        if threading.get_ident() != self.owner:
            self.asked.set()
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)


SENDS = {
    "send_text": lambda dm, conn: dm.send_text("COM3", "help", origin=PERSON),
    "send_interrupt": lambda dm, conn: dm.send_interrupt("COM3", 2, origin=PERSON),
    "send_bytes": lambda dm, conn: dm.send_bytes("COM3", conn, b"\x94\xc3", origin=PERSON),
    "send": lambda dm, conn: dm.send("COM3", "help", origin=PERSON),
}


@pytest.mark.parametrize("door", SENDS)
def test_a_connection_replaced_while_the_send_waits_for_the_port_gets_nothing(monkeypatch,
                                                                             door):
    bench = Bench(monkeypatch)
    board = bench.plug()
    wire = bench.dm._wires["COM3"]
    wire.lock = waits = _Waits(wire.lock)
    replacement = Board("COM3")
    came = []

    def call():
        try:
            came.append(SENDS[door](bench.dm, board))
        except Exception as failure:
            came.append(failure)

    with waits:
        sender = threading.Thread(target=call)
        sender.start()
        assert waits.asked.wait(5)
        bench.replace(board, replacement)
    sender.join(5)

    [result] = came
    words = "The connection on COM3 was closed. Nothing was sent."
    if door == "send":
        assert (type(result), result.refusal, result.words) == (Refused, Refusal.DECLINED, words)
    else:
        assert (type(result), str(result)) == (SendRefused, words)
    assert (board.wire, replacement.wire) == ([], [])
