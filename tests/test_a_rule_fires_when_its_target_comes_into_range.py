"""A routing rule is tested each time its target is seen, not only the first time, and its
cooldown starts when a fire went out, not when one was refused."""
from __future__ import annotations

from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.models.target import Target, TargetType

MAC = "AA:BB:CC:DD:EE:01"


def _seen(pool: TargetPool, rssi: int) -> None:
    pool.add(Target(mac=MAC, target_type=TargetType.AP, ssid="Lab", rssi=rssi, channel=6,
                    device_source="COM3"))


def _router(answers: list[str | None]):
    bus = EventBus()
    pool = TargetPool(bus)
    tried: list[tuple[str, str]] = []
    fired: list[dict] = []
    refused: list[dict] = []
    bus.subscribe("route.fired", lambda _topic, payload: fired.append(payload))
    bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))

    def send(port: str, command: str) -> str | None:
        tried.append((port, command))
        return answers.pop(0) if answers else None

    router = AutoRouter(bus, send)
    return pool, router, tried, fired, refused


def test_a_target_first_seen_far_off_fires_the_rule_once_it_is_close():
    pool, router, tried, fired, _ = _router([])
    router.add_rule(RoutingRule(name="near", device_port="COM7", command_template="info",
                                min_rssi=-60, cooldown=30.0))

    _seen(pool, -85)
    assert tried == []

    _seen(pool, -40)
    assert tried == [("COM7", "info")]
    assert [event["rule"] for event in fired] == ["near"]


def test_a_fire_refused_because_the_port_was_busy_fires_on_the_next_sighting():
    pool, router, tried, fired, refused = _router(["COM7 is running another action."])
    router.add_rule(RoutingRule(name="r", device_port="COM7", command_template="info",
                                cooldown=30.0))

    _seen(pool, -50)
    assert fired == [] and [event["reason"] for event in refused] == [
        "COM7 is running another action."]

    _seen(pool, -50)
    assert tried == [("COM7", "info"), ("COM7", "info")]
    assert [event["rule"] for event in fired] == ["r"]

    _seen(pool, -50)
    assert len(tried) == 2, "a fire that went out starts the cooldown"
