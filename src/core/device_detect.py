"""Identify USB serial hardware by VID/PID and firmware by text the board has printed.
Enumeration uses pyserial without opening ports or writing to them. Only
``DeviceManager.identify`` asks the board what it runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

try:
    from serial.tools import list_ports
    _HAVE_PYSERIAL = True
except Exception:
    _HAVE_PYSERIAL = False


USB_DEVICE_MAP: Dict[Tuple[int, Optional[int]], str] = {
    # ESP32 and BW16 boards share this CH340 ID. Use the serial banner or the user's firmware
    # choice to distinguish them.
    (0x1A86, 0x7523): "CH340/CH341 USB-Serial (ESP32 classic / Gold / WROOM / BW16 RTL8720DN)",
    # CH340K also appears on newer CYD panels (2.8" 2-USB and Guition) and ESP32 devkits.
    (0x1A86, 0x7522): "CH340K USB-Serial (ESP32 classic / CYD 2-USB / Guition / newer devkit)",
    (0x1A86, 0x55D4): "CH9102 USB-Serial (ESP32-S3 devkit)",
    (0x10C4, 0xEA60): "CP2102 USB-Serial (Heltec LoRa V3 / some ESP32)",
    (0x0403, 0x6001): "FTDI FT232R USB-Serial",
    (0x0403, 0x6015): "FTDI FT231X USB-Serial",
    (0x303A, 0x1001): "ESP32-S2/S3/C5 native USB CDC",
    (0x303A, 0x0002): "ESP32-S2 JTAG",
    (0x303A, 0x8000): "ESP32-S3 USB JTAG/serial debug",
    (0x1D6B, None):   "Linux USB gadget (Orbic RNDIS)",
    (0x18D1, 0xD00D): "Android ADB device (Orbic RC400L)",
    (0x0483, 0x5740): "Flipper Zero USB CDC",
    (0x0483, 0xDF11): "STM32 DFU bootloader (Flipper Zero DFU)",
}

FIRMWARE_SIGNATURES: Dict[str, str] = {
    # Both are whole lines of the board's own, so they are read before the banners below: a
    # detector's alerts name other firmwares. A Quartermaster node's greeting is `@H,1,<id>,
    # <firmware>,...`, and a Dragon Detector prints its banner, `BADGE_INFO <version>` and
    # `ALERT <title>: [<name> / ]<rssi> dBm / <evidence>`.
    "quartermaster-node": r"(?m)^@H,1,[0-9a-f]{12},([^,*\s]+),",
    "dragon-detector": (r"(?m)^BADGE_INFO[ \t]+(\S+)|^DRAGON DETECTOR\b"
                        r"|^ALERT [^:\n]+: (?:.* / )?-?\d{1,3} dBm / "),
    "marauder":   r"(?:ESP32\s*)?Marauder\s+v?([\d.]+)",
    "ghostesp":   r"GhostESP\s+[Vv]?([\w.]+)",
    "bruce":      r"Bruce\s+[Vv]?([\d.]+)",
    "halehound":  r"HaleHound.*?[Vv]?([\d.]+)",
    # A running Meshtastic node may emit only protobuf. The StreamAPI probe in handshake.py
    # identifies it. These text patterns cover boot and debug output, as seen on a Heltec V3.
    "meshtastic": r"Meshtastic\s+[Vv]?([\d.]+)|meshtastic/firmware",
    "esp32-div":  r"ESP32.?DIV\s+[Vv]?([\d.]+)",
    "flipper":    r"Flipper\s+Zero\s+[Vv]?([\d.]+)",
    "evil-portal": r"Evil.?Portal\s+[Vv]?([\d.]+)",
    # Match the Vampire Deauther banner before the generic BW16 signature. Both share the same
    # USB bridge and SDK banner.
    "vampire-deauther": r"Vampire\s+Deauther(?:\s+v?([\d.]+))?",
    # The Realtek SDK banner distinguishes BW16 from ESP32 even without a version.
    "bw16":       r"(?:RTL8720|BW16|AmebaD|rltk_wlan|RTL_HalBleMacInit|hci_read_rom_check)\w*\s*v?([\d.]*)",
    # LxveOS (the LxveAce security-panel firmware): the machine-readable "LXVEOS/1 status …" line or a
    # "LxveOS vX.Y" banner. The protocol's identify() is the primary detector (handshake.detect_firmware);
    # this regex covers the scan_ports / post-probe re-detect fallback that keys off match_firmware.
    "lxveos":     r"LXVEOS/\d|LxveOS(?:\s+v?([\d.]+))?",
    # Biscuit Pro and Ultra use BLE GATT. Neither USB port accepts serial commands. The Pro
    # signature comes from a serial transcript. The Ultra match is by name only and awaits
    # hardware confirmation.
    "biscuit":    r"\bBiscuit\s+(?:Pro|Ultra)\b|BISCUIT\s+V\d|Ready for commands from WROOM",
}

_SIG_COMPILED: Dict[str, re.Pattern] = {
    name: re.compile(pat, re.IGNORECASE) for name, pat in FIRMWARE_SIGNATURES.items()
}

# A read can miss a one-time version banner. Require the full set of help tokens for a name-only
# match.
_COMMAND_FINGERPRINTS: Dict[str, Tuple[str, ...]] = {
    "marauder": ("sniffbeacon", "sniffdeauth", "evilportal", "wardrive"),
    # GhostESP help spells "Ghost ESP" with a space and omits the version.
    "ghostesp": ("ghost esp command categories", "help cast", "help portal"),
}


def _fingerprint_firmware(text: str) -> Optional[str]:
    """Identify firmware by its command set when no version banner matched (returns name only)."""
    low = text.lower()
    for name, tokens in _COMMAND_FINGERPRINTS.items():
        if all(tok in low for tok in tokens):
            return name
    return None

# These boards use USB for boot or debug output only. Never send serial commands to them.
NON_SERIAL_CLI_FIRMWARE: frozenset = frozenset({"biscuit"})


def has_serial_cli(firmware: Optional[str]) -> bool:
    """Whether a firmware is driven by a serial command CLI (Marauder / GhostESP / LxveOS / ...).

    False for a firmware detected as app/BLE-driven with no serial CLI (Biscuit), so callers can gate
    blind command writes. False for None/unknown too — don't blast verbs at something we can't confirm
    speaks a CLI (the user can still force a firmware explicitly). Route to this, not to guesswork."""
    return bool(firmware) and firmware not in NON_SERIAL_CLI_FIRMWARE

_CHIP_PATTERNS: Dict[str, re.Pattern] = {
    "esp32s3": re.compile(r"ESP32-S3", re.IGNORECASE),
    "esp32s2": re.compile(r"ESP32-S2", re.IGNORECASE),
    "esp32c6": re.compile(r"ESP32-C6", re.IGNORECASE),
    "esp32c5": re.compile(r"ESP32-C5", re.IGNORECASE),
    "esp32c3": re.compile(r"ESP32-C3", re.IGNORECASE),
    "esp32h2": re.compile(r"ESP32-H2", re.IGNORECASE),
    # Match Realtek AmebaD before the broader ESP32 pattern.
    "rtl8720": re.compile(r"RTL8720|AmebaD|BW16|rltk_wlan|RTL_HalBleMacInit", re.IGNORECASE),
    # Keep ESP8266 ahead of the broad ESP32 match.
    "esp8266": re.compile(r"ESP8266", re.IGNORECASE),
    "esp32":   re.compile(r"\bESP32\b"),
    "stm32":   re.compile(r"\bSTM32\b", re.IGNORECASE),
}

@dataclass
class DeviceInfo:
    port: str
    vid: Optional[int] = None
    pid: Optional[int] = None
    description: str = ""
    device_type: str = "unknown"
    firmware: Optional[str] = None
    version: Optional[str] = None
    chip: Optional[str] = None
    serial_number: Optional[str] = None


def identify_usb(vid: Optional[int], pid: Optional[int]) -> str:
    if vid is None:
        return "unknown"
    exact = USB_DEVICE_MAP.get((vid, pid))
    if exact:
        return exact
    wildcard = USB_DEVICE_MAP.get((vid, None))
    if wildcard:
        return wildcard
    return f"USB {vid:04X}:{pid:04X}" if pid is not None else f"USB {vid:04X}:????"


def match_firmware(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Match firmware name and version from arbitrary serial output.
    Returns (firmware_name, version) or (None, None)."""
    for name, pat in _SIG_COMPILED.items():
        m = pat.search(text)
        if m:
            ver = m.group(1) if m.lastindex and m.lastindex >= 1 else None
            return name, ver
    return _fingerprint_firmware(text), None


def detect_chip_from_text(text: str) -> Optional[str]:
    for chip, pat in _CHIP_PATTERNS.items():
        if pat.search(text):
            return chip
    return None


def enumerate_ports() -> List[DeviceInfo]:
    """List all serial ports with VID/PID identification (no serial probe)."""
    if not _HAVE_PYSERIAL:
        return []

    devices: List[DeviceInfo] = []
    for p in list_ports.comports():
        vid = p.vid
        pid = p.pid
        dev = DeviceInfo(
            port=p.device,
            vid=vid,
            pid=pid,
            description=p.description or "",
            device_type=identify_usb(vid, pid),
            serial_number=p.serial_number,
        )
        devices.append(dev)
    return devices


