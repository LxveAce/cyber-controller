"""The parsers of Bruce, BlueStress, BlueJammer, the nRF nullifier and the Flipper give frozen
records, and a line longer than a record holds gives none.
"""
from __future__ import annotations

import dataclasses

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.observe.feed import AtClose
from src.core.serial_handler import _CappedLine
from src.core.target_ingest import TargetIngestor
from src.protocols import bluejammer, bluestress, bruce, flipper, get_protocol
from src.protocols.events import BoardSaid, Event, LineKind, Sighting, TextLine

SMALL = ["bruce", "bluestress", "bluejammer", "nrf-bluenullifier2", "flipper"]


class FakeConnection:
    """A connection as far as the ingestor uses one. It opens no port."""

    is_connected = True
    port = "SYNTHETIC_SMALL"

    def __init__(self) -> None:
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)


def through(parser, *lines: str) -> tuple[list[Event], list[tuple]]:
    """What a listener on the feed and what an observer is handed for *lines*."""
    got, seen, connection = [], [], FakeConnection()
    ingestor = TargetIngestor(TargetPool(EventBus()))
    try:
        ingestor.feed.on(lambda event, heard: got.append(event), Event, name="a test's mailbox",
                         queue=256, at_close=AtClose.DROP)
        ingestor.add_event_observer(
            lambda event, port: seen.append((event.event_type, dict(event.data))))
        ingestor.attach(connection, parser)
        for line in lines:
            for callback in list(connection.callbacks):
                callback(line)
        assert ingestor.feed.idle(10.0), "the mailbox never emptied"
    finally:
        ingestor.close()
    return got, seen


def plain(text: str) -> tuple:
    return TextLine, {"text": text, "kind": LineKind.INFO}


def of(module, name: str, **fields) -> tuple:
    return getattr(module, name), fields


SUBGHZ = "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz"
NFC = "NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF"
RFID = "RFID: Type: EM4100 | Data: 01 02 03 04 05"
IR = "IR: Protocol: NEC | Address: 0x04 | Command: 0x08"
BT = "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55"
POWER = "Power: Battery: 85% | Charging: No | Voltage: 4.1V"

# Each line, and the record it gives. The record is named when its case runs, so a class that
# is missing fails its own case.
CASES = [
    ("bruce", "#", lambda: of(bruce, "PromptShown", prompt=True)),
    ("bruce", "COMMAND: help", lambda: of(
        bruce, "CommandEchoed", command="help", noted=True, after_prompt=None)),
    ("bruce", "# COMMAND: help", lambda: of(
        bruce, "CommandEchoed", command="help", noted=True, after_prompt=True)),
    ("bruce", "COMMAND: info", lambda: of(
        bruce, "CommandEchoed", command="info", noted=None, after_prompt=None)),
    ("bruce", "# COMMAND: info", lambda: of(
        bruce, "CommandEchoed", command="info", noted=None, after_prompt=True)),
    ("bruce", "[CLI] Result: TRUE", lambda: of(
        bruce, "CommandEnded", success=True, result="TRUE", after_prompt=None)),
    ("bruce", "# [CLI] Result: FALSE", lambda: of(
        bruce, "CommandEnded", success=False, result="FALSE", after_prompt=True)),
    ("bruce", "Bruce v1.17", lambda: plain("Bruce v1.17")),
    ("bruce", "# Bruce v1.17", lambda: of(
        bruce, "SaidAfterPrompt", message="Bruce v1.17", after_prompt=True)),
    ("bluestress", "[TX] carrier live", lambda: of(
        bluestress, "CarrierLive", tag="TX", message="carrier live", live=True)),
    ("bluestress", "[tx]", lambda: of(
        bluestress, "CarrierLive", tag="TX", message=None, live=True)),
    ("bluestress", "[IDLE] boot", lambda: of(
        bluestress, "CarrierStopped", tag="IDLE", message="boot", live=False)),
    ("bluestress", "[OFF]", lambda: of(
        bluestress, "CarrierStopped", tag="OFF", message=None, live=False)),
    ("bluestress", "[ERR] not armed", lambda: of(
        bluestress, "BlueStressFault", tag="ERR", message="not armed", ok=False)),
    ("bluestress", "[FAIL]", lambda: of(
        bluestress, "BlueStressFault", tag="FAIL", message=None, ok=False)),
    ("bluestress", "[FAULT] radio 2", lambda: of(
        bluestress, "BlueStressFault", tag="FAULT", message="radio 2", ok=False)),
    ("bluestress", "[SYS] idle", lambda: of(
        bluestress, "BlueStressSaid", tag="SYS", message="idle")),
    ("bluestress", "[CAL]", lambda: of(bluestress, "BlueStressSaid", tag="CAL", message=None)),
    ("bluestress", "BlueStress ready", lambda: plain("BlueStress ready")),
    ("bluejammer", "[ERROR] nRF24 not found", lambda: of(
        bluejammer, "BlueJammerFault", tag="ERROR", message="nRF24 not found", ok=False)),
    ("bluejammer", "[FAIL]", lambda: of(
        bluejammer, "BlueJammerFault", tag="FAIL", message=None, ok=False)),
    ("bluejammer", "[FAULT] radio 1", lambda: of(
        bluejammer, "BlueJammerFault", tag="FAULT", message="radio 1", ok=False)),
    ("bluejammer", "[mode] BLE", lambda: of(
        bluejammer, "BlueJammerSaid", tag="MODE", message="BLE")),
    ("bluejammer", "[NRF24]", lambda: of(
        bluejammer, "BlueJammerSaid", tag="NRF24", message=None)),
    ("bluejammer", "BlueJammer-V2 starting", lambda: plain("BlueJammer-V2 starting")),
    ("nrf-bluenullifier2", "rst:0x1 (POWERON_RESET)", lambda: plain("rst:0x1 (POWERON_RESET)")),
    ("nrf-bluenullifier2", "[TX] on", lambda: plain("[TX] on")),
    *(("flipper", line, lambda line=line, name=name: of(
        flipper, "Lookalike", message=line, looks_like=flipper.Format[name]))
      for name, line in [("SUBGHZ", SUBGHZ), ("NFC", NFC), ("RFID", RFID), ("IR", IR),
                         ("BT", BT), ("POWER", POWER)]),
    ("flipper", "Emulation stopped", lambda: plain("Emulation stopped")),
]


@pytest.mark.parametrize("firmware, line, wanted", CASES,
                         ids=[f"{firmware} {line}" for firmware, line, _wanted in CASES])
def test_a_line_gives_its_record_with_these_fields(firmware, line, wanted):
    parser = get_protocol(firmware)
    if firmware == "bruce":
        parser.note_command("help")
    (made,), (_old,) = through(parser, line)
    kind, fields = wanted()
    assert type(made) is kind
    assert {field.name: getattr(made, field.name) for field in dataclasses.fields(made)} == fields
    # Neither a sighting nor what a board says of itself: no lamp and no gate rests on it.
    assert not isinstance(made, (Sighting, BoardSaid))
    # A value left out of the old view is one the line did not give.
    assert set(made.data) == {"message" if name == "text" else name
                              for name, value in fields.items()
                              if value is not None and name != "kind"}


@pytest.mark.parametrize("firmware", SMALL)
def test_a_line_longer_than_a_record_holds_gives_nothing_and_a_short_one_its_text(firmware):
    short = _CappedLine("x" * 80)
    made, seen = through(get_protocol(firmware), _CappedLine("x" * 65_537), short)
    assert made == [TextLine(text="x" * 80, kind=LineKind.INFO)]
    # What the reader marked as cut is copied to plain text.
    assert type(made[0].text) is str
    assert seen == [("info", {"message": "x" * 80})]


@pytest.mark.parametrize("firmware", SMALL)
def test_a_long_line_that_is_mostly_spaces_gives_nothing(firmware):
    # The reader may have cut it, and the spaces it lost do not say so.
    made, seen = through(get_protocol(firmware), _CappedLine("x" + " " * 65_536))
    assert (made, seen) == ([], [])


@pytest.mark.parametrize("firmware", SMALL)
def test_the_longest_line_a_record_holds_is_kept_whole(firmware):
    (made,), _seen = through(get_protocol(firmware), "x" * 65_536)
    assert made.text == "x" * 65_536


@pytest.mark.parametrize("firmware, line", [
    ("bruce", "COMMAND: " + "x" * 65_537), ("bruce", "# " + "x" * 65_537),
    ("bluestress", "[TX] " + "x" * 65_537), ("bluestress", "[OFF] " + "x" * 65_537),
    ("bluestress", "[ERR] " + "x" * 65_537), ("bluestress", "[SYS] " + "x" * 65_537),
    ("bluejammer", "[FAIL] " + "x" * 65_537), ("bluejammer", "[MODE] " + "x" * 65_537),
    ("flipper", NFC + "x" * 65_537)], ids=lambda value: value[:10])
def test_a_tagged_line_past_the_bound_costs_that_line_alone(firmware, line):
    made, _seen = through(get_protocol(firmware), line, "next")
    assert [event.data for event in made] == [{"message": "next"}]
