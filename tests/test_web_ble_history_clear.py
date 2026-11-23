"""A full BLE history kept in memory is emptied by a person through the web, and by nothing else."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core.ble_fact_projection import project_addressed
from src.core.ble_history_policy import decide_ble_history_policy
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from src.ui.web.ble_history_runtime import BleHistoryRuntime

TOKEN = {"X-CSRF-Token": "tok"}
NOT_HERE = "The BLE history is not kept in memory, so there is nothing to clear here."
_SRC = {"port": "COM1", "firmware": "fw", "connection_id": "1"}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app around a BLE history of the test's own."""

    def __init__(self, history):
        self.history, self.records = history, Records()
        self.app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                 audit=self.records, ble_history=history)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"


def _fact(i: int) -> dict:
    return project_addressed({"mac": f"aa:bb:cc:dd:{i >> 8:02x}:{i & 0xff:02x}", "rssi": -50},
                             _SRC)


def _history(settings) -> BleHistoryRuntime:
    history = BleHistoryRuntime(decide_ble_history_policy(settings))
    history.start()
    return history


def _full_history() -> BleHistoryRuntime:
    history = _history({"ble_history": {"mode": "memory"}})
    for i in range(4096):
        assert history.sink.submit(_fact(i)) == "queued"
    assert history.sink.submit(_fact(4096)) == "rejected:full"
    return history


def test_a_full_history_in_memory_is_emptied_and_takes_a_row_again():
    rig = Rig(_full_history())

    answer = rig.client.post("/api/ble-history/clear", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"status": "cleared", "count": 4096})
    assert rig.records.made == [("ble_history_cleared", {"user": "admin", "count": 4096})]
    assert rig.history.sink.submit(_fact(5000)) == "queued"
    body = rig.client.get("/api/ble-history").get_json()
    assert len(body["rows"]) == 1
    assert body["status"]["full"] is False
    rig.history.close()


@pytest.mark.parametrize("settings", [
    {"ble_history": {"mode": "disabled"}},
    {"ble_history": {"mode": "persistent", "plaintext_ack": True}},
    {},
])
def test_a_history_not_kept_in_memory_is_409_with_words(settings):
    rig = Rig(_history(settings))

    answer = rig.client.post("/api/ble-history/clear", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (409, {"error": NOT_HERE})
    assert rig.records.made == []


def test_with_no_history_at_all_it_is_409_with_words():
    rig = Rig(None)

    answer = rig.client.post("/api/ble-history/clear", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (409, {"error": NOT_HERE})
    assert rig.records.made == []


def test_a_clear_needs_the_request_token_and_a_session():
    rig = Rig(_full_history())

    without_token = rig.client.post("/api/ble-history/clear")
    without_session = rig.app.test_client().post("/api/ble-history/clear", headers=TOKEN)

    assert (without_token.status_code, without_session.status_code) == (403, 401)
    assert rig.history.status()["kept"] == 4096
    assert rig.records.made == []
    rig.history.close()


def test_only_the_route_clears_the_history():
    source = Path(__file__).resolve().parents[1] / "src"
    calls = [(str(path.relative_to(source)), call) for path in sorted(source.rglob("*.py"))
             for call in re.findall(r"\w*history\w*\s*\.\s*clear\s*\(", path.read_text("utf-8"))]

    assert calls == [(str(Path("ui/web/app.py")), "ble_history.clear(")]
