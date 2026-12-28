"""A network name can mimic a gate prompt. Marauder then echoes the password as part of the
command (CommandLine.cpp:263-270, v1.20.0). Only the gate watch sees raw lines. Until
disconnect, other readers get [removed] for passwords of four or more characters. Shorter ones
are stripped from echoes. SerialConnection processes the test lines with fictitious passwords.
"""
from __future__ import annotations

import sys

import pytest

pytest.importorskip("flask")

from flask import session

from src.core import serial_handler
from src.core.cross_comm import EventBus, TargetPool
from src.core.deadman_auth import REFUSED, UNLOCKED, GateWatch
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
    """Echo the trimmed line after # and leave the prompt unterminated before the scan rows, as
    in CommandLine.cpp:71-88 and 263-270.
    """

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
        # Outside a socket there is no room to join or leave either.
        monkeypatch.setattr(webapp, "join_room", lambda *a, **k: None)
        monkeypatch.setattr(webapp, "leave_room", lambda *a, **k: None)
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
        return [data["line"] for event, data in self.emitted
                if event == "serial_output" and "line" in data]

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


def test_echo_after_ordinary_output_is_still_redacted(marauder, monkeypatch):
    port, dm, readers = marauder
    monkeypatch.setattr(
        port, "answer",
        lambda _payload: port.print(OFFICE.decode() + f"#unlock {PASSWORD}\r\n"),
    )

    answer = dm.unlock_gate("COM7", PASSWORD, timeout=60, settle=0)
    assert port.wait_read_out()

    assert answer == UNLOCKED
    assert readers.page() == [OFFICE.decode().rstrip("\r\n"), "#unlock [removed]"]


def test_echo_after_other_row_bytes_is_redacted_without_lifting_the_gate():
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    conn = SerialConnection("COM7")
    delivered: list[str] = []
    conn.on_line(watch.feed)
    conn.on_line(delivered.append)

    def send(_line: str) -> None:
        conn._emit_line(f"scan bytes#unlock {PASSWORD}")
        assert watch.gated
        conn._emit_line("ordinary output")

    assert watch.unlock(PASSWORD, send, timeout=0) == UNLOCKED
    assert delivered == ["scan bytes#unlock [removed]", "ordinary output"]


def test_trimmed_echo_of_password_with_trailing_space_stays_private(marauder):
    port, dm, readers = marauder

    unlock(port, dm, PASSWORD + " ", OFFICE)

    assert (PASSWORD not in readers.page()[0], readers.noted[0][1]) == (True, True)


def test_gate_notice_does_not_return_password_from_safety_state(marauder, monkeypatch):
    port, dm, readers = marauder
    monkeypatch.setattr(
        port, "answer",
        lambda _payload: port.print(
            f"#unlock {PASSWORD}\r\nsuicide-gate: wrong. {PASSWORD}\r\n"),
    )

    client = readers.app.test_client()
    with client.session_transaction() as cookie:
        cookie["authenticated"] = True
        cookie["cred_gen"] = readers.app.extensions["cc_web_credentials"].generation
        cookie["csrf"] = "tok"
    unlock_response = client.post(
        "/api/device/gate-unlock",
        json={"port": "COM7", "password": PASSWORD, "reviewed": dm.gate_standing("COM7")},
        headers={"X-CSRF-Token": "tok"},
    )
    assert port.wait_read_out()
    assert unlock_response.status_code == 200
    assert unlock_response.get_json()["status"] == REFUSED
    assert PASSWORD not in unlock_response.get_data(as_text=True)
    assert all(PASSWORD not in line for line in readers.page())

    response = client.get("/api/safety-state")
    assert response.status_code == 200
    assert PASSWORD not in response.get_data(as_text=True)


def test_password_split_across_serial_reads_is_redacted():
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    conn = SerialConnection("COM7")
    delivered: list[str] = []
    conn.on_line(watch.feed)
    conn.on_line(delivered.append)
    conn._serial = _Reads(conn, [b"#unlock made-", b"up-pw\r\n"])
    conn._set_state(ConnectionState.CONNECTED)

    def send(_line: str) -> None:
        conn._reader_loop()
        conn._emit_line("ordinary output")

    assert watch.unlock(PASSWORD, send, timeout=0) == UNLOCKED
    assert delivered == ["#unlock [removed]", "ordinary output"]


def test_password_split_by_reader_line_cap_stays_out_of_delivered_text():
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    conn = SerialConnection("COM7")
    delivered: list[str] = []
    conn.on_line(watch.feed)
    conn.on_line(delivered.append)
    prefix = b"suicide-gate: "
    first = prefix + b"x" * (serial_handler._MAX_LINE_CHARS - len(prefix) - 2) + b"mad"
    conn._serial = _Reads(conn, [first, b"e-up-pw\r\n"])
    conn._set_state(ConnectionState.CONNECTED)

    def send(_line: str) -> None:
        conn._reader_loop()
        conn._emit_line("ordinary output")

    assert watch.unlock(PASSWORD, send, timeout=60) == UNLOCKED
    assert len(delivered) == 3
    assert delivered[:2] == ["[removed]", "[removed]"]
    assert PASSWORD not in "".join(delivered)


def test_a_scan_row_read_while_the_unlock_waits_has_the_password_s_text_replaced_too(marauder):
    # A password inside a network name must be redacted without lifting the gate.
    port, dm, readers = marauder

    said = unlock(port, dm, "Home", HOME, HOME, OFFICE)
    prints(port, HOME)

    home = HOME.decode().rstrip("\r\n")
    removed = home.replace("HomeNet", "[removed]Net")
    office = OFFICE.decode().rstrip("\r\n")
    assert said == UNLOCKED
    assert readers.noted == [("#unlock [removed]", True), ("> " + removed, True),
                             (removed, True), (office, False), (removed, False)]
    assert readers.page() == [line for line, _gated in readers.noted]
    assert [(event.event_type, event.data.get("ssid")) for event in readers.parsed] == [
        ("info", None), ("ap_found", "[removed]Net"), ("ap_found", "[removed]Net"),
        ("ap_found", "Office"), ("ap_found", "[removed]Net")]


def test_a_line_with_no_password_reaches_every_reader_as_the_same_object(marauder):
    # What the reader made of the board's bytes is noted before the watch reads it.
    port, dm, readers = marauder
    made: list[str] = []
    callbacks = dm.get_connection("COM7")._line_callbacks
    watch_feed = callbacks[0]

    def note_then_watch(line: str) -> str:
        made.append(line)
        return watch_feed(line)

    callbacks[0] = note_then_watch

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


def _answered(watch: GateWatch, password: str, *lines: str) -> list[str]:
    """Compare what readers receive during an unlock and when the same lines arrive afterwards."""
    got: list[str] = []

    def send(_line: str) -> None:
        got.extend(watch.feed(line) for line in lines)
        got.append(watch.feed("-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: Office"))

    watch.feed("suicide-gate: enter")
    assert watch.unlock(password, send, timeout=60) == UNLOCKED   # a limit only as a way to fail
    return got + [watch.feed(line) for line in lines]


@pytest.mark.parametrize("password, line, passed_on", [
    ("pw", "#unlock pw", "#unlock [removed]"),
    ("pass", "passpass x pass", "[removed][removed] x [removed]"),
    ("aaaa", "aaaaa", "[removed]a"),
    ("oo", "ooo", "ooo"),
    ("pw", "#unlock PW", "#unlock PW"),
], ids=["once", "each time", "overlapping", "short ordinary output", "another case"])
def test_the_watch_replaces_the_password_wherever_it_stands_while_the_unlock_waits(
        password, line, passed_on):
    got = _answered(GateWatch("COM7"), password, line)

    assert got == [passed_on, "-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: Office", passed_on]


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


@pytest.mark.parametrize("password", ["a", "arm"])
def test_a_short_password_does_not_remove_the_board_s_own_words(password):
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    conn = SerialConnection("COM7")
    delivered: list[str] = []
    conn.on_line(watch.feed)
    conn.on_line(delivered.append)

    def send(_line: str) -> None:
        conn._emit_line(f"#unlock {password}")
        assert watch.gated
        conn._emit_line("arm state: armed")

    assert watch.unlock(password, send, timeout=0) == UNLOCKED
    assert delivered == ["#unlock [removed]", "arm state: armed"]


def test_the_trimmed_echo_after_an_early_answer_does_not_show_the_password():
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    got: list[str] = []

    def send(_line: str) -> None:
        got.append(watch.feed("ordinary output"))
        got.append(watch.feed(f"#unlock {PASSWORD}"))

    assert watch.unlock(PASSWORD + " ", send, timeout=60) == UNLOCKED
    assert got == ["ordinary output", "#unlock [removed]"]


def test_a_failed_later_write_keeps_the_earlier_password_private():
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    assert watch.unlock(
        "first-pass", lambda _line: watch.feed("suicide-gate: wrong"), timeout=0
    ) == REFUSED

    def fails(_line: str) -> None:
        raise ValueError("no bytes sent")

    with pytest.raises(ValueError):
        watch.unlock("second-pass", fails, timeout=0)

    assert watch.feed("#unlock first-pass") == "#unlock [removed]"


def test_an_older_unlock_echo_does_not_answer_a_newer_unlock():
    watch = GateWatch("COM7")
    watch.feed("suicide-gate: enter")
    assert watch.unlock(
        "first-pass", lambda _line: watch.feed("suicide-gate: wrong"), timeout=0
    ) == REFUSED
    delivered: list[str] = []

    def send(_line: str) -> None:
        delivered.append(watch.feed("#unlock first-pass"))
        assert watch.gated
        delivered.append(watch.feed("ordinary output"))

    assert watch.unlock("second-pass", send, timeout=0) == UNLOCKED
    assert delivered == ["#unlock [removed]", "ordinary output"]


def test_a_bare_password_echo_with_hash_inside_it_stays_private():
    watch = GateWatch("COM7")
    watch.feed("BOOTGATE enter password")
    delivered: list[str] = []

    def send(_line: str) -> None:
        delivered.append(watch.feed("scan bytes#x#y"))
        assert watch.gated
        delivered.append(watch.feed("ordinary output"))

    assert watch.unlock("x#y", send, timeout=0) == UNLOCKED
    assert delivered == ["scan bytes#[removed]", "ordinary output"]


def _read(*callbacks) -> None:
    """The app's own reader reads two lines and hands each to *callbacks*, in order."""
    conn = SerialConnection("COM7")
    for callback in callbacks:
        conn.on_line(callback)
    conn._serial = _Reads(conn, [b"#help\r\n> -50 Ch: 6\r\n"])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()


def test_a_string_from_a_later_reader_does_not_change_the_line():
    before: list[str] = []
    after: list[str] = []

    _read(before.append, str.upper, after.append)

    assert (before, after) == (["#help", "> -50 Ch: 6"], ["#help", "> -50 Ch: 6"])


def test_only_the_first_reader_can_change_the_line():
    after: list[str] = []

    _read(str.upper, after.append)

    assert after == ["#HELP", "> -50 CH: 6"]


@pytest.mark.parametrize("returns", [None, 1, b"#other", ["#other"]],
                         ids=["nothing", "a number", "bytes", "a list"])
def test_anything_else_a_reader_returns_changes_nothing(returns):
    seen: list[str] = []
    after: list[str] = []

    _read(lambda line: seen.append(line) or returns, after.append)

    assert after == ["#help", "> -50 Ch: 6"]
    assert all(mine is theirs for mine, theirs in zip(after, seen))


def test_a_first_reader_failure_withholds_the_line_from_later_readers():
    seen: list[str] = []
    after: list[str] = []

    def fails(line: str) -> str:
        seen.append(line)
        raise RuntimeError("a reader failed")

    _read(fails, after.append)

    assert seen == ["#help", "> -50 Ch: 6"]
    assert after == []


def test_a_failed_gate_mask_sends_no_password_to_any_reader_or_log(marauder, monkeypatch,
                                                                    caplog):
    port, dm, readers = marauder
    watch = dm._wires["COM7"].watch
    watch.unlock(PASSWORD, lambda _line: None, timeout=0)
    watch.feed("ordinary output")
    assert not watch.gated

    def fails():
        raise RuntimeError("a private value was in this failure: " + PASSWORD)

    monkeypatch.setattr(watch, "_relay_now", fails)
    with caplog.at_level("DEBUG"):
        prints(port, f"#unlock {PASSWORD}\r\n".encode())

    displayed = str(readers.emitted) + str(readers.parsed) + str(readers.noted)
    assert not any(PASSWORD in place for place in (displayed, caplog.text))
    assert "A serial line was withheld because its mask failed" in caplog.text
    assert readers.page() == []
    assert [data for event, data in readers.emitted if event == "serial_notice"] == [
        {"port": "COM7", "message": "A line from COM7 was withheld because it could not be masked."}
    ]
    assert readers.parsed == readers.noted == []
    assert readers.replies.read(0) == ""
    assert watch.gated
    monkeypatch.setattr(watch, "_relay_now", None)
    watch.feed("ordinary output")
    assert watch.gated


def test_a_later_reader_failure_cannot_restore_the_unmasked_line():
    after: list[str] = []

    def fails(_line):
        raise RuntimeError("a later reader failed")

    _read(lambda line: line.replace("#help", "[removed]"), fails, after.append)

    assert after == ["[removed]", "> -50 Ch: 6"]


def test_a_gate_air_rule_failure_logs_no_exception_text(monkeypatch):
    logged: list[str] = []

    class Logger:
        def warning(self, message, *args):
            logged.append(message % args if args else message)

        def error(self, message, *args):
            logged.append(message % args if args else message)

        def exception(self, message, *args):
            self.warning(message, *args)
            logged.append(str(sys.exc_info()[1]))

    monkeypatch.setattr("src.core.deadman_auth.log", Logger())

    def fails(_port):
        raise RuntimeError("air lookup failed: " + PASSWORD)

    watch = GateWatch("COM7", air=fails)
    watch.feed("BOOTGATE enter password")

    assert not any(PASSWORD in line for line in logged)
    assert logged == ["the air rule failed for COM7: its gate is taken as one the app is sure of"]
