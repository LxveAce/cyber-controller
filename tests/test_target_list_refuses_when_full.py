"""A full target list keeps what it holds, refuses a new target and says so once. Only a person
removes a target: one by its key, or all of them."""
from __future__ import annotations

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
