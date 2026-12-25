from __future__ import annotations


def test_pool_always_dedups_by_mac():
    from src.core.cross_comm import EventBus, TargetPool
    from src.models.target import Target, TargetType
    pool = TargetPool(EventBus())
    assert pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM3")) is True
    # The pool key combines type and MAC across sources.
    assert pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, device_source="COM9")) is False
    assert len(pool.all()) == 1
