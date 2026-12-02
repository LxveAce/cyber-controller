"""Accepted firmware choices and clears leave a named audit record."""
from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


class Audit:
    def __init__(self):
        self.records = []

    def record(self, action, details):
        self.records.append((action, details))


def test_choice_and_clear_record_who_and_both_firmware_names(monkeypatch, tmp_path):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=False)
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    audit = Audit()
    app, _ = create_app(bench.dm, FlashEngine(), EventBus(), TargetPool(), audit=audit)
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
        session["user"] = "admin"

    def post(name):
        return client.post("/api/device/firmware", json={"port": PORT, "firmware": name},
                           headers={"X-CSRF-Token": "tok"})

    before = len(audit.records)
    assert post("flipper").status_code == 200
    assert post("").status_code == 200

    added = audit.records[before:]
    assert added == [
        ("device_firmware_chosen", {"ip": "127.0.0.1", "user": "admin", "port": PORT,
                                    "from_firmware": "marauder", "to_firmware": "flipper"}),
        ("device_firmware_cleared", {"ip": "127.0.0.1", "user": "admin", "port": PORT,
                                     "from_firmware": "flipper", "to_firmware": "marauder"}),
    ]
    assert board.wire == []
