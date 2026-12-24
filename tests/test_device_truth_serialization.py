from __future__ import annotations

import json
from types import SimpleNamespace

from src.models.device import BoardType, Device, Protocol


def test_device_truth_survives_json_round_trip_without_aliasing(monkeypatch) -> None:
    clock = SimpleNamespace(time=lambda: 1_800_000_000.0, monotonic=lambda: 1240.0)
    monkeypatch.setattr("src.models.device.time", clock)
    device = Device(
        port="COM23",
        name="Lab S3",
        firmware="lxveos",
        protocol=Protocol.GENERIC,
        board_type=BoardType.ESP32_S3,
        detected_chip="esp32s3",
        link={"tier": "lora", "rssi": -104, "up": True},
        link_ts=1234.5,
    )

    payload = device.to_dict()

    assert payload["detected_chip"] == "esp32s3"
    assert payload["link"] == {"tier": "lora", "rssi": -104, "up": True}
    assert payload["link_ts"] == 1_799_999_994.5
    payload["link"]["tier"] = "mutated"
    assert device.link["tier"] == "lora"

    message = json.dumps(device.to_dict())
    clock.time = lambda: 1_800_000_002.0
    clock.monotonic = lambda: 30.0
    restored = Device.from_dict(json.loads(message))
    assert restored.detected_chip == "esp32s3"
    assert restored.link == {"tier": "lora", "rssi": -104, "up": True}
    assert restored.link_ts == 22.5
    assert restored.to_dict()["link_ts"] == payload["link_ts"]
    assert device.link_ts == 1234.5


def test_legacy_device_payload_keeps_safe_defaults_for_new_truth_fields() -> None:
    payload = Device(port="COM7").to_dict()
    assert payload["link_ts"] == 0.0
    assert Device.from_dict(payload).link_ts == 0.0
    del payload["detected_chip"]
    del payload["link"]
    del payload["link_ts"]

    restored = Device.from_dict(payload)

    assert restored.detected_chip == ""
    assert restored.link == {}
    assert restored.link_ts == 0.0
