"""The capture list keeps what it holds: a full list refuses a new capture, and nothing of the
list is thrown away by the app on its own."""

from __future__ import annotations

import logging

from src.core import capture_store
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus
from src.models.capture import CaptureRecord


def _capture(n: int, **fields) -> CaptureRecord:
    return CaptureRecord(bssid=f"02:00:00:{n >> 16 & 255:02x}:{n >> 8 & 255:02x}:{n & 255:02x}",
                         capture_type="pmkid", **fields)


def _full_store(bus: EventBus | None = None) -> CaptureStore:
    store = CaptureStore(bus)
    for n in range(capture_store.MOST):
        assert store.add(_capture(n)) is True
    return store


# -- the limit ------------------------------------------------------------------------------------

def test_the_list_keeps_five_thousand_captures():
    assert capture_store.MOST == 5000


def test_a_full_list_keeps_what_it_holds_and_refuses_a_new_capture():
    store = _full_store()

    assert store.add(_capture(capture_store.MOST)) is None
    assert store.count == capture_store.MOST
    assert store.get(_capture(0).key) is not None
    assert store.get(_capture(capture_store.MOST).key) is None


def test_a_capture_of_a_key_the_full_list_holds_is_merged_in():
    store = _full_store()

    assert store.add(_capture(0, ssid="LabNet")) is False
    merged = store.get(_capture(0).key)
    assert (merged.times_seen, merged.ssid) == (2, "LabNet")
    assert store.count == capture_store.MOST


def test_after_a_delete_the_list_has_room_for_the_next_new_capture():
    store = _full_store()
    assert store.remove(_capture(7).key) is not None

    assert store.add(_capture(capture_store.MOST)) is True
    assert store.get(_capture(capture_store.MOST).key) is not None
    assert store.add(_capture(capture_store.MOST + 1)) is None


# -- a refusal is said ------------------------------------------------------------------------------

FULL_WORDS = ("The capture list is full: it keeps 5,000 captures. New captures are not kept until "
              "some are deleted.")


def _refusals(bus: EventBus) -> list[dict]:
    said: list[dict] = []
    bus.subscribe("capture.refused", lambda _topic, payload: said.append(payload))
    return said


def test_the_first_refusal_while_the_list_is_full_is_said_once(caplog):
    bus = EventBus()
    said = _refusals(bus)
    store = _full_store(bus)

    with caplog.at_level(logging.WARNING, logger="src.core.capture_store"):
        for n in range(3):
            assert store.add(_capture(capture_store.MOST + n)) is None

    assert said == [{"limit": 5000}]
    assert [r.getMessage() for r in caplog.records if r.name == "src.core.capture_store"] == [
        FULL_WORDS]


def test_a_refusal_is_said_again_once_the_list_has_had_room_and_filled_again():
    bus = EventBus()
    said = _refusals(bus)
    store = _full_store(bus)
    store.add(_capture(capture_store.MOST))
    store.remove(_capture(0).key)

    assert store.add(_capture(capture_store.MOST + 1)) is True
    assert store.add(_capture(capture_store.MOST + 2)) is None
    assert said == [{"limit": 5000}, {"limit": 5000}]


def test_a_list_says_what_it_is_in_one_call():
    store = CaptureStore()
    assert store.state() == {"kept": 0, "limit": 5000, "refused": 0, "full": False,
                             "unread": 0, "saved": True, "problem": ""}

    store.add(_capture(1))
    store.add(_capture(1))
    assert store.state()["kept"] == 1


def test_a_full_list_says_it_is_full_and_counts_every_capture_it_did_not_keep():
    store = _full_store()
    assert store.state()["full"] is True
    assert store.state()["refused"] == 0

    for n in range(3):
        store.add(_capture(capture_store.MOST + n))
    store.add(_capture(0))

    assert (store.state()["kept"], store.state()["refused"]) == (capture_store.MOST, 3)


def test_a_list_one_short_of_full_is_not_full():
    store = _full_store()
    store.remove(_capture(0).key)
    assert store.state()["full"] is False


def test_a_refusal_never_raises_into_the_caller():
    bus = EventBus()

    def broken(_topic, _payload):
        raise RuntimeError("a subscriber that fails")

    bus.subscribe("capture.refused", broken)
    store = _full_store(bus)
    assert store.add(_capture(capture_store.MOST)) is None
