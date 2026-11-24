"""How old a board's word on its arm state is."""
from __future__ import annotations

import pytest

from src.models import device as device_module
from src.models.device import Device

#: What a board's parser adds to a word that answers a question the app sent it. A word that
#: would make the app less careful is taken only so (LxveOSProtocol.note_command).
ANSWER = {"answer": {}}


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(device_module.time, "monotonic", lambda: now[0])
    return now


def test_a_new_board_has_said_nothing_yet():
    assert Device(port="COM5").arm_state_at is None


def test_the_time_moves_when_the_state_changes(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "pending", **ANSWER})
    assert dev.arm_state_at == 100.0
    clock[0] = 112.5
    assert dev.apply_arm_state({"state": "armed"}) is True
    assert dev.arm_state_at == 112.5


def test_the_time_moves_when_the_state_is_said_again(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    clock[0] = 160.0
    assert dev.apply_arm_state({"state": "armed"}) is False
    assert dev.arm_state_at == 160.0


def test_the_status_line_moves_the_time(clock):
    dev = Device(port="COM5")
    dev.apply_device_info({"arm": "safe", **ANSWER})
    assert dev.arm_state == "safe" and dev.arm_state_at == 100.0
    clock[0] = 130.0
    dev.apply_device_info({"arm": "safe", "heap": 1000, **ANSWER})
    assert dev.arm_state_at == 130.0


def test_a_line_with_no_state_leaves_the_time(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    clock[0] = 150.0
    dev.apply_arm_state({"state": ""})
    dev.apply_arm_state({})
    dev.apply_device_info({"heap": 1000})
    assert dev.arm_state == "armed" and dev.arm_state_at == 100.0


def test_a_state_that_is_not_text_leaves_the_state_and_the_time(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    clock[0] = 150.0
    assert dev.apply_arm_state({"state": 5}) is False
    assert dev.arm_state == "armed" and dev.arm_state_at == 100.0


def test_the_time_is_not_written_out(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    assert "arm_state_at" not in dev.to_dict()


def test_the_window_is_not_written_out(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "pending", "window": 45, **ANSWER})
    assert dev.arm_window_s == 45
    assert "arm_window_s" not in dev.to_dict()


def test_a_board_read_back_after_a_restart_has_no_time(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    old = dev.to_dict()
    assert Device.from_dict(old).arm_state_at is None
    assert Device.from_dict(old).arm_state == "armed"
    assert Device.from_dict({**old, "arm_state_at": 100.0}).arm_state_at is None


def test_each_word_on_the_arm_state_is_counted_also_within_one_tick_of_the_clock(clock):
    # The clock of a word can read the same for two words said close together.
    dev = Device(port="COM5")
    assert dev.arm_said == 0
    dev.apply_arm_state({"state": "armed"})
    dev.apply_arm_state({"state": "armed"})
    dev.apply_device_info({"arm": "safe", **ANSWER})
    assert dev.arm_said == 3


def test_a_line_with_no_state_is_not_counted(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": ""})
    dev.apply_arm_state({"state": 5})
    dev.apply_arm_state({})
    dev.apply_device_info({"heap": 1000})
    assert dev.arm_said == 0


def test_the_count_is_not_written_out(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    assert "arm_said" not in dev.to_dict()


def test_the_time_a_state_began_moves_only_when_the_state_changes(clock):
    dev = Device(port="COM5")
    assert dev.arm_state_since is None
    dev.apply_arm_state({"state": "armed"})
    clock[0] = 150.0
    dev.apply_arm_state({"state": "armed"})
    dev.apply_device_info({"arm": "armed"})
    assert (dev.arm_state_since, dev.arm_state_at) == (100.0, 150.0)
    clock[0] = 170.0
    dev.apply_device_info({"arm": "safe", **ANSWER})
    assert dev.arm_state_since == 170.0


def test_a_new_request_for_a_code_begins_pending_again(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "pending", "window": 30, **ANSWER})
    clock[0] = 120.0
    dev.apply_arm_state({"state": "pending", **ANSWER})
    assert dev.arm_state_since == 100.0
    clock[0] = 125.0
    dev.apply_arm_state({"state": "pending", "window": 30, **ANSWER})
    assert dev.arm_state_since == 125.0


def test_a_line_with_no_state_leaves_the_time_a_state_began(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    clock[0] = 150.0
    dev.apply_arm_state({"state": ""})
    dev.apply_arm_state({"state": 5, "window": 30})
    assert dev.arm_state_since == 100.0


def test_the_time_a_state_began_and_of_an_attack_are_not_written_out_or_read_back(clock):
    dev = Device(port="COM5")
    dev.apply_arm_state({"state": "armed"})
    dev.attack_sent_at = 120.0
    old = dev.to_dict()
    assert "arm_state_since" not in old and "attack_sent_at" not in old
    back = Device.from_dict({**old, "arm_state_since": 100.0, "attack_sent_at": 120.0})
    assert (back.arm_state_since, back.attack_sent_at) == (None, None)
