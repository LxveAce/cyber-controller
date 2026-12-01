"""These lines came from an ESP32-D0WD-V3 on COM23 running LxveOS 0.1.0-m0 (5b1ced9,
bare_esp32_headless). Replaying recorded output catches differences between firmware and the
synthetic bridge fixtures.
"""
from __future__ import annotations

from types import SimpleNamespace

from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

_BOOT_BANNER = "I (653) lxveos: LxveOS 0.1.0-m0 — by LxveLabs, built by LxveAce"
_BOOT_BOARD = "I (666) lxveos_board: board 'bare_esp32_headless' (chip esp32, ui 'headless')"
_BOOT_READY = "I (685) lxveos_cli: LxveOS ready on 'bare_esp32_headless' (ui: headless, boot #2)."
_BOOT_IDF = "I (27) boot: ESP-IDF v6.0.2 2nd stage bootloader"

# The onboarding reply is prose.
_AGREE_REPLY = "Acknowledged. Authorized, lawful security research & education only. Commands unlocked."  # noqa: E501

_STATUS = (
    "LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
    "panel=none caps=0x007 ops=17/7/12 heap=157244 arm=safe tx=1"
)
_INFO = [
    "fw    : LxveOS 0.1.0-m0", "board : bare_esp32_headless", "chip  : esp32", "ui    : headless",
]
_PROMPT = "lxveos>"

_FEATURES = [
    "LxveOS operation catalog (CI-green, not yet hardware-validated; attack ops are arm-gated, lab-only)",  # noqa: E501
    "  [ready      ] recon    std        wifi_ap_scan   Wi-Fi AP scan          (wifi, ~Marauder)",
    "  [ready      ] recon    std        airspace_summary Airspace occupancy summary (wifi, ~custom)",  # noqa: E501
    "  [ready      ] attack   offensive  evil_portal    Evil-portal captive portal (wifi, ~Marauder)",  # noqa: E501
    "  [planned    ] attack   restricted deauth_burst   Deauth/disassoc burst  (wifi, ~Marauder)",
]


def test_identify_matches_real_lxveos_lines_and_rejects_idf_noise():
    p = LxveOSProtocol()
    # Auto-detect keys on whole lines of LxveOS's own: the boot banner and ready line, the LXVEOS/
    # status line and the linenoise prompt. The `info` fw line is not one: identify never asks
    # `info`, and a name can hold the word.
    for line in (_BOOT_BANNER, _BOOT_READY, _STATUS, _PROMPT):
        assert p.identify(line) is True, f"should identify as LxveOS: {line!r}"
    assert p.identify(_INFO[0]) is False
    assert p.identify(_BOOT_IDF) is False
    # A component tag alone cannot identify the firmware.
    assert p.identify(_BOOT_BOARD) is False


def test_real_status_line_types_live_values():
    ev = LxveOSProtocol().parse_line(_STATUS)
    assert ev is not None and ev.event_type == "device_info"
    d = ev.data
    assert d["board"] == "bare_esp32_headless" and d["chip"] == "esp32" and d["ui"] == "headless"
    assert d["fw"] == "0.1.0-m0"
    assert d["caps"] == 0x007 and d["caps_tokens"] == ["wifi", "ble", "bt_classic"]
    assert d["ops"] == {"ready": 17, "planned": 7, "attachable_unavailable": 12}
    assert d["heap"] == 157244
    assert d["arm"] == "safe" and d["tx"] is True


def test_real_info_block_accumulates_to_identity():
    p = LxveOSProtocol()
    for line in _INFO[:-1]:
        assert p.parse_line(line) is None
    ev = p.parse_line(_INFO[-1])
    assert ev is not None and ev.event_type == "device_info"
    assert ev.data["board"] == "bare_esp32_headless" and ev.data["fw"] == "0.1.0-m0"


def test_agree_and_features_lines_are_benign_info_not_events():
    # The catalog and onboarding reply must never count as structured events.
    p = LxveOSProtocol()
    for line in [_AGREE_REPLY, *_FEATURES]:
        ev = p.parse_line(line)
        if ev is not None:
            assert ev.event_type in ("info", "status"), f"{line!r} -> {ev.event_type}"


class _FakeConn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def feed(self, line: str) -> None:
        for cb in list(self._cbs):
            cb(line)


class _FakeDM:
    def __init__(self, devices: dict) -> None:
        self._devices = devices

    def get_device(self, port: str):
        return self._devices.get(port)


class _NullPool:
    def __init__(self) -> None:
        self.added: list = []

    def add(self, target) -> None:
        self.added.append(target)


def test_real_boot_to_arm_session_drives_device_state(monkeypatch):
    """Only a reply to a command the app sent can relax the gate."""
    from src.core.target_ingest import TargetIngestor
    from src.models.device import Device

    monkeypatch.setattr(lxveos, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(lxveos, "QUIET_S", 0.0)
    asked = {"LXVEOS/1 arm state=pending token=428913 window=30": "arm",
             "LXVEOS/1 arm state=armed": "arm 428913", "LXVEOS/1 arm state=safe": "disarm"}

    session = [
        _BOOT_IDF, _BOOT_BANNER, _BOOT_BOARD, _BOOT_READY,
        _AGREE_REPLY, _PROMPT,
        _STATUS,
        *_INFO,
        *_FEATURES,
        "LXVEOS/1 arm state=pending token=428913 window=30",
        "LXVEOS/1 arm state=armed",
        "LXVEOS/1 arm state=safe",
    ]
    dev = Device(port="COM23", firmware="lxveos")
    ingest = TargetIngestor(pool=_NullPool(), devices=_FakeDM({"COM23": dev}))
    conn = _FakeConn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    for ln in session:
        if ln in asked:
            ingest.note_command_writing("COM23", asked[ln])
        conn.feed(ln)

    assert dev.runtime_capabilities == frozenset({"wifi", "ble", "bt_classic"})
    assert dev.telemetry["board"] == "bare_esp32_headless"
    assert dev.telemetry["heap"] == 157244
    assert dev.telemetry["ops"] == {"ready": 17, "planned": 7, "attachable_unavailable": 12}
    assert dev.arm_state == "safe"
