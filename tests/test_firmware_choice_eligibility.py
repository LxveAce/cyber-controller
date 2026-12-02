"""The web choice is for a line based board with its own commands."""
from __future__ import annotations

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    raw = False

    def __init__(self, port):
        super().__init__(port)
        self.byte_listeners = []

    def set_dtr(self, value):
        self.dtr = value

    def on_bytes(self, cb):
        self.byte_listeners.append(cb)

    def remove_byte_callback(self, cb):
        self.byte_listeners.remove(cb)

    def remove_state_callback(self, cb):
        pass


@pytest.mark.parametrize("firmware", ["meshtastic", "lxvenode"])
def test_route_refuses_a_stream_or_node_without_a_board_write(monkeypatch, tmp_path, firmware):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    CrossCommHub(bench.dm)
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(bench.dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"

    response = client.post("/api/device/firmware", json={"port": PORT, "firmware": firmware},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert "Identify" in response.get_json()["error"]
    assert bench.dm.get_device(PORT).firmware == "marauder"
    assert (board.wire, board.raw) == ([], False)


def test_direct_legacy_node_choice_cannot_claim_that_a_plain_board_has_nothing_to_stop(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    assert bench.dm.set_firmware(PORT, "lxvenode", forced=True, require_live=True)

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert board.wire == []
    assert "nothing of its own to stop" not in plan.skipped[0][2]
    assert "may still be transmitting" in plan.skipped[0][2]
