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

    assert pool.state() == {"count": 1, "limit": LIMIT, "full": False}


def test_the_state_of_a_full_list(full):
    pool, _ = full

    pool.add(_ap(LIMIT))

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "full": True}


def test_a_clear_empties_the_list(full):
    pool, heard = full

    assert pool.clear() == LIMIT

    assert pool.state() == {"count": 0, "limit": LIMIT, "full": False}
    assert heard.of("target.cleared") == [{"count": LIMIT}]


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
