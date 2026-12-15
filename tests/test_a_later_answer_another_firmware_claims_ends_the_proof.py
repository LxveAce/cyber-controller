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


def identify_route(ws, port="COM3"):  # noqa: F811
    return ws.post("/api/device/identify", {"port": port})


def ended_through_the_route(ws):  # noqa: F811
    """A board on COM3 proven as Marauder through the route, whose next answer two firmwares
    claim. Gives its connection and Identify's answer."""
    conn = ws.open("COM3", "marauder", reply=MARAUDER_REPLY)
    ws.start()
    assert identify_route(ws).get_json()["identified"] is True
    conn._reply = list(CONTESTED)
    return conn, identify_route(ws)


def test_a_proven_board_whose_next_answer_two_firmwares_claim_is_unknown_again(bench):
    board = proven(bench)
    told = changes(bench)
    board.data = crlf(*CONTESTED)

    result = ask(bench)

    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    assert bench.dm._wires[PORT].proven_at is None
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("marauder", False)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert result.proof_ended is True
    assert result.note == kept(BW16, MARAUDER, MARAUDER) + " " + ended(PORT, MARAUDER)
    assert told == [PortState.UNKNOWN]
    assert board.wire == ["help", "status", "help", "status"]


def test_a_chosen_and_proven_firmware_whose_next_answer_names_another_keeps_the_choice(bench):
    board = proven(bench, chosen=True)
    told = changes(bench)
    board.data = crlf(*BW16_ONLY)

    result = ask(bench)

    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("marauder", True)
    assert result.proof_ended is True
    assert result.note == (
        f"The answer named {BW16}, but you chose {MARAUDER}. Your choice is unverified and "
        "remains in use. A name the board prints from the air could have supplied that answer. "
        + ended(PORT, MARAUDER))
    assert told == [PortState.UNKNOWN]


#: An answer that ends nothing on a board proven as Marauder, and whether a person chose it.
KEEPS = {
    "silence": ((), False),
    "lines no firmware claims": (("ordinary output", "-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: Lab"),
                                 False),
    "marauder again beside a line of a firmware with no command line": (
        (*CLEAN, "[FLOCKYOU] Detection"), False),
}


@pytest.mark.parametrize("answer, chosen", KEEPS.values(), ids=KEEPS.keys())
def test_an_answer_no_other_firmware_contradicts_keeps_the_proof(bench, answer, chosen):
    board = proven(bench, chosen=chosen)
    board.data = crlf(*answer)

    result = ask(bench)

    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert result.proof_ended is False
    assert "no longer holds proof" not in result.note
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("marauder", chosen)

    _plan, (sent,) = stop_all(bench)

    assert sent.unproven is False


def test_a_chosen_marauder_again_beside_bw16_lines_ends_the_proof(bench):
    board = proven(bench, chosen=True)
    board.data = crlf(*CONTESTED)

    result = ask(bench)

    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    assert result.proof_ended is True
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert MARAUDER in result.note and BW16 in result.note
    assert "does not prove it" in result.note
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("marauder", True)


def test_a_board_never_proven_is_told_nothing_of_a_proof(bench):
    board = bench.plug(PORT, "marauder", board=_Answers(PORT, crlf(*CONTESTED)), known=False)

    result = ask(bench)

    assert (result.not_sure, result.proof_ended) == ("two", False)
    assert result.note == kept(BW16, MARAUDER, MARAUDER)
    assert board.wire == ["help", "status"]


class _Overtaken(_Answers):
    """A second Identify finishes silently while the first is writing help. Its result
    takes precedence over the contested reply.
    """

    def __init__(self, port, data, dm):
        super().__init__(port, data)
        self.dm, self.newer, self.armed = dm, [], False

    def write(self, text):
        if text == "help" and self.armed:
            self.armed = False
            answer, self.data = self.data, b""
            self.newer.append(self.dm.identify(self.port, origin=Origin.PERSON, timeout=0,
                                               settle=0))
            self.data = answer
            super().write(text)
            self.data = b""
            return
        super().write(text)


def test_the_contested_answer_of_a_probe_that_was_overtaken_ends_nothing(bench):
    overtaken = proven(bench, board=_Overtaken(PORT, crlf(*CLEAN), bench.dm))
    overtaken.data, overtaken.armed = crlf(*CONTESTED), True
    told = changes(bench)

    result = ask(bench)

    assert (result.stale, result.note, result.proof_ended) == (True, IDENTIFY_OVERTAKEN, False)
    [newer] = overtaken.newer
    assert (newer.identified, newer.proof_ended) == (False, False)
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    # Only the newer Identify, whose silence keeps the proof, changed the board.
    assert told == [PortState.IDENTIFIED]


def test_a_contested_answer_the_gate_gave_is_as_the_gate_leaves_it(bench):
    board = proven(bench)
    board.data = crlf(*CONTESTED, PROMPT)

    result = ask(bench)

    assert (result.gated, result.proof_ended, result.note) == (True, False, "")
    assert bench.dm.port_state(PORT) is PortState.GATED
    board.prints("ordinary output")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN


def test_a_board_whose_gate_lifted_since_its_proof_is_told_nothing_of_one(bench):
    board = proven(bench)
    board.prints(PROMPT)
    board.prints("ordinary output")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    board.data = crlf(*CONTESTED)

    result = ask(bench)

    assert (result.proof_ended, result.note) == (False, kept(BW16, MARAUDER, MARAUDER))


class _NodeLink(_Answers):
    """A node link riding the gateway on *gateway*, whose board answers ``help`` with *data*."""

    def __init__(self, port, data, gateway):
        super().__init__(port, data)
        self.gateway_port, self.is_connected = gateway, True


@pytest.mark.parametrize("gateway", ["proven", "not open"])
def test_a_node_link_s_contested_answer_ends_no_proof_of_its_own_or_its_gateway(bench, gateway):
    # A node link's proof is its own authentication, which Identify does not touch.
    if gateway == "proven":
        proven(bench)
    link = _NodeLink("node:9", crlf(*CONTESTED), PORT if gateway == "proven" else "COM9")
    bench.dm.attach_connection(Device(port="node:9", firmware="marauder"), link)

    result = ask(bench, "node:9")

    assert (result.not_sure, result.proof_ended) == ("two", False)
    assert "no longer holds proof" not in result.note
    assert bench.dm.port_state("node:9") is PortState.UNKNOWN
    if gateway == "proven":
        assert bench.dm.port_state(PORT) is PortState.IDENTIFIED


def test_no_answer_of_a_stream_board_ends_its_proof():
    class Silent:
        def on_line(self, cb):
            raise AssertionError("a stream board is not read by lines")

    result = probe_device(Silent(), Device(port=PORT, firmware="meshtastic"),
                          admitted=lambda put: put(), timeout=0, settle=0)

    assert (result.identified, result.proof_ended) == (False, False)


def test_the_board_changes_when_only_its_proof_ended(bench):
    # An answer no firmware claims keeps the proof and leaves no banner, as a contested one does.
    board = proven(bench)
    board.data = crlf("ordinary output")
    assert ask(bench).proof_ended is False
    told = changes(bench)
    board.data = crlf(*CONTESTED)

    assert ask(bench).proof_ended is True

    assert told == [PortState.UNKNOWN]


def test_identify_through_the_route_says_the_proof_ended(ws):  # noqa: F811
    _conn, reply = ended_through_the_route(ws)

    assert reply.status_code == 200
    body = reply.get_json()
    assert (body["identified"], body["proof_ended"], body["state"]) == (False, True, "unknown")
    assert body["note"].endswith(" " + ended("COM3", MARAUDER))
    [row] = [row for row in ws.client.get("/api/devices").get_json() if row["port"] == "COM3"]
    assert (row["port_state"], row["firmware"]) == ("unknown", "marauder")


def test_identify_through_the_route_says_nothing_ended_when_the_proof_holds(ws):  # noqa: F811
    conn = ws.open("COM3", "marauder", reply=MARAUDER_REPLY)
    ws.start()
    assert identify_route(ws).get_json()["identified"] is True
    conn._reply = []

    body = identify_route(ws).get_json()

    assert (body["identified"], body["proof_ended"], body["state"]) == (
        False, False, "identified")


def test_stop_all_after_it_says_the_firmware_was_not_proven(bench):
    board = ended_on(bench)

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == (PORT, "sent", unproven(PORT, MARAUDER), 1, 1, True)
    assert board.wire[-1] == "stopscan"


def test_stop_all_after_it_says_the_words_for_a_choice(bench):
    board = ended_on(bench, chosen=True)

    _plan, (sent,) = stop_all(bench)

    assert account(sent) == (PORT, "sent", " " + CHOSEN, 1, 1, False)
    assert board.wire[-1] == "stopscan"


def test_stop_all_through_the_route_after_it_says_and_records_the_doubt(ws):  # noqa: F811
    conn, _reply = ended_through_the_route(ws)

    stop = send(ws, "stop_all")

    assert stop.status_code == 200
    [result] = stop.get_json()["results"]
    assert (result["status"], result["detail"]) == ("sent", unproven("COM3", MARAUDER))
    [record] = records(ws)
    assert record["firmware_unproven"] is True
    assert conn.wire[-1] == "stopscan\n"


def paused_stop_all(bench, monkeypatch, moment):
    """Pause STOP ALL before selection or after sending. Return the pause and resume
    events, worker thread and results.
    """
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    stopped, go_on = threading.Event(), threading.Event()
    original = action_resolver.send_chosen_stop

    def paused(*args, **kwargs):
        if moment == "before":
            stopped.set()
            assert go_on.wait(60)
        result = original(*args, **kwargs)
        if moment == "after":
            stopped.set()
            assert go_on.wait(60)
        return result

    monkeypatch.setattr(action_resolver, "send_chosen_stop", paused)
    results: list = []
    worker = threading.Thread(
        target=lambda: results.extend(engine.dispatch(plan, origin=Origin.BROADCAST)))
    return stopped, go_on, worker, results


@pytest.mark.parametrize("moment, detail, marked", [
    ("before", unproven(PORT, MARAUDER), True), ("after", "", False)],
    ids=["before the selection", "after the line went"])
def test_a_contested_answer_counts_for_a_stop_all_whose_selection_comes_after_it(
        bench, monkeypatch, moment, detail, marked):
    board = proven(bench)
    board.data = crlf(*CONTESTED)
    stopped, go_on, worker, results = paused_stop_all(bench, monkeypatch, moment)
    worker.start()
    assert stopped.wait(60)

    assert ask(bench).proof_ended is True
    go_on.set()
    worker.join(60)

    assert not worker.is_alive()
    [sent] = results
    assert account(sent) == (PORT, "sent", detail, 1, 1, marked)
    assert board.wire.count("stopscan") == 1


def test_the_app_writes_nothing_on_its_own_once_the_proof_ended_until_identify_proves_it(bench):
    board = ended_on(bench)
    before = list(board.wire)

    with pytest.raises(NotIdentified):
        bench.dm.send_text(PORT, "scanall", origin=Origin.AUTOMATIC)
    assert board.wire == before

    board.data = crlf(*CLEAN)
    assert ask(bench).identified is True
    bench.dm.send_text(PORT, "scanall", origin=Origin.AUTOMATIC)
    assert board.wire[-1] == "scanall"


def test_a_run_waits_for_a_prompt_between_its_lines_once_the_proof_ended(bench, monkeypatch):
    waits: list = []
    monkeypatch.setattr(GateWatch, "wait_for_prompt",
                        lambda watch, timeout: waits.append(timeout) or watch.gated)
    board = proven(bench)
    waits.clear()
    bench.dm.wait_for_answer(bench.dm.bind(PORT))
    assert waits == []
    board.data = crlf(*CONTESTED)
    ask(bench)
    waits.clear()

    bench.dm.wait_for_answer(bench.dm.bind(PORT))

    assert len(waits) == 1


def test_the_selection_says_unproven_once_the_proof_ended(bench):
    ended_on(bench)

    selection = bench.dm.stop_selection(PORT)

    assert (selection.firmware, selection.forced, selection.identified) == (
        "marauder", False, False)


def test_a_chosen_board_left_out_of_stop_all_is_told_its_choice_is_unverified(bench):
    ended_on(bench, chosen=True)

    plan, results = stop_all(bench, busy=lambda port: True)

    assert results == []
    assert plan.skipped == [(PORT, "marauder", "busy with a flash " + CHOSEN + " STOP ALL sent "
                             "this board nothing. The board may still be transmitting.")]


def test_a_person_can_choose_the_firmware_by_hand_once_the_proof_ended(ws):  # noqa: F811
    _conn, reply = ended_through_the_route(ws)
    assert reply.get_json()["proof_ended"] is True

    chosen = ws.post("/api/device/firmware", {"port": "COM3", "firmware": "marauder"})

    assert chosen.status_code == 200
    assert "The app has not proved that the board runs it." in chosen.get_json()["message"]
    [result] = send(ws, "stop_all").get_json()["results"]
    assert result["detail"] == " " + CHOSEN


def test_the_next_connection_starts_as_it_starts_today(bench):
    board = ended_on(bench)
    device = bench.dm.get_device(PORT)
    record = device.to_dict()

    bench.replace(board, _Answers(PORT, crlf(*CLEAN)))

    assert bench.dm.get_device(PORT) is device
    assert {name: value for name, value in device.to_dict().items() if name != "connected"} == {
        name: value for name, value in record.items() if name != "connected"}
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    _plan, (sent,) = stop_all(bench)
    assert account(sent) == (PORT, "sent", unproven(PORT, MARAUDER), 1, 1, True)


#: Names of networks as they are found anywhere: nothing in them is any firmware's own word.
ORDINARY = ("HomeNet", "Cafe Guest", "NETGEAR42", "xfinitywifi", "DIRECT-7B-HP OfficeJet",
            "Pixel_4821", "eduroam", "ATT9s2a", "TP-Link_5G_1A2B", "MySpectrumWiFi",
            "Linksys00412", "Lab", "Guest", "iPhone (2)", "FRITZ!Box 7590", "DLINK-9C21")
SEEDS = (11, 29)
#: The firmwares with a command line whose rows the app's tests hold, as each prints a name.
SCANNING = ("marauder", "ghost-esp", "bw16", "bruce")


@functools.cache
def own_answers() -> dict[str, list[list[str]]]:
    """Each kept answer to ``help`` that proves a board known to run its firmware, by firmware."""
    found: dict[str, list[list[str]]] = {}
    for lines in kept_texts():
        entry = TABLE.get(digest(lines))
        if entry is None or any("\r" in line or "\n" in line or not line for line in lines):
            continue
        firmware, identified, _health, _banner, _left, *kind = entry["unknown"]
        if identified and not kind and firmware in SCANNING and lines not in found.get(
                firmware, []):
            found.setdefault(firmware, []).append(lines)
    return found


def row(firmware: str, name: str) -> str:
    """The row *firmware* prints with the network *name* in it."""
    return _ROWS_WITH_THE_NAME[firmware].replace("Bruce", name)


def ordinary_runs(seed: int):
    """Interleave scan rows with help output, then try rows alone for a board too busy
    to answer.
    """
    rng = random.Random(seed)
    for firmware in SCANNING:
        answer = rng.choice(own_answers()[firmware])
        rows = [row(firmware, name) for name in rng.sample(ORDINARY, 6)]
        mixed = list(answer)
        for each in rows:
            mixed.insert(rng.randrange(len(mixed) + 1), each)
        yield firmware, answer, "answers while it scans", mixed
        yield firmware, answer, "too busy to answer", rows


@pytest.mark.parametrize("seed", SEEDS)
def test_a_proven_board_asked_again_in_an_ordinary_session_keeps_its_proof(bench, seed):
    lost = []
    runs = list(ordinary_runs(seed))
    assert {firmware for firmware, *_ in runs} == set(SCANNING)
    for number, (firmware, answer, how, again) in enumerate(runs):
        port = f"{PORT}-{number}"
        board = proven(bench, firmware, answer=answer, port=port)
        board.data = crlf(*again)
        result = ask(bench, port)
        if result.proof_ended or bench.dm.port_state(port) is not PortState.IDENTIFIED:
            lost.append((firmware, how, [line for line in again if line not in answer]))
    assert lost == []


class _ScanningFlipper(FlipperPort):
    """A Flipper whose command line answers while it prints ordinary names, a name before each
    answer."""

    def __init__(self, names) -> None:
        super().__init__()
        self.names = list(names)

    def answer(self, payload: bytes) -> None:
        if self.cli and not self.starting and self.names:
            self.print(self.names.pop(0) + "\r\n")
        super().answer(payload)


@pytest.mark.parametrize("seed", SEEDS)
def test_a_proven_flipper_asked_again_in_an_ordinary_session_keeps_its_proof(
        monkeypatch, unplug, seed):  # noqa: F811
    port = _ScanningFlipper(random.Random(seed).sample(ORDINARY, 4))
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    port.answered.clear()

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    assert (result.identified, result.proof_ended) == (True, False)
    assert dm.port_state("COM7") is PortState.IDENTIFIED
