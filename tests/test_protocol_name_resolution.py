from __future__ import annotations

from src.protocols import resolve_protocol_name


def test_resolve_exact_registry_keys():
    assert resolve_protocol_name("marauder") == "marauder"
    assert resolve_protocol_name("ghost-esp") == "ghost-esp"
    assert resolve_protocol_name("esp32-div") == "esp32-div"
    assert resolve_protocol_name("bw16") == "bw16"


def test_resolve_tolerates_separator_and_case_drift():
    # device_detect emits 'ghostesp'; a connect stamps the display 'Ghost ESP'; both must resolve.
    assert resolve_protocol_name("ghostesp") == "ghost-esp"
    assert resolve_protocol_name("ghost_esp") == "ghost-esp"
    assert resolve_protocol_name("Ghost ESP") == "ghost-esp"
    assert resolve_protocol_name("esp32div") == "esp32-div"
    assert resolve_protocol_name("ESP32-DIV") == "esp32-div"


def test_resolve_returns_none_for_unknown_or_generic():
    # None means "no real firmware identified" so the caller keeps its default heuristic.
    assert resolve_protocol_name("") is None
    assert resolve_protocol_name("generic") is None
    assert resolve_protocol_name("raw") is None
    assert resolve_protocol_name("totally-not-a-firmware") is None
