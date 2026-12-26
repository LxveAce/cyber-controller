"""A full BLE history kept in memory is emptied by a person through the web, and by nothing else."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core.ble_fact_projection import project_addressed
from src.core.ble_history_policy import decide_ble_history_policy
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.target_ingest import TargetIngestor
from src.protocols.marauder import MarauderProtocol
from src.ui.web.app import create_app
from src.ui.web.ble_history_runtime import BleHistoryRuntime
from tests.support.web_inputs import web_inputs as web_inputs

TOKEN = {"X-CSRF-Token": "tok"}
NOT_HERE = "The BLE history is not kept in memory, so there is nothing to clear here."
_SRC = {"port": "COM1", "firmware": "fw", "connection_id": "1"}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path, web_inputs):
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


def test_an_empty_history_in_memory_is_cleared_with_a_count_of_none():
    history = _history({"ble_history": {"mode": "memory"}})
    rig = Rig(history)

    answer = rig.client.post("/api/ble-history/clear", headers=TOKEN)

    assert (answer.status_code, answer.get_json()) == (200, {"status": "cleared", "count": 0})
    assert rig.records.made == [("ble_history_cleared", {"user": "admin", "count": 0})]
    history.close()


class Refuses(BleHistoryRuntime):
    """A history that fails to clear for a reason of its own."""

    def clear(self):
        raise RuntimeError("the journal is closing")


def test_a_history_that_fails_to_clear_for_another_reason_is_not_said_to_be_elsewhere():
    rig = Rig(Refuses(decide_ble_history_policy({"ble_history": {"mode": "memory"}})))
    rig.app.config["PROPAGATE_EXCEPTIONS"] = False

    answer = rig.client.post("/api/ble-history/clear", headers=TOKEN)

    assert answer.status_code == 500
    assert rig.records.made == []


class Board:
    port = "COM1"

    def on_line(self, callback):
        self.feed = callback


def test_reading_and_reporting_into_a_full_history_never_empty_it():
    rig = Rig(_full_history())
    ingestor = TargetIngestor(TargetPool(), journal=rig.history.sink)
    board = Board()
    ingestor.attach(board, MarauderProtocol())

    first = rig.client.get("/api/ble-history?limit=5").get_json()
    rig.client.get(f"/api/ble-history?limit=5&cursor={first['cursor']}")
    board.feed("-60 Device: Label 1")
    rig.client.get("/api/ble-history")

    assert rig.history.status()["kept"] == 4096
    assert ingestor.journal_status()["receipts"]["rejected:full"] == 1
    rig.history.close()


def _clears(source: Path) -> list[tuple[str, str, str]]:
    """Every call of clear() on a BLE history, its journal or its sink, and on the history itself
    from inside it: the file, the function it is in and what it clears."""
    found = []

    class Walk(ast.NodeVisitor):
        def __init__(self, name):
            self.name, self.inside = name, ["-"]

        def visit_FunctionDef(self, node):
            self.inside.append(node.name)
            self.generic_visit(node)
            self.inside.pop()

        def visit_Call(self, node):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "clear":
                what = ast.unparse(node.func.value)
                own = what == "self" and self.name.endswith(("ble_journal.py",
                                                             "ble_history_runtime.py"))
                if own or any(word in what.lower() for word in ("journal", "history", "sink")):
                    found.append((self.name, self.inside[-1], what))
            self.generic_visit(node)

    for path in sorted(source.rglob("*.py")):
        Walk(path.relative_to(source).as_posix()).visit(ast.parse(path.read_text("utf-8")))
    return found


def test_only_the_route_clears_the_history():
    source = Path(__file__).resolve().parents[1] / "src"

    assert _clears(source) == [("ui/web/app.py", "api_ble_history_clear", "ble_history"),
                               ("ui/web/ble_history_runtime.py", "clear", "self._journal")]
