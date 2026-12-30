"""A device takes a board's word on its gate, its attacks and itself from an old event or from
a record, and the two leave it the same: each decision is one, read from two shapes."""
from __future__ import annotations

import dataclasses
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.hearing import Standing
from src.core.observe.feed import Heard, Link
from src.models import device as device_module
from src.models.device import Device
from src.protocols.events import (
    ArmSaid,
    AttackStarted,
    AttackStopped,
    BoardSaid,
    InfoSaid,
    StopAnswer,
    record,
)
from src.protocols.lxveos import LxveOSProtocol

ROOT = Path(__file__).resolve().parents[1]
AT = 500.0
HEARD = Heard(session=1, seq=1, port="COM9", firmware="lxveos", link=Link.WIRED, at=AT,
              wall=1_700_000_000.0)
PORTAL, KARMA, KEYBOARD = "the evil portal", "the karma access point", "the BLE keyboard"
#: The marks ``Hearing.doubt`` gives the old event for each standing.
MARKS = {Standing.UNASKED: {}, Standing.TAKEN: {"answer": {}},
         Standing.AIR: {"answer": {}, "air": [PORTAL]},
         Standing.PRINTING: {"answer": {"printing": True}}}
STANDINGS = pytest.mark.parametrize("standing", list(Standing), ids=lambda one: one.value)


@pytest.fixture
def clock(monkeypatch):
    """The device's clock. It stands at the moment the record was heard, and counts its
    readings: a record brings its own time."""
    reads = []

    def monotonic() -> float:
        reads.append(AT)
        return AT

    monkeypatch.setattr(device_module, "time", SimpleNamespace(monotonic=monotonic))
    return reads


def took(clock, said: BoardSaid, **before) -> Device:
    """A device as *before* that took the record *said*."""
    board = Device(port="COM9", **before)
    clock.clear()
    assert board.take(said, HEARD) is None
    assert clock == [], "the time a record was heard is its own"
    return board


def same(one: Device, other: Device) -> None:
    for field in dataclasses.fields(Device):
        assert getattr(one, field.name) == getattr(other, field.name), field.name


def test_a_line_that_brings_an_answer_key_of_its_own_answers_no_question():
    """A nearby device can print such a line through a network's name."""
    said = LxveOSProtocol().parse_line("LXVEOS/1 arm state=safe answer=1")
    assert (said.event_type, said.data["answer"]) == ("arm_state", "1")
    board = Device(port="COM9", arm_state="armed")

    assert board.apply_arm_state(said.data) is False
    assert (board.arm_state, board.not_taken, board.arm_said) == ("armed", "", 0)


WORDS = ("safe", "pending", "armed", "tx_disabled", "cooling")


@pytest.mark.parametrize("before", ["", *WORDS])
@pytest.mark.parametrize("word", WORDS)
@STANDINGS
@pytest.mark.parametrize("window", [None, 30])
def test_a_word_on_the_gate_is_taken_alike_from_an_event_and_from_a_record(
        clock, before, word, standing, window):
    prior = dict(arm_state=before, arm_state_at=1.0, arm_state_since=1.0, arm_said=4,
                 arm_window_s=60, not_taken="printing")
    old = Device(port="COM9", **prior)
    old.apply_arm_state({"state": word, **({"window": window} if window else {}),
                         **MARKS[standing]})
    new = took(clock, ArmSaid(said=word, token=None, window_s=window, standing=standing), **prior)

    same(old, new)
    raises_care = word == "armed" or (word == "pending" and before in ("safe", "tx_disabled"))
    taken = raises_care or standing is Standing.TAKEN
    assert new.arm_state == (word if taken else before)
    assert new.arm_said == (4 if standing is Standing.UNASKED and not taken else 5)
    if taken:
        assert (new.arm_state_at, new.arm_window_s, new.not_taken) == (AT, window, "")


RUNNING = dict(seen_running=(PORTAL, KEYBOARD), running_when_ended=(KARMA, KEYBOARD),
               may_be_another=True, not_taken="printing")


@pytest.mark.parametrize("name", [PORTAL, KARMA])
@pytest.mark.parametrize("before", [{}, RUNNING], ids=["nothing running", "something running"])
def test_a_start_is_taken_alike_from_an_event_and_from_a_record(clock, name, before):
    old = Device(port="COM9", **before)
    old.apply_attack_seen({"started": name})
    new = took(clock, AttackStarted(name=name), **before)

    same(old, new)
    assert name in new.seen_running


@pytest.mark.parametrize("names", [(PORTAL, KARMA), (KEYBOARD,), (PORTAL, KARMA, KEYBOARD)],
                         ids=len)
@STANDINGS
def test_a_stop_is_taken_alike_from_an_event_and_from_a_record(clock, names, standing):
    old = Device(port="COM9", **RUNNING)
    old.apply_attack_seen({"stopped": names, **MARKS[standing]})
    new = took(clock, AttackStopped(names=names, standing=standing), **RUNNING)

    same(old, new)
    ended = standing is Standing.TAKEN
    assert (set(new.seen_running) & set(names) == set()) is ended
    assert new.may_be_another is not (ended and len(names) == 3)
    assert new.not_taken == {Standing.UNASKED: "printing", Standing.TAKEN: ""}.get(
        standing, standing.value)


def info(**given) -> InfoSaid:
    return InfoSaid(**{**dict.fromkeys(
        ("fw", "board", "chip", "ui", "panel", "target_said", "ops_ready", "ops_planned",
         "ops_other", "ops_attach", "heap", "proto_version", "tx", "capabilities", "arm")),
        **given})


OPS = dict(ops_ready=3, ops_planned=2, ops_other=1)
OLD_OPS = {"ops": {"ready": 3, "planned": 2, "attachable_unavailable": 1}}


@pytest.mark.parametrize("given, old_data", [
    ({}, {}), (dict(fw="1.4.0"), {"fw": "1.4.0"}), (dict(board="cyd"), {"board": "cyd"}),
    (dict(chip="esp32"), {"chip": "esp32"}), (dict(ui="lvgl"), {"ui": "lvgl"}),
    (dict(panel=""), {"panel": ""}), (dict(target_said="bruce"), {"target_said": "bruce"}),
    (OPS, OLD_OPS), (dict(ops_attach=0), {"ops_attach": 0}), (dict(heap=9), {"heap": 9}),
    (dict(proto_version=1), {"proto_version": 1}), (dict(tx=False), {"tx": False}),
    (dict(capabilities=("wifi", "ble")), {"caps_tokens": ["wifi", "ble"]}),
    (dict(capabilities=()), {"caps_tokens": []}),
    (dict(fw="1.4.0", tx=True, capabilities=("ir",), **OPS),
     {"fw": "1.4.0", "tx": True, "caps_tokens": ["ir"], **OLD_OPS}),
], ids=lambda value: "+".join(value) or "nothing")
def test_an_info_line_is_taken_alike_from_an_event_and_from_a_record(clock, given, old_data):
    before = dict(runtime_capabilities=frozenset({"nfc"}), arm_state="armed", arm_said=4)
    old = Device(port="COM9", telemetry={"fw": "1.3.0", "heap": 1}, **before)
    old.apply_device_info(dict(old_data))
    new = took(clock, info(**given), telemetry={"fw": "1.3.0", "heap": 1}, **before)

    same(old, new)
    assert (new.arm_state, new.arm_said) == ("armed", 4), "it said nothing of its gate"
    assert set(new.telemetry) == {"fw", "heap"} | set(old_data) - {"caps_tokens"}
    if "capabilities" in given:
        assert new.runtime_capabilities == frozenset(given["capabilities"])


@pytest.mark.parametrize("before", ["", "armed", "safe"])
@pytest.mark.parametrize("word", WORDS)
@STANDINGS
def test_the_gate_word_of_an_info_line_is_taken_alike_and_once(clock, before, word, standing):
    prior = dict(arm_state=before, arm_state_since=1.0, arm_said=4, arm_window_s=60)
    old = Device(port="COM9", **prior)
    old.apply_device_info({"fw": "1.4.0", "arm": word, **MARKS[standing]})
    new = took(clock, info(fw="1.4.0", arm=word, standing=standing), **prior)

    same(old, new)
    assert new.telemetry == {"fw": "1.4.0"}
    if standing is Standing.TAKEN:
        assert (new.arm_state, new.arm_said, new.arm_window_s) == (word, 5, None)


def test_a_record_with_no_rule_here_is_refused_by_name():
    @record
    class Mooed(BoardSaid):
        loud: bool

    board = Device(port="COM9")
    for said, name in ((StopAnswer(words="badble stopped", standing=Standing.TAKEN), "StopAnswer"),
                       (Mooed(loud=True), "Mooed")):
        with pytest.raises(TypeError, match=name):
            board.take(said, HEARD)
    same(board, Device(port="COM9"))


@pytest.mark.parametrize("first", ["src.models.device", "src.core.hearing",
                                   "src.protocols.events"])
def test_each_of_the_three_modules_can_be_the_first_one_loaded(first):
    ran = subprocess.run([sys.executable, "-c", f"import {first}"], cwd=ROOT,
                         capture_output=True, text=True, timeout=120,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert ran.returncode == 0, ran.stderr
