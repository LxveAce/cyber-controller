"""The arm gate's steps as the text a board takes, and what the board last said of its gate."""
from __future__ import annotations

import pytest

from src.core import arm_gate, safety
from src.models import device as device_module
from src.models.device import Device
from src.protocols.lxveos import LxveOSProtocol

CODE_WORDS = "The code is the number the board printed after arm: 1 to 10 digits."
UNKNOWN = "The board has not said whether it is armed. Ask it."
# lxveos_arm.c:96-103: lxveos_arm_disarm only sets the state; each attack checks the gate when it
# starts (lxveos_cli.c:1999, :2020, :2068), so one already running goes on after a disarm.
SAFE = ("SAFE. The board refuses a new attack until it is armed. Disarming does not end an attack "
        "that is already running: stop it by its own command.")
LAPSED = "The code has lapsed. The board is SAFE again. Ask for a new code."
ARMED = ("ARMED. The board takes attacks until it is disarmed, "
         "or until it has sent none for 2 minutes.")
ARMED_STALE = ("ARMED when last asked. The board disarms itself after 2 minutes without an attack "
               "and does not say so. Ask it.")
TX_DISABLED = "This build of LxveOS cannot transmit attacks. There is nothing to arm."
NOT_KNOWN = "The board said a state this app does not know. Ask it."


def _waiting(seconds: int) -> str:
    return (f"Waiting for the code. Type the number the board printed after arm "
            f"within {seconds} seconds.")


# ── the four steps ──

def test_the_four_steps_in_their_order():
    assert arm_gate.STEPS == ("request", "confirm", "status", "disarm")


def test_each_step_is_the_text_the_board_takes():
    assert arm_gate.command_for("request") == "arm"
    assert arm_gate.command_for("confirm", "3735928559") == "arm 3735928559"
    assert arm_gate.command_for("status") == "arm status"
    assert arm_gate.command_for("disarm") == "disarm"


@pytest.mark.parametrize("code", ["1", "4294967295", "0000000007"])
def test_a_code_the_board_can_read_is_taken(code):
    assert arm_gate.command_for("confirm", code) == f"arm {code}"


@pytest.mark.parametrize("code", [
    "0", "-1", "12a", "4294967296", "12345678901", "00000000005", " 5", "5 ", "5;reboot", "5\n", "",
    chr(0x665), "+5", "0x10", None, 5,
])
def test_a_code_the_board_cannot_read_is_refused_with_the_words(code):
    with pytest.raises(ValueError) as refused:
        arm_gate.command_for("confirm", code)
    assert str(refused.value) == CODE_WORDS


@pytest.mark.parametrize("step", ["request", "status", "disarm"])
def test_a_code_with_any_other_step_is_refused_the_same_way(step):
    for code in ("5", ""):
        with pytest.raises(ValueError) as refused:
            arm_gate.command_for(step, code)
        assert str(refused.value) == CODE_WORDS


@pytest.mark.parametrize("step", ["reboot", "", "Request", "arm", "disarm "])
def test_a_step_that_is_not_one_of_the_four_is_refused_in_words(step):
    for code in (None, "5"):
        with pytest.raises(ValueError) as refused:
            arm_gate.command_for(step, code)
        assert str(refused.value) == "There is no such step."


def test_a_confirm_with_no_code_is_refused_with_the_words_of_the_code():
    with pytest.raises(ValueError) as refused:
        arm_gate.command_for("confirm")
    assert str(refused.value) == CODE_WORDS


@pytest.mark.parametrize("command", ["arm", "arm 5", "arm status", "disarm"])
def test_the_gate_transmits_nothing_and_disarm_never_waits_on_a_question(command):
    assert safety.command_danger(command, "lxveos") == ""


def test_every_step_the_gate_writes_is_without_danger():
    for step in arm_gate.STEPS:
        line = arm_gate.command_for(step, "4294967295" if step == "confirm" else None)
        assert safety.command_danger(line, "lxveos") == ""


def test_which_firmware_arms():
    assert arm_gate.supports_arm("lxveos") is True
    assert arm_gate.supports_arm("marauder") is False
    assert arm_gate.supports_arm("") is False


# ── the view ──

def _board(state: str = "", at: float | None = None, **fields) -> Device:
    return Device(port="COM23", firmware="lxveos", arm_state=state, arm_state_at=at, **fields)


def test_a_board_that_has_said_nothing():
    assert arm_gate.view(_board(), now=50.0) == {
        "supports_arm": True, "state": "", "age_s": None, "can_transmit": None,
        "seen_running": [], "words": UNKNOWN,
    }


def test_a_board_of_a_firmware_that_does_not_arm():
    assert arm_gate.view(Device(port="COM3", firmware="marauder"), now=1.0)["supports_arm"] is False


def test_safe_with_its_age():
    v = arm_gate.view(_board("safe", 100.0), now=104.5)
    assert v["state"] == "safe" and v["age_s"] == 4.5 and v["words"] == SAFE


def test_pending_within_the_window_and_after_it():
    assert arm_gate.view(_board("pending", 100.0), now=129.9)["words"] == _waiting(30)
    assert arm_gate.view(_board("pending", 100.0), now=130.0)["words"] == LAPSED


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(device_module.time, "monotonic", lambda: 100.0)


def test_pending_keeps_the_window_the_board_gave(clock):
    dev = _board()
    dev.apply_arm_state({"state": "pending", "token": 3735928559, "window": 45})
    assert arm_gate.view(dev, now=144.9)["words"] == _waiting(45)
    assert arm_gate.view(dev, now=145.0)["words"] == LAPSED


@pytest.mark.parametrize("window", [None, "x", 0, -5])
def test_pending_with_no_usable_window_waits_30_seconds(clock, window):
    dev = _board()
    data = {"state": "pending"} if window is None else {"state": "pending", "window": window}
    dev.apply_arm_state(data)
    assert arm_gate.view(dev, now=129.9)["words"] == _waiting(30)
    assert arm_gate.view(dev, now=130.0)["words"] == LAPSED


def test_pending_said_again_without_a_window_waits_30_seconds(clock):
    dev = _board()
    dev.apply_arm_state({"state": "pending", "window": 45})
    dev.apply_device_info({"arm": "pending"})
    assert arm_gate.view(dev, now=129.9)["words"] == _waiting(30)
    assert arm_gate.view(dev, now=130.0)["words"] == LAPSED


def test_pending_from_before_a_restart_has_lapsed():
    v = arm_gate.view(_board("pending"), now=5.0)
    assert v["age_s"] is None and v["words"] == LAPSED


def test_armed_until_two_minutes_then_asked_again():
    assert arm_gate.view(_board("armed", 100.0), now=219.9)["words"] == ARMED
    assert arm_gate.view(_board("armed", 100.0), now=220.0)["words"] == ARMED_STALE


def test_armed_from_before_a_restart_is_not_fresh():
    assert arm_gate.view(_board("armed"), now=5.0)["words"] == ARMED_STALE


def test_a_build_that_cannot_transmit():
    v = arm_gate.view(_board("tx_disabled", 100.0), now=500.0)
    assert v["state"] == "tx_disabled" and v["words"] == TX_DISABLED


def test_a_word_the_firmware_said_is_kept_as_said():
    v = arm_gate.view(_board("?", 100.0), now=101.0)
    assert v["state"] == "?" and v["words"] == NOT_KNOWN


def test_can_transmit_is_the_status_lines_tx():
    p = LxveOSProtocol()
    status = ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
              "panel=none caps=0x007 ops=12/3/6 heap=184988 arm=safe tx={}")
    dev = _board()
    dev.apply_device_info(p.parse_line(status.format(1)).data)
    assert arm_gate.view(dev, now=1.0)["can_transmit"] is True
    dev.apply_device_info(p.parse_line(status.format(0)).data)
    assert arm_gate.view(dev, now=1.0)["can_transmit"] is False
    dev.apply_device_info(p.parse_line(status.format("x")).data)
    assert arm_gate.view(dev, now=1.0)["can_transmit"] is None


def test_the_view_never_carries_the_code(clock):
    dev = _board()
    dev.apply_arm_state(LxveOSProtocol().parse_line(
        "arm requested. Confirm within 30s:  arm 3735928559").data)
    v = arm_gate.view(dev, now=110.0)
    assert v["state"] == "pending" and v["age_s"] == 10.0
    assert "3735928559" not in repr(v) and "3735928559" not in repr(dev.to_dict())
    # nor anything the device keeps, written out or not
    assert "3735928559" not in repr(vars(dev))
