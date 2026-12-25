from __future__ import annotations


def test_protocols_declare_capabilities():
    from src.protocols import get_protocol
    assert set(get_protocol("marauder").capabilities) == {"wifi", "ble", "gps", "deauth"}
    assert set(get_protocol("bw16").capabilities) == {"wifi", "deauth"}
    assert set(get_protocol("flipper").capabilities) == {"subghz", "nfc", "rfid", "ir", "ble", "badusb"}
    assert set(get_protocol("meshtastic").capabilities) == {"lora", "mesh"}


def test_capabilities_for_helper():
    from src.protocols import capabilities_for
    assert "wifi" in capabilities_for("marauder")
    assert "deauth" in capabilities_for("bw16")
    assert capabilities_for("does-not-exist") == frozenset()


def test_line_ending_for_helper():
    from src.protocols import line_ending_for
    assert line_ending_for("flipper") == "\r"   # Flipper CLI submits on CR
    assert line_ending_for("marauder") == "\n"
    assert line_ending_for("does-not-exist") == "\n"  # safe LF default


def test_protocols_declare_driver_type():
    from src.protocols import get_protocol
    assert get_protocol("marauder").driver_type == "text-cli"
    assert get_protocol("bruce").driver_type == "text-cli"
    assert get_protocol("meshtastic").driver_type == "stream"
    assert get_protocol("bluejammer").driver_type == "controlmap"


def test_driver_type_for_helper():
    from src.protocols import driver_type_for
    assert driver_type_for("meshtastic") == "stream"
    assert driver_type_for("bluejammer") == "controlmap"
    assert driver_type_for("marauder") == "text-cli"
    assert driver_type_for("does-not-exist") == "text-cli"
