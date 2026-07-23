"""Captured Biscuit Pro banners identify proprietary firmware on both ESPs. Control uses BLE
GATT only. Neither chip exposes a serial command channel.
"""
from __future__ import annotations

from src.core.device_detect import has_serial_cli, match_firmware

# Verbatim excerpts from the board's boot output.
WROOM_BANNER = (
    "  BISCUIT V1 - WROOM BLE Gateway\r\n  Version: v1.4.16\r\n"
    "[Storage] Device name: Biscuit Pro\r\nUART Bridge initialized\r\n"
    "C5 STATUS: C5 Scanner connected and ready\r\nBLE GATT Server initialized\r\n"
)
C5_BANNER = (
    "  *** NEW FIRMWARE BUILD ***\r\n  Board: Biscuit Pro\r\n  OTA: Biscuit_V1\r\n"
    "Version: v1.4.16\r\nESP-IDF version: v5.5.1-710-g8410210c9a\r\n"
    "  Ready for commands from WROOM\r\n"
)


def test_wroom_banner_detects_biscuit():
    fw, _ver = match_firmware(WROOM_BANNER)
    assert fw == "biscuit"


def test_c5_banner_detects_biscuit():
    fw, _ver = match_firmware(C5_BANNER)
    assert fw == "biscuit"


def test_biscuit_is_not_serial_controllable():
    assert has_serial_cli("biscuit") is False    # BLE-app-driven, no USB CLI
    assert has_serial_cli("marauder") is True     # a real serial CLI
    assert has_serial_cli("lxveos") is True
    assert has_serial_cli(None) is False          # unknown → don't blind-write


def test_biscuit_not_misdetected_as_marauder():
    fw, _ = match_firmware(WROOM_BANNER)
    assert fw != "marauder"


def test_biscuit_driver_type_is_controlmap():
    # The driver type keeps serial probes and multi-wardrive off both chips and informs the
    # network badge.
    from src.protocols import driver_type_for
    assert driver_type_for("biscuit") == "controlmap"
    assert driver_type_for("marauder") == "text-cli"


def test_biscuit_ultra_matched_by_name():
    # Ultra detection relies on its name and shared BLE design (biscuitshop.us). Its boot output
    # remains unverified, so keep serial control disabled.
    fw, _ = match_firmware("  BISCUIT V2 - WROOM BLE Gateway\r\n  Device name: Biscuit Ultra\r\n")
    assert fw == "biscuit"
    assert has_serial_cli("biscuit") is False
