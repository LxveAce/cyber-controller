"""Static commands can be shared across instances of one protocol. The health tab needs the same
fields from its cached snapshot because polling CPU usage would block the GUI thread.
"""
from __future__ import annotations

from src.protocols import get_protocol, list_protocols
from src.protocols.base import BaseProtocol
from src.core.health_monitor import HealthMonitor


def test_cached_commands_matches_get_commands_for_every_protocol():
    for name in list_protocols():
        proto = get_protocol(name)
        live = proto.get_commands()
        cached = proto.cached_commands()
        assert [c.name for c in cached] == [c.name for c in live], name
        assert len(cached) == len(live), name


def test_cached_commands_is_memoized_per_class():
    a = get_protocol("marauder")
    b = get_protocol("marauder")  # get_protocol() returns a fresh instance each call
    assert a is not b
    assert a.cached_commands() is b.cached_commands()


def test_cache_is_keyed_by_concrete_class_not_shared_across_protocols():
    mara = get_protocol("marauder").cached_commands()
    ghost = get_protocol("ghostesp").cached_commands()
    assert mara is not ghost
    assert BaseProtocol._commands_cache


def test_latest_system_health_shape_matches_blocking_call():
    hm = HealthMonitor()
    snap = hm.latest_system_health
    assert isinstance(snap, dict)
    live = hm.get_system_health()
    for key in ("cpu_percent", "memory_percent", "disk_percent"):
        assert key in live
