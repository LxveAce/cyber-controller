from types import SimpleNamespace

import pytest

from src.core.alerts import finder as finder_module


class Hub:
    def subscribe(self, channel, callback):
        assert channel == "observation"
        self.callback = callback
        return lambda: None


class Position:
    def nearest(self, when):
        return SimpleNamespace(lat=40.0, lon=-73.0, sure=True)


def observation(when, rssi, address="AA:BB", source="one", kind="wifi", **extras):
    return SimpleNamespace(heard_at=when, rssi=rssi, address=address, kind=kind,
                           source=SimpleNamespace(family="host_wifi", id=source),
                           address_type=extras.get("address_type", ""),
                           name=extras.get("name", ""), mfgr_id=extras.get("mfgr_id"),
                           name_hex=extras.get("name_hex"))


def test_signal_states_and_levels(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    hub = Hub()
    finder = finder_module.Finder(hub, Position())
    finder.start("aa:bb")
    assert finder.read()["state"] == "starting"
    clock[0] += 0.3
    assert finder.read()["state"] == "listening"
    for _ in range(3):
        clock[0] += 0.1
        hub.callback(observation(clock[0], -60))
    assert finder.read()["state"] == "live"
    assert finder.read()["peak"] is not None
    assert finder.read()["trail"]
    clock[0] += 4
    assert finder.read()["state"] == "coasting"
    clock[0] += 13
    assert finder.read()["state"] == "lost"
    assert finder.read()["smoothed"] is None


def test_each_heat_level(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    for level, rssi in enumerate((-90, -75, -67, -59, -51, -43, -35)):
        hub = Hub()
        finder = finder_module.Finder(hub, Position())
        finder.start("aa:bb")
        for _ in range(3):
            clock[0] += 0.1
            hub.callback(observation(clock[0], rssi))
        assert finder.read()["level"] == level


def test_rejects_stale_and_unrelated_readings(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    hub = Hub()
    finder = finder_module.Finder(hub, Position())
    with pytest.raises(ValueError):
        finder.start(" ")
    finder.start("aa:bb")
    hub.callback(observation(100, -40, address="CC:DD"))
    hub.callback(observation(80, -40))
    hub.callback(observation(100, 10))
    assert finder.read()["peak"] is None
    hub.callback(observation(100, -60, source="one"))
    hub.callback(observation(100, -50, source="two"))
    assert len(finder.read()["sources"]) == 2


def test_random_address_follow_needs_stable_fingerprint(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(finder_module, "time", lambda: clock[0])
    hub = Hub()
    finder = finder_module.Finder(hub, Position())
    finder.start("aa:bb")
    hub.callback(observation(100, -60, kind="ble", address_type="random", name="Beacon", mfgr_id=76))
    clock[0] = 107.0
    assert finder.read()["state"] == "searching"
    hub.callback(observation(107, -59, address="CC:DD", kind="ble", name="Other", mfgr_id=76))
    assert finder.read()["address"] == "AA:BB"
    hub.callback(observation(107, -59, address="CC:DD", kind="ble", name="Beacon", mfgr_id=76))
    assert finder.read()["address"] == "AA:BB"
    hub.callback(observation(107, -58, address="CC:DD", kind="ble", name="Beacon", mfgr_id=76))
    assert finder.read()["address"] == "CC:DD"
    assert finder.read()["moves"] == 1
