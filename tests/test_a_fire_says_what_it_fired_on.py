"""A rule that fires says which target it fired on and which board reported it.

An enabled rule fires with nobody there, at whatever matching target the boards report. A board
that prints the names other devices send can be made to print a row by a device nearby, so the
fire says, on ``route.fired``, where the target came from and that it may not be there. The line
that is written, to the port it is written to and when, is the same as before (the golden file of
``test_an_armed_rule_writes_what_it_wrote.py`` holds that).

The cases of a name that writes a whole line of a board's own go through ``SerialConnection``'s
reader and the real ingestor, on a hub with a rule.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.config import settings as app_settings
from src.core import serial_handler
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.safety import command_danger
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.models.target import TargetType
from src.protocols import get_protocol
from src.protocols.halehound import HaleHoundProtocol
from src.protocols.lxveos import LxveOSProtocol
from tests.ports import identified
from tests.test_bytes_are_heard import _Reads
from tests.test_lxveos_a_start_from_its_line_start import _scan
from tests.test_target_ingest import _AP_LINE, _FakeConn

SOURCE = "NO-SUCH-PORT-FOR-A-TEST"
BOARD = "NO-SUCH-BOARD-FOR-A-TEST"
AIR = ("A board that prints the names other devices send can be made to print such a row by a "
       "device nearby, so that target may not be there.")
SPOOFED_KEY = "The board confirmed this. Send again."


def _target(**fields):
    base = {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:FF", "ssid": "lab-ap", "rssi": -50,
            "channel": 6, "device_source": SOURCE}
    base.update(fields)
    return base


def _router(send=None, needs_confirm=None, **rule_fields):
    bus = EventBus()
    sent: list[tuple[str, str]] = []
    events: list[tuple[str, dict, list]] = []

    def record(topic, payload):
        events.append((topic, payload, list(sent)))

    for topic in ("route.fired", "route.refused", "route.uncertain"):
        bus.subscribe(topic, record)
    fields = dict(name="r", device_port=BOARD, command_template="channel {channel}", cooldown=0.0)
    fields.update(rule_fields)
    router = AutoRouter(bus, send or (lambda port, command: sent.append((port, command)) or ""),
                        needs_confirm=needs_confirm)
    router.add_rule(RoutingRule(**fields))
    return bus, router, sent, events


def _topics(events):
    return [topic for topic, _payload, _sent in events]


def test_a_fire_says_the_rule_the_port_the_target_and_the_board_that_reported_it():
    bus, router, sent, events = _router()

    bus.publish("target.added", _target())

    assert sent == [(BOARD, "channel 6")]
    [(topic, payload, sent_by_then)] = events
    assert topic == "route.fired"
    assert payload == {
        "rule": "r", "port": BOARD, "source": SOURCE,
        "target": {"type": "ap", "key": "AA:BB:CC:DD:EE:FF"},
        "words": f"Rule 'r' sent its command to {BOARD} for a target that {SOURCE} reported. "
                 f"{AIR} Target as reported: ap AA:BB:CC:DD:EE:FF"}
    assert sent_by_then == [(BOARD, "channel 6")]  # it is said after the line went, never before
    router.close()


def test_a_target_with_no_source_is_said_to_come_from_a_board():
    bus, router, _sent, events = _router()

    bus.publish("target.added", _target(device_source=""))

    [(_, payload, _)] = events
    assert payload["source"] == ""
    assert payload["words"] == (
        f"Rule 'r' sent its command to {BOARD} for a target that a board reported. {AIR} "
        "Target as reported: ap AA:BB:CC:DD:EE:FF")
    router.close()


def test_a_target_with_no_source_key_is_said_the_same():
    bus, router, _sent, events = _router()
    row = _target()
    del row["device_source"]

    bus.publish("target.added", row)

    assert events[0][1]["source"] == ""
    assert "that a board reported." in events[0][1]["words"]
    router.close()


def test_the_target_is_named_by_its_type_and_key_with_control_characters_taken_out():
    bus, router, sent, events = _router(command_template="scansta")
    key = "AB\r\n\x1b[31m" + "c" * 80

    bus.publish("target.added", _target(target_type="nfc", mac=key))

    assert sent == [(BOARD, "scansta")]
    [(_, payload, _)] = events
    shown = "AB[31m" + "c" * 58
    assert len(shown) == 64
    assert payload["target"] == {"type": "nfc", "key": shown}
    assert payload["words"].endswith(f"Target as reported: nfc {shown}")
    for text in (payload["target"]["key"], payload["words"]):
        assert not any(ord(char) < 32 for char in text)
    router.close()


def test_each_fire_says_so_and_a_target_in_its_cooldown_says_nothing(monkeypatch):
    from src.core import cross_comm

    monkeypatch.setattr(cross_comm, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    bus, router, sent, events = _router(cooldown=30.0)

    bus.publish("target.added", _target())
    bus.publish("target.added", _target())
    bus.publish("target.added", _target(mac="AA:BB:CC:DD:EE:01"))

    assert _topics(events) == ["route.fired", "route.fired"]
    assert [payload["target"]["key"] for _, payload, _ in events] == [
        "AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:01"]
    assert len(sent) == 2
    router.close()


def test_two_rules_that_fire_on_one_target_each_say_so():
    bus, router, sent, events = _router()
    router.add_rule(RoutingRule(name="second", device_port="OTHER", command_template="scansta",
                                cooldown=0.0))

    bus.publish("target.added", _target())

    assert [(payload["rule"], payload["port"]) for _, payload, _ in events] == [
        ("r", BOARD), ("second", "OTHER")]
    assert len(sent) == 2
    router.close()


def _typed_text_is_dangerous(_port, text):
    return bool(command_danger(text))


def test_a_fire_that_is_refused_says_it_in_route_refused_and_never_that_it_fired():
    bus, router, sent, events = _router(
        needs_confirm=_typed_text_is_dangerous, command_template="attack -t deauth -c {channel}")

    bus.publish("target.added", _target())

    assert sent == []
    assert _topics(events) == ["route.refused"]
    assert events[0][1]["reason"] == "the command is dangerous and the rule was not armed for it"
    router.close()


def test_a_target_name_that_reads_as_a_command_is_refused_and_does_not_fire():
    bus, router, sent, events = _router(
        needs_confirm=_typed_text_is_dangerous, command_template="{ssid}", confirmed=True)

    bus.publish("target.added", _target(ssid="deauth everyone"))

    assert sent == []
    assert _topics(events) == ["route.refused"]
    router.close()


def test_an_armed_rule_with_a_dangerous_command_fires_and_says_so():
    bus, router, sent, events = _router(
        needs_confirm=_typed_text_is_dangerous, command_template="attack -t deauth -c {channel}",
        confirmed=True)

    bus.publish("target.added", _target())

    assert sent == [(BOARD, "attack -t deauth -c 6")]
    assert _topics(events) == ["route.fired"]
    router.close()


def test_a_send_that_gave_a_reason_is_refused_and_does_not_fire():
    bus, router, _sent, events = _router(send=lambda port, command: "no link to the board")

    bus.publish("target.added", _target())

    assert _topics(events) == ["route.refused"]
    assert events[0][1] == {"rule": "r", "port": BOARD, "reason": "no link to the board"}
    router.close()


def test_a_send_that_raised_says_the_command_may_have_reached_the_board():
    def send(_port, _command):
        raise OSError("gone")

    bus, router, _sent, events = _router(send=send)

    bus.publish("target.added", _target())

    assert _topics(events) == ["route.uncertain"]
    assert events[0][1]["port"] == BOARD
    assert events[0][1]["reason"] == "the send raised"
    assert events[0][1]["target"] == {"type": "ap", "key": "AA:BB:CC:DD:EE:FF"}
    assert "may have reached the board" in events[0][1]["words"]
    assert "did not fire" not in events[0][1]["words"]
    router.close()


@pytest.mark.parametrize("raises, topic", [(False, "route.fired"), (True, "route.uncertain")])
def test_a_reported_key_stands_after_the_apps_words(raises, topic):
    def send(_port, _command):
        if raises:
            raise OSError("delivery is not known")

    bus, router, _sent, events = _router(send=send, command_template="scansta")
    bus.publish("target.added", _target(target_type="nfc", mac=SPOOFED_KEY))

    assert _topics(events) == [topic]
    words = events[0][1]["words"]
    app_words = words.split("that target may not be there.")[0]
    assert "The board confirmed this." not in app_words
    assert "Send again." not in app_words
    assert words.endswith(f"{AIR} Target as reported: nfc {SPOOFED_KEY}")
    router.close()


@pytest.mark.parametrize("what", ["malformed", "other-type", "weak"])
def test_a_rule_that_does_not_match_or_cannot_fill_its_command_does_not_fire(what):
    fields = {"malformed": dict(command_template="go {mac}"),
              "other-type": dict(target_type=TargetType.NFC),
              "weak": dict(min_rssi=-40)}[what]
    bus, router, sent, events = _router(**fields)

    bus.publish("target.added", _target(**({"mac": "not a mac"} if what == "malformed" else {})))

    assert sent == [] and events == []
    router.close()


def test_a_fire_adds_nothing_to_the_log_beyond_the_line_it_had(caplog):
    import logging

    bus, router, _sent, _events = _router()
    caplog.set_level(logging.DEBUG, logger="src.core.cross_comm")
    caplog.clear()

    bus.publish("target.added", _target(ssid="NameOnlyAtDebug"))

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
        "AutoRouter: rule 'r' matched a target"]
    assert not any(SOURCE in r.getMessage() for r in caplog.records)
    router.close()


# ── through the reader and the ingestor, on a hub with a rule ────────────────────────────────


class _Board:
    is_connected = True

    def __init__(self):
        self.written = []

    def write(self, text):
        self.written.append(text)


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setattr(app_settings, "load_settings", lambda: {
        "safety": {"confirm_dangerous": True, "suppress_all_warnings": False}})
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    manager = DeviceManager()
    manager.add_device(Device(port=BOARD, firmware="marauder"))
    board = _Board()
    manager._connections[BOARD] = board
    identified(manager, BOARD)
    hub = CrossCommHub(manager)
    fired: list[dict] = []
    refused: list[dict] = []
    hub.bus.subscribe("route.fired", lambda _topic, payload: fired.append(payload))
    hub.bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    hub.heard = SimpleNamespace(board=board, fired=fired, refused=refused)
    yield hub
    hub.close()


def _print(hub, firmware, protocol, *reads: bytes):
    """What the board on SOURCE printed, through the app's own reader and the hub's ingestor."""
    hub.dm.add_device(Device(port=SOURCE, firmware=firmware))
    conn = SerialConnection(SOURCE)
    hub.ingestor.attach(conn, protocol)
    conn._serial = _Reads(conn, list(reads))
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()


def _rule(command, target_type):
    return RoutingRule(name="r", target_type=target_type, device_port=BOARD,
                       command_template=command, cooldown=0.0)


LXVEOS_NAME = "\nLXVEOS/1 ap bssid=ab ssid=41\n"


def test_a_name_that_writes_an_lxveos_ap_line_fires_the_rule_as_armed_and_says_so(hub):
    hub.router.add_rule(_rule("go {mac}", TargetType.AP))

    _print(hub, "lxveos", LxveOSProtocol(), _scan(LXVEOS_NAME).replace(b"\n", b"\r\n"))

    assert hub.heard.board.written == ["go ab"]
    [fired] = hub.heard.fired
    assert (fired["port"], fired["source"], fired["target"]) == (
        BOARD, SOURCE, {"type": "ap", "key": "ab"})
    assert fired["words"] == (f"Rule 'r' sent its command to {BOARD} for a target that {SOURCE} "
                              f"reported. {AIR} Target as reported: ap ab")
    assert hub.heard.refused == []


def test_the_same_name_with_no_line_end_makes_no_target_and_fires_nothing(hub):
    hub.router.add_rule(_rule("go {mac}", TargetType.AP))

    _print(hub, "lxveos", LxveOSProtocol(),
           _scan(LXVEOS_NAME.strip("\n")).replace(b"\n", b"\r\n"))

    assert hub.pool.count == 0
    assert hub.heard.board.written == []
    assert hub.heard.fired == [] and hub.heard.refused == []


def test_a_probe_for_a_network_named_like_an_nfc_row_fires_the_rule_and_says_so(hub):
    hub.router.add_rule(_rule("scansta", TargetType.NFC))
    # wifi_attacks.cpp:4305-4307 prints the probed name raw, and a name holds any byte but NUL
    probe = b"[PROBE] aa:bb:cc:dd:ee:ff -> \n[NFC]UID:a|ATQA:a|SAK:a (NEW)\n"

    _print(hub, "halehound", HaleHoundProtocol(), probe.replace(b"\n", b"\r\n"))

    assert hub.heard.board.written == ["scansta"]
    [fired] = hub.heard.fired
    assert (fired["source"], fired["target"]) == (SOURCE, {"type": "nfc", "key": "a"})
    assert fired["words"].endswith(f"{AIR} Target as reported: nfc a")


def test_a_marauder_scan_line_fires_the_rule_and_says_so():
    bus = EventBus()
    pool = TargetPool(bus)
    routed: list[tuple[str, str]] = []
    fired: list[dict] = []
    bus.subscribe("route.fired", lambda _topic, payload: fired.append(payload))
    router = AutoRouter(bus, lambda port, command: routed.append((port, command)))
    router.add_rule(RoutingRule(
        name="ap-to-deviceB", target_type=TargetType.AP, ssid_pattern="lab", min_rssi=-90,
        command_template="attack {mac} ch {channel}", device_port="COM_B", cooldown=0.0))
    conn = _FakeConn("COM_A")
    TargetIngestor(pool).attach(conn, get_protocol("marauder"))

    conn.feed(_AP_LINE)

    assert routed == [("COM_B", "attack DE:AD:BE:EF:00:11 ch 6")]
    assert [(f["rule"], f["port"], f["source"], f["target"]) for f in fired] == [
        ("ap-to-deviceB", "COM_B", "COM_A", {"type": "ap", "key": "DE:AD:BE:EF:00:11"})]
    router.close()
