"""Load shipped firmware profiles without contacting the network or running a flash tool."""

from __future__ import annotations

import pytest

from conftest import shipped_profile_paths

profile_loader = pytest.importorskip("src.core.profile_loader")
flash_core = pytest.importorskip("src.core.flash_core")
flash_engine = pytest.importorskip("src.core.flash_engine")

FirmwareProfile = flash_engine.FirmwareProfile


@pytest.mark.parametrize(
    "json_id, core_id",
    [
        ("ghost_esp", "ghostesp"),
        ("esp32_div", "esp32-div"),
        ("minigotchi", "minigotchi-v3"),
        ("flipper_momentum", "momentum"),
        ("flipper_roguemaster", "roguemaster"),
        ("marauder", "marauder"),
    ],
)
def test_core_id_for_mapping(json_id: str, core_id: str) -> None:
    assert profile_loader.core_id_for(json_id) == core_id


def test_core_id_for_empty_is_custom() -> None:
    assert profile_loader.core_id_for("") == "custom"


def test_core_id_for_unknown_passes_through() -> None:
    # At flash time the engine treats an unregistered core ID as custom.
    assert profile_loader.core_id_for("totally_new_fw") == "totally_new_fw"


_PROFILE_PATHS = shipped_profile_paths()


def test_profiles_dir_is_populated() -> None:
    # An empty glob would skip the profile checks.
    assert len(_PROFILE_PATHS) >= 14


# Only esptool and qFlipper profiles need flash_core registry entries. SD images and ADB use
# their own backends.
_FLASH_CORE_BACKENDS = {"esptool", "qflipper"}


@pytest.mark.parametrize("path", _PROFILE_PATHS, ids=lambda p: p.stem)
def test_shipped_profile_from_file(path) -> None:
    prof = FirmwareProfile.from_file(path)

    assert prof.core_id, f"{path.name}: empty core_id"

    assert prof.chip, f"{path.name}: empty chip"

    if prof.backend in _FLASH_CORE_BACKENDS:
        assert prof.core_id in flash_core.PROFILES or prof.core_id == "custom", (
            f"{path.name}: core_id {prof.core_id!r} not in PROFILES and not 'custom'"
        )
