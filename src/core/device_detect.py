"""
DeviceDetect — automatic device identification for the Universal Flasher.

Enumerates USB serial ports, identifies hardware by VID/PID, and matches firmware
names in text a board has printed. It opens no port and writes to none: a board is
asked what it runs through ``DeviceManager.identify``. Pure Python + pyserial.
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


# ── USB VID/PID → device type ──────────────────────────────────────────── #

USB_DEVICE_MAP: Dict[Tuple[int, Optional[int]], str] = {
    # NOTE: the BW16 / RTL8720DN also ships a CH340, so this VID/PID is AMBIGUOUS —
    # it cannot tell a classic ESP32 from a BW16. Disambiguate by probing the serial
    # banner (see FIRMWARE_SIGNATURES["bw16"]) or let the user pick the firmware.
    (0x1A86, 0x7523): "CH340/CH341 USB-Serial (ESP32 classic / Gold / WROOM / BW16 RTL8720DN)",
    # CH340K (0x7522) — the compact CH340 variant on newer CYD panels (2.8" 2-USB, Guition capacitive)
    # and many recent ESP32 devkits. Without this it fell through to a generic "USB 1A86:7522" and the
    # board wasn't recognized as an ESP32/CYD at all — the first half of the "CYD detect is broken" report.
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

# ── firmware signature patterns ─────────────────────────────────────────── #

FIRMWARE_SIGNATURES: Dict[str, str] = {
    "marauder":   r"(?:ESP32\s*)?Marauder\s+v?([\d.]+)",
    "ghostesp":   r"GhostESP\s+[Vv]?([\w.]+)",
    "bruce":      r"Bruce\s+[Vv]?([\d.]+)",
    "halehound":  r"HaleHound.*?[Vv]?([\d.]+)",
    # Meshtastic's serial banner is protobuf, not a "Meshtastic vX.Y" line — the reliable text tells are the
    # boot line `S:B:<hw>,<ver>,<board>,meshtastic/firmware` and any `meshtastic/firmware` mention (verified
    # against a real Heltec V3). The definitive detector is the StreamAPI probe in handshake.py
    # (a running node has no text marker at all); this regex covers the boot-banner / debug-log fallback.
    "meshtastic": r"Meshtastic\s+[Vv]?([\d.]+)|meshtastic/firmware",
    "esp32-div":  r"ESP32.?DIV\s+[Vv]?([\d.]+)",
    "flipper":    r"Flipper\s+Zero\s+[Vv]?([\d.]+)",
    "evil-portal": r"Evil.?Portal\s+[Vv]?([\d.]+)",
    # Vampire Deauther — the AmebaD / BW16 (RTL8720DN) deauth firmware CC flashes via the rtl8720
    # backend's "Vampire Deauther AmebaD bundle". HIL-grounded on its runtime banner
    # `[Vampire Deauther Ready]` (machine `extra`, COM38). Checked BEFORE the generic
    # "bw16" Realtek-SDK boot banner so a running board is named by its firmware, not the bare chip
    # family (it shares the BW16's CH340 VID/PID, so the app banner is the only reliable tell).
    # The board was unidentified: no signature matched it.
    "vampire-deauther": r"Vampire\s+Deauther(?:\s+v?([\d.]+))?",
    # BW16 / RTL8720DN (AmebaD): the Realtek SDK boot banner is the reliable tell — a
    # CH340 VID/PID alone can't distinguish a BW16 from a classic ESP32 (they share it),
    # so probe the serial banner for these RTL markers. Version is usually absent.
    "bw16":       r"(?:RTL8720|BW16|AmebaD|rltk_wlan|RTL_HalBleMacInit|hci_read_rom_check)\w*\s*v?([\d.]*)",
    # LxveOS (the LxveAce security-panel firmware): the machine-readable "LXVEOS/1 status …" line or a
    # "LxveOS vX.Y" banner. The protocol's identify() is the primary detector (handshake.detect_firmware);
    # this regex covers the scan_ports / post-probe re-detect fallback that keys off match_firmware.
    "lxveos":     r"LXVEOS/\d|LxveOS(?:\s+v?([\d.]+))?",
    # Biscuit family (Pro + Ultra) — a closed dual-ESP appliance (WROOM BLE-gateway + ESP32-C5 scanner,
    # "native 5GHz + WiFi 6, app-controlled"; the Ultra adds SD/battery/range) running its OWN custom
    # firmware, NOT Marauder, driven ONLY over BLE-GATT — NEITHER USB port exposes a serial command CLI.
    # The Pro is HIL-verified from its serial transcript;
    # the Ultra shares the architecture and is matched by name until its own HIL confirms. Detect it so CC
    # names it correctly AND knows never to send it serial verbs (see NON_SERIAL_CLI_FIRMWARE / has_serial_cli).
    "biscuit":    r"\bBiscuit\s+(?:Pro|Ultra)\b|BISCUIT\s+V\d|Ready for commands from WROOM",
}

# compiled once
_SIG_COMPILED: Dict[str, re.Pattern] = {
    name: re.compile(pat, re.IGNORECASE) for name, pat in FIRMWARE_SIGNATURES.items()
}

# Command-set fingerprints — the fallback when a firmware's version banner is NOT in the captured
# read window. Real-HW finding (HIL capture, machine `extra`): three Marauder boards on
# COM34/35/36 emitted the identical Marauder command list, yet only the one that happened to reprint
# its "Marauder vX.Y" banner in the window matched above; the other two came back unidentified. A
# firmware's command SET is a far more stable tell than a one-shot version banner, so fall back to
# it when the version regex misses. Match requires ALL tokens (no version is captured this way).
_COMMAND_FINGERPRINTS: Dict[str, Tuple[str, ...]] = {
    # Marauder's serial command set — these tokens co-occur in no other supported firmware's help,
    # so requiring several together makes a false positive effectively impossible.
    "marauder": ("sniffbeacon", "sniffdeauth", "evilportal", "wardrive"),
    # GhostESP: the version regex (`GhostESP v…`) MISSES the real firmware. HIL capture (COM35,
    # freshly flashed GhostESP): its `help` prints "Ghost ESP Command Categories:" (a SPACE,
    # no version) with a `ghost>` prompt, so nothing matched → unidentified. These help tokens co-occur
    # only in GhostESP (its YouTube-`cast` + Evil-`portal` categories under that header).
    "ghostesp": ("ghost esp command categories", "help cast", "help portal"),
}


def _fingerprint_firmware(text: str) -> Optional[str]:
    """Identify firmware by its command set when no version banner matched (returns name only)."""
    low = text.lower()
    for name, tokens in _COMMAND_FINGERPRINTS.items():
        if all(tok in low for tok in tokens):
            return name
    return None

# Detected firmwares that expose NO serial command CLI — they run, but are driven over another transport
# (BLE / the app), so their USB is a boot/debug console only. CC must DETECT + label them, but NEVER send
# them serial verbs: a blind write no-ops silently and looks exactly like a dead control (the Biscuit bug).
# Grounded in the HIL transcript, not an assumption.
NON_SERIAL_CLI_FIRMWARE: frozenset = frozenset({"biscuit"})


def has_serial_cli(firmware: Optional[str]) -> bool:
    """Whether a firmware is driven by a serial command CLI (Marauder / GhostESP / LxveOS / ...).

    False for a firmware detected as app/BLE-driven with no serial CLI (Biscuit), so callers can gate
    blind command writes. False for None/unknown too — don't blast verbs at something we can't confirm
    speaks a CLI (the user can still force a firmware explicitly). Route to this, not to guesswork."""
    return bool(firmware) and firmware not in NON_SERIAL_CLI_FIRMWARE

# chip identification from boot output
_CHIP_PATTERNS: Dict[str, re.Pattern] = {
    "esp32s3": re.compile(r"ESP32-S3", re.IGNORECASE),
    "esp32s2": re.compile(r"ESP32-S2", re.IGNORECASE),
    "esp32c6": re.compile(r"ESP32-C6", re.IGNORECASE),
    "esp32c5": re.compile(r"ESP32-C5", re.IGNORECASE),
    "esp32c3": re.compile(r"ESP32-C3", re.IGNORECASE),
    "esp32h2": re.compile(r"ESP32-H2", re.IGNORECASE),
    # RTL8720DN / BW16 (Realtek AmebaD) — before the broad esp32 match.
    "rtl8720": re.compile(r"RTL8720|AmebaD|BW16|rltk_wlan|RTL_HalBleMacInit", re.IGNORECASE),
    # esp8266 — before the broad esp32 match (distinct chip; the bare \bESP32\b must not shadow it).
    "esp8266": re.compile(r"ESP8266", re.IGNORECASE),
    "esp32":   re.compile(r"\bESP32\b"),
    "stm32":   re.compile(r"\bSTM32\b", re.IGNORECASE),
}

# ── DeviceInfo ──────────────────────────────────────────────────────────── #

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


# ── VID/PID lookup ──────────────────────────────────────────────────────── #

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


# ── firmware detection from serial text ─────────────────────────────────── #

def match_firmware(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Match firmware name and version from arbitrary serial output.
    Returns (firmware_name, version) or (None, None)."""
    for name, pat in _SIG_COMPILED.items():
        m = pat.search(text)
        if m:
            ver = m.group(1) if m.lastindex and m.lastindex >= 1 else None
            return name, ver
    # No version-banner signature matched — fall back to the command-set fingerprint (name only).
    return _fingerprint_firmware(text), None


def detect_chip_from_text(text: str) -> Optional[str]:
    for chip, pat in _CHIP_PATTERNS.items():
        if pat.search(text):
            return chip
    return None


# ── port scanner ────────────────────────────────────────────────────────── #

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


