"""The read window can miss Marauder's version banner. These board captures preserve the
command list available in that case.
"""
from __future__ import annotations

from src.core.device_detect import match_firmware

# Captured without the version banner.
MARAUDER_NO_BANNER = """\
#version
> #?
> #help
============ Commands ============
channel [-s <channel>]
settings [-s <setting> enable/disable>]/[-r]
reboot
evilportal [-c start [-w html.html]/sethtml <html.html>]
wardrive
wardrivepoi [label] - Tag a GPS POI during wardrive
sniffbeacon
sniffprobe
sniffdeauth
sniffpmkid [-c <channel>][-d][-l]
stopscan [-f]
attack -t <quiet/csa/sae/beacon [-l/-r/-a]/deauth [-c]/probe/rickroll/badmsg [-c]/sleep [-c]>
"""

# LxveOS capture for comparison.
LXVEOS_HELP = """\
lxveos> help
info
  Show firmware version, board id, chip and UI profile
scan
  Passive Wi-Fi AP scan (listen only, no frames sent)
sniff
  Passive Wi-Fi packet monitor: sniff [seconds] [channel] (listen only)
stations
  Passive client-station scan: stations [seconds] [channel] (listen only)
"""


def test_marauder_identified_by_command_set_without_version_banner():
    fw, ver = match_firmware(MARAUDER_NO_BANNER)
    assert fw == "marauder", "Marauder command list must identify even with no version banner"
    assert ver is None


def test_version_banner_path_still_wins_with_version():
    fw, ver = match_firmware("ESP32 Marauder v4.0.1\n" + MARAUDER_NO_BANNER)
    assert fw == "marauder"
    assert ver == "4.0.1", "the version-banner signature still wins and captures the version"


def test_lxveos_not_false_matched_as_marauder():
    fw, _ = match_firmware(LXVEOS_HELP)
    assert fw == "lxveos", "real LxveOS help must resolve to lxveos, not a Marauder false positive"


def test_unrelated_text_stays_unidentified():
    fw, ver = match_firmware("boot ok\nsome random device banner\n> ")
    assert fw is None and ver is None
