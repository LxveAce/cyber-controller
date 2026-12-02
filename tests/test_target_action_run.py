"""Running one action that a board offers for a target: every check is made before anything is
written, and every line goes to the connection the run began on."""
from __future__ import annotations

import copy
import dataclasses
import logging
import queue
import sys
import threading
import time
import types

import pytest
import serial

from src.config import settings as app_settings
from src.core import action_resolver, safety
from src.core import device_manager as dm_module
from src.core.action_resolver import (
    ActionResolver,
    AskedWords,
    execute_action,
    run_target_action,
)
from src.core.capture_correlate import CaptureCorrelator
from src.core.cross_comm import EventBus, TargetPool
from src.core.deadman_auth import GateWatch
from src.core.device_manager import (
    GATE_SETTLE_SECONDS,
    DeviceManager,
    NotIdentified,
    Origin,
    PortGated,
    SendRefused,
)
from src.core.serial_handler import (
    IncompleteSerialWrite,
    WriteDisposition,
    WriteErrorCode,
    WriteReceipt,
)
from src.core.target_ingest import TargetIngestor
from src.models.action import ActionCategory, TargetAction
from src.models.device import Device
from src.models.target import Target, TargetType
from src.protocols import get_protocol, marauder
from tests.marauder_answers import asked_words, printed_for
from tests.ports import identified
from tests.support.sim_gate import PROMPT, Gate

BSSID = "AA:BB:CC:DD:EE:01"
NEIGHBOUR = "AA:BB:CC:DD:EE:05"
DEAUTH = ("select -a 3", "attack -t deauth")
PMKID = ("channel -s 6", "sniffpmkid")
#: The question asked before an action on number 3, and what is said of the answer.
CHECK = "info -a 3"
ANSWERED_3 = action_resolver.ANSWERED.format(port="COM3", index=3, found=BSSID.lower())
DEFAULTS = copy.deepcopy(app_settings.DEFAULTS)
NO_CONFIRM = {**DEFAULTS, "safety": {**DEFAULTS["safety"], "confirm_dangerous": False},
              "_disclaimer_ack": True}


def not_written(line: str) -> IncompleteSerialWrite:
    """How the serial layer fails a write of *line* when the port took none of its bytes."""
    size = len(line) + 1
    return IncompleteSerialWrite(WriteReceipt(
        WriteDisposition.DEFINITELY_NOT_WRITTEN, size, 0, WriteErrorCode.ZERO_WRITE))


def flush_failed(line: str) -> IncompleteSerialWrite:
    """How the serial layer fails a write of *line* when the port took every byte and only the
    flush after it failed."""
    size = len(line) + 1
    return IncompleteSerialWrite(WriteReceipt(
        WriteDisposition.DELIVERY_UNCERTAIN, size, size, WriteErrorCode.FLUSH_ERROR))


def timed_out(line: str) -> serial.SerialTimeoutException:
    """How the serial layer fails a write of *line* when pyserial's own write timed out: it
    raises pyserial's exception with its receipt on it."""
    error = serial.SerialTimeoutException("Write timeout")
    error.receipt = WriteReceipt(WriteDisposition.DELIVERY_UNCERTAIN, len(line) + 1,
                                 safe_error_code=WriteErrorCode.WRITE_ERROR)
    return error


class Board:
    """Stands in for a serial port with a board on it. ``wire`` keeps every line that reached
    the board, and each write of bytes as one item. It answers the question the app asks before
    an action by number for the networks its list holds (*listed*, number to address), as a
    Marauder board does (tests/marauder_answers.py). The question is no line of a run for
    :meth:`fails` and :attr:`on_write`."""

    #: Its DTR line, low as a port opens unless a person said the board is a Flipper.
    dtr = False

    @property
    def dtr_taken(self):
        """The line as the port took it: a stand-in takes every line it is asked for."""
        return self.dtr

    def __init__(self, port: str) -> None:
        self.port = port
        self.line_ending = "\n"
        self.is_connected = False
        self.wire: list[str | bytes] = []
        self.listed = {3: BSSID, 5: NEIGHBOUR}
        #: Called once, just after the next line reached the board.
        self.on_write = None
        self._fail_at: int | None = None
        self._failure: Exception | None = None
        self._writes = 0
        self._listeners: list = []

    def fails(self, at: int, failure: Exception) -> None:
        """The write number *at* raises *failure*, as the port's own write would."""
        self._fail_at, self._failure = at, failure

    def on_line(self, cb) -> None:
        self._listeners.append(cb)

    def remove_line_callback(self, cb) -> None:
        if cb in self._listeners:
            self._listeners.remove(cb)

    def on_state_change(self, cb) -> None:
        pass

    def connect(self) -> None:
        self.is_connected = True

    def disconnect(self) -> None:
        self.is_connected = False

    def prints(self, line: str) -> None:
        for cb in list(self._listeners):
            cb(line)

    def write(self, text: str) -> None:
        self._put(text)

    def write_bytes(self, payload: bytes) -> None:
        self._put(payload)

    def _put(self, written: str | bytes) -> None:
        answer = printed_for(written, self.listed) if isinstance(written, str) else []
        if answer:
            self.wire.append(written)
            for line in answer:
                self.prints(line)
            return
        self._writes += 1
        if self._writes == self._fail_at:
            raise self._failure
        self.wire.append(written)
        if self.on_write is not None:
            hook, self.on_write = self.on_write, None
            hook()


class GateBoard(Board):
    """A board at its Dead Man's Switch gate, which printed its prompt before the port opened and
    is silent until it is typed at. What it prints in answer reaches the app on a reader thread,
    a moment after the line that made it print, as from a real port."""

    #: How long after a line its answer is read.
    LAG = 0.05

    def __init__(self, port: str, gate: Gate) -> None:
        super().__init__(port)
        self.gate = gate
        gate.power_on(time.monotonic())
        self._printed: queue.Queue = queue.Queue()
        self._reader = threading.Thread(target=self._read, name=f"reader-{port}", daemon=True)
        self._reader.start()

    def write(self, text: str) -> None:
        super().write(text)
        for printed in self.gate.write((text + self.line_ending).encode(), time.monotonic()):
            self._printed.put(printed.line)

    def _read(self) -> None:
        while (line := self._printed.get()) is not None:
            time.sleep(self.LAG)
            self.prints(line)

    def close(self) -> None:
        self._printed.put(None)
        self._reader.join(5)


class Bench:
    """Boards on ports of a real device manager, and the pool the targets they found are in.
    Each board's lines are read by its firmware's parser in a real ingestor, which is told of
    every write before it is made, as the hub does. The answer to a question is waited for no
    time: a board here prints it while the question is written."""

    def __init__(self, monkeypatch) -> None:
        self.dm = DeviceManager(identify_on_connect=lambda: False)
        self.bus = EventBus()
        self.pool = TargetPool(self.bus)
        self.asked = AskedWords()
        self.ingestor = TargetIngestor(self.pool)
        self.dm.on_connection_opened(lambda port, conn: self.ingestor.attach(
            conn, get_protocol(self.dm.get_device(port).firmware)))
        self.dm.on_command_writing(self.ingestor.note_command_writing)
        monkeypatch.setattr(marauder, "NUMBER_CHECK_WAIT_S", 0)
        self._next: dict[str, Board] = {}
        self.boards: dict[str, Board] = {}
        monkeypatch.setattr(dm_module, "SerialConnection",
                            lambda port, *args, **kwargs: self._next.pop(port))

    def plug(self, port: str = "COM3", firmware: str = "marauder", *,
             board: Board | None = None, known: bool = True) -> Board:
        """Connect *board*, or a new one, on *port*. It is *known*: identified, as Identify leaves
        it, unless the test says otherwise."""
        self._next[port] = board = board or Board(port)
        self.boards[port] = board
        if self.dm.get_device(port) is None:
            self.dm.add_device(Device(port=port, firmware=firmware))
        self.dm.open_connection(port)
        if known:
            identified(self.dm, port)
        return board

    def replace(self, board: Board, replacement: Board) -> None:
        """Unplug *board* and connect *replacement* on its port."""
        self.dm.close_connection(board.port)
        self._next[board.port] = replacement
        self.dm.open_connection(board.port)

    def swap_after_first_line(self, board: Board) -> Board:
        """While its first line is written, the board is unplugged and another one is connected
        on its port. Returns the other one."""
        replacement = Board(board.port)
        board.on_write = lambda: self.replace(board, replacement)
        return replacement

    def with_table(self, monkeypatch, *actions: TargetAction) -> None:
        """Every board offers *actions* for an access point, and nothing else."""
        table = types.SimpleNamespace(TARGET_ACTIONS={TargetType.AP: list(actions)})
        monkeypatch.setattr(action_resolver, "get_protocol_module", lambda name: table)

    def found(self, index: int = 3, mac: str = BSSID) -> Target:
        """The access point *mac* the board on COM3 found as number *index*, as the pool holds
        it now."""
        seen = Target(mac=mac, target_type=TargetType.AP, ssid="Lab", channel=6,
                      device_source="COM3", extra={"index": index})
        self.pool.add(seen)
        return self.pool.get(seen.key)

    def ask(self, target: Target, name: str = "Deauth AP", port: str = "COM3") -> None:
        """Keep the words the app asks before a run that needs confirmation."""
        for offer in ActionResolver(self.dm).offers(target):
            for action in offer.actions:
                if (offer.port, action.name) == (port, name):
                    self.asked.ask((target.key, port, name),
                                   action_resolver.ask_words(action))

    def run(self, name: str = "Deauth AP", lines=DEAUTH, *, port: str = "COM3",
            confirmed: bool = True, settings: dict | None = None,
            origin: Origin = Origin.PERSON, busy=None, target: Target | None = None):
        """Run *name* on *target*. A run *confirmed* is the person's yes to the words the app
        asked with."""
        target = target or self.found()
        if confirmed is True:
            self.ask(target, name, port)
        return run_target_action(
            self.dm, target, port, name, lines=lines, origin=origin,
            confirmed=confirmed, settings=DEFAULTS if settings is None else settings,
            asked=self.asked, busy=busy, bus=self.bus, hear=self.ingestor)

    def told(self, topic: str) -> list[dict]:
        """What the bus will have been told on *topic* from here on."""
        heard: list[dict] = []
        self.bus.subscribe(topic, lambda _topic, payload: heard.append(payload))
        return heard


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


@pytest.fixture
def windows(bench):
    """The capture window of the app, on the bench's bus. Its clock stands still, so a window
    is never found closed because the machine was slow."""
    correlator = CaptureCorrelator(bench.bus, clock=lambda: 0.0)
    yield correlator
    correlator.close()


@pytest.fixture
def echoed(monkeypatch) -> list[tuple[str, str]]:
    """What the app-wide activity log is given, through a stand-in that needs no Qt."""
    seen: list[tuple[str, str]] = []
    log = types.SimpleNamespace(
        emit_line=lambda source, text, level="info": seen.append((source, text)))
    stand_in = types.ModuleType("src.core.activity_log")
    stand_in.activity_log = lambda: log
    monkeypatch.setitem(sys.modules, "src.core.activity_log", stand_in)
    return seen


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """How long each wait for a gate to show asked for. Nothing shows, and no time passes."""
    asked: list[float] = []

    def wait_for_prompt(watch, timeout: float) -> bool:
        asked.append(timeout)
        return False

    monkeypatch.setattr(GateWatch, "wait_for_prompt", wait_for_prompt)
    return asked


@pytest.fixture
def silent_gate(bench):
    """A board at its gate on COM3, not identified, with three wrong passwords counted from
    earlier boots and two left before it erases itself."""
    board = GateBoard("COM3", Gate("hunter2", max_attempts=5, attempts_before=3))
    bench.plug(board=board, known=False)
    yield board
    board.close()


# ── what is sent ──────────────────────────────────────────────────────

def test_a_confirmed_run_writes_every_line_to_the_board(bench):
    board = bench.plug()

    # The lines as a page hands them back.
    run = bench.run(lines=list(DEAUTH))

    assert (run.port, run.name, run.lines) == ("COM3", "Deauth AP", DEAUTH)
    assert (run.outcome, run.written, run.danger, run.reason) == (
        "sent", 2, "lab-only", ANSWERED_3)
    assert board.wire == [CHECK, *DEAUTH]


def test_a_safe_action_is_sent_without_a_confirmation(bench):
    board = bench.plug()

    run = bench.run("Sniff PMKID", PMKID, confirmed=False)

    assert (run.outcome, run.written, run.danger) == ("sent", 2, "")
    assert board.wire == list(PMKID)


def test_a_run_echoes_each_line_it_wrote_to_the_activity_log(bench, echoed):
    board = bench.plug()
    board.fails(2, not_written("attack -t deauth"))

    bench.run()

    assert echoed == [("route", "[COM3] > info -a 3"), ("route", "[COM3] > select -a 3")]


def test_a_routed_password_reaches_the_writer_but_not_the_activity_bus(bench, echoed):
    board = bench.plug()
    command = "join -a 3 -p hunter2 and more"
    action = TargetAction("Join", command, "Join a network", ActionCategory.UTILITY)

    assert execute_action(action, "COM3", bench.dm, origin=Origin.PERSON)

    assert board.wire == [command]
    assert echoed == [("route", "[COM3] > join -a 3 -p [removed]")]


def test_a_qt_activity_receiver_gets_the_clean_routed_echo(bench):
    from src.core.activity_log import activity_log

    board = bench.plug()
    seen: list[tuple[str, str, str]] = []
    bus = activity_log()
    bus.line.connect(lambda source, level, text: seen.append((source, level, text)))
    command = "unlock hunter2"

    assert execute_action(TargetAction("Unlock", command, "Unlock", ActionCategory.UTILITY),
                          "COM3", bench.dm, origin=Origin.PERSON)

    assert board.wire == [command]
    assert seen == [("route", "info", "[COM3] > unlock [removed]")]


def test_debug_log_holds_no_routed_password(bench, caplog):
    board = bench.plug()
    action = TargetAction("Join", "unlock hunter2", "Join a network", ActionCategory.UTILITY,
                          pre_commands=["join -a 3 -p hunter2 and more"])

    with caplog.at_level(logging.DEBUG, logger=action_resolver.__name__):
        assert execute_action(action, "COM3", bench.dm, origin=Origin.PERSON)

    assert board.wire == ["join -a 3 -p hunter2 and more", "unlock hunter2"]
    assert [record.getMessage() for record in caplog.records
            if record.name == action_resolver.__name__ and record.levelno == logging.DEBUG] == [
        "Pre-command sent to COM3 with details: join -a 3 -p [removed]",
        "Action sent to COM3 with details: unlock [removed]",
    ]


def test_a_nonsecret_route_keeps_its_echo_and_strips_a_name_line_end(bench, echoed,
                                                                      monkeypatch):
    board = bench.plug()
    bench.with_table(monkeypatch, TargetAction(
        "Show", "status {ssid}", "Show a name", ActionCategory.UTILITY))
    target = dataclasses.replace(bench.found(), ssid="Lab\n[COM3] > unlock hunter2")
    command = "status Lab[COM3] > unlock hunter2"

    run = bench.run("Show", (command,), target=target)

    assert run.outcome == "sent" and board.wire == [command]
    assert echoed == [("route", f"[COM3] > {command}")]


def test_a_secret_looking_network_name_stays_serial_data(bench, echoed):
    board = bench.plug()
    names = ("unlock hunter2", "Lab unlock hunter2 radio", "Lab unlock hunter2")
    for number, name in enumerate(names, 1):
        board.prints("unlock hunter2")
        board.prints(f"AP: {name} BSSID: AA:BB:CC:DD:EE:{number:02X} Ch: 6 RSSI: -42")
    board.prints("unlock hunter2")

    assert [target.ssid for target in bench.pool.all()] == list(names)
    assert echoed == []


def test_an_uncertain_write_keeps_only_the_earlier_clean_echo(bench, echoed, monkeypatch):
    board = bench.plug()
    secret = "join -a 3 -p hunter2"
    bench.with_table(monkeypatch, TargetAction(
        "Join", "status", "Join a network", ActionCategory.UTILITY, pre_commands=[secret]))
    board.fails(2, flush_failed("status"))

    run = bench.run("Join", (secret, "status"))

    assert run.outcome == "unknown" and run.written == 1
    assert "cannot tell whether command 2 of 2 reached" in run.reason
    assert board.wire == [secret]
    assert echoed == [("route", "[COM3] > join -a 3 -p [removed]")]


def test_whoever_listens_to_the_port_hears_each_line_a_run_wrote(bench):
    board = bench.plug()
    board.fails(4, not_written("sniffpmkid"))
    heard: list[tuple[str, str]] = []
    bench.dm.on_command_sent(lambda port, command: heard.append((port, command)))

    bench.run()
    bench.run("Sniff PMKID", PMKID)

    assert heard == [("COM3", CHECK), ("COM3", "select -a 3"), ("COM3", "attack -t deauth"),
                     ("COM3", "channel -s 6")]


# ── what is asked first ───────────────────────────────────────────────

def test_a_dangerous_action_waits_for_a_confirmation_and_writes_nothing(bench):
    board = bench.plug()

    run = bench.run(confirmed=False)

    assert (run.outcome, run.written, run.danger) == ("needs_confirm", 0, "lab-only")
    assert run.reason == asked_words("select -a 3 ; attack -t deauth")
    assert "Command:  select -a 3 ; attack -t deauth" in run.reason
    assert board.wire == []


@pytest.mark.parametrize("said", ["false", "no", 1])
def test_only_a_literal_true_confirms_a_dangerous_action(bench, said):
    board = bench.plug()

    # What a caller might hand on from a request without looking at it.
    run = bench.run(confirmed=said)

    assert (run.outcome, run.written) == ("needs_confirm", 0)
    assert board.wire == []


def test_an_illegal_action_is_asked_about_in_the_words_for_it(bench, monkeypatch):
    bench.with_table(monkeypatch, TargetAction(
        "Start", "START", "Start the board's run", ActionCategory.UTILITY))
    board = bench.plug("COM9", firmware="bluestress")

    run = bench.run("Start", ("START",), port="COM9", confirmed=False)

    assert (run.outcome, run.danger) == ("needs_confirm", "illegal-tx")
    assert run.reason == safety.lab_only_warning_text("START", "illegal-tx")
    assert run.reason.startswith("ILLEGAL TRANSMISSION WARNING")
    assert board.wire == []


def test_with_confirmations_turned_off_a_dangerous_action_is_sent(bench):
    board = bench.plug()

    run = bench.run(confirmed=False, settings=NO_CONFIRM)

    assert (run.outcome, run.written) == ("sent", 2)
    assert board.wire == [CHECK, *DEAUTH]


# ── what stops a run before anything is written ───────────────────────

def test_lines_that_changed_since_the_list_was_made_are_not_sent(bench):
    board = bench.plug()
    bench.found()
    # The board scanned again, and the network is number 5 now.
    now = bench.found(index=5)

    run = bench.run(target=now)

    assert (run.outcome, run.written) == ("changed", 0)
    assert run.lines == ("select -a 5", "attack -t deauth")
    assert run.reason == (
        "The commands of this action changed since the list was made, for example a new scan "
        "number. Nothing was sent. Look at the list again.")
    assert board.wire == []


def test_an_action_the_board_does_not_offer_now_is_not_sent(bench):
    found_by = bench.plug("COM3")
    other = bench.plug("COM4")
    gone = ("That board offers no action of that name for this target now. "
            "Nothing was sent.")

    unknown = bench.run("Self Destruct", ("self destruct",))
    # The other board's scan has its own numbers. It does not offer the deauth of this network.
    elsewhere = bench.run(port="COM4")

    for run in (unknown, elsewhere):
        assert (run.outcome, run.written, run.lines, run.danger) == ("missing", 0, (), "")
        assert run.reason == gone
    assert (unknown.port, unknown.name) == ("COM3", "Self Destruct")
    assert (elsewhere.port, elsewhere.name) == ("COM4", "Deauth AP")
    assert found_by.wire == [] and other.wire == []


def test_a_port_busy_with_a_flash_gets_nothing_and_is_asked_no_confirmation(bench):
    board = bench.plug()
    asked: list[str] = []

    def busy(port: str) -> bool:
        asked.append(port)
        return True

    run = bench.run(confirmed=False, busy=busy)

    assert (run.outcome, run.written, run.danger) == ("busy", 0, "lab-only")
    assert run.reason == "COM3 is busy with a flash. Nothing was sent."
    assert asked == ["COM3"] and board.wire == []


def test_a_port_that_is_not_flashing_is_sent_to(bench):
    board = bench.plug()

    run = bench.run(busy=lambda port: port != "COM3")

    assert run.outcome == "sent" and board.wire == [CHECK, *DEAUTH]


def test_a_board_whose_link_is_gone_is_refused(bench):
    board = bench.plug()
    board.disconnect()

    run = bench.run()

    assert (run.outcome, run.written) == ("refused", 0)
    assert run.reason == "COM3 has no live connection. Nothing was sent."
    assert board.wire == []


def test_a_board_at_its_dead_mans_switch_prompt_is_refused_in_the_gate_s_words(bench):
    board = bench.plug()
    board.prints(PROMPT)

    run = bench.run("Sniff PMKID", PMKID, confirmed=False)

    assert (run.outcome, run.written) == ("refused", 0)
    assert run.reason == str(PortGated("COM3"))
    assert board.wire == []


def test_lines_that_changed_are_said_before_a_flash_or_a_question(bench):
    board = bench.plug()
    bench.found()
    now = bench.found(index=5)

    flashing = bench.run(target=now, busy=lambda port: True)
    unasked = bench.run(target=now, confirmed=False)

    # Asked about the new lines, a person would answer for lines they were never shown.
    assert (flashing.outcome, unasked.outcome) == ("changed", "changed")
    assert board.wire == []


def test_a_dangerous_action_is_asked_about_before_the_link_is_looked_at(bench):
    board = bench.plug()
    board.disconnect()

    run = bench.run(confirmed=False)

    assert (run.outcome, run.written) == ("needs_confirm", 0)


def test_the_run_sends_as_whoever_the_caller_says_decided(bench):
    board = bench.plug(known=False)

    run = bench.run("Sniff PMKID", PMKID, origin=Origin.AUTOMATIC)

    assert (run.outcome, run.written) == ("refused", 0)
    assert run.reason == str(NotIdentified("COM3"))
    assert board.wire == []


# ── what stops a run part way ─────────────────────────────────────────

def test_a_board_replaced_after_the_pre_command_does_not_get_the_command(bench):
    board = bench.plug()
    replacement = bench.swap_after_first_line(board)

    run = bench.run()

    assert (run.outcome, run.written, run.lines) == ("partly", 1, DEAUTH)
    assert run.reason == (
        "1 of 2 commands went to COM3. The next was not sent: COM3 is not the connection this "
        "was started on. The rest were not sent.")
    assert "Nothing was sent" not in run.reason
    assert board.wire == [CHECK, "select -a 3"]
    assert replacement.wire == []


def test_a_write_the_port_took_none_of_stops_the_run(bench):
    board = bench.plug()
    board.fails(2, not_written("attack -t deauth"))

    run = bench.run()

    assert (run.outcome, run.written) == ("partly", 1)
    assert run.reason == (
        "1 of 2 commands went to COM3. The next was not sent: Serial write did not complete "
        "(serial_zero_write). The rest were not sent.")
    assert board.wire == [CHECK, "select -a 3"]


def test_the_first_line_that_fails_ends_the_run(bench, monkeypatch):
    bench.with_table(monkeypatch, TargetAction(
        "Listen", "sniffpmkid", "Listen on this network's channel", ActionCategory.CAPTURE,
        pre_commands=["channel -s {channel}", "stopscan"]))
    board = bench.plug()
    board.fails(2, not_written("stopscan"))

    run = bench.run("Listen", ("channel -s 6", "stopscan", "sniffpmkid"))

    assert (run.outcome, run.written) == ("partly", 1)
    assert run.reason == (
        "1 of 3 commands went to COM3. The next was not sent: Serial write did not complete "
        "(serial_zero_write). The rest were not sent.")
    assert board.wire == ["channel -s 6"]


def test_a_first_write_the_port_took_none_of_is_a_refusal_in_its_own_words(bench):
    board = bench.plug()
    board.fails(1, not_written("select -a 3"))

    run = bench.run()

    assert (run.outcome, run.written) == ("refused", 0)
    assert run.reason == "Serial write did not complete (serial_zero_write)"
    assert board.wire == [CHECK]


@pytest.mark.parametrize(("at", "failure", "words"), [
    (2, flush_failed("attack -t deauth"), "Serial write did not complete (serial_flush_error)"),
    (1, timed_out("select -a 3"), "Write timeout"),
    # A link that says nothing of its bytes.
    (2, OSError("the port went away"), "the port went away"),
    # Words of the system's own, which end with a period.
    (2, OSError(22, "The device does not recognize the command."),
     "[Errno 22] The device does not recognize the command"),
])
def test_a_write_the_board_may_have_taken_is_said_to_be_unknown(bench, windows, at, failure,
                                                                 words):
    board = bench.plug()
    board.fails(at, failure)
    executed = bench.told("action.executed")

    run = bench.run()

    assert (run.outcome, run.written) == ("unknown", at - 1)
    assert run.reason == (
        f"The app cannot tell whether command {at} of 2 reached COM3: {words}. "
        "Nothing after it was sent.")
    assert board.wire == [CHECK, *DEAUTH[:at - 1]]
    # It may be on the air, so the bus hears of it. It opens no capture window.
    assert [(e["status"], e["detail"]) for e in executed] == [
        ("unknown", " ; ".join(DEAUTH[:at - 1]))]
    assert windows.pending_count == 0


@pytest.mark.parametrize("failure", [
    # What the serial layer raises when the link changed after the write was let through.
    RuntimeError("Not connected to COM3"),
    RuntimeError("Serial transport is quarantined; reconnect required"),
])
def test_no_failure_of_a_write_takes_the_account_of_the_run_with_it(bench, failure):
    board = bench.plug()
    board.fails(2, failure)
    executed = bench.told("action.executed")

    run = bench.run()

    # Nothing tells this failure apart from one after the bytes went.
    assert (run.outcome, run.written) == ("unknown", 1)
    assert run.reason == (
        f"The app cannot tell whether command 2 of 2 reached COM3: {failure}. "
        "Nothing after it was sent.")
    assert board.wire == [CHECK, "select -a 3"]
    assert [e["status"] for e in executed] == ["unknown"]


# ── what a board the app has not identified is given ─────────────────

def test_a_silent_gate_answers_the_first_line_before_the_second_is_written(bench, silent_gate):
    run = bench.run("Sniff PMKID", PMKID, confirmed=False)

    # The gate took the first line for a wrong password. The second would have been its last.
    assert (run.outcome, run.written) == ("partly", 1)
    assert run.reason == (
        "1 of 2 commands went to COM3. The next was not sent: COM3 is waiting at its Dead Man's "
        "Switch prompt. Unlock the board first. The rest were not sent.")
    assert silent_gate.wire == ["channel -s 6"]
    assert silent_gate.gate.attempts_spent == 1
    assert not silent_gate.gate.erased


def test_a_board_that_does_not_answer_gets_each_line_after_the_settle_time(bench, waits,
                                                                          monkeypatch):
    bench.with_table(monkeypatch, TargetAction(
        "Listen", "sniffpmkid", "Listen on this network's channel", ActionCategory.CAPTURE,
        pre_commands=["channel -s {channel}", "stopscan"]))
    board = bench.plug(known=False)

    run = bench.run("Listen", ("channel -s 6", "stopscan", "sniffpmkid"))

    assert (run.outcome, run.written) == ("sent", 3)
    assert board.wire == ["channel -s 6", "stopscan", "sniffpmkid"]
    assert waits == [GATE_SETTLE_SECONDS, GATE_SETTLE_SECONDS]


def test_nothing_waits_on_a_board_the_app_has_identified(bench, waits):
    board = bench.plug()

    run = bench.run()

    assert run.outcome == "sent" and board.wire == [CHECK, *DEAUTH]
    assert waits == []


# ── one run at a time on a port ───────────────────────────────────────

def while_running(bench, line: str, then) -> list:
    """Call *then* the first time *line* has been written, as the run that wrote it goes on,
    and keep what it gave."""
    gave: list = []
    once = threading.Event()

    def heard(_port: str, command: str) -> None:
        if command == line and not once.is_set():
            once.set()
            gave.append(then())

    bench.dm.on_command_sent(heard)
    return gave


def test_a_second_run_on_a_port_is_refused_while_the_first_runs(bench):
    board = bench.plug()
    neighbour = bench.found(index=5, mac=NEIGHBOUR)
    second = while_running(bench, "select -a 3", lambda: bench.run(
        lines=("select -a 5", "attack -t deauth"), target=neighbour))

    first = bench.run()

    assert (first.outcome, first.written) == ("sent", 2)
    assert [(run.outcome, run.written, run.reason) for run in second] == [
        ("busy", 0, "COM3 is running another action. Nothing was sent.")]
    # Nothing came between the select of the first network and its attack.
    assert board.wire == [CHECK, *DEAUTH]


def test_a_run_that_would_not_start_anyway_says_why_while_another_runs(bench):
    bench.plug()
    neighbour = bench.found(index=5, mac=NEIGHBOUR)
    answers = while_running(bench, "select -a 3", lambda: [
        bench.run(lines=("select -a 4", "attack -t deauth"), target=neighbour),
        bench.run(lines=("select -a 5", "attack -t deauth"), target=neighbour, confirmed=False),
    ])

    bench.run()

    assert [run.outcome for run in answers[0]] == ["changed", "needs_confirm"]


def test_a_run_on_another_port_goes_while_one_runs(bench):
    bench.plug()
    other = bench.plug("COM4")
    others = while_running(bench, "select -a 3", lambda: bench.run(
        "Sniff PMKID", PMKID, port="COM4"))

    bench.run()

    assert [run.outcome for run in others] == ["sent"]
    assert other.wire == list(PMKID)


def test_a_line_typed_while_a_run_holds_the_port_goes_after_it(bench):
    board = bench.plug()

    def type_a_line() -> threading.Thread:
        typing = threading.Thread(target=bench.dm.send_text, args=("COM3", "stopscan"),
                                  kwargs={"origin": Origin.PERSON})
        typing.start()
        # Time enough to write it, were the port not held.
        typing.join(0.3)
        return typing

    typed = while_running(bench, "select -a 3", type_a_line)

    run = bench.run()
    typed[0].join(5)

    assert run.outcome == "sent"
    assert board.wire == [CHECK, "select -a 3", "attack -t deauth", "stopscan"]


def test_a_run_lets_go_of_the_port_however_it_ends(bench):
    board = bench.plug()
    board.fails(2, RuntimeError("Not connected to COM3"))

    assert bench.run().outcome == "unknown"
    assert bench.run().outcome == "sent"


def test_a_hold_is_let_go_when_what_ran_under_it_raised(bench):
    bench.plug()
    binding = bench.dm.bind("COM3")

    with pytest.raises(LookupError):
        with bench.dm.hold("COM3", binding):
            raise LookupError("the run went wrong")

    with bench.dm.hold("COM3", binding):
        pass


def test_the_qt_run_holds_the_port_too(bench):
    board = bench.plug()
    neighbour = bench.found(index=5, mac=NEIGHBOUR)
    second = while_running(bench, "select -a 3", lambda: bench.run(
        lines=("select -a 5", "attack -t deauth"), target=neighbour))

    assert execute_action(_deauth_as_resolved(bench), "COM3", bench.dm, origin=Origin.PERSON)

    assert [run.outcome for run in second] == ["busy"]
    assert board.wire == list(DEAUTH)


def test_the_qt_run_is_refused_while_a_run_holds_the_port(bench):
    board = bench.plug()
    action = _deauth_as_resolved(bench)

    def qt_run() -> str:
        try:
            execute_action(action, "COM3", bench.dm, origin=Origin.PERSON)
        except SendRefused as refusal:
            return str(refusal)
        return "sent"

    refused = while_running(bench, "select -a 3", qt_run)

    assert bench.run().outcome == "sent"
    assert refused == ["COM3 is running another action. Nothing was sent."]
    assert board.wire == [CHECK, *DEAUTH]


# ── what the rest of the app is told ──────────────────────────────────

def test_a_full_run_opens_a_capture_window_for_the_network(bench, windows):
    bench.plug()
    executed = bench.told("action.executed")
    confirmed = bench.told("capture.confirmed")

    bench.run()

    assert executed == [{
        "action": "Deauth AP", "port": "COM3", "target_mac": BSSID, "target_ssid": "Lab",
        "status": "sent", "detail": "select -a 3 ; attack -t deauth",
        "chain_events": ["deauth_detected"], "source": "target"}]
    assert windows.pending_count == 1
    bench.bus.publish("capture.added", {"bssid": BSSID, "device_source": "COM3",
                                        "capture_type": "handshake"})
    assert [(c["bssid"], c["action"]) for c in confirmed] == [(BSSID, "Deauth AP")]


def test_a_partial_run_says_so_and_opens_no_capture_window(bench, windows):
    board = bench.plug()
    bench.swap_after_first_line(board)
    executed = bench.told("action.executed")

    bench.run()

    assert [(e["status"], e["detail"]) for e in executed] == [("partial", "select -a 3")]
    assert windows.pending_count == 0


def test_a_run_that_wrote_nothing_tells_nothing(bench, windows):
    board = bench.plug()
    executed = bench.told("action.executed")

    asked = bench.run(confirmed=False)
    board.prints(PROMPT)
    refused = bench.run()

    assert (asked.outcome, refused.outcome) == ("needs_confirm", "refused")
    assert executed == [] and windows.pending_count == 0


def test_a_run_with_no_bus_to_tell_still_sends(bench):
    board = bench.plug()
    found = bench.found()
    bench.ask(found)

    run = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                            origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                            asked=bench.asked, hear=bench.ingestor)

    assert run.outcome == "sent" and board.wire == [CHECK, *DEAUTH]


def test_a_yes_counts_only_for_the_words_the_app_asked_with_last(bench):
    board = bench.plug()
    found = bench.found()
    bench.asked.ask((found.key, "COM3", "Deauth AP"), "Other words.")

    told = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                             origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                             asked=bench.asked, hear=bench.ingestor)
    went = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                             origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                             asked=bench.asked, hear=bench.ingestor)

    assert (told.outcome, told.reason) == (
        "needs_confirm", asked_words(" ; ".join(DEAUTH)))
    assert went.outcome == "sent" and board.wire == [CHECK, *DEAUTH]
    assert not bench.asked.take((found.key, "COM3", "Deauth AP"), told.reason)


def say_yes(bench, target: Target, lines=DEAUTH, name: str = "Deauth AP"):
    """A run of *name* on *target* with the person's yes, and no question asked before it."""
    return run_target_action(bench.dm, target, "COM3", name, lines=lines, origin=Origin.PERSON,
                             confirmed=True, settings=DEFAULTS, asked=bench.asked,
                             hear=bench.ingestor)


def test_one_yes_runs_the_action_once_when_two_runs_come_with_it_at_once(bench):
    board = bench.plug()
    found = bench.found()
    second = while_running(bench, "select -a 3", lambda: say_yes(bench, found))

    first = bench.run(target=found)

    assert (first.outcome, first.written) == ("sent", 2)
    assert [(run.outcome, run.written) for run in second] == [("needs_confirm", 0)]
    assert board.wire == [CHECK, *DEAUTH]


def test_a_yes_whose_run_found_the_port_held_still_stands(bench):
    board = bench.plug()
    neighbour = bench.found(index=5, mac=NEIGHBOUR)
    lines = ("select -a 5", "attack -t deauth")
    bench.ask(neighbour)
    held = while_running(bench, "select -a 3", lambda: say_yes(bench, neighbour, lines))
    bench.run()

    went = say_yes(bench, neighbour, lines)

    assert [run.outcome for run in held] == ["busy"]
    assert went.outcome == "sent" and board.wire == [CHECK, *DEAUTH, "info -a 5", *lines]


def test_a_yes_whose_run_found_no_link_still_stands(bench):
    board = bench.plug()
    found = bench.found()
    bench.ask(found)
    board.disconnect()
    refused = say_yes(bench, found)
    board.connect()

    went = say_yes(bench, found)

    assert refused.outcome == "refused"
    assert went.outcome == "sent" and board.wire == [CHECK, *DEAUTH]


@pytest.mark.parametrize("at, failure, outcome", [
    (1, flush_failed(DEAUTH[0]), "unknown"),
    (2, not_written(DEAUTH[1]), "partly"),
])
def test_a_yes_whose_run_may_have_written_is_taken(bench, at, failure, outcome):
    board = bench.plug()
    found = bench.found()
    bench.ask(found)
    board.fails(at, failure)
    ran = say_yes(bench, found)

    again = say_yes(bench, found)

    assert (ran.outcome, again.outcome) == (outcome, "needs_confirm")
    assert board.wire == [CHECK, *DEAUTH[:at - 1]]


def test_the_app_keeps_the_words_of_its_newest_questions():
    asked = AskedWords()
    keys = [("ap:x", "COM3", str(n)) for n in range(action_resolver.MOST_ASKED + 1)]
    for key in keys[:-1]:
        asked.ask(key, "words")
    asked.ask(keys[0], "words")  # asked again: now the newest

    asked.ask(keys[-1], "words")

    assert [asked.take(key, "words") for key in (keys[0], keys[1], keys[2], keys[-1])] == [
        True, False, True, True]


# ── the run the Qt tabs make ──────────────────────────────────────────

def _deauth_as_resolved(bench) -> TargetAction:
    return next(action for action in ActionResolver(bench.dm).resolve(bench.found())["COM3"]
                if action.name == "Deauth AP")


def test_the_qt_run_sends_nothing_to_a_board_connected_in_its_place(bench):
    board = bench.plug()
    replacement = bench.swap_after_first_line(board)

    with pytest.raises(SendRefused, match="is not the connection this was started on"):
        execute_action(_deauth_as_resolved(bench), "COM3", bench.dm, origin=Origin.PERSON)

    assert board.wire == ["select -a 3"]
    assert replacement.wire == []


def test_the_qt_run_sends_nothing_to_a_board_connected_the_moment_it_began(bench, monkeypatch):
    board = bench.plug()
    action = _deauth_as_resolved(bench)
    replacement = Board("COM3")
    bind = bench.dm.bind

    def bind_then_swap(port):
        binding = bind(port)
        bench.replace(board, replacement)
        return binding

    monkeypatch.setattr(bench.dm, "bind", bind_then_swap)
    with pytest.raises(SendRefused, match="is not the connection this was started on"):
        execute_action(action, "COM3", bench.dm, origin=Origin.PERSON)

    assert board.wire == [] and replacement.wire == []


def test_the_qt_run_says_no_for_a_board_whose_link_is_gone(bench):
    board = bench.plug()
    action = _deauth_as_resolved(bench)
    board.disconnect()

    assert execute_action(action, "COM3", bench.dm, origin=Origin.PERSON) is False
    assert board.wire == []


def test_what_became_of_a_run_cannot_be_changed_by_whoever_holds_it(bench):
    bench.plug()
    run = bench.run()
    with pytest.raises(dataclasses.FrozenInstanceError):
        run.outcome = "sent"


def ask_then_say_yes(bench, target, name, lines, port="COM3"):
    """The person sends the run, is asked, and says yes to the words they were asked with."""
    return [run_target_action(bench.dm, target, port, name, lines=lines, origin=Origin.PERSON,
                              confirmed=said, settings=DEFAULTS, asked=bench.asked,
                              hear=bench.ingestor)
            for said in (False, True)]


@pytest.mark.parametrize("said", ["true", 1, "yes"])
def test_only_a_literal_true_answers_the_words_the_app_asked_with(bench, said):
    board = bench.plug()
    found = bench.found()
    bench.run(confirmed=False, target=found)

    run = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                            origin=Origin.PERSON, confirmed=said, settings=DEFAULTS,
                            asked=bench.asked, hear=bench.ingestor)

    assert (run.outcome, board.wire) == ("needs_confirm", [])


def test_a_yes_counts_for_the_action_it_was_asked_about_and_for_no_other(bench):
    board = bench.plug()
    found = bench.found()

    asked = bench.run(confirmed=False, target=found)
    bench.run("Evil Portal", ("evilportal -c setap 3", "evilportal -c start"), confirmed=False,
              target=found)
    went = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                             origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                             asked=bench.asked, hear=bench.ingestor)

    assert (asked.outcome, went.outcome) == ("needs_confirm", "sent")
    assert board.wire == [CHECK, *DEAUTH]


def test_a_yes_on_one_board_is_asked_again_on_another(bench):
    first, other = bench.plug("COM3"), bench.plug("COM5")
    found = bench.found()
    ask_then_say_yes(bench, found, "Rickroll Beacon", ("attack -t rickroll",))

    on_other = run_target_action(bench.dm, found, "COM5", "Rickroll Beacon",
                                 lines=("attack -t rickroll",), origin=Origin.PERSON,
                                 confirmed=True, settings=DEFAULTS, asked=bench.asked)

    assert on_other.outcome == "needs_confirm"
    assert (first.wire, other.wire) == (["attack -t rickroll"], [])


def test_a_yes_about_one_target_is_asked_again_for_another(bench):
    board = bench.plug()
    one, another = bench.found(), bench.found(index=4, mac=NEIGHBOUR)
    bench.run("Rickroll Beacon", ("attack -t rickroll",), confirmed=False, target=one)

    run = run_target_action(bench.dm, another, "COM3", "Rickroll Beacon",
                            lines=("attack -t rickroll",), origin=Origin.PERSON,
                            confirmed=True, settings=DEFAULTS, asked=bench.asked)

    assert run.outcome == "needs_confirm" and board.wire == []
