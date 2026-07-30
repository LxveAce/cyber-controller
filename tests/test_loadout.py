from __future__ import annotations

from src.config import loadout as L


def test_full_stack_shows_everything():
    lo = L.full_stack_loadout()
    assert L.is_full_stack(lo)
    assert L.visible_tabs(lo) == list(L.TAB_ORDER)
    assert L.firmware_visible("bluejammer", lo)


def test_unconfigured_fails_open():
    assert L.is_full_stack(None)
    assert L.is_full_stack({"configured": False})
    assert L.visible_tabs(None) == list(L.TAB_ORDER)


def test_empty_configured_fails_open():
    # configured but nothing selected -> still show everything (never strand the user with no tabs)
    lo = {"full_stack": False, "configured": True, "firmwares": [], "hardware": []}
    assert L.is_full_stack(lo)


def test_core_tabs_always_visible():
    # Loadouts can group tools under a tab but must leave every top-level tab reachable.
    lo = {"full_stack": False, "configured": True, "firmwares": ["meshtastic"], "hardware": []}
    vis = L.visible_tabs(lo)
    for core in ("RIG", "HUNT", "OPERATE", "CRACK", "MAP", "Settings"):
        assert core in vis
    for sub in ("Devices", "Health"):
        assert sub not in vis  # RIG sub-views now, never top-level


def test_offline_tools_live_under_always_shown_verbs():
    # A Wi-Fi requirement would hide offline captures and BLE tools from mesh users.
    lo = {"full_stack": False, "configured": True, "firmwares": ["meshtastic"], "hardware": []}
    vis = L.visible_tabs(lo)
    assert "CRACK" in vis and "HUNT" in vis
    assert "Analyze" not in vis and "Network" not in vis
    for sub in ("Targets", "Control", "Cross-Comm", "Crack Lab", "Graph"):
        assert sub not in vis
    assert set(vis) == set(L.TAB_ORDER)


def test_map_surface_always_shown_holds_wardrive():
    # Wardrive belongs to MAP. GPS availability cannot hide the whole tab.
    no_gps = {"full_stack": False, "configured": True, "firmwares": ["marauder"], "hardware": ["esp32"]}
    assert "MAP" in L.visible_tabs(no_gps)
    assert "Wardrive" not in L.visible_tabs(no_gps)
    with_gps = {**no_gps, "hardware": ["esp32", "gps"]}
    assert "MAP" in L.visible_tabs(with_gps)


def test_software_os_is_a_rig_subview():
    # Software OS shares DEVICE with Firmware, so the tab stays visible without usb_os.
    no_os = {"full_stack": False, "configured": True, "firmwares": ["marauder"], "hardware": ["esp32"]}
    vis = L.visible_tabs(no_os)
    assert "Software OS" not in vis   # not a top-level tab anymore (it's a RIG sub-view)
    assert "RIG" in vis              # the surface that holds it is always shown


def test_firmware_filtering():
    lo = {"full_stack": False, "configured": True, "firmwares": ["marauder", "ghostesp"], "hardware": []}
    assert L.filter_firmwares(["marauder", "ghostesp", "bruce", "flipper"], lo) == ["marauder", "ghostesp"]
    assert not L.firmware_visible("flipper", lo)


def test_normalize_drops_junk():
    lo = L.normalize({"firmwares": ["marauder", "NOPE"], "hardware": ["gps", "bogus"], "full_stack": "x"})
    assert lo["firmwares"] == ["marauder"]
    assert lo["hardware"] == ["gps"]
    assert lo["full_stack"] is True


def test_normalize_coerces_non_list_containers():
    """A hand-edited loadout can have a null or scalar firmware list. Keep the other settings."""
    lo = L.normalize({"configured": True, "firmwares": None, "hardware": ["esp32", "gps"]})
    assert lo["firmwares"] == []
    assert lo["hardware"] == ["esp32", "gps"]
    assert lo["configured"] is True
    assert L.normalize({"firmwares": 5, "hardware": "esp32"})["firmwares"] == []
    assert L.normalize({"firmwares": 5, "hardware": "esp32"})["hardware"] == []


def test_default_loadout_is_unconfigured():
    d = L.default_loadout()
    assert d["configured"] is False
    assert L.is_full_stack(d)


def test_firmware_filtering_contract_is_honest():
    """The module can claim firmware filtering in the GUI only once a picker uses the helpers."""
    from pathlib import Path

    loadout_path = Path(L.__file__).resolve()
    src_root = loadout_path.parents[1]

    consumers: list[str] = []
    for p in src_root.rglob("*.py"):
        if p.resolve() == loadout_path:
            continue  # its own definitions don't count as consumption
        text = p.read_text(encoding="utf-8")
        if "firmware_visible(" in text or "filter_firmwares(" in text:
            consumers.append(p.name)

    doc = " ".join((L.__doc__ or "").split())
    overclaims = "consumes ``visible_tabs()`` / ``firmware_visible()``" in doc

    if consumers:
        return
    assert not overclaims, (
        "loadout docstring claims the GUI consumes firmware_visible() but no src/ picker "
        f"does (consumers={consumers}); relabel firmware-level filtering as a follow-up."
    )
