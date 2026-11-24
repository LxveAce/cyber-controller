"""Only Flock-You's JSON output escapes names. A raw name can forge a line in the
human-readable output, so that text is display only. Fixtures follow dualPrintf,
emitDetectionJSON and macToStr with the reader's CR/LF splitting.
"""
from __future__ import annotations

import re

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.protocols.flock_you import FlockYouProtocol

MAC = "aa:bb:cc:11:22:33"


def _json_escape(name: str) -> str:
    """The name as the firmware's jsonEscape writes it."""
    out = []
    for ch in name:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def _ssid_hit(ssid: str, mac: str = MAC) -> str:
    """What Flock-You prints for a network whose name holds one of its keywords: the human line,
    then the JSON line."""
    return (
        f'[flockyou] DETECT-SSID type=probe_req mac={mac} ssid="{ssid}" rssi=-61 ch=6 count=1\n'
        '{"event":"detection","detection_method":"wifi_ssid","detection_tier":0,'
        f'"protocol":"wifi_2_4ghz","mac_address":"{mac}","oui":"{mac[:8]}",'
        f'"device_name":"","rssi":-61,"channel":6,"frequency":2437,'
        f'"ssid":"{_json_escape(ssid)}"}}\n')


def _as_the_reader_cuts(printed: str) -> list[str]:
    return [part for part in re.split(r"[\r\n]+", printed) if part]


class Board:
    port = "COM9"

    def on_line(self, callback):
        self.feed = callback


def test_a_detection_is_one_camera_and_its_human_line_is_shown():
    human, json_line = _as_the_reader_cuts(_ssid_hit("Flock-a1b2c3"))
    proto = FlockYouProtocol()

    shown = proto.parse_line(human)
    found = proto.parse_line(json_line)

    assert shown.event_type == "info"
    assert shown.data["message"] == (
        'DETECT-SSID type=probe_req mac=aa:bb:cc:11:22:33 ssid="Flock-a1b2c3" '
                "rssi=-61 ch=6 count=1")
    assert (found.event_type, found.data["mac"], found.data["ssid"]) == (
        "alpr_found", MAC, "Flock-a1b2c3")

    hub = CrossCommHub(DeviceManager())
    board = Board()
    hub.ingestor.attach(board, FlockYouProtocol())
    for line in (human, json_line):
        board.feed(line)
    assert [(t.target_type.value, t.mac) for t in hub.pool.all()] == [("alpr", MAC)]
