"""What LxveOS prints about its arm gate with the bridge off, read as the board's arm state.

Every line here is the firmware's own, character for character, dash included (U+2014):
``components/lxveos_cli/src/lxveos_cli.c`` and ``components/lxveos_arm/src/lxveos_arm.c``.
"""
from __future__ import annotations

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxveos import LxveOSProtocol

DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
DISARMED_LOG = "W (48211) lxveos_arm: disarmed"
NOT_PERMITTED = "offensive TX not permitted — run 'arm' first (this is an offensive-TX op)."
DISARM_HELP = "Hard-disarm: return to SAFE (offensive TX not permitted)"


def _arm_state(line: str):
    ev = LxveOSProtocol().parse_line(line)
    return ev.data["state"] if ev.event_type == "arm_state" else None


def test_the_disarm_reply_reads_safe():
    assert _arm_state(DISARMED) == "safe"


def test_the_gate_log_line_of_a_disarm_reads_safe():
    assert _arm_state(DISARMED_LOG) == "safe"


def test_disarmed_is_read_only_as_a_word_of_its_own_in_small_letters():
    for line in ("DISARMED", "Disarmed", "undisarmed", "disarmedness"):
        assert _arm_state(line) is None, line


def test_disarmed_counts_before_armed_in_one_line():
    assert _arm_state("was ARMED, now disarmed") == "safe"


def test_state_now_is_read_only_after_a_failed_confirm():
    for line in ("state now armed", "arm failed — state now armed",
                 "confirm failed — state now armed"):
        assert _arm_state(line) is None, line


def test_arm_on_an_armed_board_reads_armed_though_it_names_disarm():
    assert _arm_state(
        "already ARMED — offensive TX permitted. Run 'disarm' to return to SAFE "
        "(also auto-disarms after inactivity)."
    ) == "armed"


def test_a_refused_attack_says_nothing_of_the_arm_state():
    assert _arm_state(NOT_PERMITTED) is None


def test_a_wrong_code_reads_the_state_the_board_names():
    assert _arm_state(
        "arm confirm failed (ESP_ERR_INVALID_ARG) — state now safe. Re-run 'arm' to start over."
    ) == "safe"
    assert _arm_state(
        "arm confirm failed (ESP_ERR_INVALID_STATE) — state now armed. Re-run 'arm' to start over."
    ) == "armed"


def test_a_failed_confirm_is_read_whatever_dash_arrived():
    for dash in ("-", "â€”", "�", ""):
        assert _arm_state(f"arm confirm failed (ESP_ERR_TIMEOUT) {dash} state now safe. "
                          "Re-run 'arm' to start over.") == "safe"


def test_the_help_line_of_disarm_says_nothing_of_the_arm_state():
    assert _arm_state(DISARM_HELP) is None
    assert _arm_state("disarm") is None


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def feed(self, line: str) -> None:
        for cb in list(self._cbs):
            cb(line)


class _Devices:
    def __init__(self, devices: dict) -> None:
        self._devices = devices

    def get_device(self, port: str):
        return self._devices.get(port)


class _Pool:
    def add(self, target) -> None:
        pass


def _board_after(*lines: str) -> Device:
    dev = Device(port="COM23", firmware="lxveos")
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices({"COM23": dev}))
    conn = _Conn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    for line in lines:
        conn.feed(line)
    return dev


def test_an_armed_board_that_prints_its_disarm_reads_safe():
    dev = _board_after("ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout.")
    assert dev.arm_state == "armed"
    dev = _board_after("ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout.",
                       DISARMED)
    assert dev.arm_state == "safe"
