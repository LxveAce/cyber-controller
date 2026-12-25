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


def test_a_doubt_mark_or_a_dropped_number_on_a_target_in_range_fires_nothing():
    pool, router, tried, fired, _ = _router([])
    pool.add(Target(mac=MAC, target_type=TargetType.AP, ssid="Lab", rssi=-85, channel=6,
                    device_source="COM3", extra={"index": 2, "run": 1}))
    router.add_rule(RoutingRule(name="r", device_port="COM7", command_template="info",
                                min_rssi=-90, cooldown=0.0))

    pool.mark_doubt("COM3", 1, [{"why": "list changed"}])
    pool.invalidate_index("COM3")

    assert tried == [] and fired == []


def test_a_second_sighting_without_a_signal_reading_is_not_taken_as_close():
    pool, router, tried, _, _ = _router([])
    _seen(pool, -40)
    router.add_rule(RoutingRule(name="near", device_port="COM7", command_template="info",
                                min_rssi=-60, cooldown=0.0))

    _seen(pool, 0)

    assert tried == []


def test_a_hundred_refusals_keep_the_record_of_a_fire_and_make_few_records():
    from src.core.cross_comm import EventHistory

    bus = EventBus()
    pool = TargetPool(bus)
    history = EventHistory(lambda: 0.0)
    for topic in EventHistory.TOPICS:
        bus.subscribe(topic, history.record)
    answers = [None] + ["COM7 is running another action."] * 200
    router = AutoRouter(bus, lambda port, command: answers.pop(0))
    router.add_rule(RoutingRule(name="r", device_port="COM7", command_template="info",
                                cooldown=0.0))
    router.add_rule(RoutingRule(name="armed", device_port="COM7",
                                command_template="attack -t deauth", cooldown=0.0))
    router._needs_confirm = lambda port, text: text.startswith("attack")

    for _ in range(101):
        _seen(pool, -50)

    rules = [r for r in history.read(0)["records"] if r["topic"].startswith("route.")]
    assert [r["topic"] for r in rules].count("route.fired") == 1
    assert len([r for r in rules if r["topic"] == "route.refused"]) <= 2


def test_a_new_reason_for_the_same_rule_and_target_is_recorded_at_once():
    pool, router, tried, _, refused = _router(
        ["COM7 is running another action.", "No active connection on COM7.",
         "COM7 is running another action."])
    router.add_rule(RoutingRule(name="r", device_port="COM7", command_template="info",
                                cooldown=0.0))

    for _ in range(3):
        _seen(pool, -50)

    assert len(tried) == 3
    assert [event["reason"] for event in refused] == [
        "COM7 is running another action.", "No active connection on COM7."]


def test_a_standing_refusal_that_changes_its_reason_is_recorded_at_once():
    pool, router, tried, _, refused = _router([])
    router.add_rule(RoutingRule(name="r", device_port="COM7", command_template="attack -t deauth",
                                cooldown=0.0))
    reasons = iter(["the first reason", "a second reason", "the first reason"])
    router._refusal = lambda rule, ssid, cmd: next(reasons)

    for _ in range(3):
        _seen(pool, -50)

    assert tried == []
    assert [event["reason"] for event in refused] == ["the first reason", "a second reason"]
