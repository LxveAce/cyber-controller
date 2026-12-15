"""The Quartermaster node firmware in the flash list, and a folder of its builds read for a
first install. No network, no tool, no board."""
from __future__ import annotations

import hashlib
import json
import re

import pytest

from src.core import flash_badges, flash_core, profile_loader, safety
from src.integrations.quartermaster import firmware
from src.protocols import PROTOCOLS

CHIPS = ["esp32c5", "esp32c3", "esp32c6", "esp32s3"]
PINNED_AT = ("https://raw.githubusercontent.com/valleytechsolutions/Quartermaster/"
             "e866e88795a15c2c78559ca7ab50fe5c1304cfea/docs/flasher/")


def test_the_profile_is_in_the_flash_core_under_the_name_of_its_protocol():
    shipped = firmware.profile()
    core = flash_core.get_profile(firmware.PROFILE_ID)

    assert profile_loader.core_id_for(shipped["id"]) == shipped["core_id"] == firmware.PROFILE_ID
    assert core.image_model == flash_core.IMAGE_MERGED
    assert shipped["protocol"] in PROTOCOLS
    assert shipped["danger"] in (safety.SAFE, safety.LAB_ONLY, safety.ILLEGAL_TX)
    assert profile_loader.why_no_file(shipped) is None


def test_each_chip_has_one_whole_image_at_a_fixed_address_with_its_sha256():
    core = flash_core.get_profile(firmware.PROFILE_ID)
    tag, assets = core.latest_release()

    assert tag == "1.3.0"
    assert [asset["chip"] for asset in assets] == CHIPS
    for asset in assets:
        assert asset["url"] == f"{PINNED_AT}quartermaster-node-1.3.0-{asset['chip']}.bin"
        assert re.fullmatch(r"[0-9a-f]{64}", asset["sha256"])
        assert (asset["offset"], asset["merged"]) == ("0x0", True)
        assert core.default_variant(assets, asset["chip"]) == asset
    assert core.default_variant(assets, "esp32") is None
    assert core.support_files("esp32c5", "", print) is None


def test_the_flash_list_has_it_as_a_pinned_firmware_with_its_label_of_danger():
    row = next(row for row in flash_badges.rows(lambda _backend: True)
               if row.id == "quartermaster_node")

    assert (row.name, row.file, row.why, row.danger) == ("Quartermaster Node", "pinned", "", "")
    assert {board["chip"] for board in row.boards} == set(CHIPS)


def test_what_is_offered_is_what_the_profile_pins():
    offered = firmware.offered()
    _tag, assets = flash_core.get_profile(firmware.PROFILE_ID).latest_release()

    assert (offered["profile_id"], offered["name"], offered["version"]) == (
        "quartermaster-node", "Quartermaster Node", "1.3.0")
    assert offered["builds"] == [{"chip": asset["chip"], "file": asset["name"],
                                  "sha256": asset["sha256"], "offset": "0x0"}
                                 for asset in assets]
    assert {board["chip"] for board in offered["boards"]} == set(CHIPS)


VERSION = "9.9.9"


def _family(chip: str) -> str:
    return "ESP32-" + chip.removeprefix("esp32").upper()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A folder of the builds of two chips, with the profile that pins them. ``folder.first``
    and ``folder.update`` are its manifests, to change and write again with ``folder.write``."""
    assets, first, update = [], [], []
    for chip in ("esp32c5", "esp32s3"):
        name, data = f"quartermaster-node-{VERSION}-{chip}.bin", f"image of {chip}".encode()
        (tmp_path / name).write_bytes(data)
        assets.append({"name": name, "chip": chip, "offset": "0x0",
                       "sha256": hashlib.sha256(data).hexdigest()})
        first.append({"chipFamily": _family(chip), "parts": [{"path": name, "offset": 0}]})
        update.append({"chipFamily": _family(chip), "parts": [
            {"path": f"quartermaster-node-{VERSION}-{chip}-app.bin", "offset": 0x20000},
            {"path": "otadata-blank.bin", "offset": 0xF000}]})
    monkeypatch.setattr(firmware, "profile", lambda: {
        "name": "Quartermaster Node", "boards": [],
        "resolver_params": {"tag": VERSION, "assets": assets}})

    class Folder:
        path = tmp_path

        def __init__(self):
            self.first = {"name": "Quartermaster Node", "version": VERSION, "builds": first}
            self.update = {"name": "Quartermaster Node", "version": VERSION, "builds": update}
            self.write()

        def write(self):
            (tmp_path / firmware.MANIFEST_FIRST).write_text(json.dumps(self.first), "utf-8")
            (tmp_path / firmware.MANIFEST_UPDATE).write_text(json.dumps(self.update), "utf-8")

    return Folder()


def test_a_folder_that_holds_the_pinned_builds_offers_each_first_install_and_no_update(folder):
    found = firmware.read_manifest(folder.path)

    assert found["version"] == VERSION
    assert [(build["chip"], build["offset"]) for build in found["first"]] == [
        ("esp32c5", "0x0"), ("esp32s3", "0x0")]
    for build in found["first"]:
        assert build["path"] == str(folder.path / build["file"])
        assert build["bytes"] == len(f"image of {build['chip']}")
    assert found["update"] == {"chips": ["esp32c5", "esp32s3"], "offered": False,
                               "why": firmware.UPDATE_NOT_OFFERED}


def test_a_folder_with_a_changed_file_is_refused(folder):
    (folder.path / f"quartermaster-node-{VERSION}-esp32s3.bin").write_bytes(b"image of esp32s4")

    with pytest.raises(firmware.Refused, match="SHA-256 differs"):
        firmware.read_manifest(folder.path)


def test_a_folder_with_a_named_file_missing_is_refused(folder):
    (folder.path / f"quartermaster-node-{VERSION}-esp32c5.bin").unlink()

    with pytest.raises(firmware.Refused, match="is not in the folder"):
        firmware.read_manifest(folder.path)


@pytest.mark.parametrize("change", [
    lambda first: first["builds"][0]["parts"][0].update(path="../elsewhere.bin"),
    lambda first: first["builds"][0]["parts"][0].update(offset=0x1000),
    lambda first: first["builds"][0]["parts"][0].update(offset=False),
    lambda first: first["builds"][0]["parts"].append({"path": "more.bin", "offset": 0x9000}),
    lambda first: first["builds"][0].update(chipFamily="ESP32"),
    lambda first: first["builds"].append(first["builds"][0]),
    lambda first: first["builds"][0].update(chipFamily="ESP32-C6"),
    lambda first: first.update(version="9.9.8"),
    lambda first: first.update(name="Another Node"),
    lambda first: first.update(builds=[]),
], ids=["another file", "another offset", "an offset that is no number", "a second part",
        "an unknown chip", "a chip twice", "a chip the app pins no build for",
        "another version", "another firmware", "no build"])
def test_a_first_install_manifest_that_differs_from_the_pins_is_refused(folder, change):
    change(folder.first)
    folder.write()

    with pytest.raises(firmware.Refused):
        firmware.read_manifest(folder.path)


def test_an_update_manifest_with_another_offset_is_refused_and_one_absent_is_not(folder):
    folder.update["builds"][1]["parts"][0]["offset"] = 0x10000
    folder.write()

    with pytest.raises(firmware.Refused, match=firmware.MANIFEST_UPDATE):
        firmware.read_manifest(folder.path)

    (folder.path / firmware.MANIFEST_UPDATE).unlink()

    found = firmware.read_manifest(folder.path)
    assert len(found["first"]) == 2 and found["update"]["chips"] == []


def test_a_folder_with_no_manifest_and_one_that_is_no_json_are_refused(tmp_path):
    with pytest.raises(firmware.Refused, match="is not in the folder"):
        firmware.read_manifest(tmp_path)

    (tmp_path / firmware.MANIFEST_FIRST).write_bytes(b"\xff not json")

    with pytest.raises(firmware.Refused, match="not a manifest"):
        firmware.read_manifest(tmp_path)
