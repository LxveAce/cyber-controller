"""External requirements of a selected firmware build, without starting a tool."""
from __future__ import annotations

from src.core import flash_backends, flash_badges, flash_inventory, qflipper_tool
from src.core.backends import rtl8720_backend


def test_every_shipped_profile_and_selected_uf2_build_has_its_own_requirement():
    paths = flash_badges.profiles()
    assert len(paths) == 52
    for name, path in paths.items():
        raw = flash_badges._read(path)
        assert raw is not None, name
        backend, _chip = flash_backends.backend_of(raw)
        answer = flash_inventory.for_profile(raw)
        assert answer["backend"] == backend
        expected = [backend] if flash_backends.BACKENDS[backend].tool else []
        if raw["id"] == "rayhunter":
            expected = []
        assert [item["id"] for item in answer["requirements"]] == expected

    meshtastic = flash_badges._read(next(path for path in paths.values()
                                         if path.stem == "meshtastic"))
    assert meshtastic is not None
    assert flash_backends.backend_of(meshtastic, "rak4631")[0] == "uf2"
    answer = flash_inventory.for_profile(meshtastic, "rak4631")
    assert [item["id"] for item in answer["requirements"]] == ["uf2_drive"]


def test_a_found_program_is_only_found_and_a_missing_one_has_a_next_step(monkeypatch, tmp_path):
    program = str(tmp_path / "cc2538-bsl")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: program
                        if name == "cc2538-bsl" else None)
    found = flash_inventory.for_profile({"id": "cat", "backend": "cc2538_bsl"})
    missing = flash_inventory.for_profile({"id": "hack", "backend": "hackrf_spiflash"})
    assert found["requirements"][0]["state"] == "installed"
    assert found["requirements"][0]["version"] == "unknown"
    assert found["requirements"][0]["compatibility"] == "unknown"
    assert found["requirements"][0]["path"] == program
    assert missing["requirements"][0]["state"] == "missing"
    assert "hackrf" in missing["requirements"][0]["next_step"]


def test_inventory_in_a_row_does_not_change_the_flash_admission_reason(monkeypatch):
    monkeypatch.setattr(flash_backends.shutil, "which", lambda _name: None)
    row = next(row for row in flash_badges.rows() if row.id == "catsniffer")
    assert row.requirements["requirements"][0]["state"] == "missing"
    assert row.why == "no tool"
    assert row.tool_found is False


def test_selected_paths_match_the_flash_lookup_order(tmp_path, monkeypatch):
    chosen = tmp_path / "chosen"
    other = tmp_path / "other"
    chosen.mkdir()
    other.mkdir()
    qcli = chosen / "qFlipper-cli.exe"
    qgui = chosen / "qFlipper.exe"
    realtek = chosen / "upload_image_tool.exe"
    dll = chosen / "cygwin1.dll"
    for path in (qcli, qgui, realtek, dll):
        path.touch()
    monkeypatch.setenv("CC_QFLIPPER", str(qcli))
    monkeypatch.setenv("CYBERC_AMEBAD_TOOL", str(realtek))
    monkeypatch.setattr(flash_backends.shutil, "which", lambda _name: str(other / "tool"))
    q = flash_inventory.for_profile({"id": "f", "backend": "qflipper"})
    rtl = flash_inventory.for_profile({"id": "r", "backend": "rtl8720"})
    assert q["requirements"][0]["path"] == qflipper_tool.find_qflipper().cli
    assert q["requirements"][0]["gui_path"] == str(qgui)
    assert rtl["requirements"][0]["path"] == rtl8720_backend.find_ambd_tool()
    assert rtl["requirements"][0]["source"] == "configured"
    assert rtl["requirements"][0]["windows_dll_present"] is True


def test_named_nrf_program_precedes_the_default_and_bad_override_is_named(monkeypatch, tmp_path):
    own = str(tmp_path / "my-nrfutil")
    fallback = str(tmp_path / "nrfutil")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: {
        "my-nrfutil": own, "nrfutil": fallback}.get(name))
    raw = {"id": "n", "backend": "nrf_dfu", "nrf_dfu_tool": "my-nrfutil"}
    item = flash_inventory.for_profile(raw)["requirements"][0]
    assert item["path"] == flash_backends.program("nrf_dfu", "my-nrfutil") == own
    assert item["source"] == "profile"
    raw["nrf_dfu_tool"] = "gone"
    item = flash_inventory.for_profile(raw)["requirements"][0]
    assert item["path"] == fallback
    assert item["configured_path_missing"] == "gone"
    assert "gone" in item["next_step"]
