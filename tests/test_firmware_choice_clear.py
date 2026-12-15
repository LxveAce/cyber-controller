"""Clearing a choice restores this connection's earlier name without retaining proof."""
from __future__ import annotations

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import PortState
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def connected(monkeypatch, tmp_path, firmware="marauder", *, known=False):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, firmware, board=LineBoard(PORT), known=known)
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(bench.dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    return bench, board, client


def choose(client, name):
    return client.post("/api/device/firmware", json={"port": PORT, "firmware": name},
                       headers={"X-CSRF-Token": "tok"})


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
    assert "STOP ALL" in cleared.get_json()["message"]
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
    assert "STOP ALL will send this board nothing" in cleared.get_json()["message"]
    assert "bruce has no STOP ALL line" in cleared.get_json()["message"]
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


def test_clear_without_an_earlier_name_says_stop_will_skip(monkeypatch, tmp_path):
    bench, board, client = connected(monkeypatch, tmp_path, firmware="")
    assert choose(client, "ghost-esp").status_code == 200

    cleared = choose(client, "")
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert cleared.status_code == 200
    assert cleared.get_json()["firmware"] == ""
    assert "STOP ALL" in cleared.get_json()["message"]
    assert "skip" in cleared.get_json()["message"].lower()
    assert plan.concrete == []
    assert "may still be transmitting" in plan.skipped[0][2]
    assert board.wire == []


def test_earlier_name_does_not_follow_choice_to_a_new_connection(monkeypatch, tmp_path):
    bench, board, client = connected(monkeypatch, tmp_path)
    assert choose(client, "ghost-esp").status_code == 200
    bench.replace(board, LineBoard(PORT))

    cleared = choose(client, "")

    assert cleared.status_code == 200
    assert cleared.get_json()["firmware"] == ""
    assert "skip" in cleared.get_json()["message"].lower()
