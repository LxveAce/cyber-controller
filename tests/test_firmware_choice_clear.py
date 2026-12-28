"""Clearing a choice restores this connection's earlier name without retaining proof."""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import Origin, PortState
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from tests.test_broadcast import _Bus, joined_to_the_end  # noqa: F401
from tests.test_target_action_run import Bench, Board
from tests.test_web_send_gate import Audit

PORT = "TEST_PORT"
NOTHING_NEW = (" While the board has no name, a new press of STOP ALL sends it nothing. The board "
               "may still be transmitting. ")


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def connected(monkeypatch, tmp_path, firmware="marauder", *, known=False, audit=None):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, firmware, board=LineBoard(PORT), known=known)
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(bench.dm, FlashEngine(), EventBus(), TargetPool(), audit=audit)
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    return bench, board, client


def choose(client, name):
    return client.post("/api/device/firmware", json={"port": PORT, "firmware": name},
                       headers={"X-CSRF-Token": "tok"})


@contextmanager
def a_waiting_stop(monkeypatch, dm):
    """A STOP ALL that waits because another run holds the port."""
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    engine = BroadcastEngine(dm, _Bus(), answer_seconds=0)
    with dm.hold(PORT, dm.bind(PORT)):
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
        yield


@pytest.mark.parametrize("known", [False, True])
def test_clear_without_a_choice_does_not_erase_a_banner_or_identify(monkeypatch, tmp_path, known):
    bench, board, client = connected(monkeypatch, tmp_path, known=known)
    before = bench.dm.port_state(PORT)

    response = choose(client, "")

    assert response.status_code == 400
    assert "no firmware choice" in response.get_json()["error"].lower()
    assert bench.dm.get_device(PORT).firmware == "marauder"
    assert bench.dm.port_state(PORT) is before
    assert [cc.port for cc in BroadcastEngine(bench.dm, _Bus()).plan(
        BroadcastVerb.STOP_ALL).concrete] == [PORT]
    assert board.wire == []


def test_clear_restores_earlier_name_without_its_proof(monkeypatch, tmp_path):
    bench, board, client = connected(monkeypatch, tmp_path, known=True)
    chosen = choose(client, "ghost-esp")
    assert chosen.status_code == 200
    assert chosen.get_json()["port_state"] == PortState.UNKNOWN.value

    cleared = choose(client, "")

    assert cleared.status_code == 200
    assert cleared.get_json()["firmware"] == "marauder"
    assert cleared.get_json()["port_state"] == PortState.UNKNOWN.value
    assert (" While the board has this name, STOP ALL sends it only the stop line of marauder. "
            ) in cleared.get_json()["message"]
    assert [cc.port for cc in BroadcastEngine(bench.dm, _Bus()).plan(
        BroadcastVerb.STOP_ALL).concrete] == [PORT]
    assert board.wire == []


def test_clear_says_stop_all_has_no_line_for_the_restored_name(monkeypatch, tmp_path):
    bench, board, client = connected(monkeypatch, tmp_path, firmware="bruce", known=True)
    assert choose(client, "marauder").status_code == 200

    cleared = choose(client, "")
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert cleared.status_code == 200
    assert cleared.get_json()["firmware"] == "bruce"
    assert (" While the board has this name, a new press of STOP ALL sends it nothing: bruce has "
            "no STOP ALL line. The board may still be transmitting. ") in cleared.get_json()["message"]
    assert plan.concrete == []
    assert "STOP ALL sent this board nothing" in plan.skipped[0][2]
    assert "may still be transmitting" in plan.skipped[0][2]
    assert board.wire == []


def test_clear_of_a_choice_of_the_proved_name_says_it_is_still_identified(monkeypatch, tmp_path):
    bench, _board, client = connected(monkeypatch, tmp_path, known=True)
    assert choose(client, "marauder").status_code == 200

    cleared = choose(client, "").get_json()

    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert cleared["port_state"] == PortState.IDENTIFIED.value
    assert "unproven" not in cleared["message"]
    assert "has not proved" not in cleared["message"]


def test_choice_of_the_proved_name_does_not_say_it_is_unproved(monkeypatch, tmp_path):
    bench, _board, client = connected(monkeypatch, tmp_path, known=True)

    chosen = choose(client, "marauder").get_json()

    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert chosen["port_state"] == PortState.IDENTIFIED.value
    assert "identified this firmware on this connection" in chosen["message"]
    assert "has not proved" not in chosen["message"]


def test_clear_without_an_earlier_name_says_a_new_stop_sends_nothing(monkeypatch, tmp_path):
    bench, board, client = connected(monkeypatch, tmp_path, firmware="")
    assert choose(client, "ghost-esp").status_code == 200

    cleared = choose(client, "")
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert cleared.status_code == 200
    assert cleared.get_json()["firmware"] == ""
    assert NOTHING_NEW in cleared.get_json()["message"]
    assert plan.concrete == []
    assert "may still be transmitting" in plan.skipped[0][2]
    assert board.wire == []


@pytest.mark.parametrize("asked, words", [
    ("marauder", "The name was not changed. Choose it again when the stop has ended."),
    ("", "Your choice was not removed. Remove it again when the stop has ended.")],
    ids=["a choice", "a removal"])
def test_a_name_is_refused_between_the_lines_of_a_stop(monkeypatch, tmp_path, asked, words):
    audit = Audit()
    bench, board, client = connected(monkeypatch, tmp_path, firmware="", audit=audit)
    assert choose(client, "lxveos").status_code == 200
    before = list(audit.records)
    replies = []
    monkeypatch.setattr(bench.dm, "wait_for_answer",
                        lambda _binding: replies.append(choose(client, asked)))

    engine = BroadcastEngine(bench.dm, _Bus())
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert [(reply.status_code, reply.get_json()) for reply in replies] == [
        (409, {"error": f"STOP ALL is being sent to {PORT}. {words}"})] * 2
    assert (result.status, len(board.wire)) == ("sent", 3)
    assert audit.records == before
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced) == ("lxveos", True)
    assert choose(client, asked).status_code == 200


STILL_WAITS = f" A STOP ALL pressed earlier still waits for {PORT}. While the board "


@pytest.mark.parametrize("before, sends, wire", [
    ("", "has no name it sends only the stop line of ghost-esp.", ["stop"]),
    ("marauder", "keeps this name it sends only the stop line of marauder.", ["stopscan"]),
    ("bruce", "keeps this name it sends only the stop line of ghost-esp.", ["stop"]),
    ("lxvenode", "keeps this name it sends nothing.", []),
    ("meshtastic", "keeps this name it sends nothing.", [])])
def test_a_name_says_what_a_waiting_stop_sends_now(
        monkeypatch, tmp_path, joined_to_the_end, before, sends, wire):  # noqa: F811
    bench, board, client = connected(monkeypatch, tmp_path, firmware=before)
    plain = choose(client, "ghost-esp").get_json()["message"]
    with a_waiting_stop(monkeypatch, bench.dm):
        assert choose(client, "ghost-esp").get_json()["message"] == (
            plain + STILL_WAITS + "keeps this name it sends only the stop line of ghost-esp.")
        counted = choose(client, "lxveos").get_json()["message"]
        assert counted.endswith(
            STILL_WAITS + "keeps this name it sends only the 3 stop lines of lxveos.")
        cleared = choose(client, "").get_json()["message"]
        assert cleared.endswith(STILL_WAITS + sends)
    assert board.wire == wire
    assert choose(client, "ghost-esp").get_json()["message"] == plain
    assert choose(client, "").get_json()["message"] == cleared.partition(" A STOP ALL pressed")[0]


def test_a_board_that_leaves_while_a_stop_waits_was_promised_none(
        monkeypatch, tmp_path, joined_to_the_end):  # noqa: F811
    bench, board, client = connected(monkeypatch, tmp_path)
    assert choose(client, "ghost-esp").status_code == 200
    with a_waiting_stop(monkeypatch, bench.dm):
        message = choose(client, "").get_json()["message"]
        bench.dm.close_connection(PORT)
    assert board.wire == []
    assert "STOP ALL sends it only the stop line of marauder." in message
    assert "will send" not in message


def test_earlier_name_does_not_follow_choice_to_a_new_connection(monkeypatch, tmp_path):
    bench, board, client = connected(monkeypatch, tmp_path)
    assert choose(client, "ghost-esp").status_code == 200
    bench.replace(board, LineBoard(PORT))

    cleared = choose(client, "")

    assert cleared.status_code == 200
    assert cleared.get_json()["firmware"] == ""
    assert NOTHING_NEW in cleared.get_json()["message"]
