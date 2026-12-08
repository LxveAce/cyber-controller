"""Identify loses proof when a new answer proves no firmware and a different firmware claims
a line. The saved firmware and the user's choice survive. Identify reports the loss and STOP
ALL can no longer rely on the proof.

A busy board may stay silent or print unrelated lines. Neither invalidates proof, nor does a
gate response or a superseded probe.
"""
from __future__ import annotations

import functools
import random
import threading

import pytest

from src.core import action_resolver
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import IDENTIFY_OVERTAKEN, NotIdentified, Origin, PortState
from src.core.handshake import probe_device
from src.models.device import Device
from tests.support.sim_gate import PROMPT
from tests.test_broadcast import _Bus
from tests.test_bruce_lines import _ROWS_WITH_THE_NAME
from tests.test_first_sighting_names_no_firmware_from_two import (
    BW16,
    CLEAN,
    CONTESTED,
    MARAUDER,
    _Answers,
)
from tests.test_identify_a_name_through_the_reader import PORT, crlf
from tests.test_identify_flipper import FlipperPort, plug, unplug  # noqa: F401
from tests.test_identify_names_every_kept_answer_as_before import TABLE, digest, kept_texts
from tests.test_identify_says_when_two_firmwares_answer import kept
from tests.test_target_action_run import Bench
from tests.test_web_broadcast_intents import records, send, ws  # noqa: F401
from tests.test_web_send_gate import MARAUDER_REPLY
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

CHOSEN = ("The firmware was chosen by you and is unverified. The app cannot tell whether the "
          "board stopped transmitting.")
#: Three whole lines of BW16's, and nothing of Marauder's.
BW16_ONLY = ("AT+", "AT+", "AT+")


def ended(port: str, firmware: str) -> str:
    """The sentence Identify adds when its answer ended the proof."""
    return (f"The app no longer holds proof that {port} runs {firmware}. Press Identify again "
            "while nothing else prints on it.")


def unproven(port: str, firmware: str) -> str:
    return (f"STOP ALL sent {port} the stop line of {firmware}, the firmware the app remembered "
            f"for it. The app has no proof that the board runs {firmware} now, so the board may "
            "not have taken that line and may still be transmitting.")


@pytest.fixture
def bench(monkeypatch):
    # A board the app has not identified is given time to answer between its lines. None
    # passes here.
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: watch.gated)
    return Bench(monkeypatch)


def ask(bench, port=PORT):
    return bench.dm.identify(port, origin=Origin.PERSON, timeout=0, settle=0)


def proven(bench, firmware="marauder", *, chosen=False, answer=CLEAN, port=PORT, board=None):
    """A board on *port* that Identify proved to run *firmware*, on a person's choice of it when
    *chosen*. Its answer to ``help`` is ``board.data``."""
    board = bench.plug(port, firmware, board=board or _Answers(port, crlf(*answer)), known=False)
    if chosen:
        assert bench.dm.set_firmware(port, firmware, forced=True)
    assert ask(bench, port).firmware == firmware
    assert bench.dm.port_state(port) is PortState.IDENTIFIED
    return board


def ended_on(bench, chosen=False):
    """A board proven as Marauder whose next answer ended the proof: two firmwares claim it, or
    on a person's choice of Marauder, only BW16."""
    board = proven(bench, chosen=chosen)
    board.data = crlf(*(BW16_ONLY if chosen else CONTESTED))
    assert ask(bench).proof_ended is True
    return board


def changes(bench):
    """What the change event told, as the port's state when it fired."""
    told: list = []
    bench.dm.on_device_changed(lambda dev: told.append(bench.dm.port_state(dev.port)))
    return told


def stop_all(bench, **engine):
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0, **engine)
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    return plan, engine.dispatch(plan, origin=Origin.BROADCAST)


def account(result) -> tuple:
    return result.port, result.status, result.detail, result.written, result.of, result.unproven


def identify_route(ws, port="COM3"):
    return ws.post("/api/device/identify", {"port": port})


def ended_through_the_route(ws):
    """A board on COM3 proven as Marauder through the route, whose next answer two firmwares
    claim. Gives its connection and Identify's answer."""
    conn = ws.open("COM3", "marauder", reply=MARAUDER_REPLY)
    ws.start()
    assert identify_route(ws).get_json()["identified"] is True
    conn._reply = list(CONTESTED)
    return conn, identify_route(ws)


def test_a_proven_board_whose_next_answer_two_firmwares_claim_is_unknown_again(bench):
    board = proven(bench)
    board.data = crlf(*CONTESTED)

    result = ask(bench)

    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    assert bench.dm._wires[PORT].proven_at is None
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("marauder", False)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert result.proof_ended is True
    assert board.wire == ["help", "status", "help", "status"]


def test_a_chosen_and_proven_firmware_whose_next_answer_names_another_keeps_the_choice(bench):
    board = proven(bench, chosen=True)
    board.data = crlf(*BW16_ONLY)

    result = ask(bench)

    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("marauder", True)
    assert result.proof_ended is True
