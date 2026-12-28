"""The browser and desktop flashers must agree on image layout and offsets. Fixtures supply
release assets without network access."""

from __future__ import annotations

from scripts.gen_web_flasher_manifest import (
    build_manifest,
    manifest_for_assets,
    variant_entry,
)
from src.core import flash_core as fc


def _asset(name, url, chip, label="v"):
    return {"name": name, "url": url, "chip": chip, "label": label}


def test_merged_firmware_is_one_segment_at_app_offset():
    ghost = fc.get_profile("ghostesp")
    assert ghost.image_model == fc.IMAGE_MERGED
    entry = variant_entry(ghost, _asset("ESP32.bin", "https://x/ESP32.bin", "esp32"))
    assert entry["chip"] == "esp32"
    assert entry["segments"] == [{"offset": "0x0", "url": "https://x/ESP32.bin"}]


def test_zip_bundle_carries_the_member_to_extract():
    # The manifest needs the member name so the browser extracts the same image as the desktop
    # instead of writing the archive.
    ghost = fc.get_profile("ghostesp")
    asset = _asset("ACE_S3.zip", "https://x/ACE_S3.zip", "esp32s3")
    asset["zip_member"] = "merged.bin"
    seg = variant_entry(ghost, asset)["segments"][0]
    assert seg["url"] == "https://x/ACE_S3.zip"
    assert seg["zip_member"] == "merged.bin"
    plain = variant_entry(ghost, _asset("ESP32.bin", "https://x/ESP32.bin", "esp32"))["segments"][0]
    assert "zip_member" not in plain

    # esptool-js can't write UF2 images. Leave them unavailable in the browser.
    uf2 = _asset("meshtastic-rak4631.zip", "https://x/firmware-nrf52.zip", "esp32s3")
    uf2["zip_member"] = "firmware-rak4631.uf2"
    uf2["offset"] = "0x0"
    uf2_seg = variant_entry(ghost, uf2)["segments"][0]
    assert "zip_member" not in uf2_seg


def test_marauder_multi_file_segments_have_the_right_offsets_and_flashfiles_urls():
    # Marauder ships only the app image. Resolve the supporting files from the profile through
    # the same URL helper the desktop downloader uses.
    mar = fc.get_profile("marauder")
    assert mar.image_model == fc.IMAGE_MULTI
    sf = mar.cfg["support_files"]
    branch = sf["branches"][0]
    d = sf["support_dir_by_chip"]["esp32"]
    entry = variant_entry(mar, _asset("esp32_marauder_old_hw.bin", "https://x/app.bin", "esp32"))
    assert entry["segments"] == [
        {"offset": fc._bootloader_offset("esp32"),
         "url": fc._tree_url(sf, branch, sf["bootloader_path"].format(dir=d))},
        {"offset": sf["partitions_offset"],
         "url": fc._tree_url(sf, branch, sf["partitions_path"].format(dir=d))},
        {"offset": sf["boot_app0_offset"],
         "url": fc._tree_url(sf, branch, sf["boot_app0_path"].format(dir=d))},
        {"offset": "0x10000", "url": "https://x/app.bin"},   # app image, written last
    ]
    # Incorrect offsets can leave the board unbootable.
    assert [s["offset"] for s in entry["segments"]] == \
        [fc._bootloader_offset("esp32"), "0x8000", "0xe000", "0x10000"]


def test_marauder_chip_without_support_mapping_is_skipped_not_broken():
    # Without a FlashFiles mapping for esp32c5, the browser would offer an incomplete image.
    mar = fc.get_profile("marauder")
    assert "esp32c5" not in mar.cfg["support_files"]["support_dir_by_chip"]
    assert variant_entry(mar, _asset("dual_mini_c5.bin", "https://x/c5.bin", "esp32c5")) is None

    built = manifest_for_assets(mar, "v1.13.0", [
        _asset("esp32_marauder_old_hardware.bin", "https://x/app.bin", "esp32"),
        _asset("dual_mini_c5.bin", "https://x/c5.bin", "esp32c5"),
    ])
    assert [v["chip"] for v in built["section"]["variants"]] == ["esp32"]
    assert len(built["skipped"]) == 1
    assert built["skipped"][0]["chip"] == "esp32c5"
    assert "support-file" in built["skipped"][0]["reason"]


def test_authorized_testing_labels_survive_manifest_generation(monkeypatch):
    def fake_latest(self):
        return "v1", [_asset("board.bin", "https://x/board.bin", "esp8266", "Board")]

    monkeypatch.setattr(fc.GenericProfile, "latest_release", fake_latest)
    ids = ("esp8266_deauther", "wifi_duck")
    sections = build_manifest(ids)["firmwares"]
    for pid in ids:
        assert sections[pid]["label"] == fc.get_profile(pid).label + " (authorized testing only)"
        assert sections[pid]["variants"][0]["label"] == "Board (authorized testing only)"


def test_danger_labels_apply_once_and_leave_other_variants_alone():
    asset = _asset("board.bin", "https://x/board.bin", "esp32", "Board")
    for danger in ("lab-only", "illegal-tx", "disruptive", "authorized-use"):
        profile = fc.GenericProfile({
            "id": "sample", "image_model": fc.IMAGE_MERGED, "danger": danger,
        })
        section = manifest_for_assets(profile, "v1", [asset])["section"]
        assert section["label"] == "sample (authorized testing only)"
        label = section["variants"][0]["label"]
        assert label == "Board (authorized testing only)"
        assert variant_entry(profile, dict(asset, label=label))["label"] == label
        unnamed = dict(asset, label=None)
        assert variant_entry(profile, unnamed)["label"] == "board.bin (authorized testing only)"
    safe = manifest_for_assets(fc.get_profile("ghostesp"), "v1", [asset])["section"]
    assert "label" not in safe
    assert safe["variants"][0]["label"] == "Board"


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
