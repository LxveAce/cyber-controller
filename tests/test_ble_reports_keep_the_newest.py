"""The list of BLE reports shows the newest: at its limit a new report is taken in and the oldest
goes, and the list counts what went. Every report still goes to the BLE history. Otherwise only a
person removes a report: one, or all of them."""
from __future__ import annotations

import itertools
from types import SimpleNamespace
from typing import get_type_hints

import pytest

from src.core import target_ingest
from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.marauder import MarauderProtocol

LIMIT = 3


@pytest.fixture(autouse=True)
def small(monkeypatch):
    monkeypatch.setattr(target_ingest, "BLE_REPORTS_KEPT", LIMIT)


class FakeConnection:
    port = "SYNTHETIC_BLE"

    def __init__(self):
        self.callbacks = []

    def on_line(self, callback):
        self.callbacks.append(callback)

    def remove_line_callback(self, callback):
        self.callbacks.remove(callback)

    def feed(self, line):
        for callback in list(self.callbacks):
            callback(line)


class History:
    """A BLE history that takes every report it is offered."""

    def __init__(self):
        self.labels = []

    def submit(self, fact):
        self.labels.append(fact["label"])
        return "queued"


def wired(history=None):
    ingestor = TargetIngestor(TargetPool(EventBus()), journal=history)
    connection = FakeConnection()
    ingestor.attach(connection, MarauderProtocol())
    return ingestor, connection


def _feed(connection, count, start=0):
    for index in range(start, start + count):
        connection.feed(f"-60 Device: Label {index}")


def _labels(ingestor):
    return [row["label"] for row in ingestor.ble_observations()]


def _state(ingestor):
    """The counts of the list, after holding that its reports come with them."""
    state = ingestor.ble_observations_state()
    assert state.pop("observations") == ingestor.ble_observations()
    return state


def test_a_full_list_takes_a_new_report_and_lets_the_oldest_go():
    ingestor, connection = wired()

    _feed(connection, LIMIT + 1)

    assert _labels(ingestor) == [f"Label {index}" for index in range(1, LIMIT + 1)]


def test_the_state_of_an_empty_list():
    ingestor, _ = wired()

    assert _state(ingestor) == {
        "kept": 0, "limit": LIMIT, "dropped": 0, "full": False,
        "removed_since_cleared": False}


def test_the_state_of_a_full_list_counts_every_report_that_went():
    ingestor, connection = wired()

    _feed(connection, LIMIT + 3)

    assert _state(ingestor) == {
        "kept": LIMIT, "limit": LIMIT, "dropped": 3, "full": True,
        "removed_since_cleared": False}


def test_a_full_list_is_full_before_anything_went():
    ingestor, connection = wired()

    _feed(connection, LIMIT)

    assert _state(ingestor) == {
        "kept": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
        "removed_since_cleared": False}


def test_the_state_is_not_full_below_the_limit():
    ingestor, connection = wired()

    _feed(connection, LIMIT - 1)

    assert _state(ingestor) == {
        "kept": LIMIT - 1, "limit": LIMIT, "dropped": 0, "full": False,
        "removed_since_cleared": False}


def test_a_report_kept_is_given_back_and_one_not_kept_gives_none():
    ingestor, connection = wired()
    port = connection.port
    epoch = ingestor._ble_sessions[port][0]
    report = {"label": "Tag", "rssi": -60, "reported_index": None, "format": "live",
              "label_truncated": False, "addressable": False}
    retain = ingestor._retain_ble_observation

    kept = retain(SimpleNamespace(data=report), port, epoch)

    assert kept == ingestor.ble_observations()[-1] and kept["label"] == "Tag"
    assert retain(SimpleNamespace(data=None), port, epoch) is None
    assert retain(SimpleNamespace(data={**report, "rssi": 500}), port, epoch) is None
    assert retain(SimpleNamespace(data=report), port, epoch + 1) is None
    assert len(ingestor.ble_observations()) == 1
    assert get_type_hints(TargetIngestor._retain_ble_observation)["return"] == dict | None


def test_the_words_of_reports_that_went():
    went = {"kept": 200, "limit": 200, "dropped": 1234, "full": True,
            "removed_since_cleared": False}
    counted = ("Since the list was last cleared, 1,234 older scan reports went from it while it "
               "was full.")
    assert target_ingest.reports_went(went) == (
        "The list shows the 200 newest scan reports. 1,234 older ones have gone from the list "
        "since it was last cleared.")
    assert target_ingest.reports_went({**went, "kept": 199, "full": False}) == counted
    assert target_ingest.reports_went({**went, "removed_since_cleared": True}) == counted
    assert target_ingest.reports_went({**went, "dropped": 0}) is None
    assert target_ingest.reports_went(
        {**went, "dropped": 0, "removed_since_cleared": True}) is None
    assert target_ingest.reports_went({**went, "kept": 1200, "limit": 1200}).startswith(
        "The list shows the 1,200 newest scan reports.")


def test_the_words_of_a_full_list_of_one_report():
    went = {"kept": 1, "limit": 1, "dropped": 1, "full": True, "removed_since_cleared": False}

    assert target_ingest.reports_went(went) == (
        "The list shows the 1 newest scan report. 1 older one has gone from the list since it "
        "was last cleared.")


#: What can happen to the list: a new report, a person's remove of the newest, of the oldest or
#: of one between, and a clear.
STEPS = ("add", "newest", "oldest", "middle", "clear")


def said_truly(said, kept: list, seen: list, went: int) -> bool:
    """Whether *said* is true of a list of LIMIT that shows *kept*, after *seen* came into it
    since it was last cleared and *went* of them went because it was full. Only a list that
    shows the LIMIT newest of what came may say so."""
    if not went:
        return said is None
    newest = (f"The list shows the {LIMIT} newest scan reports. {went} "
              f"{'older one has' if went == 1 else 'older ones have'} gone from the list since "
              "it was last cleared.")
    counted = (f"Since the list was last cleared, {went} older scan "
               f"report{'' if went == 1 else 's'} went from it while it was full.")
    return said == counted or (said == newest and kept == seen[-LIMIT:])


def test_what_the_list_says_is_true_in_every_order_of_adds_removes_and_clears():
    ingestor, connection = wired()
    orders = 0
    for length in range(1, 7):
        for steps in itertools.product(STEPS, repeat=length):
            ingestor.clear_ble_observations()
            kept, seen, went = [], [], 0
            for step in steps:
                if step == "add":
                    if len(kept) == LIMIT:
                        kept.pop(0)
                        went += 1
                    _feed(connection, 1, start=len(seen))
                    kept.append(f"Label {len(seen)}")
                    seen.append(kept[-1])
                elif step == "clear":
                    ingestor.clear_ble_observations()
                    kept, seen, went = [], [], 0
                elif kept:
                    at = {"newest": -1, "oldest": 0, "middle": len(kept) // 2}[step]
                    rows = ingestor.ble_observations()
                    assert ingestor.remove_ble_observation(rows[at]["observation_id"]) is True
                    kept.pop(at)
            state = ingestor.ble_observations_state()
            assert _labels(ingestor) == kept and state["dropped"] == went, steps
            assert said_truly(target_ingest.reports_went(state), kept, seen, went), steps
            orders += 1
    assert orders == sum(len(STEPS) ** length for length in range(1, 7))


def test_one_report_is_removed_by_its_id_and_makes_room():
    ingestor, connection = wired()
    _feed(connection, LIMIT)
    second = ingestor.ble_observations()[1]["observation_id"]

    assert ingestor.remove_ble_observation(second) is True
    assert ingestor.remove_ble_observation(second) is False
    _feed(connection, 1, start=500)

    assert _labels(ingestor) == ["Label 0", "Label 2", "Label 500"]
    assert _state(ingestor) == {
        "kept": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
        "removed_since_cleared": True}


def test_an_id_the_list_does_not_hold_removes_nothing():
    ingestor, connection = wired()
    _feed(connection, 3)

    assert ingestor.remove_ble_observation("999") is False
    assert ingestor.remove_ble_observation("") is False
    assert len(ingestor.ble_observations()) == 3


def test_a_clear_empties_the_list_and_its_count_that_went():
    ingestor, connection = wired()
    _feed(connection, LIMIT + 5)

    assert ingestor.clear_ble_observations() == LIMIT

    assert ingestor.ble_observations() == []
    assert _state(ingestor) == {
        "kept": 0, "limit": LIMIT, "dropped": 0, "full": False,
        "removed_since_cleared": False}
    _feed(connection, 1, start=900)
    assert _labels(ingestor) == ["Label 900"]


def test_every_report_goes_to_the_history_whether_or_not_an_older_one_went():
    history = History()
    ingestor, connection = wired(history)

    _feed(connection, LIMIT + 1)

    assert history.labels == [f"Label {index}" for index in range(LIMIT + 1)]
    assert ingestor.journal_status()["receipts"]["queued"] == LIMIT + 1
