"""Treat device names as untrusted command input. Limit substitutions to known fields and
reject embedded command boundaries. No hardware is needed.
"""

from __future__ import annotations

import logging

import pytest

cross_comm = pytest.importorskip("src.core.cross_comm")

_MAX = cross_comm._MAX_VALUE_LEN


def test_routed_command_password_is_absent_from_debug_log(caplog) -> None:
    bus = cross_comm.EventBus()
    sent = []
    router = cross_comm.AutoRouter(bus, lambda port, cmd: sent.append((port, cmd)))
    router.add_rule(cross_comm.RoutingRule(
        name="join", target_type=cross_comm.TargetType.AP, ssid_pattern="",
        min_rssi=-100, device_port="COM7", command_template="join -a 3 -p hunter2 and more",
        cooldown=0.0, enabled=True))

    with caplog.at_level(logging.DEBUG, logger=cross_comm.__name__):
        bus.publish("target.added", {
            "target_type": "ap", "mac": "AA:BB:CC:DD:EE:FF", "ssid": "Lab",
            "rssi": -42, "channel": 6,
        })

    router.close()
    assert sent == [("COM7", "join -a 3 -p hunter2 and more")]
    assert [record.getMessage() for record in caplog.records
            if record.name == cross_comm.__name__ and record.levelno == logging.DEBUG] == [
        "AutoRouter: rule 'join' matched target ap:AA:BB:CC:DD:EE:FF -> "
        "join -a 3 -p [removed]",
    ]


def test_pool_add_refreshes_stale_index_on_mac_keyed_rescan() -> None:
    # A scan can reorder entries. Stale indices or source ports could direct an action to the
    # wrong AP.
    from src.models.target import Target, TargetType
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, ssid="CoffeeShop",
                    channel=6, rssi=-42, device_source="COM7", extra={"index": 1}))
    pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, ssid="CoffeeShop",
                    channel=6, rssi=-40, device_source="COM7", extra={"index": 0}))
    t = pool.get("ap:AA:BB:CC:DD:EE:FF")
    assert t.extra["index"] == 0 and t.device_source == "COM7"


def test_pool_add_keeps_index_when_reobserved_without_one() -> None:
    # An observation without an index must preserve the known one.
    from src.models.target import Target, TargetType
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM7", extra={"index": 2}))
    pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM3"))
    t = pool.get("ap:AA:BB:CC:DD:EE:FF")
    assert t.extra["index"] == 2 and t.device_source == "COM7"


def test_safe_render_substitutes_all_placeholders() -> None:
    out = cross_comm._safe_render(
        "deauth {mac} ssid={ssid} ch={channel}",
        mac="AA:BB:CC:DD:EE:FF",
        ssid="CoffeeShop",
        channel=6,
    )
    assert out == "deauth AA:BB:CC:DD:EE:FF ssid=CoffeeShop ch=6"


def test_safe_render_ignores_unknown_placeholders() -> None:
    # Restrict placeholders because unrestricted str.format allows attribute traversal.
    out = cross_comm._safe_render(
        "{mac} {unknown} {ssid.__class__}",
        mac="AA:BB:CC:DD:EE:FF",
        ssid="net",
        channel=1,
    )
    assert "{unknown}" in out
    assert "{ssid.__class__}" in out
    assert out.startswith("AA:BB:CC:DD:EE:FF ")


def test_safe_render_strips_newline_bearing_ssid() -> None:
    # A crafted SSID 'a\nreboot' must not inject a second serial command.
    out = cross_comm._safe_render(
        "attack {ssid}",
        mac="AA:BB:CC:DD:EE:FF",
        ssid="a\nreboot",
        channel=1,
    )
    assert "\n" not in out
    assert "\r" not in out
    assert out == "attack areboot"


def test_safe_render_non_numeric_channel_blanks() -> None:
    out = cross_comm._safe_render("ch={channel}", mac="", ssid="", channel="not-a-number")
    assert out == "ch="


def test_sanitize_value_removes_control_chars() -> None:
    assert cross_comm._sanitize_value("a\nb\tc\r\x00d") == "abcd"


def test_sanitize_value_caps_length() -> None:
    long = "x" * (_MAX + 50)
    out = cross_comm._sanitize_value(long)
    assert len(out) == _MAX


def test_sanitize_value_coerces_non_str() -> None:
    assert cross_comm._sanitize_value(12345) == "12345"


def _ap(mac, ssid="", channel=0, rssi=0):
    from src.models.target import Target, TargetType
    return Target(mac=mac, target_type=TargetType.AP, ssid=ssid, channel=channel, rssi=rssi)


def test_pool_add_does_not_clobber_known_channel_rssi_with_zero() -> None:
    # Zero indicates missing channel or RSSI and must preserve a known reading.
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    pool.add(_ap("AA:BB:CC:DD:EE:FF", ssid="Net", channel=6, rssi=-40))
    pool.add(_ap("AA:BB:CC:DD:EE:FF", ssid="", channel=0, rssi=0))
    t = pool.get("ap:AA:BB:CC:DD:EE:FF")
    assert t.channel == 6 and t.rssi == -40 and t.ssid == "Net"


def test_pool_add_latest_wins_ssid_for_synthetic_index_key() -> None:
    # Reordered scans reuse synthetic keys. Keeping the first name could pair it with another
    # device's channel and RSSI.
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    pool.add(_ap("idx:COM3:0", ssid="HomeWiFi", channel=1, rssi=-42))
    pool.add(_ap("idx:COM3:0", ssid="CoffeeShop", channel=6, rssi=-50))
    t = pool.get("ap:idx:COM3:0")
    assert t.ssid == "CoffeeShop" and t.channel == 6 and t.rssi == -50


def test_pool_add_publishes_update_outside_lock_no_deadlock() -> None:
    # Subscribers may read the pool inside a callback. Publishing under the pool lock could
    # deadlock.
    pool = cross_comm.TargetPool(cross_comm.EventBus())
    snapshots: list[int] = []
    pool.bus.subscribe("target.updated", lambda _topic, _p: snapshots.append(len(pool.all())))
    pool.add(_ap("AA:BB:CC:DD:EE:FF", ssid="Net", channel=6, rssi=-40))
    pool.add(_ap("AA:BB:CC:DD:EE:FF", ssid="Net", channel=6, rssi=-41))
    assert snapshots == [1]


def test_a_rule_added_under_a_name_that_is_there_takes_its_place() -> None:
    from src.core.cross_comm import AutoRouter, RoutingRule

    bus, sent = cross_comm.EventBus(), []
    router = AutoRouter(bus, lambda port, command: sent.append(command))
    first = RoutingRule("r", device_port="COMX", command_template="scanall", cooldown=3600)
    other = RoutingRule("other", device_port="COMX", command_template="stopscan", cooldown=3600)
    second = RoutingRule("r", device_port="COMX", command_template="scanap", cooldown=3600)
    seen = {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:FF", "ssid": "x", "rssi": -30, "channel": 1}
    router.add_rule(first)
    router.add_rule(other)
    bus.publish("target.added", seen)
    assert sent == ["scanall", "stopscan"]

    router.add_rule(second)

    assert router.list_rules() == [other, second]
    bus.publish("target.added", seen)
    assert sent == ["scanall", "stopscan", "scanap"]
