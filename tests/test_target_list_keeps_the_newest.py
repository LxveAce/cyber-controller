"""A full target list keeps the targets seen most recently: a new target is taken in and the one
seen longest ago goes. Otherwise only a person removes a target: one by its key, or all of them."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.core import cross_comm
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.models.target import Target, TargetType

LIMIT = 3


def _ap(n: int, **fields) -> Target:
    return Target(mac=f"02:00:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.AP,
                  **fields)


def _ble(n: int, **fields) -> Target:
    return Target(mac=f"02:bb:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.BLE,
                  **fields)


class Heard:
    """Every event of the bus, in order."""

    def __init__(self, bus: EventBus) -> None:
        self.events: list[tuple[str, dict]] = []
        bus.subscribe("*", lambda topic, payload: self.events.append((topic, payload)))

    def of(self, topic: str) -> list[dict]:
        return [payload for name, payload in self.events if name == topic]

    def topics(self) -> list[str]:
        return [name for name, _ in self.events]


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", LIMIT)


@pytest.fixture
def full(small) -> tuple[TargetPool, Heard]:
    bus = EventBus()
    pool = TargetPool(bus)
    for n in range(LIMIT):
        assert pool.add(_ap(n)) is True
    return pool, Heard(bus)


def _keys(pool: TargetPool) -> list[str]:
    return [target.key for target in pool.all()]


def test_the_target_list_holds_5000():
    assert TargetPool().state()["limit"] == 5000


def test_a_full_list_takes_a_new_target_and_lets_the_one_seen_longest_ago_go(full):
    pool, heard = full

    assert pool.add(_ap(LIMIT)) is True

    assert _keys(pool) == [_ap(1).key, _ap(2).key, _ap(LIMIT).key]
    assert heard.topics() == ["target.removed", "target.added"]
    assert heard.of("target.removed")[0]["mac"] == _ap(0).mac
    assert heard.of("target.added")[0]["mac"] == _ap(LIMIT).mac


def test_a_target_seen_again_moves_to_the_recent_end_and_stays(full):
    pool, heard = full

    assert pool.add(_ap(0, rssi=-30)) is False
    pool.add(_ap(LIMIT))

    assert _keys(pool) == [_ap(2).key, _ap(0).key, _ap(LIMIT).key]
    assert pool.get(_ap(0).key).rssi == -30
    assert [payload["mac"] for payload in heard.of("target.removed")] == [_ap(1).mac]


def test_a_ble_target_seen_again_at_the_limit_takes_its_new_report_and_moves_to_the_end(small):
    pool = TargetPool(EventBus())
    for n in range(LIMIT):
        pool.add(_ble(n, rssi=-70, device_source="COM1"))

    assert pool.add(_ble(0, rssi=-40, device_source="COM2")) is False
    pool.add(_ble(LIMIT))

    held = pool.get(_ble(0).key)
    assert (held.rssi, held.device_source) == (-40, "COM2")
    assert _keys(pool) == [_ble(2).key, _ble(0).key, _ble(LIMIT).key]


def test_a_held_target_is_updated_at_the_limit_and_nothing_goes(full):
    pool, heard = full

    assert pool.add(_ap(0, rssi=-30, ssid="LabNet")) is False

    held = pool.get(_ap(0).key)
    assert (held.rssi, held.ssid) == (-30, "LabNet")
    assert heard.topics() == ["target.updated"]
    assert pool.count == LIMIT


def test_after_one_is_removed_the_next_new_target_takes_its_room(full):
    pool, heard = full

    pool.remove(_ap(1).key)

    assert pool.add(_ap(LIMIT)) is True
    assert _keys(pool) == [_ap(0).key, _ap(2).key, _ap(LIMIT).key]
    assert [payload["mac"] for payload in heard.of("target.removed")] == [_ap(1).mac]


def test_a_new_target_taken_in_at_the_limit_reaches_the_rules(full):
    pool, _ = full
    sent: list[tuple[str, str]] = []
    router = AutoRouter(pool.bus, lambda port, command: sent.append((port, command)))
    router.add_rule(RoutingRule(name="every", device_port="SIM1", command_template="go {mac}",
                                cooldown=0.0))

    pool.add(_ap(LIMIT))

    assert sent == [("SIM1", f"go {_ap(LIMIT).mac}")]
    router.close()


def test_the_state_says_what_the_list_is(small):
    pool = TargetPool(EventBus())
    pool.add(_ap(1))

    assert pool.state() == {"count": 1, "limit": LIMIT, "dropped": 0, "full": False}


def test_the_state_of_a_full_list_counts_every_target_that_went(full):
    pool, _ = full

    pool.add(_ap(LIMIT))
    pool.add(_ap(LIMIT + 1))
    pool.add(_ap(LIMIT))
    pool.add(_ap(2, rssi=-20))

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "dropped": 2, "full": True}


def test_a_full_list_is_full_before_anything_went(full):
    pool, _ = full

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "dropped": 0, "full": True}


def test_the_list_one_short_of_its_limit_is_not_full(full):
    pool, _ = full
    pool.remove(_ap(1).key)

    assert pool.state() == {"count": LIMIT - 1, "limit": LIMIT, "dropped": 0, "full": False}


FULL = ("The target list is full: it holds the 5,000 targets seen most recently, and those seen "
        "longest ago go from it.")
DROPPED = ("The list holds the 5,000 targets seen most recently. 1,234 seen longer ago have gone "
           "from the list since it was last cleared.")


def test_the_words_of_a_full_list():
    assert cross_comm.TARGETS_FULL.format(5000) == FULL
    assert cross_comm.TARGETS_DROPPED.format(5000, 1234) == DROPPED


def _said(caplog) -> list[str]:
    """The lines the list logged. A target that went is a warning: a person has to see it."""
    lines = [record for record in caplog.records if record.name == cross_comm.__name__]
    assert {record.levelname for record in lines} <= {"WARNING"}
    return [record.getMessage() for record in lines]


def test_the_first_target_to_go_is_said_once(full, caplog):
    pool, _ = full
    caplog.set_level("INFO", logger=cross_comm.__name__)

    for n in range(LIMIT, LIMIT + 5):
        pool.add(_ap(n))
    pool.add(_ap(LIMIT + 1, rssi=-20))

    assert _said(caplog) == [cross_comm.TARGETS_FULL.format(LIMIT)]


def test_a_full_list_says_nothing_until_a_target_goes(full, caplog):
    pool, _ = full
    caplog.set_level("INFO", logger=cross_comm.__name__)

    pool.add(_ap(0, rssi=-20))

    assert _said(caplog) == []


def test_a_clear_empties_the_list(full):
    pool, heard = full

    assert pool.clear() == LIMIT

    assert pool.state() == {"count": 0, "limit": LIMIT, "dropped": 0, "full": False}
    assert heard.of("target.cleared") == [{"count": LIMIT}]


def test_a_clear_sets_the_count_of_targets_that_went_to_nothing(full):
    pool, _ = full
    pool.add(_ap(LIMIT))
    pool.add(_ap(LIMIT + 1))

    pool.clear()

    assert pool.state()["dropped"] == 0


def test_after_a_clear_the_first_target_to_go_is_said_again(full, caplog):
    pool, _ = full
    caplog.set_level("INFO", logger=cross_comm.__name__)
    pool.add(_ap(LIMIT))

    pool.clear()
    for n in range(LIMIT + 2):
        pool.add(_ap(100 + n))

    assert _said(caplog) == [cross_comm.TARGETS_FULL.format(LIMIT)] * 2
    assert pool.state()["dropped"] == 2


def test_a_target_a_person_removed_is_not_counted_as_gone(full):
    pool, _ = full

    pool.remove(_ap(0).key)
    pool.add(_ap(LIMIT))

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "dropped": 0, "full": True}


def test_nothing_removes_a_target_by_its_age():
    source = Path(cross_comm.__file__).resolve().parents[1]
    callers = [str(path.relative_to(source)) for path in source.rglob("*.py")
               if re.search(r"pool\w*\s*\.\s*prune\b", path.read_text("utf-8"))]

    assert not hasattr(TargetPool, "prune")
    assert callers == []


def test_the_target_that_went_and_the_new_one_are_published_with_the_list_let_go(full):
    pool, _ = full
    seen: list[tuple[str, bool]] = []
    for topic in ("target.removed", "target.added"):
        pool.bus.subscribe(topic, lambda name, _payload: seen.append((name, pool._lock.locked())))

    pool.add(_ap(LIMIT))

    assert seen == [("target.removed", False), ("target.added", False)]
