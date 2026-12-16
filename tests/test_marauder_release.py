"""Release filenames and timestamps from v1.21.1, chips from its installer/targets.json."""
import csv
import json
from pathlib import Path

import pytest

from src.core import flash_core
from src.core.flash_engine import FirmwareProfile, FlashEngine

HERE = Path(__file__).parent
PROFILE = HERE.parent / "src/config/profiles/marauder.json"
with (HERE / "fixtures/marauder/v1_21_1.csv").open(encoding="utf-8") as source:
    FILES = list(csv.DictReader(source))


def release(monkeypatch, rows):
    assets = [dict(row, browser_download_url=row["name"]) for row in rows]
    assets.append({"name": "marauder-installer-assets.zip"})
    monkeypatch.setattr(flash_core, "_github_latest", lambda url: ("v1.21.1", assets))


def test_every_filename_maps_to_its_own_board_and_chip(monkeypatch):
    boards = json.loads(PROFILE.read_text(encoding="utf-8"))["boards"]
    mapped = {board["asset"]: board["chip"] for board in boards if "asset" in board}
    assert len(FILES) == 57
    missing = []
    for row in FILES:
        name = row["name"]
        suffix = name.split("_", 6)[6].removesuffix(".bin")
        release(monkeypatch, [row])
        _, builds = flash_core.latest_release()
        if (mapped.get(suffix) != row["chip"] or len(builds) != 1
                or builds[0]["chip"] != row["chip"] or builds[0]["label"] in ("", name)):
            missing.append(name)
    assert not missing, missing
    assert len(mapped) == 30


@pytest.mark.parametrize("reverse", [False, True])
def test_newest_build_per_board_reaches_both_pickers_and_defaults(monkeypatch, reverse):
    release(monkeypatch, reversed(FILES) if reverse else FILES)
    profile = flash_core.get_profile("marauder")
    tag, assets = profile.latest_release()
    assert tag == "v1.21.1"
    assert len(assets) == len({item["label"] for item in assets}) == 30
    expected = {row["name"] for row in FILES if "_20261206_" in row["name"]
                or row["name"].endswith(("_dual_mini_c5.bin", "_v8.bin", "_mini_v3.bin"))}
    assert {item["name"] for item in assets} == expected
    assert flash_core.latest_release() == (tag, assets)
    listed = FlashEngine().builds_of(FirmwareProfile.from_file(PROFILE))
    assert {item["name"] for item in listed.builds} == expected
    for chip in {row["chip"] for row in FILES}:
        assert "_20261206_" in profile.default_variant(assets, chip)["name"]
        assert flash_core.default_variant(assets, chip) == profile.default_variant(assets, chip)


def test_build_date_precedes_upload_time_and_winner_keeps_its_metadata(monkeypatch):
    first = FILES[0]
    newer = dict(first, name=first["name"].replace("1201_", "1206_"), size=44)
    last = dict(newer, updated_at="2026-12-07T09:00:00Z", size=55, digest="sha256:" + "1" * 64)
    release(monkeypatch, [newer, last, dict(first, updated_at="2026-12-08T10:00:00Z")])
    _, assets = flash_core.latest_release()
    assert len(assets) == 1
    assert assets[0]["url"] == last["name"]
    for key in ("updated_at", "size", "digest"):
        assert assets[0][key] == last[key]


@pytest.mark.parametrize("position", [0, 1, 2])
def test_name_lines_do_not_identify_the_running_version(position):
    from src.protocols.marauder import VersionReply

    source = HERE / "fixtures/marauder/v1_21_1_protocolinfo_647_657.txt"
    line = source.read_text(encoding="utf-8").splitlines()[0]
    token = "0123456789abcdef0123456789abcdef"
    for fake in (line, "#protocolinfo --machine " + token, "> #protocolinfo --machine " + token):
        query = VersionReply("f" * 32)
        name = ["one", "two"]
        name.insert(position, fake)
        for part in "\n".join(name).splitlines():
            query.receive(part)
        assert query.wait(0) is None


def test_an_interrupted_version_reply_stays_unknown():
    from src.protocols.marauder import VersionReply

    source = HERE / "fixtures/marauder/v1_21_1_protocolinfo_647_657.txt"
    line = source.read_text(encoding="utf-8").splitlines()[0]
    token = "0123456789abcdef0123456789abcdef"
    for bad in ("name\n" + line, line + "\nname", "name" + line, line + "name",
                line.replace('"OK"', '"BAD"'), line.replace(token, "e" * 32)):
        query = VersionReply(token)
        query.receive("#" + query.command)
        query.receive(bad)
        query.receive(line)
        assert query.wait(0) is None


def test_unknown_board_with_known_prefix_cannot_inherit_a_chip(monkeypatch):
    release(monkeypatch, [dict(FILES[0], name="esp32_marauder_v1_21_1_20261206_mini_new.bin")])
    assert flash_core.latest_release()[1] == []
