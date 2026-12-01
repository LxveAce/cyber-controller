"""A board that prints the gate's password back has it taken out of what every reader gets.

A line written like the gate's prompt makes the app offer the unlock. Typed into a board that is
not at its gate, ``unlock <password>`` goes into that board's command line, and Marauder prints
every command it reads back after a ``#`` (CommandLine.cpp:263-270, v1.20.0). While the unlock is
unanswered, the gate's watch reads each line first, as it came, and every other reader of the
port gets the line with the password replaced by ``[removed]``.

Every line here goes through the app's own ``SerialConnection`` reader. The passwords are made up
for these tests.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from flask import session

from src.core import serial_handler
from src.core.cross_comm import EventBus, TargetPool
from src.core.deadman_auth import UNLOCKED, GateWatch
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.macro_recorder import ReplyReader
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.marauder import MarauderProtocol
from src.ui.web import app as webapp
from tests.test_bytes_are_heard import _Reads
from tests.test_gate_lines_from_a_name import HEAD, HOME, PROMPT, TAIL, named
from tests.test_identify_flipper import Recorder

#: A password made up for these tests. No gate has it.
PASSWORD = "made-up-pw"
#: The row of a network named Office, as the reader cuts it.
OFFICE = HEAD + b"Office" + TAIL


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class Marauder(Recorder):
    """A Marauder board in a scan. It reads what is written up to a line feed, trims it, prints
    it back after ``#`` with a line end and then ``> `` with none (CommandLine.cpp:71-88,
    :263-270). Then its scan prints *rows*, each as the scan prints a network."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: tuple[bytes, ...] = ()

    def answer(self, payload: bytes) -> None:
        for typed in payload.decode().split("\n")[:-1]:
            if typed.strip():
                self.print("#" + typed.strip() + "\r\n> ")
        self.print(b"".join(self.rows).decode("latin-1"))


class Readers:
    """The readers of COM7 after the watch: the page's terminal, the ingestor, a macro's reply
    reader, and one that notes whether the port was gated when each line reached it."""

    def __init__(self, monkeypatch, dm: DeviceManager) -> None:
        captured: dict = {}
        original = webapp.SocketIO.on

        def capturing(sio, message, namespace=None):
            register = original(sio, message, namespace=namespace)

            def capture(handler):
                captured[message] = handler
                return register(handler)
            return capture

        monkeypatch.setattr(webapp.SocketIO, "on", capturing)
        monkeypatch.setattr(webapp, "emit", lambda *a, **k: None)
        self.app, sio = webapp.create_app(dm, FlashEngine(), EventBus(), TargetPool())
        self.emitted: list = []
        monkeypatch.setattr(sio, "emit", lambda *a, **k: self.emitted.append(a))
        with self.app.test_request_context(environ_base={"REMOTE_ADDR": "10.0.0.1"}):
            session["authenticated"] = True
            session["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            captured["subscribe_serial"]({"port": "COM7"})

        conn = dm.get_connection("COM7")
        self.parsed: list = []
        ingestor = TargetIngestor(TargetPool())
        ingestor.add_event_observer(lambda event, _port: self.parsed.append(event))
        ingestor.attach(conn, MarauderProtocol())
        self.replies = ReplyReader()
        conn.on_line(self.replies.feed)
        watch = dm._wires["COM7"].watch
        self.noted: list[tuple[str, bool]] = []
        conn.on_line(lambda line: self.noted.append((line, watch.gated)))

    def page(self) -> list[str]:
        return [data["line"] for event, data in self.emitted if event == "serial_output"]

    def close(self) -> None:
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()


@pytest.fixture
def marauder(monkeypatch):
    """A Marauder on COM7 behind the app's real reader, with a name in its scan that wrote the
    gate's prompt. Gives the port, the manager and the readers after the watch."""
    port = Marauder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM7", firmware="marauder"))
    dm.open_connection("COM7")
    readers = Readers(monkeypatch, dm)
    prints(port, HOME, named(b"\n" + PROMPT))
    assert dm._wires["COM7"].watch.gated
    readers.emitted.clear()
    readers.parsed.clear()
    readers.replies.clear()
    readers.noted.clear()
    yield port, dm, readers
    readers.close()
    dm.close_connection("COM7")


def prints(port: Recorder, *rows: bytes) -> None:
    port.print(b"".join(rows).decode("latin-1"))
    assert port.wait_read_out(), "what the board printed was never read"


def unlock(port: Marauder, dm: DeviceManager, password: str, *rows: bytes):
    """Unlock COM7 with *password*. The board echoes it and its scan prints *rows*."""
    port.rows = rows
    said = dm.unlock_gate("COM7", password, timeout=60, settle=0)  # a limit only as a way to fail
    assert port.wait_read_out(), "what the board printed was never read"
    return said


def test_a_password_the_board_prints_back_reaches_no_reader_and_its_echo_lifts_nothing(marauder):
    port, dm, readers = marauder

    said = unlock(port, dm, PASSWORD, OFFICE)

    row = "> " + OFFICE.decode().rstrip("\r\n")
    assert said == UNLOCKED
    assert port.written() == f"unlock {PASSWORD}\n".encode()
    assert readers.noted == [("#unlock [removed]", True), (row, False)]
    assert readers.page() == ["#unlock [removed]", row]
    assert [event.raw for event in readers.parsed] == ["#unlock [removed]", row.strip()]
    assert readers.replies.read(60) == f"#unlock [removed]\n{row}"   # a limit only to fail


def test_a_scan_row_read_while_the_unlock_waits_has_the_password_s_text_replaced_too(marauder):
    # A short password is found inside a network's name. That row neither lifts the gate nor
    # reaches a reader whole: its network is listed under the name with the text replaced.
    port, dm, readers = marauder

    said = unlock(port, dm, "Home", HOME, HOME, OFFICE)
    prints(port, HOME)

    home = HOME.decode().rstrip("\r\n")
    removed = home.replace("HomeNet", "[removed]Net")
    office = OFFICE.decode().rstrip("\r\n")
    assert said == UNLOCKED
    assert readers.noted == [("#unlock [removed]", True), ("> " + removed, True),
                             (removed, True), (office, False), (home, False)]
    assert readers.page() == [line for line, _gated in readers.noted]
    assert [(event.event_type, event.data.get("ssid")) for event in readers.parsed] == [
        ("info", None), ("ap_found", "[removed]Net"), ("ap_found", "[removed]Net"),
        ("ap_found", "Office"), ("ap_found", "HomeNet")]


def test_a_line_with_no_password_reaches_every_reader_as_the_same_object(marauder):
    # What the reader made of the board's bytes is noted before the watch reads it.
    port, dm, readers = marauder
    made: list[str] = []
    dm.get_connection("COM7")._line_callbacks.insert(0, made.append)

    unlock(port, dm, PASSWORD, OFFICE)
    prints(port, HOME)

    page = readers.page()
    noted = [line for line, _gated in readers.noted]
    assert made[0] == f"#unlock {PASSWORD}" and (page[0], noted[0]) == ("#unlock [removed]",) * 2
    assert len(made) == len(page) == len(noted) == 3
    assert all(a is b is c for a, b, c in zip(made[1:], page[1:], noted[1:]))


def test_the_watch_is_the_first_reader_of_every_connection_the_manager_opens(monkeypatch):
    ports = iter([Recorder(), Recorder()])
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: next(ports))
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM7", firmware="marauder"))
    first = dm.open_connection("COM7")
    at_first = (list(first._line_callbacks), dm._wires["COM7"].watch.feed)
    first.disconnect()

    again = dm.open_connection("COM7")
    try:
        assert again is not first
        assert at_first[0] == [at_first[1]]
        assert again._line_callbacks == [dm._wires["COM7"].watch.feed] != [at_first[1]]
    finally:
        dm.close_connection("COM7")


# -- the watch on its own ----------------------------------------------------------------------

def _answered(watch: GateWatch, password: str, *lines: str) -> list[str]:
    """What the readers after *watch* get of *lines*, printed in answer to an unlock with
    *password*, and of the same lines again once the unlock is over."""
    got: list[str] = []

    def send(_line: str) -> None:
        got.extend(watch.feed(line) for line in lines)
        got.append(watch.feed("-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: Office"))

    watch.feed("suicide-gate: enter")
    assert watch.unlock(password, send, timeout=60) == UNLOCKED   # a limit only as a way to fail
    return got + [watch.feed(line) for line in lines]


@pytest.mark.parametrize("password, line, passed_on", [
    ("pw", "#unlock pw", "#unlock [removed]"),
    ("pw", "pwpw x pw", "[removed][removed] x [removed]"),
    ("oo", "ooo", "[removed]o"),
    ("pw", "#unlock PW", "#unlock PW"),
], ids=["once", "each time", "overlapping", "another case"])
def test_the_watch_replaces_the_password_wherever_it_stands_while_the_unlock_waits(
        password, line, passed_on):
    got = _answered(GateWatch("COM7"), password, line)

    assert got == [passed_on, "-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: Office", line]


def test_the_watch_passes_on_a_line_without_the_password_as_the_same_object():
    watch = GateWatch("COM7")
    line = "#help"

    got = _answered(watch, PASSWORD, line)

    assert got[0] is line and got[-1] is line


def test_the_line_that_answers_the_unlock_has_the_password_taken_out_too():
    watch = GateWatch("COM7")
    got: list[str] = []
    watch.feed("suicide-gate: enter")

    said = watch.unlock(PASSWORD, lambda _line: got.append(watch.feed(f"SM_AUTH_OK {PASSWORD}")),
                        timeout=60)                             # a limit only as a way to fail

    assert (said, got, watch.gated) == (UNLOCKED, ["SM_AUTH_OK [removed]"], False)


# -- the reader hands on what a reader returns ------------------------------------------------

def _read(*callbacks) -> None:
    """The app's own reader reads two lines and hands each to *callbacks*, in order."""
    conn = SerialConnection("COM7")
    for callback in callbacks:
        conn.on_line(callback)
    conn._serial = _Reads(conn, [b"#help\r\n> -50 Ch: 6\r\n"])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()


def test_a_string_a_reader_returns_is_what_the_readers_after_it_get():
    before: list[str] = []
    after: list[str] = []

    _read(before.append, str.upper, after.append)

    assert (before, after) == (["#help", "> -50 Ch: 6"], ["#HELP", "> -50 CH: 6"])


@pytest.mark.parametrize("returns", [None, 1, b"#other", ["#other"]],
                         ids=["nothing", "a number", "bytes", "a list"])
def test_anything_else_a_reader_returns_changes_nothing(returns):
    seen: list[str] = []
    after: list[str] = []

    _read(lambda line: seen.append(line) or returns, after.append)

    assert after == ["#help", "> -50 Ch: 6"]
    assert all(mine is theirs for mine, theirs in zip(after, seen))


def test_a_reader_that_fails_leaves_the_line_as_it_came_for_the_readers_after_it():
    seen: list[str] = []
    after: list[str] = []

    def fails(line: str) -> str:
        seen.append(line)
        raise RuntimeError("a reader failed")

    _read(fails, after.append)

    assert after == ["#help", "> -50 Ch: 6"]
    assert all(mine is theirs for mine, theirs in zip(after, seen))
