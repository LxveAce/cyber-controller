"""The browser and desktop flashers must agree on image layout and offsets. Fixtures supply
release assets without network access."""

from __future__ import annotations

from src.core import flash_core as fc
from scripts.gen_web_flasher_manifest import (
    build_manifest,
    manifest_for_assets,
    variant_entry,
)


def _asset(name, url, chip, label="v"):
    return {"name": name, "url": url, "chip": chip, "label": label}


def test_merged_firmware_is_one_segment_at_app_offset():
    ghost = fc.get_profile("ghostesp")
    assert ghost.image_model == fc.IMAGE_MERGED
    entry = variant_entry(ghost, _asset("ESP32.bin", "https://x/ESP32.bin", "esp32"))
    assert entry["chip"] == "esp32"
    assert entry["segments"] == [{"offset": "0x0", "url": "https://x/ESP32.bin"}]


def test_marauder_multi_file_segments_have_the_right_offsets_and_flashfiles_urls():
    # marauder ships the app .bin only; a full flash also needs bootloader/partitions/boot_app0 from
    # the repo FlashFiles tree. Segments must be, in order, bootloader@chip-offset, partitions@0x8000,
    # boot_app0@0xe000, app@0x10000 — and the support URLs must be derived from the profile's OWN
    # support_files config via flash_core's URL helper (the same source the downloader uses).
    mar = fc.get_profile("marauder")
    assert mar.image_model == fc.IMAGE_MULTI
    sf = mar.cfg["support_files"]
    branch = sf["branches"][0]
    d = sf["support_dir_by_chip"]["esp32"]
    entry = variant_entry(mar, _asset("esp32_marauder_old_hardware.bin", "https://x/app.bin", "esp32"))
    assert entry["segments"] == [
        {"offset": fc._bootloader_offset("esp32"),
         "url": fc._tree_url(sf, branch, sf["bootloader_path"].format(dir=d))},
        {"offset": sf["partitions_offset"],
         "url": fc._tree_url(sf, branch, sf["partitions_path"].format(dir=d))},
        {"offset": sf["boot_app0_offset"],
         "url": fc._tree_url(sf, branch, sf["boot_app0_path"].format(dir=d))},
        {"offset": "0x10000", "url": "https://x/app.bin"},   # app image, written last
    ]
    # concrete offset invariants (a wrong offset bricks a board): partitions 0x8000, boot_app0 0xe000
    assert [s["offset"] for s in entry["segments"]] == \
        [fc._bootloader_offset("esp32"), "0x8000", "0xe000", "0x10000"]


def test_marauder_chip_without_support_mapping_is_skipped_not_broken():
    # Without a FlashFiles mapping for esp32c5, the browser would offer an incomplete image.
    mar = fc.get_profile("marauder")
    assert "esp32c5" not in fc._SUPPORT_DIR
    assert variant_entry(mar, _asset("dual_mini_c5.bin", "https://x/c5.bin", "esp32c5")) is None

    built = manifest_for_assets(mar, "v1.13.0", [
        _asset("esp32_marauder_old_hardware.bin", "https://x/app.bin", "esp32"),
        _asset("dual_mini_c5.bin", "https://x/c5.bin", "esp32c5"),
    ])
    assert [v["chip"] for v in built["section"]["variants"]] == ["esp32"]
    assert len(built["skipped"]) == 1
    assert built["skipped"][0]["chip"] == "esp32c5"
    assert "support-file" in built["skipped"][0]["reason"]


def test_build_manifest_assembles_firmwares_and_skips(monkeypatch):
    def fake_latest(self):
        if self.id == "marauder":
            return "v1.13.0", [
                _asset("esp32_marauder_old_hardware.bin", "https://m/app.bin", "esp32"),
                _asset("dual_mini_c5.bin", "https://m/c5.bin", "esp32c5"),
            ]
        if self.id == "ghostesp":
            return "v2.0", [_asset("ESP32.bin", "https://g/ESP32.bin", "esp32")]
        return "v1.0", [_asset("Bruce-ESP32.bin", "https://b/Bruce-ESP32.bin", "esp32")]

    # GenericProfile overrides latest_release. Patch the override to keep the test offline.
    monkeypatch.setattr(fc.GenericProfile, "latest_release", fake_latest, raising=True)
    man = build_manifest(("marauder", "ghostesp", "bruce"))

    assert set(man["firmwares"]) == {"marauder", "ghostesp", "bruce"}
    assert man["firmwares"]["ghostesp"]["variants"][0]["segments"][0]["offset"] == "0x0"
    assert man["firmwares"]["bruce"]["image_model"] == fc.IMAGE_MERGED
    assert [s["chip"] for s in man["skipped"]] == ["esp32c5"]
    assert len(man["firmwares"]["marauder"]["variants"]) == 1
