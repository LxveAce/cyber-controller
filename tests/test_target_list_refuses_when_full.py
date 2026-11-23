"""A full target list keeps what it holds, refuses a new target and says so once. Only a person
removes a target: one by its key, or all of them."""
from __future__ import annotations

import re
from pathlib import Path

from src.core import cross_comm
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.models.target import Target, TargetType


def _ap(n: int, **fields) -> Target:
    return Target(mac=f"02:00:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.AP,
                  **fields)


class Heard:
    """Every event of the bus, in order."""

    def __init__(self, bus: EventBus) -> None:
        self.events: list[tuple[str, dict]] = []
        bus.subscribe("*", lambda topic, payload: self.events.append((topic, payload)))

    def of(self, topic: str) -> list[dict]:
        return [payload for name, payload in self.events if name == topic]


def _full_pool() -> tuple[TargetPool, Heard]:
    bus = EventBus()
    pool = TargetPool(bus)
    for n in range(5000):
        assert pool.add(_ap(n)) is True
    return pool, Heard(bus)


def test_a_full_list_refuses_a_new_target_and_keeps_the_first():
    pool, heard = _full_pool()

    assert pool.add(_ap(5000)) is None

    assert pool.count == 5000
    assert pool.get(_ap(0).key) is not None
    assert pool.get(_ap(5000).key) is None
    assert heard.of("target.removed") == []
    assert heard.of("target.added") == []


def test_a_held_target_is_updated_at_the_limit():
    pool, heard = _full_pool()

    assert pool.add(_ap(0, rssi=-30, ssid="LabNet")) is False

    held = pool.get(_ap(0).key)
    assert (held.rssi, held.ssid) == (-30, "LabNet")
    assert [payload["mac"] for payload in heard.of("target.updated")] == [_ap(0).mac]
    assert pool.count == 5000


def test_after_one_is_removed_the_next_new_target_is_kept():
    pool, heard = _full_pool()
    pool.add(_ap(5000))

    pool.remove(_ap(17).key)

    assert pool.add(_ap(5001)) is True
    assert pool.get(_ap(5001).key) is not None
    assert pool.count == 5000
    assert [payload["mac"] for payload in heard.of("target.removed")] == [_ap(17).mac]


def test_a_refused_target_reaches_no_rule():
    pool, _ = _full_pool()
    sent: list[tuple[str, str]] = []
    router = AutoRouter(pool.bus, lambda port, command: sent.append((port, command)))
    router.add_rule(RoutingRule(name="every", device_port="SIM1", command_template="go {mac}",
                                cooldown=0.0))

    pool.add(_ap(5000))
    pool.add(_ap(0, rssi=-20))

    assert sent == []
    router.close()


FULL = ("The target list is full: it keeps 5,000 targets. New ones are not added until some are "
        "removed or the list is cleared.")


def _said(caplog) -> list[str]:
    """The lines the list logged. A refusal is a warning: a person has to see it."""
    lines = [record for record in caplog.records if record.name == cross_comm.__name__]
    assert {record.levelname for record in lines} <= {"WARNING"}
    return [record.getMessage() for record in lines]


def test_many_refusals_are_said_once(caplog):
    pool, heard = _full_pool()
    caplog.set_level("INFO", logger=cross_comm.__name__)

    for n in range(5000, 5010):
        pool.add(_ap(n))
    pool.add(_ap(0, rssi=-20))
    pool.add(_ap(5010))

    assert heard.of("target.refused") == [{"limit": 5000}]
    assert _said(caplog) == [FULL]


def test_the_refusal_is_said_again_after_room_and_a_second_fill(caplog):
    pool, heard = _full_pool()
    caplog.set_level("INFO", logger=cross_comm.__name__)
    pool.add(_ap(5000))

    pool.remove(_ap(3).key)
    pool.add(_ap(5001))
    pool.add(_ap(5002))
    pool.add(_ap(5003))

    assert heard.of("target.refused") == [{"limit": 5000}, {"limit": 5000}]
    assert _said(caplog) == [FULL, FULL]


def test_the_state_says_what_the_list_is():
    pool = TargetPool(EventBus())
    pool.add(_ap(1))

    assert pool.state() == {"count": 1, "limit": 5000, "refused": 0, "full": False}


def test_the_state_of_a_full_list_counts_every_refusal():
    pool, _ = _full_pool()

    pool.add(_ap(5000))
    pool.add(_ap(5001))
    pool.add(_ap(5000))
    pool.add(_ap(0, rssi=-20))

    assert pool.state() == {"count": 5000, "limit": 5000, "refused": 3, "full": True}


def test_the_state_is_not_full_below_the_limit():
    pool, _ = _full_pool()
    pool.remove(_ap(9).key)

    assert pool.state() == {"count": 4999, "limit": 5000, "refused": 0, "full": False}


def test_a_clear_empties_the_list_and_its_count_of_refused():
    pool, heard = _full_pool()
    pool.add(_ap(5000))
    pool.add(_ap(5001))

    assert pool.clear() == 5000

    assert pool.state() == {"count": 0, "limit": 5000, "refused": 0, "full": False}
    assert heard.of("target.cleared") == [{"count": 5000}]
    assert pool.add(_ap(5000)) is True


def test_nothing_removes_a_target_by_its_age():
    source = Path(cross_comm.__file__).resolve().parents[1]
    callers = [str(path.relative_to(source)) for path in source.rglob("*.py")
               if re.search(r"pool\w*\s*\.\s*prune\b", path.read_text("utf-8"))]

    assert not hasattr(TargetPool, "prune")
    assert callers == []


def test_the_refusal_is_published_with_the_list_let_go():
    pool, _ = _full_pool()
    seen: list[bool] = []
    pool.bus.subscribe("target.refused", lambda _topic, _payload: seen.append(pool._lock.locked()))

    pool.add(_ap(5000))

    assert seen == [False]
