from __future__ import annotations


def test_set_detected_chip_creates_caches_and_fires():
    # Pure registry test (no Qt): set_detected_chip registers a minimal Device, caches the chip, and fires
    # on_device_changed only when the value changes.
    from src.core.device_manager import DeviceManager
    dm = DeviceManager()
    assert dm.get_device("COMTEST") is None
    fired = []
    dm.on_device_changed(lambda d: fired.append(d.detected_chip))
    dev = dm.set_detected_chip("COMTEST", "esp32")   # registers a minimal Device
    assert dev.detected_chip == "esp32"
    assert dm.get_device("COMTEST").detected_chip == "esp32"
    assert fired == ["esp32"]
    dm.set_detected_chip("COMTEST", "esp32")          # unchanged -> no extra fire
    assert fired == ["esp32"]
    dm.set_detected_chip("COMTEST", "esp32s3")         # changed -> fires
    assert fired == ["esp32", "esp32s3"]
