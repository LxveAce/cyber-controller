"""The drive recorder's save, and what one row that cannot be written costs."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from src.core.drive import recorder
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from tests.test_drive_recorder import sighting

FULL = "Recording queue full. Some rows are missing."


@pytest.fixture(autouse=True)
def no_upkeep(monkeypatch):
    monkeypatch.setattr(recorder, "Thread", Mock())


@pytest.mark.parametrize("policy", ["representative", "full"])
@pytest.mark.parametrize("placed", [False, True])
@pytest.mark.parametrize("spoiled", [{"name": "\ud800"}, {"rssi": float("nan")}])
def test_one_sighting_that_cannot_be_written_costs_itself_alone(tmp_path, policy, placed, spoiled):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    live = DriveRecorder(store, session, None, {"row_policy": policy}, None)
    where = dict(lat=1.0, lon=2.0) if placed else {}
    heard = [replace(sighting(100 + i, i), **where) for i in range(5)]
    heard[1] = replace(heard[1], **spoiled)
    for obs in heard[:4]:
        live.on_observation(obs)
    live.checkpoint()
    assert live.counters()["dropped"] == 1
    assert [w.text for w in live.warnings()] == [FULL]
    live.on_observation(heard[4])
    saved = live.finish(True)
    assert (saved.state, saved.counts["rows"], saved.counts["dropped"]) == ("stopped", 4, 1)
    assert [w.text for w in saved.warnings] == [FULL]
    assert store.load(session.id) == saved
    rows = store.read(session.id, "observations", 0, 10).rows
    assert [(row["heard_at"], row["seq"]) for row in rows] == [(100, 1), (102, 2), (103, 3), (104, 4)]


def test_a_sighting_that_cannot_be_written_changes_nothing_of_its_device(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "survey")
    live = DriveRecorder(store, session, None, {}, None)
    good = replace(sighting(100, rssi=-60), lat=1.0, lon=2.0)
    live.on_observation(good)
    live.on_observation(replace(good, heard_at=101, rssi=-40, name="\ud800"))
    assert live.finish(True).counts["dropped"] == 1
    row, = store.read(session.id, "observations", 0, 10).rows
    assert (row["rssi"], row["name"]) == (-60, "test")
