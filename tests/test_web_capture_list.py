"""/api/captures says what the capture list is beside its rows."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import capture_store
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.capture import CaptureRecord
from src.ui.web.app import create_app

TOKEN = {"X-CSRF-Token": "tok"}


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
    """The real app around a capture list of the test's own."""

    def __init__(self, store):
        self.store, self.records = store, Records()
        self.app, self.socketio = create_app(DeviceManager(), FlashEngine(), EventBus(),
                                             TargetPool(), audit=self.records,
                                             capture_store=store)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"


def _capture(n: int, **fields) -> CaptureRecord:
    return CaptureRecord(bssid=f"02:00:00:00:00:{n:02x}", capture_type="pmkid", **fields)


def test_the_list_s_state_stands_beside_its_rows():
    store = CaptureStore()
    store.add(_capture(1, ssid="LabNet"))
    body = Rig(store).client.get("/api/captures").get_json()

    assert [row["ssid"] for row in body["captures"]] == ["LabNet"]
    assert {name: value for name, value in body.items() if name != "captures"} == {
        "kept": 1, "limit": 5000, "refused": 0, "full": False, "unread": 0, "saved": True,
        "problem": ""}


def test_a_full_list_says_so_in_the_answer(monkeypatch):
    monkeypatch.setattr(capture_store, "MOST", 2)
    store = CaptureStore()
    for n in range(3):
        store.add(_capture(n))
    body = Rig(store).client.get("/api/captures").get_json()

    assert (len(body["captures"]), body["full"], body["refused"], body["limit"]) == (2, True, 1, 2)
