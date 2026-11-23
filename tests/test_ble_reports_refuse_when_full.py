"""The list of BLE reports keeps its first 200 and says how many it did not keep. A report it does
not keep still goes to the BLE history. Only a person removes a report: one, or all of them."""
from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.target_ingest import TargetIngestor
from src.protocols.marauder import MarauderProtocol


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


def test_a_full_list_keeps_its_first_200_reports():
    ingestor, connection = wired()

    _feed(connection, 201)

    rows = ingestor.ble_observations()
    assert len(rows) == 200
    assert rows[0]["label"] == "Label 0"
    assert rows[-1]["label"] == "Label 199"


def test_the_state_of_an_empty_list():
    ingestor, _ = wired()

    assert ingestor.ble_observations_state() == {
        "kept": 0, "limit": 200, "not_kept": 0, "full": False}


def test_the_state_of_a_full_list_counts_every_report_not_kept():
    ingestor, connection = wired()

    _feed(connection, 203)

    assert ingestor.ble_observations_state() == {
        "kept": 200, "limit": 200, "not_kept": 3, "full": True}


def test_the_state_is_not_full_below_the_limit():
    ingestor, connection = wired()

    _feed(connection, 199)

    assert ingestor.ble_observations_state() == {
        "kept": 199, "limit": 200, "not_kept": 0, "full": False}


def test_one_report_is_removed_by_its_id_and_makes_room():
    ingestor, connection = wired()
    _feed(connection, 201)
    second = ingestor.ble_observations()[1]["observation_id"]

    assert ingestor.remove_ble_observation(second) is True
    assert ingestor.remove_ble_observation(second) is False
    _feed(connection, 1, start=500)

    labels = [row["label"] for row in ingestor.ble_observations()]
    assert labels[:2] == ["Label 0", "Label 2"]
    assert labels[-1] == "Label 500"
    assert ingestor.ble_observations_state() == {
        "kept": 200, "limit": 200, "not_kept": 1, "full": True}


def test_an_id_the_list_does_not_hold_removes_nothing():
    ingestor, connection = wired()
    _feed(connection, 3)

    assert ingestor.remove_ble_observation("999") is False
    assert ingestor.remove_ble_observation("") is False
    assert len(ingestor.ble_observations()) == 3


def test_a_clear_empties_the_list_and_its_count_not_kept():
    ingestor, connection = wired()
    _feed(connection, 205)

    assert ingestor.clear_ble_observations() == 200

    assert ingestor.ble_observations() == []
    assert ingestor.ble_observations_state() == {
        "kept": 0, "limit": 200, "not_kept": 0, "full": False}
    _feed(connection, 1, start=900)
    assert [row["label"] for row in ingestor.ble_observations()] == ["Label 900"]


def test_a_report_the_list_does_not_keep_still_goes_to_the_history():
    history = History()
    ingestor, connection = wired(history)

    _feed(connection, 201)

    assert history.labels == [f"Label {index}" for index in range(201)]
    assert ingestor.journal_status()["receipts"]["queued"] == 201
