"""The BLE reports say through the web whether their list is full, and a person removes one report
or all of them."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.protocols.marauder import MarauderProtocol
from src.ui.web.app import create_app

FULL = ("The BLE report list is full: it keeps 200 reports. Later ones are not kept until some "
        "are removed.")


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class ScanInput:
    port = "SYNTHETIC_BLE"

    def on_line(self, callback):
        self.feed = callback


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    """The real app and hub, fed BLE reports by the test."""

    def __init__(self, ble_history=None):
        self.hub, self.records = CrossCommHub(DeviceManager()), Records()
        self.app, _ = create_app(self.hub.dm, FlashEngine(), self.hub.bus, self.hub.pool,
                                 audit=self.records, ble_history=ble_history)
        self.app.config["cc_hub"] = self.hub
        self.board = ScanInput()
        self.hub.ingestor.attach(self.board, MarauderProtocol())
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"

    def feed(self, count, start=0):
        for index in range(start, start + count):
            self.board.feed(f"-60 Device: Label {index}")


def test_the_reports_say_their_list_has_room():
    rig = Rig()
    rig.feed(2)

    body = rig.client.get("/api/ble-observations").get_json()

    assert [row["label"] for row in body.pop("observations")] == ["Label 0", "Label 1"]
    assert body == {"available": True, "kept": 2, "limit": 200, "not_kept": 0, "full": False}


def test_a_full_list_of_reports_says_so_in_words():
    rig = Rig()
    rig.feed(202)

    body = rig.client.get("/api/ble-observations").get_json()

    assert len(body.pop("observations")) == 200
    assert body == {"available": True, "kept": 200, "limit": 200, "not_kept": 2, "full": True,
                    "message": FULL}


def test_with_no_hub_there_are_no_reports():
    rig = Rig()
    del rig.app.config["cc_hub"]

    assert rig.client.get("/api/ble-observations").get_json() == {
        "available": False, "observations": []}
