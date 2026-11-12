"""The handshake probe: ask an open board what it runs.

The pure helpers are tested against canned help dumps (no hardware). probe_device is tested with a
synchronous fake connection. Whether real firmware answers as its source reads is a bench question.
"""
from __future__ import annotations

import pytest

from src.core.device_manager import DeviceManager, Origin
from src.core.handshake import (
    detect_firmware,
    firmware_proof,
    learn_vocabulary,
    probe_commands_for,
    probe_device,
)
from src.models.device import Device, Protocol
from src.protocols import PROTOCOLS

# A representative Marauder `help` reply (banner line + a few real commands).
MARAUDER_HELP = [
    "ESP32 Marauder v1.9.1",
    "  scanall",
    "  stopscan",
    "  sniffpmkid",
    "  list -a",
    "  attack -t deauth",
]


class _FakeConn:
    """Synchronous fake: firing on write means probe_device sees the reply immediately (no real waiting)."""

    def __init__(self, reply_lines=(), connected: bool = True) -> None:
        self.is_connected = connected
        self.writes: list[str] = []
        self._cbs: list = []
        self._reply = list(reply_lines)

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def remove_line_callback(self, cb) -> None:
        try:
            self._cbs.remove(cb)
        except ValueError:
            pass

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)
        for ln in self._reply:
            for cb in list(self._cbs):
                cb(ln)


def _run(put):
    """An admission wrapper that lets every write through."""
    return put()


# ── pure: firmware_proof ───────────────────────────────────────────────

def test_proof_is_the_line_the_firmware_s_own_protocol_claims():
    firmware, banner = firmware_proof(MARAUDER_HELP, Device(port="C", firmware="marauder"))
    assert firmware == "marauder"
    assert "Marauder" in banner  # the identify()-matched line, not a random one


def test_text_no_firmware_owns_is_not_proof():
    # The old probe called any line "alive" and showed the first one as the firmware banner.
    assert firmware_proof(["> ready", "ok"], Device(port="C", firmware="generic")) == ("", "")
    assert firmware_proof(["> ready", "ok"], Device(port="C")) == ("", "")


def test_silence_is_not_proof():
    assert firmware_proof(["", "   ", "\n"], Device(port="C", firmware="marauder")) == ("", "")


def test_an_echo_of_the_probe_is_not_proof():
    # "scanall" names Marauder when the board prints it, not when the board repeats what it
    # was sent.
    device = Device(port="C")
    assert firmware_proof(["scanall"], device)[0] == "marauder"
    echoes = ["scanall", "#scanall", "> scanall"]
    assert firmware_proof(echoes, device, sent=["scanall"]) == ("", "")


def test_a_hand_picked_firmware_is_the_only_one_asked():
    device = Device(port="C", firmware="flipper", firmware_forced=True)
    assert firmware_proof(MARAUDER_HELP, device) == ("", "")
    device = Device(port="C", firmware="marauder", firmware_forced=True)
    assert firmware_proof(MARAUDER_HELP, device)[0] == "marauder"


def test_a_remembered_firmware_gives_way_to_what_the_board_prints():
    assert firmware_proof(MARAUDER_HELP, Device(port="C", firmware="bruce"))[0] == "marauder"


# What a Dead Man's Switch gate prints (deadmans-switch firmware/bootgate/GateInput_serial.cpp),
# what an ESP32 prints as it boots, and the probe's own commands coming back.
GATE_LINES = [
    "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase.",
    "suicide-gate: wrong. attempts left: 2",
    "suicide-gate: locked for 3s.",
    'SM>{"cmd":"STATUS","provisioned":true,"armed":1,"deadman":0,"max_att":3,"att_ct":0,'
    '"wipe_armed":0,"resume_count":0}',
    'SM>{"cmd":"INFO","fw_version":"1.0.0","arm_pin":0,"arm_level":0,"arm_pull":1,"brick":0}',
]
BOOT_LINES = [
    "ets Jul 29 2019 12:21:46",
    "rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)",
    "configsip: 0, SPIWP:0xee",
    "clk_drv:0x00,q_drv:0x00,d_drv:0x00,cs0_drv:0x00,hd_drv:0x00,wp_drv:0x00",
    "mode:DIO, clock div:1",
    "load:0x3fff0030,len:1184",
    "entry 0x400805f0",
]
ECHO_LINES = ["help", "status"]


@pytest.mark.parametrize("line", GATE_LINES + BOOT_LINES + ECHO_LINES)
def test_no_firmware_claims_a_gate_line_a_boot_line_or_the_probe_s_own_words(line):
    # Identification decides whether the app may write to a board by itself. A protocol that
    # claimed one of these lines would make a board waiting at its gate look identified.
    claimed = [name for name, proto in PROTOCOLS.items() if proto().identify(line)]
    assert claimed == []
    assert firmware_proof([line], Device(port="C")) == ("", "")


# ── pure: learn_vocabulary (drift detection) ───────────────────────────

def test_learn_vocabulary_detects_live_commands():
    vocab = learn_vocabulary(MARAUDER_HELP, Device(port="C", firmware="marauder"))
    assert "scanall" in vocab and "sniffpmkid" in vocab
    # 'scanap' is the OLD token — not advertised here and not even a known Marauder command, so never learned.
    assert "scanap" not in vocab


def test_learn_vocabulary_empty_for_unknown_firmware():
    assert learn_vocabulary(MARAUDER_HELP, Device(port="C", firmware="")) == frozenset()


# ── probe command selection respects driver_type ───────────────────────

def test_probe_commands_only_for_text_cli():
    # "help" and "status": LxveOS answers `status` with its LXVEOS/1 identity line. Other
    # firmwares ignore an unknown token harmlessly. Stream and controlmap firmwares get no text
    # probe: they have no text CLI to answer it.
    assert probe_commands_for(Device(port="C", firmware="marauder")) == ["help", "status"]
    assert probe_commands_for(Device(port="C", firmware="meshtastic")) == []   # stream
    assert probe_commands_for(Device(port="C", firmware="bluejammer")) == []   # controlmap


# ── probe_device orchestration ─────────────────────────────────────────

def test_probe_device_alive_sets_health_and_banner():
    dev = Device(port="C_M", firmware="marauder")
    conn = _FakeConn(MARAUDER_HELP)
    res = probe_device(conn, dev, admitted=_run)
    assert res.health == "alive" and res.alive and res.identified
    assert dev.health == "alive"
    assert "Marauder" in dev.fw_banner
    assert "scanall" in res.live_commands
    assert conn.writes == ["help", "status"]


def test_probe_device_no_reply_when_silent():
    dev = Device(port="C_S", firmware="marauder")
    conn = _FakeConn(reply_lines=())  # opens fine but answers nothing
    res = probe_device(conn, dev, admitted=_run, timeout=0.05)
    assert res.health == "no-reply" and not res.alive and not res.identified
    assert dev.health == "no-reply"
    assert conn.writes == ["help"]  # nothing follows a line that drew no answer


def test_probe_device_alive_is_not_identified():
    dev = Device(port="C_A")
    res = probe_device(_FakeConn(["unknown command"]), dev, admitted=_run)
    assert res.alive and not res.identified
    assert dev.health == "alive" and dev.fw_banner == "" and dev.firmware == ""


def test_probe_device_writes_no_text_to_a_stream_device():
    dev = Device(port="C_MESH", firmware="meshtastic")
    conn = _FakeConn(MARAUDER_HELP)  # even if it would answer, a protobuf stream gets no text
    res = probe_device(conn, dev, admitted=_run)
    assert not res.identified
    assert conn.writes == []


def test_probe_device_no_cli_for_controlmap_without_writing():
    dev = Device(port="C_BJ", firmware="bluejammer")
    conn = _FakeConn(MARAUDER_HELP)
    res = probe_device(conn, dev, admitted=_run)
    assert res.health == "no-cli" and not res.identified
    assert dev.health == "no-cli"
    assert conn.writes == []  # nothing written to a node with no serial command channel


# ── firmware autodetect (1.4) ──────────────────────────────────────────

GHOST_HELP = ["GhostESP v1.0.0", "  scanwifi", "  stopscan", "  help"]


def test_detect_firmware_from_banner():
    assert detect_firmware(MARAUDER_HELP) == "marauder"
    assert detect_firmware(GHOST_HELP) == "ghost-esp"


def test_detect_firmware_none_on_unrecognized():
    assert detect_firmware(["> ready", "unknown board", "ok"]) is None
    assert detect_firmware([]) is None


def test_probe_sets_firmware_on_unknown_device():
    # An unknown board (no firmware; USB VID only) that prints a Marauder banner should be identified.
    dev = Device(port="C_U", firmware="")
    probe_device(_FakeConn(MARAUDER_HELP), dev, admitted=_run)
    assert dev.firmware == "marauder"
    assert dev.protocol == Protocol.MARAUDER


# ── LxveOS identify ────────────────────────────────────────────────────

LXVEOS_REPLY = ["LXVEOS/1 status board=cyd fw=0.1.0 arm=safe caps=0x3", "lxveos> "]


def test_detect_firmware_identifies_lxveos():
    assert detect_firmware(LXVEOS_REPLY) == "lxveos"


def test_match_firmware_regex_recognizes_lxveos():
    from src.core.device_detect import match_firmware
    assert match_firmware("LXVEOS/1 status board=cyd fw=0.1.0")[0] == "lxveos"
    assert match_firmware("LxveOS v0.2.0")[0] == "lxveos"
    assert match_firmware("ESP32 Marauder v1.12.3")[0] == "marauder"  # unaffected


def test_a_provisional_firmware_is_replaced_by_the_one_the_board_proves():
    # A device can carry a firmware nobody proved: a default, or one kept from an earlier
    # connection. An LxveOS board answers `status` with its LXVEOS/1 identity line, and that is
    # what the device is from then on.
    from src.core.device_detect import match_firmware
    dev = Device(port="C_LX", firmware="marauder")
    res = probe_device(_FakeConn(LXVEOS_REPLY), dev, admitted=_run)
    assert res.identified and dev.firmware == "lxveos"
    assert "LXVEOS/1" in dev.fw_banner
    assert match_firmware(dev.fw_banner)[0] == "lxveos"
    assert dev.health == "alive"


def test_probe_keeps_a_hand_picked_firmware_and_does_not_call_it_proven():
    dev = Device(port="C_K", firmware="bruce", firmware_forced=True)
    res = probe_device(_FakeConn(MARAUDER_HELP), dev, admitted=_run)
    assert dev.firmware == "bruce"
    assert res.alive and not res.identified


# ── DeviceManager.identify entry point ─────────────────────────────────

def test_device_manager_identify_sets_health():
    dm = DeviceManager()
    dm.add_device(Device(port="C_M", firmware="marauder"))
    dm._connections["C_M"] = _FakeConn(MARAUDER_HELP)
    res = dm.identify("C_M", origin=Origin.PERSON, settle=0)
    assert res is not None and res.health == "alive"
    assert dm.get_device("C_M").health == "alive"


def test_device_manager_identify_none_without_live_connection():
    dm = DeviceManager()
    dm.add_device(Device(port="C_X", firmware="marauder"))
    assert dm.identify("C_X", origin=Origin.PERSON, settle=0) is None  # no connection injected


# ── proof is an answer to a probe that was written ─────────────────────

class _Chatty(_FakeConn):
    """A board that prints a firmware banner the moment someone listens, asked or not."""

    def on_line(self, cb) -> None:
        super().on_line(cb)
        cb("ESP32 Marauder v1.9.1")


def test_no_line_written_means_nothing_is_proven():
    from src.core.handshake import NOT_WRITTEN

    dev = Device(port="C_N")
    conn = _Chatty()
    res = probe_device(conn, dev, admitted=lambda put: NOT_WRITTEN)
    assert conn.writes == [] and res.sent == 0
    assert not res.identified and res.firmware == "" and dev.firmware == "" and dev.fw_banner == ""


def test_lines_from_before_the_first_probe_line_are_not_its_answer():
    dev = Device(port="C_B")
    conn = _Chatty(["unknown command"])      # speaks unasked, then answers help with nothing useful
    res = probe_device(conn, dev, admitted=_run)
    assert conn.writes == ["help", "status"] and res.sent == 2
    assert res.alive and not res.identified and dev.firmware == ""


def test_a_line_that_arrives_while_the_write_waits_its_turn_is_not_its_answer():
    dev = Device(port="C_W")
    conn = _FakeConn()                     # answers no command

    def after_a_wait(put):
        for cb in list(conn._cbs):
            cb("ESP32 Marauder v1.9.1")    # the board spoke while the write was waiting
        return put()

    res = probe_device(conn, dev, admitted=after_a_wait, timeout=0.05)
    assert conn.writes == ["help"] and res.sent == 1
    assert res.alive and not res.identified and dev.firmware == ""
