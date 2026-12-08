"""A failed unlock write may count toward erasure. Warn about the threshold and advise
reconnecting to check the board. Log the attempt without its password. A confirmed unsent
line gets an error or refusal instead. COM3 is a fake and no port opens.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import json
import logging
import os
import random
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core import serial_handler
from src.core.deadman_auth import MOST_WRONG
from src.core.device_manager import DeviceManager, UnlockMayHaveCounted
from src.core.serial_handler import (
    IncompleteSerialWrite,
    WriteDisposition,
    WriteErrorCode,
    WriteReceipt,
    nothing_written,
)
from src.models.device import Device
from tests.test_gate_lines_from_a_name import ERASE, HOME, named
from tests.test_gate_lines_from_a_name import PROMPT as PROMPT_IN_A_NAME
from tests.test_identify_flipper import Recorder
from tests.test_web_send_gate import (  # noqa: F401
    PROMPT_LINE,
    WRONG_LINE,
    _creds,
    _quick,
    rig,
    settings,
)

MAY_HAVE_COUNTED = (
    "The password may have reached the Dead Man's Switch gate on COM3, and the gate may have "
    "counted it as a wrong attempt. The write began and then failed, so the app cannot tell. "
    "The gate erases the board after " + MOST_WRONG + " wrong ones. Do not type the password "
    "again yet. The connection to COM3 failed with the write, and the app shows no gate for "
    "COM3 until it is connected again. Connect COM3 again and read what the board prints first: "
    "its prompt again, or the attempts it has left. If it prints nothing, check the board "
    "itself before you try again.")
NOT_SENT = "No byte of the password was sent to COM3. Check the connection, then try again."
CANNOT_BE_SENT = ("The password has a character that cannot be sent to the board. Nothing was "
                  "sent.")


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


def _unlock(rig, password, port="COM3"):
    return rig.post("/api/device/gate-unlock", {"port": port, "password": password})


def _records(rig, action="gate_unlock"):
    return [details for name, details in rig.audit.records if name == action]


def _at_its_prompt(rig):
    conn = rig.open("COM3", firmware="")
    rig.start()
    conn.emit(PROMPT_LINE)
    return conn


def test_an_unlock_whose_write_failed_after_it_began_says_it_may_have_counted(
        rig, caplog, monkeypatch):
    conn = _at_its_prompt(rig)
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    with caplog.at_level(logging.DEBUG):
        response = _unlock(rig, "hunter2")

    assert response.status_code == 502
    assert response.get_json() == {"status": "unknown", "error": MAY_HAVE_COUNTED}
    assert MOST_WRONG in response.get_json()["error"]
    assert conn.wire == ["unlock hunter2\n"]
    assert _records(rig) == [{"ip": "127.0.0.1", "user": None, "port": "COM3",
                              "not_known": True}]
    assert "hunter2" not in str(rig.audit.records)
    assert "hunter2" not in response.get_data(as_text=True)
    assert "hunter2" not in caplog.text


def test_an_unlock_the_port_took_none_of_is_still_an_error_with_no_record(rig, monkeypatch):
    conn = _at_its_prompt(rig)
    monkeypatch.setattr(conn, "write", _refused_before_a_byte(conn))

    response = _unlock(rig, "hunter2")

    assert response.status_code == 500
    assert response.get_json() == {"error": NOT_SENT}
    assert conn.wire == []
    assert _records(rig) == []


def test_a_password_with_braces_is_never_read_as_part_of_the_words(rig, caplog, monkeypatch):
    conn = _at_its_prompt(rig)
    monkeypatch.setattr(conn, "write", _interrupted(conn))
    password = "{port}{most}{0}{}{x.y}{z[0]}%s%(p)s"

    with caplog.at_level(logging.DEBUG):
        response = _unlock(rig, password)

    assert response.status_code == 502
    assert response.get_json() == {"status": "unknown", "error": MAY_HAVE_COUNTED}
    assert conn.wire == [f"unlock {password}\n"]
    for piece in ("{most}", "{0}", "{x.y}", "{z[0]}", "%(p)s"):
        for text in (response.get_data(as_text=True), str(rig.audit.records), caplog.text):
            assert piece not in text


# Every four-character password fragment includes one of these markers, absent from normal
# replies and logs.
MARKS = "{}%éßЖ中€"
FILL = " '\"%{}\nabzAZ09éЖ:;,.-_"
# What each password holds: a blank, a quote, a percent sign, braces, letters outside ASCII and a
# line end.
HELD = (" ", "'\"", "%", "{}", "éßЖ中€", "\n")


def _passwords(seed, count):
    """*count* passwords, the first 64 characters long, the same for the same *seed*."""
    rng = random.Random(seed)
    made: list[str] = []
    while len(made) < count:
        size = 64 if not made else rng.randint(12, 64)
        password = "".join(rng.choice(MARKS if i % 3 == 0 else FILL) for i in range(size))
        if all(any(char in password for char in kind) for kind in HELD):
            made.append(password)
    return made


def _runs_found(password, texts):
    """Each run of four characters of *password* that one of *texts* holds."""
    runs = {password[i:i + 4] for i in range(len(password) - 3)}
    return sorted(run for run in runs if any(run in text for text in texts))


def _words(value):
    """Every name and every value *value* holds, as text, without the braces and quotes of the
    form that holds them."""
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in [str(key), *_words(item)]]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _words(item)]
    return [str(value)]


def _node():
    node = shutil.which("node") or next(
        (p for p in (r"C:\nvm4w\nodejs\node.exe", "/c/nvm4w/nodejs/node.exe")
         if os.path.exists(p)), None)
    if not node:
        pytest.skip("node is not available to run the activity log's script")
    return node


_CARD = Path(__file__).resolve().parents[1] / "src" / "ui" / "web" / "static" / "activity_log.js"
_SAY = ("const card = require(process.argv[1]); let given = '';"
        "process.stdin.on('data', part => { given += part; }).on('end', () => "
        "process.stdout.write(JSON.stringify(JSON.parse(given).map(r => card.sentence(r)))));")


def _card_says(records):
    """What the activity log card says of each record, by the card's own script."""
    given = json.dumps([{"action": action, "details": details} for action, details in records])
    done = subprocess.run([_node(), "-e", _SAY, str(_CARD)], input=given, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def _uncertain(requested):
    return WriteReceipt(WriteDisposition.DELIVERY_UNCERTAIN, requested,
                        safe_error_code=WriteErrorCode.WRITE_ERROR)


def _after_the_line(conn, failure):
    def write(text):
        conn.wire.append(text + conn.line_ending)
        raise failure(text)
    return write


def _before_a_byte(conn, failure):
    def write(text):
        raise failure(text)
    return write


def _value_error_after_the_line(text):
    error = ValueError(f"closed while writing {text}")
    error.receipt = _uncertain(len(text) + 1)
    return error


# How the write fails, whether its line may have gone, and what the person is told. Each
# failure carries the line in its own words where its kind can.
FAILURES = {
    "the transport failed after the line": (
        lambda conn: _after_the_line(conn, lambda text: OSError(f"lost after {text}")),
        502),
    "the port took part of the line": (
        lambda conn: _after_the_line(conn, lambda text: IncompleteSerialWrite(WriteReceipt(
            WriteDisposition.DELIVERY_UNCERTAIN, len(text) + 1, 3,
            WriteErrorCode.SHORT_WRITE))),
        502),
    "a value error after the line": (
        lambda conn: _after_the_line(conn, _value_error_after_the_line), 502),
    "the port was gone before a byte": (
        lambda conn: _before_a_byte(conn, lambda text: nothing_written(
            OSError(f"port gone before {text}"), len(text) + 1)),
        500),
    "a character the port cannot take": (
        lambda conn: _before_a_byte(conn, lambda text: ValueError(f"cannot send {text!r}")),
        400),
}
SAID = {502: {"status": "unknown", "error": MAY_HAVE_COUNTED}, 500: {"error": NOT_SENT},
        400: {"error": CANNOT_BE_SENT}}


@pytest.mark.parametrize("failure", list(FAILURES))
def test_no_four_characters_of_a_password_reach_anything_a_person_or_the_log_reads(
        rig, caplog, monkeypatch, failure):
    conn = _at_its_prompt(rig)
    breaking, status = FAILURES[failure]
    monkeypatch.setattr(conn, "write", breaking(conn))
    passwords = _passwords(sorted(FAILURES).index(failure), 10)
    answers = []

    with caplog.at_level(logging.DEBUG):
        for password in passwords:
            response = _unlock(rig, password)
            answers.append((response.status_code, response.get_json()))
            texts = [*_words(response.get_json()), *_words(rig.audit.records), caplog.text,
                     *_words(rig.client.get("/api/safety-state").get_json())]
            assert _runs_found(password, texts) == [], password

    assert answers == [(status, SAID[status])] * len(passwords)
    assert len(_records(rig)) == (len(passwords) if status == 502 else 0)
    said = _card_says(rig.audit.records)
    for password in passwords:
        assert _runs_found(password, said) == [], password


def test_no_four_characters_of_a_password_whose_answer_was_not_read_reach_anything_read(
        rig, caplog, monkeypatch):
    # The whole line goes each time, and the app fails while it waits for the board's answer.
    _at_its_prompt(rig)

    def breaks(*_args, **_kwargs):
        raise RuntimeError("the wait for the answer broke")

    monkeypatch.setattr(rig.dm.gate("COM3")._changed, "wait_for", breaks)
    passwords = _passwords(len(FAILURES), 10)

    with caplog.at_level(logging.DEBUG):
        for password in passwords:
            response = _unlock(rig, password)
            assert (response.status_code, response.get_json()["status"]) == (502, "unknown")
            texts = [*_words(response.get_json()), *_words(rig.audit.records), caplog.text,
                     *_words(rig.client.get("/api/safety-state").get_json())]
            assert _runs_found(password, texts) == [], password

    said = _card_says(rig.audit.records)
    for password in passwords:
        assert _runs_found(password, said) == [], password


def _prints(port, text):
    """The board prints *text*, and every line of it reaches the watch before this returns."""
    port.print(text)
    assert port.wait_read_out(), "what the board printed was never read"


@pytest.fixture
def board(rig, monkeypatch):
    """A board at its Dead Man's Switch prompt on COM3, behind the app's real serial connection
    over a stand-in for the port. Its write and its answer are the test's to set."""
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    rig.dm.add_device(Device(port="COM3", firmware=""))
    rig.dm.open_connection("COM3", owner="web")
    rig.start()
    _quick(rig, monkeypatch, unlock_gate={"timeout": 60, "settle": 0})   # 60: a way to fail
    _prints(port, PROMPT_LINE + "\r\n")
    assert rig.dm.gate("COM3") is not None
    yield port
    rig.dm.close_connection("COM3")


def _takes_then_fails(port, failure):
    def write(payload):
        port.events.append(("write", bytes(payload)))
        raise failure
    return write


def test_through_the_real_connection_an_unlock_whose_write_broke_may_have_counted(rig, board):
    board.write = _takes_then_fails(board, OSError("transport lost after write"))

    response = _unlock(rig, "hunter2")

    assert response.status_code == 502
    assert response.get_json() == {"status": "unknown", "error": MAY_HAVE_COUNTED}
    assert board.written() == b"unlock hunter2\n"
    assert [record["not_known"] for record in _records(rig)] == [True]


def test_through_the_real_connection_a_value_error_after_the_write_began_may_have_counted(
        rig, board):
    board.write = _takes_then_fails(board, ValueError("I/O operation on closed file"))

    response = _unlock(rig, "hunter2")

    assert response.status_code == 502
    assert response.get_json() == {"status": "unknown", "error": MAY_HAVE_COUNTED}
    assert [record["not_known"] for record in _records(rig)] == [True]


def test_through_the_real_connection_an_unlock_the_port_took_none_of_is_an_error(rig, board):
    def takes_nothing(payload):
        board.events.append(("write", bytes(payload)))
        return 0
    board.write = takes_nothing

    response = _unlock(rig, "hunter2")

    assert response.status_code == 500
    assert response.get_json() == {"error": NOT_SENT}
    assert _records(rig) == []


def test_through_the_real_connection_a_password_the_port_cannot_take_is_said_not_sent(
        rig, board):
    response = _unlock(rig, "bell\x07")

    assert response.status_code == 400
    assert response.get_json() == {"error": CANNOT_BE_SENT}
    assert board.written() == b""
    assert _records(rig) == []
    assert rig.dm.gate("COM3") is not None


def test_through_the_real_connection_the_right_password_unlocks_and_is_recorded(rig, board):
    board.answer = lambda payload: board.print("ESP32 Marauder v1.20.0\r\n")

    response = _unlock(rig, "hunter2")

    assert response.status_code == 200
    assert response.get_json() == {"status": "unlocked", "unlocked": True, "gate": None}
    assert board.written() == b"unlock hunter2\n"
    assert _records(rig) == [{"ip": "127.0.0.1", "user": None, "port": "COM3",
                              "unlocked": True}]


def test_through_the_real_connection_a_wrong_password_is_refused_and_recorded(rig, board):
    board.answer = lambda payload: board.print(WRONG_LINE + "\r\n" + PROMPT_LINE + "\r\n")

    response = _unlock(rig, "nope")

    body = response.get_json()
    assert response.status_code == 200
    assert (body["status"], body["unlocked"]) == ("refused", False)
    assert body["gate"]["attempts_left"] == 1
    assert board.written() == b"unlock nope\n"
    assert _records(rig) == [{"ip": "127.0.0.1", "user": None, "port": "COM3",
                              "unlocked": False}]


# The reader splits on CR or LF. A name can put a forged gate reply on its own line, with the
# row's suffix attached to the last line of the name.

REFUSAL = b"suicide-gate: wrong. attempts left: 1"     # 37 bytes: a Bluetooth name


@pytest.fixture
def scanning(monkeypatch):
    """A Marauder on COM3 whose scan the air rule names, at its Dead Man's Switch prompt, behind
    the app's real serial connection over a stand-in for the port."""
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm._prints_from_air = lambda _port: ("its scan",)
    dm.add_device(Device(port="COM3", firmware="marauder"))
    dm.open_connection("COM3")
    _prints(port, "\r\n" + PROMPT_LINE + "\r\n")
    yield port, dm
    dm.close_connection("COM3")


def _unlock_that_broke(port, dm):
    """A person's unlock whose write broke after the port took it, as the route calls it."""
    port.write = _takes_then_fails(port, OSError("transport lost after write"))
    with pytest.raises(UnlockMayHaveCounted) as raised:
        dm.unlock_gate("COM3", "guess", timeout=60, settle=0)    # 60: a way to fail
    assert raised.value.__cause__.receipt.disposition is WriteDisposition.DELIVERY_UNCERTAIN
    assert port.written() == b"unlock guess\n"


def _each_line(dm):
    """What the watch holds after each line the board prints from now on."""
    watch = dm._wires["COM3"].watch
    seen: list = []
    dm.get_connection("COM3").on_line(lambda line: seen.append(
        (watch.gated, watch.doubt, watch.lifted_untyped, watch.attempts_left,
         watch.erase_asked)))
    return seen


# What the watch holds after a gate's line a name wrote, and after an ordinary line: the gate up
# and in doubt, or lifted with nothing typed, which holds the app's own lines.
AFTER = {REFUSAL: (True, ("its scan",), True, 1, False),
         PROMPT_IN_A_NAME: (True, ("its scan",), True, None, False),
         ERASE: (True, ("its scan",), True, None, True)}
ORDINARY = (False, (), True, None, False)
LINES = {"refusal": REFUSAL, "prompt": PROMPT_IN_A_NAME, "erase question": ERASE}
POSITIONS = ["first", "middle", "last"]


def _rows(line, end, position):
    rows = [HOME, HOME, HOME]
    rows[POSITIONS.index(position)] = named(end + line)
    return rows


@pytest.mark.parametrize("position", POSITIONS)
@pytest.mark.parametrize("line", list(LINES))
def test_a_gate_s_line_a_name_writes_after_an_unlock_that_broke_keeps_its_doubt(
        scanning, line, position):
    port, dm = scanning
    _unlock_that_broke(port, dm)
    seen = _each_line(dm)

    _prints(port, b"".join(_rows(LINES[line], b"\n", position)).decode("latin-1"))

    # The named row prints the row's head, then the name's line; the other rows one line each.
    at = POSITIONS.index(position) + 1
    assert seen == [AFTER[LINES[line]] if index == at else ORDINARY for index in range(4)]
    assert dm._wires["COM3"].watch.gated is (position == "last")


@pytest.mark.parametrize("line", list(LINES))
def test_a_gate_s_line_that_comes_first_after_an_unlock_that_broke_keeps_its_doubt(
        scanning, line):
    # As the gate prints it, or as a name could. The gate was never lifted.
    port, dm = scanning
    _unlock_that_broke(port, dm)
    seen = _each_line(dm)

    _prints(port, (LINES[line] + b"\r\n").decode("latin-1"))

    gated, doubt, _lifted, attempts, erase_asked = AFTER[LINES[line]]
    assert seen == [(gated, doubt, False, attempts, erase_asked)]


@pytest.mark.parametrize("end", [b"\n", b"\r\n", b"\r"], ids=["LF", "CRLF", "CR"])
@pytest.mark.parametrize("position", POSITIONS)
def test_a_refusal_a_name_writes_after_an_unlock_that_broke_is_cut_out_by_any_line_end(
        scanning, end, position):
    port, dm = scanning
    _unlock_that_broke(port, dm)
    seen = _each_line(dm)

    _prints(port, b"".join(_rows(REFUSAL, end, position)).decode("latin-1"))

    at = POSITIONS.index(position) + 1
    assert seen == [AFTER[REFUSAL] if index == at else ORDINARY for index in range(4)]


def test_a_refusal_inside_a_row_after_an_unlock_that_broke_is_only_a_row(scanning):
    # With no line end before it, the refusal is part of the row: the row lifts the gate as any
    # row does, and sets no count of attempts.
    port, dm = scanning
    _unlock_that_broke(port, dm)
    seen = _each_line(dm)
    gatings = dm._wires["COM3"].watch.gatings

    _prints(port, named(REFUSAL).decode("latin-1"))

    assert seen == [ORDINARY]
    assert dm._wires["COM3"].watch.gatings == gatings
