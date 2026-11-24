"""The app writes to a board on its own initiative only after identifying it on this connection.

A board with a Dead Man's Switch gate counts wrong passwords and erases itself after too many. At
its prompt almost any line is a wrong password, and a gate that printed its prompt before the port
opened says nothing. So an open port is unknown until a probe proves what is on it, a person's own
send goes to any port that is not gated, and everything the app sends by itself waits for proof.
"""
from __future__ import annotations

import threading
import time

import pytest

from src.core import device_manager as dm_module
from src.core.cross_comm import RoutingRule
from src.core.cross_comm_hub import CrossCommHub
from src.core.deadman_auth import UNLOCKED
from src.core.device_manager import (
    DeviceManager,
    NotIdentified,
    Origin,
    PortGated,
    PortState,
    SendRefused,
)
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from src.core.node_link import NodeLink
from src.models.device import Device
from src.models.target import Target, TargetType
from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer

PERSON, AUTOMATIC, ON_CONNECT = Origin.PERSON, Origin.AUTOMATIC, Origin.IDENTIFY_ON_CONNECT

PROMPT_LINE = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."
WRONG_LINE = "suicide-gate: wrong. attempts left: 2"
STATUS_JSON = ('SM>{"cmd":"STATUS","provisioned":true,"armed":1,"deadman":0,"max_att":3,'
               '"att_ct":0,"wipe_armed":0,"resume_count":0}')
BOOT_LINE = "rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)"
MARAUDER = {"help": ["ESP32 Marauder v1.9.1", "  scanall", "  sniffpmkid"]}


class Board:
    """A fake serial port. The manager builds it, listens to it, then opens it, as it does a real
    one. ``answers`` maps a written line to what the board prints back at once."""

    def __init__(self, port="COM7", baud=115200, line_ending="\n", *, on_open=(), answers=None,
                 frame=None):
        self.port = port
        self.line_ending = line_ending
        self.is_connected = False
        self.raw = False
        self.wire: list[str] = []
        self.frames: list[bytes] = []
        self.answers = dict(answers or {})
        self.broken = False
        self.on_write = None
        self.hold: threading.Event | None = None
        self.writing = threading.Event()
        self._on_open = list(on_open)
        self._frame = frame
        self._lines: list = []
        self._bytes: list = []
        self._states: list = []

    def on_line(self, cb):
        self._lines.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._lines:
            self._lines.remove(cb)

    def on_bytes(self, cb):
        self._bytes.append(cb)

    def remove_byte_callback(self, cb):
        if cb in self._bytes:
            self._bytes.remove(cb)

    def on_state_change(self, cb):
        self._states.append(cb)

    def remove_state_callback(self, cb):
        if cb in self._states:
            self._states.remove(cb)

    def connect(self):
        self.is_connected = True
        for line in self._on_open:
            self.emit(line)

    def disconnect(self):
        self.is_connected = False

    def emit(self, line):
        for cb in list(self._lines):
            cb(line)

    def relink(self):
        """The serial link dropped and came back on the same connection object."""
        for cb in list(self._states):
            cb("connected")

    def set_dtr(self, value):
        self.dtr = value

    def write(self, text):
        if self.broken:
            raise OSError("the port went away")
        self.writing.set()
        if self.hold is not None:
            self.hold.wait(5)
        self.wire.append(text)
        if self.on_write is not None:
            self.on_write()
        for line in self.answers.get(text, ()):
            self.emit(line)

    def write_bytes(self, payload):
        self.frames.append(bytes(payload))
        if self._frame is not None:
            for cb in list(self._bytes):
                cb(self._frame)


@pytest.fixture
def plug(monkeypatch):
    """Open a fake board through the manager. "Identify boards as soon as they connect" is off
    unless *setting* says otherwise."""
    def plug_(firmware="", manager=None, setting=False, **behaviour):
        board = Board(**behaviour)
        monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: board)
        manager = manager or DeviceManager(identify_on_connect=lambda: setting)
        manager.add_device(Device(port=board.port, firmware=firmware))
        manager.open_connection(board.port)
        return manager, board
    return plug_


def identify(manager, board, origin=PERSON, timeout=0.05):
    return manager.identify(board.port, origin=origin, timeout=timeout, settle=0)


# ── connect listens ───────────────────────────────────────────────────

def test_opening_a_silent_port_writes_nothing_and_leaves_it_unknown(plug):
    manager, board = plug()

    assert manager.listen(board.port, settle=0.05) is PortState.UNKNOWN
    assert board.wire == [] and board.frames == []


def test_a_prompt_inside_the_settle_time_gates_the_port_and_nothing_is_written(plug):
    manager, board = plug()
    threading.Timer(0.1, board.emit, args=(PROMPT_LINE,)).start()

    assert manager.listen(board.port, settle=2.0) is PortState.GATED
    assert board.wire == []
    assert manager.gate(board.port).prompt == PROMPT_LINE


def test_a_port_with_no_live_connection_has_no_state():
    manager = DeviceManager()
    manager.add_device(Device(port="COM7"))
    assert manager.port_state("COM7") is None


# ── identify is an action, and it needs proof ─────────────────────────

def test_identify_proves_a_board_that_answers_as_marauder(plug):
    manager, board = plug(answers=MARAUDER)

    result = identify(manager, board)
    assert board.wire == ["help", "status"]
    assert result.alive and result.identified and not result.gated
    assert result.firmware == "marauder" and "Marauder" in result.banner
    assert manager.port_state(board.port) is PortState.IDENTIFIED
    device = manager.get_device(board.port)
    assert device.firmware == "marauder" and device.health == "alive"


def test_a_gate_that_refuses_help_stops_status_and_is_not_a_banner(plug):
    manager, board = plug(answers={"help": [WRONG_LINE]})

    result = identify(manager, board)
    assert board.wire == ["help"]
    assert manager.port_state(board.port) is PortState.GATED
    assert result.gated and not result.identified and not result.alive
    assert result.banner == "" and result.health == "gated"
    device = manager.get_device(board.port)
    assert device.health == "unknown" and device.fw_banner == "" and device.firmware == ""
    assert manager.gate(board.port).attempts_left == 2


def test_a_board_that_stays_silent_gets_one_line_from_a_probe(plug):
    manager, board = plug()

    result = identify(manager, board)
    assert board.wire == ["help"]
    assert not result.alive and not result.identified
    assert manager.port_state(board.port) is PortState.UNKNOWN
    assert manager.get_device(board.port).health == "no-reply"


@pytest.mark.parametrize("reply", [
    [BOOT_LINE, "ets Jul 29 2019 12:21:46", "entry 0x400805f0"],
    [STATUS_JSON],
    ["help"],
    ["#help", "> status"],
    ["unknown command"],
], ids=["boot-log", "gate-status-json", "echo", "echo-with-prompt-mark", "plain-text"])
def test_an_answer_that_no_firmware_owns_is_alive_and_not_identified(plug, reply):
    manager, board = plug(answers={"help": reply, "status": ["status"]})

    result = identify(manager, board)
    assert result.alive and not result.identified and not result.gated
    assert result.banner == "" and result.firmware == ""
    assert manager.port_state(board.port) is PortState.UNKNOWN
    device = manager.get_device(board.port)
    assert device.health == "alive" and device.fw_banner == "" and device.firmware == ""


def test_a_firmware_chosen_by_hand_does_not_make_a_port_identified(plug):
    manager, board = plug(answers={"help": ["unknown command"]})
    manager.set_firmware(board.port, "marauder", forced=True)
    assert manager.port_state(board.port) is PortState.UNKNOWN

    result = identify(manager, board)
    assert not result.identified
    assert manager.port_state(board.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)


def test_a_hand_chosen_firmware_is_kept_and_must_prove_itself(plug):
    # The board answers as Marauder, and the person said it is a Flipper.
    manager, board = plug(answers=MARAUDER)
    manager.set_firmware(board.port, "flipper", forced=True)

    result = identify(manager, board)
    assert not result.identified
    assert manager.get_device(board.port).firmware == "flipper"
    assert manager.port_state(board.port) is PortState.UNKNOWN


def test_a_firmware_remembered_from_before_gives_way_to_what_the_board_says_now(plug):
    manager, board = plug(firmware="bruce", answers=MARAUDER)

    result = identify(manager, board)
    assert result.identified and result.firmware == "marauder"
    assert manager.get_device(board.port).firmware == "marauder"


def test_identify_refuses_a_gated_port_without_writing(plug):
    manager, board = plug(on_open=[PROMPT_LINE], answers=MARAUDER)

    with pytest.raises(PortGated):
        identify(manager, board)
    assert board.wire == []


def test_a_stale_result_for_a_replaced_connection_changes_nothing(plug, monkeypatch):
    manager, board = plug(answers=MARAUDER)
    board.hold = threading.Event()
    results = []
    probe = threading.Thread(target=lambda: results.append(identify(manager, board)))
    probe.start()
    assert board.writing.wait(5)

    # The port is closed and opened again while the first probe is still writing.
    manager.close_connection(board.port)
    replacement = Board()
    monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: replacement)
    manager.open_connection(replacement.port)
    board.hold.set()
    probe.join(5)

    assert results[0].stale and not results[0].identified
    assert results[0].sent == 1, "the line that was in flight went out, and the result says so"
    assert manager.port_state(replacement.port) is PortState.UNKNOWN
    device = manager.get_device(replacement.port)
    assert device.firmware == "" and device.fw_banner == "" and device.health == "unknown"
    assert replacement.wire == []


# ── every send names who decided it ───────────────────────────────────

def test_a_send_without_an_origin_does_not_run(plug):
    manager, board = plug()

    with pytest.raises(TypeError):
        manager.send_text(board.port, "help")
    with pytest.raises(TypeError):
        manager.send_text(board.port, "help", origin="person")
    with pytest.raises(TypeError):
        manager.identify(board.port, origin=None)
    assert board.wire == []


def test_a_person_s_own_send_goes_to_an_unknown_port(plug):
    manager, board = plug()

    manager.send_text(board.port, "help", origin=PERSON)
    assert board.wire == ["help"]
    assert manager.port_state(board.port) is PortState.UNKNOWN  # an answer to it proves nothing


def test_an_automatic_send_waits_for_proof_and_loses_it_on_reconnect(plug, monkeypatch):
    manager, board = plug(answers=MARAUDER)

    with pytest.raises(NotIdentified) as refusal:
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)
    assert "has not been identified" in str(refusal.value)
    assert board.wire == []

    identify(manager, board)
    manager.send_text(board.port, "scanall", origin=AUTOMATIC)
    assert board.wire == ["help", "status", "scanall"]

    manager.close_connection(board.port)
    again = Board(answers=MARAUDER)
    monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: again)
    manager.open_connection(again.port)
    assert manager.port_state(again.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(again.port, "scanall", origin=AUTOMATIC)
    assert again.wire == []


def test_a_link_that_drops_and_returns_on_the_same_connection_is_unknown_again(plug):
    manager, board = plug(answers=MARAUDER)
    identify(manager, board)
    assert manager.port_state(board.port) is PortState.IDENTIFIED

    board.relink()
    assert manager.port_state(board.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)


def test_a_gate_wins_over_proof_and_an_unlock_leads_back_to_unknown(plug):
    manager, board = plug(answers=MARAUDER)
    identify(manager, board)

    board.emit(PROMPT_LINE)  # the board restarted into its gate
    assert manager.port_state(board.port) is PortState.GATED
    for origin in (PERSON, AUTOMATIC, ON_CONNECT):
        with pytest.raises(PortGated):
            manager.send_text(board.port, "scanall", origin=origin)

    board.answers["unlock hunter2"] = ["ESP32 Marauder v1.9.1"]
    assert manager.unlock_gate(board.port, "hunter2", timeout=1, settle=0.05) == UNLOCKED
    assert manager.port_state(board.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)


def test_a_failed_write_leaves_the_state_as_it_was(plug):
    manager, board = plug(answers=MARAUDER)
    board.broken = True
    with pytest.raises(OSError):
        manager.send_text(board.port, "help", origin=PERSON)
    assert manager.port_state(board.port) is PortState.UNKNOWN

    board.broken = False
    identify(manager, board)
    board.broken = True
    with pytest.raises(OSError):
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)
    assert manager.port_state(board.port) is PortState.IDENTIFIED
    assert manager.gate(board.port) is None


def test_a_prompt_read_while_a_send_waits_for_the_port_refuses_that_send(plug):
    manager, board = plug()
    board.hold = threading.Event()
    outcome: dict = {}

    def send(name, command):
        try:
            manager.send_text(board.port, command, origin=PERSON)
            outcome[name] = "sent"
        except PortGated:
            outcome[name] = "gated"

    first = threading.Thread(target=send, args=("first", "scanall"))
    first.start()
    assert board.writing.wait(5)            # the first write holds the port
    second = threading.Thread(target=send, args=("second", "stopscan"))
    second.start()
    time.sleep(0.1)                         # the second send is waiting for it
    reader = threading.Thread(target=board.emit, args=(PROMPT_LINE,))
    reader.start()                          # the reader thread delivers the prompt
    deadline = time.monotonic() + 5
    while manager.gate(board.port) is None and time.monotonic() < deadline:
        time.sleep(0.01)
    board.hold.set()
    for thread in (first, second, reader):
        thread.join(5)

    assert outcome == {"first": "sent", "second": "gated"}
    assert board.wire == ["scanall"]


def test_feed_returns_only_after_a_write_in_flight_has_finished(plug):
    manager, board = plug()
    board.hold = threading.Event()
    sender = threading.Thread(
        target=lambda: manager.send_text(board.port, "scanall", origin=PERSON))
    sender.start()
    assert board.writing.wait(5)
    fed = threading.Event()
    reader = threading.Thread(target=lambda: (board.emit(PROMPT_LINE), fed.set()))
    reader.start()

    assert not fed.wait(0.2)                # the prompt's delivery waits out the write
    assert manager.port_state(board.port) is PortState.GATED   # and the port is gated already
    board.hold.set()
    assert fed.wait(5)
    sender.join(5)
    reader.join(5)


# ── identify on connect is its own origin, behind one setting ─────────

def test_with_the_setting_off_the_connect_probe_writes_nothing(plug):
    manager, board = plug(answers=MARAUDER, setting=False)

    with pytest.raises(SendRefused) as refusal:
        identify(manager, board, origin=ON_CONNECT)
    assert "turned off in Settings" in str(refusal.value)
    assert board.wire == []
    assert manager.port_state(board.port) is PortState.UNKNOWN


def test_with_the_setting_on_the_connect_probe_identifies_the_board(plug):
    manager, board = plug(answers=MARAUDER, setting=True)

    assert identify(manager, board, origin=ON_CONNECT).identified
    assert board.wire == ["help", "status"]


def test_the_setting_is_not_a_pass_for_other_automatic_traffic(plug):
    manager, board = plug(setting=True)

    with pytest.raises(NotIdentified):
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)
    assert board.wire == []


def test_the_setting_reads_off_unless_it_is_a_literal_true(monkeypatch):
    from src.config import settings as app_settings

    for stored in ({}, {"safety": None}, {"safety": {}}, {"safety": {"identify_on_connect": 1}},
                   {"safety": {"identify_on_connect": "true"}}):
        monkeypatch.setattr(app_settings, "load_settings", lambda stored=stored: stored)
        assert dm_module.identify_on_connect_enabled() is False
    monkeypatch.setattr(
        app_settings, "load_settings", lambda: {"safety": {"identify_on_connect": True}})
    assert dm_module.identify_on_connect_enabled() is True
    assert app_settings.DEFAULTS["safety"]["identify_on_connect"] is False


# ── the stream probe is not a fallback ────────────────────────────────

FROM_RADIO = StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, 0x043AE298)))


def test_the_stream_probe_never_runs_on_a_board_that_did_not_answer_text(plug):
    manager, board = plug(frame=FROM_RADIO)

    result = identify(manager, board)
    assert board.wire == ["help"] and board.frames == []
    assert not result.identified


def test_a_stream_device_is_probed_with_one_frame_and_no_text(plug):
    manager, board = plug(firmware="meshtastic", frame=FROM_RADIO)

    result = identify(manager, board)
    assert board.wire == [] and len(board.frames) == 1
    assert result.identified and result.health == "no-cli"
    assert manager.port_state(board.port) is PortState.IDENTIFIED


def test_a_stream_device_that_does_not_answer_its_frame_is_not_identified(plug):
    manager, board = plug(firmware="meshtastic")

    result = manager.identify(board.port, origin=PERSON, settle=0)
    assert len(board.frames) == 1 and not result.identified
    assert manager.port_state(board.port) is PortState.UNKNOWN


def test_the_stream_backend_starts_only_once_the_port_is_identified(plug):
    manager = DeviceManager(identify_on_connect=lambda: False)
    hub = CrossCommHub(manager)
    manager, board = plug(firmware="meshtastic", manager=manager, frame=FROM_RADIO)
    assert hub.mesh_backend(board.port) is None and board.frames == []

    identify(manager, board)
    assert hub.mesh_backend(board.port) is not None
    assert len(board.frames) == 2          # the probe's request, then the backend's own
    hub.close()


# ── the app's own senders ─────────────────────────────────────────────

def _rule(command="channel {channel}"):
    return RoutingRule(name="r", target_type=TargetType.AP, ssid_pattern="", min_rssi=-90,
                       command_template=command, device_port="COM7", cooldown=0.0, enabled=True)


def _see_ap(hub, mac="AA:BB:CC:DD:EE:FF"):
    hub.pool.add(Target(target_type=TargetType.AP, mac=mac, ssid="lab-ap", channel=6, rssi=-50))


def test_a_routing_rule_sends_nothing_to_an_unknown_port_and_says_why(plug):
    manager = DeviceManager(identify_on_connect=lambda: False)
    hub = CrossCommHub(manager)
    manager, board = plug(manager=manager, answers=MARAUDER)
    refused = []
    hub.bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    hub.router.add_rule(_rule())

    _see_ap(hub)
    assert board.wire == []
    assert len(refused) == 1 and refused[0]["rule"] == "r" and refused[0]["port"] == "COM7"
    assert "has not been identified" in refused[0]["reason"]

    identify(manager, board)
    _see_ap(hub, mac="AA:BB:CC:DD:EE:01")
    assert board.wire == ["help", "status", "channel 6"]
    hub.close()


def _macro():
    return Macro(name="two-steps", steps=[MacroStep("scanall"), MacroStep("stopscan")])


def _play(manager, board, origin):
    ended = []
    MacroRecorder().play(
        _macro(), lambda command: manager.send_text(board.port, command, origin=origin),
        complete_callback=lambda ok, message: ended.append((ok, message)), async_=False)
    return ended


def test_a_macro_the_app_started_is_refused_at_its_first_step_on_an_unknown_port(plug):
    manager, board = plug()

    ended = _play(manager, board, AUTOMATIC)
    assert board.wire == []
    assert ended and ended[0][0] is False and "step 1" in ended[0][1]


def test_a_macro_a_person_started_runs_on_an_unknown_port_and_keeps_going(plug):
    manager, board = plug()

    ended = _play(manager, board, PERSON)
    assert board.wire == ["scanall", "stopscan"]
    assert ended and ended[0][0] is True


# ── a node link answers to its gateway's port ─────────────────────────

def _node(manager, gateway):
    host = NodeLink(gateway, bytes(32), 5)
    manager.attach_connection(Device(port=host.port, firmware="node"), host)
    return host


def _frame_from_node(gateway_port="COM7"):
    """A sealed line as the node on the far side of the gateway would send it."""
    class Loop:
        port = gateway_port
        is_connected = True

        def __init__(self):
            self.lines = []

        def on_line(self, cb):
            pass

        def remove_line_callback(self, cb):
            pass

        def write(self, line):
            self.lines.append(line)

    loop = Loop()
    NodeLink(loop, bytes(32), 5, role="node").write("LXNODE/1 ready")
    return loop.lines[0]


def test_a_node_link_is_unknown_until_it_authenticates_a_frame(plug):
    manager, gateway = plug()
    link = _node(manager, gateway)
    assert manager.port_state(link.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(link.port, "scanap", origin=AUTOMATIC)
    assert gateway.wire == []

    gateway.emit("not a frame")
    assert manager.port_state(link.port) is PortState.UNKNOWN
    gateway.emit(_frame_from_node())
    assert manager.port_state(link.port) is PortState.IDENTIFIED
    manager.send_text(link.port, "scanap", origin=AUTOMATIC)
    assert len(gateway.wire) == 1


def test_a_node_link_s_proof_ends_when_its_gateway_shows_a_gate(plug):
    manager, gateway = plug()
    link = _node(manager, gateway)
    gateway.emit(_frame_from_node())
    assert manager.port_state(link.port) is PortState.IDENTIFIED

    gateway.emit(PROMPT_LINE)
    assert manager.port_state(link.port) is PortState.GATED
    gateway.answers["unlock hunter2"] = ["booting"]
    assert manager.unlock_gate(link.port, "hunter2", timeout=1, settle=0.05) == UNLOCKED
    assert manager.port_state(link.port) is PortState.UNKNOWN   # the old frame proves nothing now


# ── an unlock, a send and a macro stay with the connection they were admitted on ──

def test_a_second_unlock_queued_behind_the_first_types_nothing_into_the_booted_board(plug):
    manager, board = plug(
        on_open=[PROMPT_LINE], answers={"unlock hunter2": ["ESP32 Marauder v1.9.1"]})
    board.hold = threading.Event()
    outcomes = {}

    def unlock(name):
        try:
            outcomes[name] = manager.unlock_gate(board.port, "hunter2", timeout=1, settle=0.05)
        except SendRefused as refusal:
            outcomes[name] = str(refusal)

    first = threading.Thread(target=unlock, args=("first",))
    first.start()
    assert board.writing.wait(5)
    second = threading.Thread(target=unlock, args=("second",))
    second.start()            # passed the manager's check while the port was still gated
    time.sleep(0.1)
    board.hold.set()
    first.join(5)
    second.join(5)

    assert outcomes["first"] == UNLOCKED
    assert "not waiting at a Dead Man's Switch prompt" in outcomes["second"]
    assert board.wire == ["unlock hunter2"]


def test_an_unlock_is_not_written_to_a_connection_that_was_replaced(plug, monkeypatch):
    manager, board = plug(on_open=[PROMPT_LINE])
    wire = manager._wires[board.port]
    outcome = []

    def unlock():
        try:
            outcome.append(manager.unlock_gate(board.port, "hunter2", timeout=0.2, settle=0))
        except SendRefused as refusal:
            outcome.append(refusal)

    replacement = Board(on_open=[PROMPT_LINE])
    with wire.lock:                       # the port is busy, so the unlock waits to write
        waiting = threading.Thread(target=unlock)
        waiting.start()
        time.sleep(0.1)
        manager.close_connection(board.port)
        monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: replacement)
        manager.open_connection(replacement.port)
    waiting.join(5)

    assert isinstance(outcome[0], SendRefused)
    assert board.wire == [] and replacement.wire == []


def test_a_send_admitted_just_before_its_connection_was_replaced_is_not_made(plug, monkeypatch):
    manager, board = plug()
    wire = manager._wires[board.port]
    outcome = []

    def send():
        try:
            manager.send_text(board.port, "scanall", origin=PERSON)
            outcome.append("sent")
        except SendRefused as refusal:
            outcome.append(refusal)

    replacement = Board()
    with wire.lock:                       # the send has found its connection and waits to write
        waiting = threading.Thread(target=send)
        waiting.start()
        time.sleep(0.1)
        manager.close_connection(board.port)
        monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: replacement)
        manager.open_connection(replacement.port)
    waiting.join(5)

    assert isinstance(outcome[0], SendRefused)
    assert board.wire == [] and replacement.wire == []


def test_closing_a_port_waits_for_a_write_in_flight_and_then_lets_none_through(plug):
    manager, board = plug()
    board.hold = threading.Event()
    sender = threading.Thread(
        target=lambda: manager.send_text(board.port, "scanall", origin=PERSON))
    sender.start()
    assert board.writing.wait(5)
    closed = threading.Event()
    closer = threading.Thread(
        target=lambda: (manager.close_connection(board.port), closed.set()))
    closer.start()

    assert not closed.wait(0.2)            # the close waits for the write to finish
    board.hold.set()
    assert closed.wait(5)
    sender.join(5)
    assert board.wire == ["scanall"] and not board.is_connected


def test_a_bound_send_stops_when_its_port_gets_a_new_connection(plug, monkeypatch):
    manager, board = plug()
    bound = manager.bind(board.port)
    manager.send_text(board.port, "help", origin=PERSON, bound=bound)

    manager.close_connection(board.port)
    replacement = Board()
    monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: replacement)
    manager.open_connection(replacement.port)

    with pytest.raises(SendRefused) as refusal:
        manager.send_text(replacement.port, "status", origin=PERSON, bound=bound)
    assert "is not the connection this was started on" in str(refusal.value)
    assert board.wire == ["help"] and replacement.wire == []
    manager.send_text(replacement.port, "status", origin=PERSON)   # a new decision still works
    assert replacement.wire == ["status"]


def test_a_bound_send_stops_when_the_link_dropped_and_came_back(plug):
    manager, board = plug()
    bound = manager.bind(board.port)

    board.relink()
    with pytest.raises(SendRefused):
        manager.send_text(board.port, "status", origin=PERSON, bound=bound)
    assert board.wire == []


def test_a_macro_does_not_follow_its_port_to_a_new_connection(plug, monkeypatch):
    manager, board = plug()
    bound = manager.bind(board.port)
    replacement = Board()
    ended = []

    def step(command):
        manager.send_text(board.port, command, origin=PERSON, bound=bound)
        if command == "scanall":           # the board is swapped between the two steps
            manager.close_connection(board.port)
            monkeypatch.setattr(dm_module, "SerialConnection", lambda *a, **k: replacement)
            manager.open_connection(replacement.port)

    MacroRecorder().play(_macro(), step, async_=False,
                         complete_callback=lambda ok, message: ended.append((ok, message)))
    assert board.wire == ["scanall"] and replacement.wire == []
    assert ended[0][0] is False and "step 2" in ended[0][1]


def test_binding_a_port_with_no_connection_gives_nothing():
    manager = DeviceManager()
    manager.add_device(Device(port="COM7"))
    assert manager.bind("COM7") is None


# ── proof is an answer to a probe that was written ────────────────────

def test_text_the_board_printed_by_itself_does_not_identify_it_when_no_probe_was_written(plug):
    # The setting was on when the probe was admitted and off by the time it went to write.
    reads = iter([True, False])
    board_ref = {}

    def setting():
        allowed = next(reads)
        if not allowed:
            board_ref["board"].emit("ESP32 Marauder v1.9.1")   # the board speaks unasked
        return allowed

    manager = DeviceManager(identify_on_connect=setting)
    manager, board = plug(manager=manager)
    board_ref["board"] = board

    result = identify(manager, board, origin=ON_CONNECT)
    assert board.wire == []
    assert result.sent == 0 and not result.identified and result.firmware == ""
    assert manager.port_state(board.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(board.port, "scanall", origin=AUTOMATIC)


def test_a_probe_result_counts_what_it_wrote(plug):
    manager, board = plug(answers=MARAUDER)
    assert identify(manager, board).sent == 2

    manager, board = plug()
    assert identify(manager, board).sent == 1

    manager, board = plug(answers={"help": [WRONG_LINE]})
    result = identify(manager, board)
    assert result.gated and result.sent == 1


def test_a_probe_of_the_gateway_says_nothing_about_the_node_behind_it(plug):
    manager, gateway = plug(answers=MARAUDER)
    link = _node(manager, gateway)
    identify(manager, gateway)
    assert manager.port_state(gateway.port) is PortState.IDENTIFIED

    assert manager.port_state(link.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(link.port, "scanap", origin=AUTOMATIC)


def test_a_probe_dropped_as_stale_still_says_what_it_wrote(plug):
    # A person picks a firmware for the port while the probe's first line is going out. The
    # probe's answer is dropped, and the line it wrote was still written.
    manager, board = plug(answers=MARAUDER)
    board.on_write = lambda: manager.set_firmware(board.port, "flipper", forced=True)

    result = identify(manager, board)
    assert board.wire[0] == "help"
    assert result is not None and result.stale and result.sent >= 1
    assert not result.identified and not result.alive and result.banner == ""
    assert manager.port_state(board.port) is PortState.UNKNOWN
    assert manager.get_device(board.port).firmware == "flipper"    # the person's choice stands


def test_identify_returns_nothing_only_when_there_was_no_connection_to_write_to():
    manager = DeviceManager()
    manager.add_device(Device(port="COM7"))
    assert manager.identify("COM7", origin=PERSON, settle=0) is None


# ── what arrives while a write waits its turn, and a link that came back ──

def test_a_banner_that_arrives_while_the_probe_waits_to_write_is_not_its_answer(plug):
    manager, board = plug()               # the board answers no command at all
    wire = manager._wires[board.port]
    results = []
    with wire.lock:                       # the port is busy, so the probe's first line waits
        probing = threading.Thread(target=lambda: results.append(identify(manager, board)))
        probing.start()
        time.sleep(0.2)
        board.emit("ESP32 Marauder v1.9.1")   # the board speaks unasked in the meantime
    probing.join(5)

    assert board.wire == ["help"], "a line that drew no answer was followed by another"
    assert results[0].sent == 1 and not results[0].identified
    assert manager.port_state(board.port) is PortState.UNKNOWN


def test_an_unlock_that_waited_through_a_reconnect_is_not_written(plug):
    manager, board = plug(on_open=[PROMPT_LINE])
    wire = manager._wires[board.port]
    outcome = []

    def unlock():
        try:
            outcome.append(manager.unlock_gate(board.port, "hunter2", timeout=0.2, settle=0))
        except SendRefused as refusal:
            outcome.append(refusal)

    with wire.lock:                       # the port is busy, so the unlock waits to write
        waiting = threading.Thread(target=unlock)
        waiting.start()
        time.sleep(0.1)
        board.relink()                    # the link drops and returns on the same connection
    waiting.join(5)

    assert isinstance(outcome[0], SendRefused), outcome
    assert board.wire == [], "the password went to whatever is on the link now"


def test_a_link_change_waits_for_a_write_in_flight_and_ends_the_run_it_belonged_to(plug):
    manager, board = plug()
    bound = manager.bind(board.port)
    board.hold = threading.Event()
    sender = threading.Thread(
        target=lambda: manager.send_text(board.port, "scanall", origin=PERSON, bound=bound))
    sender.start()
    assert board.writing.wait(5)
    relinked = threading.Event()
    changer = threading.Thread(target=lambda: (board.relink(), relinked.set()))
    changer.start()

    assert not relinked.wait(0.2)         # the change is not seen in the middle of a write
    board.hold.set()
    assert relinked.wait(5)
    sender.join(5)
    changer.join(5)
    with pytest.raises(SendRefused):
        manager.send_text(board.port, "stopscan", origin=PERSON, bound=bound)
    assert board.wire == ["scanall"]


def test_an_unlock_that_waited_while_the_gate_lifted_is_not_written(plug):
    # The answer to an earlier unlock, which had timed out, arrives while this one waits for
    # the port. The board has booted, and the password must not be typed into its firmware.
    manager, board = plug(on_open=[PROMPT_LINE])
    wire = manager._wires[board.port]
    outcome = []

    def unlock():
        try:
            outcome.append(manager.unlock_gate(board.port, "hunter2", timeout=0.2, settle=0))
        except SendRefused as refusal:
            outcome.append(refusal)

    with wire.lock:                       # the port is busy, so the unlock waits to write
        waiting = threading.Thread(target=unlock)
        waiting.start()
        time.sleep(0.1)
        board.emit("SM_AUTH_OK")          # the gate lifts in the meantime
    waiting.join(5)

    assert isinstance(outcome[0], SendRefused), outcome
    assert "not waiting at a Dead Man's Switch prompt" in str(outcome[0])
    assert board.wire == []
    assert manager.port_state(board.port) is PortState.UNKNOWN


def test_a_probe_does_not_carry_on_across_a_link_that_came_back(plug):
    manager, board = plug(answers=MARAUDER)
    board.on_write = board.relink          # the link drops and returns as the first line goes out

    result = identify(manager, board)
    assert board.wire == ["help"], "the second probe line went to whatever is on the link now"
    assert result.stale and not result.identified and result.sent == 1
    assert manager.port_state(board.port) is PortState.UNKNOWN
    assert manager.get_device(board.port).firmware == ""


def test_a_link_s_proof_is_void_once_its_gateway_s_link_came_back(plug):
    # Whether or not the link has heard of the change itself yet.
    import types

    manager, gateway = plug()
    link = types.SimpleNamespace(
        port="node:9", gateway_port=gateway.port, is_connected=True, wire=[],
        authenticated_at=time.monotonic())
    link.write = link.wire.append
    time.sleep(0.02)
    manager.attach_connection(Device(port=link.port, firmware="node"), link)
    link.authenticated_at = time.monotonic()
    time.sleep(0.02)
    assert manager.port_state(link.port) is PortState.IDENTIFIED

    time.sleep(0.02)
    gateway.relink()
    assert manager.port_state(link.port) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        manager.send_text(link.port, "scanap", origin=AUTOMATIC)
    assert link.wire == []
