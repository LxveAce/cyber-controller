from __future__ import annotations

from functools import reduce
from operator import xor

from src.core import device_detect


def marked(body: str) -> str:
    return f"@{body}*{reduce(xor, body.encode('ascii'), 0):02X}"


HELLO = marked("H,1,a1b2c3d4e5f6,1.3.0,0.2,8,0,c5-8mb,wifi24+wifi5+ble+espnow,US,4,idle")
ALERT = "ALERT Flipper: Flipper Zero / -61 dBm / name"


def test_only_a_whole_checksummed_line_names_the_node():
    assert device_detect.match_firmware("boot\n" + HELLO + "\n") == (
        "quartermaster-node", "1.3.0")


def test_a_detector_s_lines_are_its_own():
    assert device_detect.match_firmware("BADGE_INFO 2.4.1\n" + ALERT) == (
        "dragon-detector", "2.4.1")
