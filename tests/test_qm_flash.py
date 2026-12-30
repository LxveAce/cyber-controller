"""Offline reviews of local first installs and settings-preserving updates."""
from __future__ import annotations

import hashlib
import json
import re
import struct
from types import SimpleNamespace

import pytest
from flask import Flask

from src.core import flash_badges, flash_core, profile_loader, safety
from src.core.stop_order import StopOrder
from src.integrations.quartermaster import firmware
from src.protocols import PROTOCOLS
from src.ui.web import scanners_api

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


def _table(settings_size=0x6000, app_offset=0x20000):
    records = b"".join(struct.pack("<2sBBII16sI", b"\xaa\x50", *row, 0) for row in (
        (1, 2, 0x9000, settings_size, b"nvs"),
        (1, 0, 0xF000, 0x2000, b"otadata"),
        (0, 16, app_offset, 0x100000, b"ota_0"),
    ))
    marker = b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(records, usedforsecurity=False).digest()
    return (records + marker).ljust(0xC00, b"\xff")


def _image(chip, table):
    return (b"\xff" * 0x8000 + table).ljust(0x20000, b"\xff") + f"app of {chip}".encode()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A folder of the builds of two chips, with the profile that pins them. ``folder.first``
    and ``folder.update`` are its manifests, to change and write again with ``folder.write``."""
    assets, first, update = [], [], []
    for chip in ("esp32c5", "esp32s3"):
        name, data = f"quartermaster-node-{VERSION}-{chip}.bin", _image(chip, _table())
        (tmp_path / name).write_bytes(data)
        (tmp_path / name.replace(".bin", "-app.bin")).write_bytes(data[0x20000:])
        assets.append({"name": name, "chip": chip, "offset": "0x0",
                       "sha256": hashlib.sha256(data).hexdigest()})
        first.append({"chipFamily": _family(chip), "parts": [{"path": name, "offset": 0}]})
        update.append({"chipFamily": _family(chip), "parts": [
            {"path": f"quartermaster-node-{VERSION}-{chip}-app.bin", "offset": 0x20000},
            {"path": "otadata-blank.bin", "offset": 0xF000}]})
    (tmp_path / "otadata-blank.bin").write_bytes(b"\xff" * 0x2000)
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
        assert build["bytes"] == len(_image(build["chip"], _table()))
    assert found["update"]["chips"] == ["esp32c5", "esp32s3"]
    assert found["update"]["offered"] is False
    assert found["update"]["why"] == firmware.UPDATE_NOT_OFFERED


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


@pytest.fixture
def board():
    return firmware.BoardReport("node-a", "esp32c5", _table())


def test_only_the_matching_build_can_keep_settings(folder, board):
    review = firmware.read_manifest(folder.path, board=board)
    update, other = review["update"]["builds"]
    assert review["update"]["offered"] and update["mode"] == "preserve"
    assert update["layout_sha256"] == hashlib.sha256(_table()).hexdigest()
    assert update["build_sha256"] == review["first"][0]["sha256"]
    assert other["review_id"] is None and "chip" in other["why"]
    assert review["first"][1]["review_id"] is None
    job = firmware.handoff(folder.path, update["review_id"], board=board)
    assert job.board_id == board.board_id and job.version == VERSION
    assert [(part.offset, part.data) for part in job.parts] == [
        (0x20000, b"app of esp32c5"), (0xF000, b"\xff" * 0x2000)]
    assert [part.sha256 for part in job.parts] == [p["sha256"] for p in update["parts"]]
    assert job.post_restart(None) == "unknown"
    assert job.post_restart(board, version=VERSION) == "unknown"
    assert job.post_restart(board, version=VERSION, app_sha256="0" * 64) == "mismatch"
    assert job.post_restart(board, version=VERSION, app_sha256=job.parts[0].sha256) == "match"
    other_board = firmware.BoardReport("node-b", board.chip, _table())
    assert job.post_restart(other_board, version=VERSION,
                            app_sha256=job.parts[0].sha256) == "mismatch"
    assert job.post_restart(board, version="older") == "mismatch"
    (folder.path / update["parts"][0]["file"]).write_bytes(b"later change")
    assert job.parts[0].data == b"app of esp32c5"


@pytest.mark.parametrize("chip,table", [
    ("esp32c3", _table()), ("esp32c5", None), ("esp32c5", b""),
    ("esp32c5", _table()[:-1]), ("esp32c5", _table(settings_size=0x5000)),
])
def test_no_preserve_without_the_whole_layout_and_chip(folder, board, chip, table):
    reviewed = firmware.read_manifest(folder.path, board=board)["update"]["builds"][0]
    changed = firmware.BoardReport(board.board_id, chip, table)
    result = firmware.read_manifest(folder.path, board=changed)
    assert not result["update"]["offered"]
    with pytest.raises(firmware.Refused):
        firmware.handoff(folder.path, reviewed["review_id"], board=changed, confirm_erase=True)


def test_first_install_needs_its_own_erasure_decision(folder):
    board = firmware.BoardReport("node-a", "esp32s3", None)
    review = firmware.read_manifest(folder.path, board=board)
    first = review["first"][1]
    assert first["mode"] == "first" and first["erases_settings"]
    assert "erases" in review["first_install_note"]
    for decision in (False, "yes", 1):
        with pytest.raises(firmware.Refused, match="erase"):
            firmware.handoff(folder.path, first["review_id"], board=board, confirm_erase=decision)
    job = firmware.handoff(folder.path, first["review_id"], board=board, confirm_erase=True)
    assert job.mode == "first" and len(job.parts) == 1
    assert job.parts[0].offset == 0 and job.parts[0].data == _image(board.chip, _table())
    changed = firmware.BoardReport(board.board_id, board.chip, _table())
    with pytest.raises(firmware.Refused):
        firmware.handoff(folder.path, first["review_id"], board=changed, confirm_erase=True)


@pytest.mark.parametrize("which", ["first", "app", "slot", "first manifest", "update manifest"])
def test_a_review_does_not_survive_a_changed_file(folder, board, which):
    review = firmware.read_manifest(folder.path, board=board)
    update = review["update"]["builds"][0]
    name = {"first": review["first"][0]["file"], "app": update["parts"][0]["file"],
            "slot": update["parts"][1]["file"], "first manifest": firmware.MANIFEST_FIRST,
            "update manifest": firmware.MANIFEST_UPDATE}[which]
    path = folder.path / name
    raw = path.read_bytes()
    path.write_bytes(raw + b" " if name.endswith(".json") else bytes([raw[0] ^ 1]) + raw[1:])
    for choice in (update, review["first"][0]):
        with pytest.raises(firmware.Refused):
            firmware.handoff(folder.path, choice["review_id"], board=board,
                             confirm_erase=choice["mode"] == "first")


def test_review_is_bound_to_the_reported_board_and_build(folder, board):
    choice = firmware.read_manifest(folder.path, board=board)["update"]["builds"][0]
    other = firmware.BoardReport("node-b", board.chip, board.table)
    with pytest.raises(firmware.Refused):
        firmware.handoff(folder.path, choice["review_id"], board=other)
    with pytest.raises(firmware.Refused):
        firmware.handoff(folder.path, "0" * 64, board=board)
    with pytest.raises(firmware.Refused):
        firmware.handoff(folder.path, None, board=board)


@pytest.mark.parametrize("table", [_table(app_offset=0x30000), _table(settings_size=0x7000),
                                    b"\xff" * 0xC00])
def test_matching_but_invalid_build_layout_cannot_authorize_an_update(folder, table):
    pin = firmware.profile()["resolver_params"]["assets"][0]
    data = _image(pin["chip"], table)
    (folder.path / pin["name"]).write_bytes(data)
    pin["sha256"] = hashlib.sha256(data).hexdigest()
    with pytest.raises(firmware.Refused, match="layout"):
        firmware.read_manifest(folder.path, board=firmware.BoardReport("a", pin["chip"], table))


def test_update_must_correspond_to_a_pinned_first_build(folder):
    folder.first["builds"] = folder.first["builds"][1:]
    folder.write()
    with pytest.raises(firmware.Refused, match=firmware.MANIFEST_UPDATE):
        firmware.read_manifest(folder.path)


@pytest.mark.parametrize("mode,index", [("first", 0), ("update", 0), ("update", 1)])
def test_a_declared_digest_cannot_override_the_verified_bytes(folder, mode, index):
    part = getattr(folder, mode)["builds"][0]["parts"][index]
    part["sha256"] = "0" * 64
    folder.write()
    with pytest.raises(firmware.Refused, match="SHA-256"):
        firmware.read_manifest(folder.path)


def test_duplicate_manifest_keys_are_ambiguous(folder):
    path = folder.path / firmware.MANIFEST_UPDATE
    path.write_text('{"builds": [],' + json.dumps(folder.update)[1:], encoding="utf-8")
    with pytest.raises(firmware.Refused, match=firmware.MANIFEST_UPDATE):
        firmware.read_manifest(folder.path)


def test_missing_update_file_prevents_handoff(folder, board, monkeypatch):
    choice = firmware.read_manifest(folder.path, board=board)["update"]["builds"][0]
    read = firmware.firmware_artifact.read_build_file

    def missing(root, name, limit):
        if name == choice["parts"][1]["file"]:
            raise FileNotFoundError
        return read(root, name, limit)

    monkeypatch.setattr(firmware.firmware_artifact, "read_build_file", missing)
    with pytest.raises(firmware.Refused, match="is not in the folder"):
        firmware.handoff(folder.path, choice["review_id"], board=board)


def test_folder_route_checks_both_manifests_and_does_not_trust_a_posted_layout(folder):
    app = Flask(__name__)
    ctx = SimpleNamespace(requires_auth=lambda f: f, requires_csrf=lambda f: f,
                          service=lambda name: None, admit=StopOrder().admit,
                          local_only=True, behind_proxy=False)
    scanners_api.register(app, ctx)
    client = app.test_client()
    route = "/api/scanners/firmware/folder"
    request = {"folder": str(folder.path), "chip": "esp32c5", "table": _table().hex()}
    result = client.post(route, json=request)
    assert result.status_code == 200
    assert not result.json["update"]["offered"]
    assert len(result.json["update"]["builds"]) == 2
    folder.update["builds"] = folder.update["builds"][1:]
    folder.write()
    assert client.post(route, json=request).json["update"]["chips"] == ["esp32s3"]
    path = folder.path / folder.update["builds"][0]["parts"][0]["path"]
    path.write_bytes(b"unverified")
    refused = client.post(route, json=request)
    assert refused.status_code == 400 and "SHA-256" in refused.json["message"]
