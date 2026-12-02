"""A firmware choice cannot move a board's line while its gate is showing."""
from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from tests.support.sim_gate import PROMPT
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def test_gate_refuses_choice_without_moving_line(monkeypatch, tmp_path):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    board.prints(PROMPT)
    assert bench.dm.gate(PORT) is not None
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(bench.dm, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"

    response = client.post("/api/device/firmware", json={"port": PORT, "firmware": "flipper"},
                           headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 409
    assert "Unlock" in response.get_json()["error"]
    assert not bench.dm.set_firmware(PORT, "flipper", forced=True, require_live=True)
    assert bench.dm.get_device(PORT).firmware == "marauder"
    assert (board.dtr, board.wire) == (False, [])
