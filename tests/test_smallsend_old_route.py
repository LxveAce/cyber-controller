"""What an observer is given for each kind of line the parsers of Bruce, BlueStress, BlueJammer,
the nRF nullifier and the Flipper read, as the name and the dict it gets. Each list is written
out in full, so a change to what a reader is told shows here as a changed line.
"""
from __future__ import annotations

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol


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


BRUCE = [
    ("#", "status", {"prompt": True}),
    # The app wrote "help" twice and "info" never.
    ("COMMAND: help", "command", {"command": "help", "noted": True}),
    ("# COMMAND: help", "command", {"command": "help", "noted": True, "after_prompt": True}),
    ("COMMAND: info", "command", {"command": "info"}),
    ("# COMMAND: info", "command", {"command": "info", "after_prompt": True}),
    ("[CLI] Result: TRUE", "status", {"success": True, "result": "TRUE"}),
    ("[CLI] Result: FALSE", "status", {"success": False, "result": "FALSE"}),
    ("# [CLI] Result: TRUE", "status",
     {"success": True, "result": "TRUE", "after_prompt": True}),
    ("# [CLI] Result: FALSE", "status",
     {"success": False, "result": "FALSE", "after_prompt": True}),
    ("Bruce v1.17", "info", {"message": "Bruce v1.17"}),
    ("# Bruce v1.17", "info", {"message": "Bruce v1.17", "after_prompt": True}),
    ("#   COMMAND: help", "info", {"message": "  COMMAND: help", "after_prompt": True}),
]

BLUESTRESS = [
    ("[TX] carrier live", "warning", {"tag": "TX", "message": "carrier live", "live": True}),
    ("[tx]", "warning", {"tag": "TX", "live": True}),
    ("[IDLE] boot", "stopped", {"tag": "IDLE", "message": "boot", "live": False}),
    ("[IDLE]", "stopped", {"tag": "IDLE", "live": False}),
    ("[OFF] disarmed", "stopped", {"tag": "OFF", "message": "disarmed", "live": False}),
    ("[ERR] not armed", "status", {"tag": "ERR", "message": "not armed", "ok": False}),
    ("[FAIL] radio 2", "status", {"tag": "FAIL", "message": "radio 2", "ok": False}),
    ("[FAULT]", "status", {"tag": "FAULT", "ok": False}),
    ("[SYS] idle", "info", {"tag": "SYS", "message": "idle"}),
    ("[band] ble-adv 37/38/39", "info", {"tag": "BAND", "message": "ble-adv 37/38/39"}),
    ("[CAL]", "info", {"tag": "CAL"}),
    ("BlueStress ready", "info", {"message": "BlueStress ready"}),
]

BLUEJAMMER = [
    ("[ERROR] nRF24 not found", "status",
     {"tag": "ERROR", "message": "nRF24 not found", "ok": False}),
    ("[fail] radio 1", "status", {"tag": "FAIL", "message": "radio 1", "ok": False}),
    ("[FAULT]", "status", {"tag": "FAULT", "ok": False}),
    ("[MODE] BLE", "info", {"tag": "MODE", "message": "BLE"}),
    ("[NRF24]", "info", {"tag": "NRF24"}),
    ("BlueJammer-V2 by @emensta starting...", "info",
     {"message": "BlueJammer-V2 by @emensta starting..."}),
]

NULLIFIER = [
    ("rst:0x1 (POWERON_RESET),boot:0x13", "info",
     {"message": "rst:0x1 (POWERON_RESET),boot:0x13"}),
    ("[TX] on", "info", {"message": "[TX] on"}),
]

SUBGHZ = "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz"
NFC = "NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF"
RFID = "RFID: Type: EM4100 | Data: 01 02 03 04 05"
IR = "IR: Protocol: NEC | Address: 0x04 | Command: 0x08"
BT = "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55"
POWER = "Power: Battery: 85% | Charging: No | Voltage: 4.1V"
FLIPPER = [
    (SUBGHZ, "info", {"message": SUBGHZ, "looks_like": "subghz"}),
    (NFC, "info", {"message": NFC, "looks_like": "nfc"}),
    (RFID, "info", {"message": RFID, "looks_like": "rfid"}),
    (IR, "info", {"message": IR, "looks_like": "ir"}),
    (BT, "info", {"message": BT, "looks_like": "bt"}),
    (POWER, "info", {"message": POWER, "looks_like": "power"}),
    ("Packets received 3", "info", {"message": "Packets received 3"}),
    # A line that says a command ended is plain text to the parser.
    ("Emulation stopped", "info", {"message": "Emulation stopped"}),
]


@pytest.mark.parametrize("firmware, corpus", [
    ("bruce", BRUCE), ("bluestress", BLUESTRESS), ("bluejammer", BLUEJAMMER),
    ("nrf-bluenullifier2", NULLIFIER), ("flipper", FLIPPER)])
def test_each_kind_of_line_gives_the_same_name_and_dict(firmware, corpus):
    parser, seen, connection = get_protocol(firmware), [], FakeConnection()
    assert parser.protocol_name == firmware
    pool = TargetPool(EventBus())
    ingestor = TargetIngestor(pool)
    if firmware == "bruce":
        parser.note_command("help")
        parser.note_command("help")
    try:
        ingestor.add_event_observer(
            lambda event, port: seen.append((event.event_type, dict(event.data))))
        ingestor.attach(connection, parser)
        for line, _name, _data in corpus:
            for callback in list(connection.callbacks):
                # The reader hands a line over with the spaces the board put round it.
                callback(f" {line} ")
    finally:
        ingestor.close()
    assert seen == [(name, data) for _line, name, data in corpus]
    assert pool.all() == []
