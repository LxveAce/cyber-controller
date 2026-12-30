"""A full BLE history refuses new entries. Targets, reports, observers and tail detection
must still see everything they would see with history disabled.
"""
from __future__ import annotations

import functools
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.core import target_ingest
from src.core.ble_history_policy import decide_ble_history_policy
from src.core.ble_journal import JournalLimits
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.tail_detect import PersistenceTracker, listen_for_tails
from src.protocols.base import ParsedEvent
from src.ui.web import ble_history_runtime
from src.ui.web.app import create_app
from src.ui.web.ble_history_runtime import BleHistoryRuntime

ROWS = 3
NEW_MAC = "02:cc:00:00:00:01"
REPORT = "Beacon X"


@pytest.fixture(autouse=True)
def _setup(monkeypatch, tmp_path):
    monkeypatch.setattr(ble_history_runtime, "JournalLimits",
                        functools.partial(JournalLimits, max_mem_rows=ROWS))
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class Tracker(PersistenceTracker):
    """Tail detection on the test's clock: the time the app hands in is set aside."""

    def __init__(self):
        super().__init__(window_seconds=300, num_windows=4)
        self.now = 0.0

    def tails(self, now, min_persistence=0.5):
        return super().tails(self.now, min_persistence)


class Board:
    port = "COM9"

    def on_line(self, callback):
        self.feed = callback


def _found(mac: str) -> ParsedEvent:
    return ParsedEvent(event_type="ble_found", raw=mac,
                       data={"mac": mac, "name": "", "rssi": -60, "type": "public"})


class Says:
    """A protocol that reads each line as the event the test gave it."""

    protocol_name = "fake-fw"
    events = {
        **{f"old-{n}": _found(f"02:aa:00:00:00:0{n}") for n in range(ROWS)},
        "new": _found(NEW_MAC),
        "report": ParsedEvent(event_type="ble_observation", raw="report", data={
            "label": REPORT, "rssi": -70, "reported_index": None, "format": "live",
            "label_truncated": False, "addressable": False}),
    }

    def parse_line(self, line):
        return self.events.get(line)


class Rig:
    def __init__(self, history: BleHistoryRuntime | None):
        self.history = history
        if history is None:
            self.hub = CrossCommHub(DeviceManager())
        else:
            history.start()
            self.hub = CrossCommHub(DeviceManager(), defer=True)
            self.hub.initialize(journal=history.sink)
        self.tracker = Tracker()
        listen_for_tails(self.hub.feed, self.tracker)
        app, _ = create_app(self.hub.dm, FlashEngine(), self.hub.bus, self.hub.pool,
                            tail_tracker=self.tracker, ble_history=history)
        app.config["cc_hub"] = self.hub
        self.app = app
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        self.observed: list[tuple[str, str]] = []
        self.hub.ingestor.add_event_observer(
            lambda ev, port: self.observed.append(
                (ev.event_type, ev.data.get("mac") or ev.data.get("label"))))
        self.board = Board()
        self.hub.ingestor.attach(self.board, Says())

    def get(self, path):
        return self.client.get(path).get_json()

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()
        self.hub.close()
        if self.history is not None:
            self.history.close()


@pytest.fixture(params=["full history", "no history"])
def rig(request, monkeypatch):
    history = None
    if request.param == "full history":
        history = BleHistoryRuntime(decide_ble_history_policy({"ble_history": {"mode": "memory"}}))
    made = Rig(history)
    request.addfinalizer(made.close)
    clock = SimpleNamespace(time=lambda: made.tracker.now, monotonic=time.monotonic)
    monkeypatch.setattr(target_ingest, "time", clock)
    for n in range(ROWS):
        made.board.feed(f"old-{n}")
    assert made.hub.feed.idle(10)
    made.observed.clear()
    return made


def _history_rows(rig):
    return [(row["seq"], row["address"]) for row in rig.get("/api/ble-history")["rows"]]


def _receipts(rig):
    return rig.hub.ingestor.journal_status()["receipts"]


def test_a_new_device_has_its_row_in_the_target_list(rig):
    before = rig.history and _history_rows(rig)

    rig.board.feed("new")

    rows = rig.get("/api/targets")
    assert [(row["target_type"], row["mac"]) for row in rows][-1] == ("ble", NEW_MAC)
    assert len(rows) == ROWS + 1
    if rig.history:
        assert len(before) == ROWS and _history_rows(rig) == before
        assert rig.history.status()["full"] is True
        assert _receipts(rig)["rejected:full"] == 1 and _receipts(rig)["queued"] == ROWS


def test_a_new_report_has_its_row_in_the_ble_reports(rig):
    before = rig.history and _history_rows(rig)

    rig.board.feed("report")

    shown = rig.get("/api/ble-observations")
    assert [row["label"] for row in shown["observations"]] == [REPORT]
    assert shown["kept"] == 1 and shown["dropped"] == 0
    if rig.history:
        assert _history_rows(rig) == before
        assert _receipts(rig)["rejected:full"] == 1


def test_an_event_observer_hears_the_new_device_and_the_new_report(rig):
    rig.board.feed("new")
    rig.board.feed("report")

    assert rig.observed == [("ble_found", NEW_MAC), ("ble_observation", REPORT)]


def test_a_device_seen_in_four_windows_is_named_as_a_tail(rig):
    for window in range(4):
        rig.tracker.now = window * 300.0
        rig.board.feed("new")
        assert rig.hub.feed.idle(10)

    tails = rig.get("/api/tails")
    assert [(tail["device"], tail["windows"]) for tail in tails] == [(f"ble:{NEW_MAC}", 4)]
    if rig.history:
        assert _receipts(rig)["rejected:full"] == 4
        assert rig.hub.ingestor.journal_status()["last_result"] == "rejected:full"
