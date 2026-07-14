"""A numeric overflow in one checkpoint feature must leave other cameras readable."""
from __future__ import annotations

import json

from src.core import flock as fk


def _write(tmp_path, obj):
    p = tmp_path / "cameras.geojson"
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)


def _feature(mac, coords, props=None):
    f = {"geometry": {"coordinates": coords}, "properties": {"mac": mac}}
    f["properties"].update(props or {})
    return f


def test_giant_int_coord_feature_skipped_not_fatal(tmp_path):
    bad = _feature("AA:BB:CC:11:22:33", [int("9" * 400), 6])
    good = _feature("DD:EE:FF:00:11:22", [5, 6], {"rssi": -40})
    s = fk.FlockSession.from_checkpoint(_write(tmp_path, {"features": [bad, good]}))
    assert set(s.cameras) == {"DD:EE:FF:00:11:22"}


def test_infinite_property_does_not_sink_load(tmp_path):
    bad = _feature("AA:BB:CC:11:22:33", [5, 6], {"rssi": 1e400})
    good = _feature("DD:EE:FF:00:11:22", [7, 8])
    s = fk.FlockSession.from_checkpoint(_write(tmp_path, {"features": [bad, good]}))
    # The invalid reading may be skipped or replaced with zero.
    assert "DD:EE:FF:00:11:22" in s.cameras


def test_clean_checkpoint_loads(tmp_path):
    good = _feature("DD:EE:FF:00:11:22", [5, 6], {"rssi": -40, "ssid": "home"})
    s = fk.FlockSession.from_checkpoint(_write(tmp_path, {"features": [good]}))
    assert set(s.cameras) == {"DD:EE:FF:00:11:22"}
    assert s.cameras["DD:EE:FF:00:11:22"].rssi == -40


def test_as_int_infinity_is_zero():
    assert fk._as_int(float("inf")) == 0
    assert fk._as_int("5") == 5


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
