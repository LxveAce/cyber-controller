"""Build the firmware list from shipped profiles with a fixed tool inventory so host
installations cannot affect it.
"""
from __future__ import annotations

import dataclasses
import json
import shutil
from typing import NamedTuple

import pytest
from conftest import PROFILES_DIR

from src.core import flash_backends, flash_badges, profile_loader
from src.core.flash_backends import BACKENDS
from src.core.flash_badges import Row, categories, profiles, rows
from src.core.flash_engine import write_mode


def _no_tools(_backend):
    return False


def _all_tools(_backend):
    return True


class Listings(NamedTuple):
    without_tools: tuple[Row, ...]
    with_tools: tuple[Row, ...]


@pytest.fixture(scope="module")
def shipped_rows():
    made = Listings(tuple(rows(_no_tools)), tuple(rows(_all_tools)))
    assert tuple(rows(_no_tools)) == made.without_tools
    return made


def _shipped():
    return {path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(PROFILES_DIR.glob("*.json"))}


def _by_id(listing):
    return {row.id: row for row in listing}


def test_every_shipped_profile_is_one_row_once_with_its_id_name_and_boards(shipped_rows):
    listing = shipped_rows.without_tools
    shipped = _shipped()

    assert sorted(row.id for row in listing) == sorted(data["id"] for data in shipped.values())
    by_id = _by_id(listing)
    for data in shipped.values():
        row = by_id[data["id"]]
        assert row.name == data["name"]
        # A board with no chip of its own (a Raspberry Pi) has "" for its chip.
        assert row.boards == tuple({"name": board["name"], "chip": board["chip"] or ""}
                                   for board in data.get("boards") or [])
        assert row.danger == str(data.get("danger") or "")
        assert row.backend == str(data.get("backend") or "esptool")


def test_the_name_of_a_row_is_the_name_the_flash_route_takes(shipped_rows):
    names = profiles()

    assert [row.name for row in shipped_rows.without_tools] == sorted(
        names, key=lambda name: (flash_badges.CATEGORIES.index(flash_badges._category(name)),
                                 name.lower()))
    assert set(names.values()) == set(PROFILES_DIR.glob("*.json"))


def test_a_profile_file_that_cannot_be_read_is_listed_under_its_file_name(tmp_path, monkeypatch):
    (tmp_path / "broken.json").write_text("{ not json", encoding="utf-8")
    (tmp_path / "fine.json").write_text(json.dumps({"id": "fine", "name": "A Fine One"}),
                                        encoding="utf-8")
    (tmp_path / "unnamed.json").write_text(json.dumps({"id": "u", "name": ""}), encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)

    assert profiles() == {"broken": tmp_path / "broken.json", "A Fine One": tmp_path / "fine.json",
                          "unnamed": tmp_path / "unnamed.json"}


def test_only_profile_files_are_walked_in_the_order_of_their_names(tmp_path, monkeypatch):
    """Two files of one name: the one whose file name comes last stands for it, whatever order
    the file system gives them in. A file that is no profile file is not read."""
    class Backwards(type(tmp_path)):
        def glob(self, pattern, **options):
            return reversed(sorted(super().glob(pattern, **options)))

    for stem in ("a", "b"):
        (tmp_path / f"{stem}.json").write_text(json.dumps({"id": stem, "name": "Same"}),
                                               encoding="utf-8")
    (tmp_path / "README.txt").write_text("notes", encoding="utf-8")
    (tmp_path / "c.json.bak").write_text(json.dumps({"id": "c", "name": "Kept"}),
                                         encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", Backwards(tmp_path))

    assert profiles() == {"Same": tmp_path / "b.json"}


UNREADABLE = "The app's own file for this firmware cannot be read, so it cannot be flashed."

#: Files the flash cannot read, or that name no firmware, by the name of each file.
CANNOT_BE_READ = {
    "broken": "{ not json",
    "listed": "[1, 2]",
    "nameless": json.dumps({"id": "n", "backend": "esptool"}),
    "blank": json.dumps({"id": "b", "name": " "}),
    "numbered": json.dumps({"id": "7", "name": 7}),
    # Valid JSON that the flash itself cannot read: its baud is no number, a board is no object.
    "slow": json.dumps({"id": "s", "name": "A Slow One", "flash_baud": "fast"}),
    "boarded": json.dumps({"id": "x", "name": "Boards", "boards": ["no", {"name": "B"}]}),
}


def test_a_profile_file_that_cannot_be_read_is_one_row_that_says_so(tmp_path, monkeypatch):
    alone, mixed = tmp_path / "alone", tmp_path / "mixed"
    for folder in (alone, mixed):
        folder.mkdir()
        (folder / "fine.json").write_text(json.dumps({"id": "fine", "name": "ESP32 Marauder"}),
                                          encoding="utf-8")
    for stem, text in CANNOT_BE_READ.items():
        (mixed / f"{stem}.json").write_text(text, encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", alone)
    (fine,) = rows(_all_tools)
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", mixed)

    assert set(profiles()) == {*CANNOT_BE_READ, "ESP32 Marauder"}
    by_name = {row.name: row for row in rows(_all_tools)}

    assert by_name["ESP32 Marauder"] == fine and fine.why == ""
    for stem in CANNOT_BE_READ:
        assert by_name[stem] == Row(
            id=stem, name=stem, cat="Other", backend="", label="", danger="", reason=UNREADABLE,
            why="unreadable", key="", tool="", tool_found=None, port="", file="none",
            boards=()), stem


def test_a_profile_file_that_cannot_be_read_is_grouped_by_the_name_it_is_listed_under(
        tmp_path, monkeypatch):
    (tmp_path / "meshtastic.json").write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)

    (row,) = rows(_all_tools)

    assert (row.name, row.cat, row.why) == ("meshtastic", "Mesh / LoRa", "unreadable")


def test_the_list_is_made_of_the_profiles_it_is_handed(tmp_path, monkeypatch):
    for stem, name in (("a", "Meshtastic"), ("b", "ESP32 Marauder")):
        (tmp_path / f"{stem}.json").write_text(json.dumps({"id": stem, "name": name}),
                                               encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    held = {"Meshtastic": tmp_path / "a.json", "Gone Since": tmp_path / "gone.json"}

    listing = rows(_all_tools, paths=held)

    assert [(row.name, row.why) for row in listing] == [("Meshtastic", ""),
                                                         ("Gone Since", "unreadable")]
    assert [row.name for row in rows(_all_tools)] == ["ESP32 Marauder", "Meshtastic"]


def test_rows_are_sorted_by_category_then_name_and_categories_keep_their_order(shipped_rows):
    listing = shipped_rows.without_tools
    cats = categories(listing)

    assert [row.cat for row in listing] == sorted((row.cat for row in listing), key=cats.index)
    for cat in cats:
        names = [row.name for row in listing if row.cat == cat]
        assert names == sorted(names, key=str.lower)
    assert cats == [cat for cat in flash_badges.CATEGORIES if any(r.cat == cat for r in listing)]
    assert cats[-1] == "Other" and cats[0] == "Wi-Fi / BLE multitools"
    assert categories([]) == []


def test_each_category_is_found_by_the_words_of_the_name():
    category = flash_badges._category

    assert category("ESP32 Marauder") == "Wi-Fi / BLE multitools"
    assert category("ESP32 Dual-Band Wardriver") == "Wardriving"
    assert category("BW16 Deauther") == "Offensive / lab-only"
    assert category("Meshtastic") == "Mesh / LoRa"
    assert category("Custom / local `.bin`") == "Other"
    assert category("PWNAGOTCHI") == "Pwnagotchi"
    assert category("Mayhem") == "Sub-GHz / RF & SDR"
    # A name with the words of two groups goes to the first.
    assert category("Marauder Wardriver") == "Wi-Fi / BLE multitools"


GROUPS = {
    "Wi-Fi / BLE multitools": {"bruce", "esp_at", "marauder", "esp32_div", "ghost_esp",
                               "halehound", "m5stick_nemo", "poseidon", "trex"},
    "Wardriving": {"esp32_wardriver", "quartermaster_node"},
    "Mesh / LoRa": {"mclite", "meshcore", "meshtastic", "rnode", "rnode_nrf"},
    "Sub-GHz / RF & SDR": {"catsniffer", "bit_pirate", "nautilus", "mayhem", "sniffle",
                           "zstack_coordinator"},
    "Detectors & counter-surveillance": {"airtag_scanner", "cyt_ng", "ble_collector", "flock_you",
                                         "nrf802154_sniffer", "oui_spy", "rayhunter", "sky_spy",
                                         "whad_butterfly", "drone_mesh_mapper"},
    "Pwnagotchi": {"m5gotchi", "minigotchi", "pwnagotchi"},
    "Flipper Zero": {"flipper_momentum", "flipper_roguemaster", "flipper_unleashed"},
    "Launchers & OS": {"kali-arm", "lxveos", "m5launcher", "raspyjack"},
    "Offensive / lab-only": {"bluejammer_bw16", "bluejammer_esp32", "bluestress", "rtl8720",
                             "esp32_wifi_pentest", "esp8266_deauther", "hydra32", "porkchop",
                             "nrf_bluenullifier2", "wifi_duck"},
    "Other": {"custom"},
}


def test_each_shipped_firmware_is_in_its_group(shipped_rows):
    found = {}
    for row in shipped_rows.without_tools:
        found.setdefault(row.cat, set()).add(row.id)

    assert found == GROUPS


def test_the_groups_of_a_list_in_any_order_come_in_the_order_a_page_shows_them(shipped_rows):
    by_id = _by_id(shipped_rows.without_tools)

    assert categories([by_id["custom"], by_id["meshtastic"], by_id["marauder"]]) == [
        "Wi-Fi / BLE multitools", "Mesh / LoRa", "Other"]


def test_a_row_names_the_tool_of_its_backend_and_whether_it_was_found(shipped_rows):
    with_none, with_all = map(_by_id, shipped_rows)

    assert (with_none["sniffle"].tool, with_none["sniffle"].tool_found) == ("cc2538-bsl", False)
    assert with_all["sniffle"].tool_found is True
    assert (with_none["marauder"].tool, with_none["marauder"].tool_found) == ("", None)
    assert with_all["marauder"].tool_found is None
    assert (with_none["pwnagotchi"].tool, with_none["pwnagotchi"].tool_found) == ("", None)
    assert with_none["rayhunter"].tool == "Android platform-tools (adb)"
    for row in with_none.values():
        assert row.tool == BACKENDS[row.backend].tool
        assert row.label == BACKENDS[row.backend].label
        assert row.port == BACKENDS[row.backend].port


@pytest.mark.parametrize("there, gone", [("rtl8720", "flipper_momentum"),
                                         ("flipper_momentum", "rtl8720")])
def test_each_row_follows_the_answer_for_its_own_backend(monkeypatch, there, gone):
    from src.core import qflipper_tool

    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda directory=None: qflipper_tool.QFlipperTools(None, None, ""))
    backend = {"rtl8720": "rtl8720", "flipper_momentum": "qflipper"}
    by_id = _by_id(rows(lambda name: name == backend[there]))

    assert (by_id[there].why, by_id[there].tool_found) == ("", True)
    assert (by_id[gone].why, by_id[gone].tool_found) == ("no tool", False)


def test_the_tools_are_asked_once_a_backend_in_one_list():
    asked = []

    def installed(backend):
        asked.append(backend)
        return False

    rows(installed)

    assert sorted(asked) == sorted(set(asked))
    assert "esptool" not in asked


def test_a_stand_in_for_the_tool_check_is_what_the_list_asks(monkeypatch):
    monkeypatch.setattr(flash_badges, "tool_installed", _all_tools)

    assert _by_id(rows())["sniffle"].tool_found is True


def test_a_row_as_data_has_every_field_a_route_sends(shipped_rows):
    row = _by_id(shipped_rows.without_tools)["marauder"]
    data = row.as_dict()

    assert list(data) == ["id", "name", "cat", "backend", "label", "danger", "reason", "why",
                          "key", "tool", "tool_found", "port", "file", "boards",
                          "requirements", "mode"]
    assert data["id"] == "marauder" and data["tool_found"] is None
    assert json.loads(json.dumps(data))["boards"][0] == {"name": row.boards[0]["name"],
                                                         "chip": row.boards[0]["chip"]}


def test_a_row_cannot_be_changed(shipped_rows):
    row = shipped_rows.without_tools[0]

    with pytest.raises(AttributeError):
        row.reason = ""  # type: ignore[misc]
    assert isinstance(row, Row)


def _odd(tmp_path, monkeypatch):
    (tmp_path / "odd.json").write_text(json.dumps(
        {"name": "Odd", "backend": " Teleport ", "boards": [{"name": "B"}, {"chip": "c"}]}),
        encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    (row,) = rows()
    return row


def test_a_profile_with_a_backend_the_app_has_no_record_of_is_listed_by_that_name(
        tmp_path, monkeypatch):
    row = _odd(tmp_path, monkeypatch)

    assert (row.id, row.backend, row.label, row.tool) == ("odd", "teleport", "teleport", "")
    assert (row.why, row.reason, row.tool_found) == ("unknown tool", UNKNOWN_TOOL, None)
    assert row.boards == ({"name": "B", "chip": ""}, {"name": "", "chip": "c"})


UNKNOWN_TOOL = ("The app does not know the tool this firmware is flashed with, so it cannot "
                "flash it.")


def test_a_backend_the_app_has_no_record_of_is_said_as_unknown_whatever_the_tools(
        tmp_path, monkeypatch):
    github = {"resolver": "github_release", "resolver_params": {"api_url": LATEST}}
    row = _built(tmp_path, monkeypatch, fw={**github, "backend": "teleport"})["fw"]

    assert (row.why, row.reason, row.tool, row.tool_found) == (
        "unknown tool", UNKNOWN_TOOL, "", None)
    assert "command ready" not in row.reason


def test_a_project_that_publishes_no_file_says_so_whatever_its_backend(tmp_path, monkeypatch):
    source_only = {"resolver": "github_release",
                   "resolver_params": {"api_url": LATEST, "on_error": "source_only_empty"}}
    built = _built(tmp_path, monkeypatch, **{backend: {**source_only, "backend": backend}
                                             for backend in ("cc2538_bsl", "uf2", "sd", "adb",
                                                             "teleport", "esptool")})

    for backend, row in built.items():
        assert (row.why, row.reason, row.file) == ("source only", flash_badges.SOURCE_ONLY,
                                                   "none"), backend


WHY = ("", "unreadable", "no file", "not published", "source only", "no image", "unknown tool",
       "sd card", "own flow", "not shown", "your file", "no tool")


def _built(tmp_path, monkeypatch, **profiles_by_id):
    for pid, profile in profiles_by_id.items():
        (tmp_path / f"{pid}.json").write_text(json.dumps({"id": pid, "name": pid, **profile}),
                                              encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    return _by_id(rows(_all_tools))


@pytest.mark.parametrize("profile, mode", [({"flash_mode": "app"}, "app"),
                                           ({"flash_mode": "full"}, "full"),
                                           ({}, "full"), ({"flash_mode": "dio"}, "full")])
def test_a_row_says_the_mode_its_flash_is_written_in_when_none_is_named(
        tmp_path, monkeypatch, profile, mode):
    built = _built(tmp_path, monkeypatch, fw=profile, flipper={**profile, "backend": "qflipper"})

    assert (built["fw"].mode, built["flipper"].mode) == (mode, "")
    assert write_mode(profile.get("flash_mode")) == mode


def test_a_profile_file_that_cannot_be_read_has_no_mode(tmp_path, monkeypatch):
    (tmp_path / "broken.json").write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)

    (row,) = rows(_all_tools)

    assert (row.why, row.mode) == ("unreadable", "")


def test_every_row_says_the_kind_of_its_reason_in_one_word(shipped_rows):
    for listing in shipped_rows:
        for row in listing:
            assert row.why in WHY, row
            assert bool(row.why) == bool(row.reason), row


@pytest.mark.parametrize("pid, why", [
    ("marauder", ""), ("ble_collector", ""), ("rnode", ""),
    # Their projects publish source first, and their notes confirm a shipped binary.
    ("poseidon", ""), ("m5gotchi", ""), ("porkchop", ""),
    ("nrf802154_sniffer", "not published"), ("bluestress", "not published"),
    ("flock_you", "source only"), ("cyt_ng", "source only"),
    ("pwnagotchi", "sd card"), ("rayhunter", "own flow"),
    ("sniffle", "no tool"), ("mayhem", "no tool"), ("rnode_nrf", "no tool"),
    ("custom", "your file"), ("esp_at", "your file"),
    ("flipper_momentum", "no tool"), ("rtl8720", "no tool"),
])
def test_the_kind_of_reason_of_a_shipped_profile_with_no_tool(shipped_rows, pid, why):
    assert _by_id(shipped_rows.without_tools)[pid].why == why


@pytest.mark.parametrize("pid", ["airtag_scanner", "cyt_ng", "flock_you", "halehound",
                                 "minigotchi", "oui_spy", "sky_spy"])
def test_each_shipped_project_that_publishes_source_only_says_so(shipped_rows, pid):
    for listing in shipped_rows:
        row = _by_id(listing)[pid]

        assert (row.why, row.reason, row.file) == ("source only", flash_badges.SOURCE_ONLY,
                                                   "none")


def test_a_tool_that_is_found_clears_only_the_reason_of_a_missing_tool(shipped_rows):
    with_none, with_all = map(_by_id, shipped_rows)

    for pid, row in with_none.items():
        expected = row.why
        if row.why == "no tool":
            # Its tool found, a backend no board has shown still says so.
            expected = "" if BACKENDS[row.backend].offered else "not shown"
        assert with_all[pid].why == expected, pid


def test_the_nrf_sniffer_gives_the_key_of_the_profile_that_is_not_fixed(shipped_rows):
    row = _by_id(shipped_rows.without_tools)["nrf802154_sniffer"]
    profile = json.loads((PROFILES_DIR / "nrf802154_sniffer.json").read_text(encoding="utf-8"))

    assert (row.why, row.key) == ("not published", profile_loader.why_no_file(profile).key)
    assert row.key.startswith("resolver_params.")


GITHUB = {"resolver": "github_release"}
LATEST = "https://api.github.com/repos/o/r/releases/latest"


@pytest.mark.parametrize("profile, why, key", [
    ({**GITHUB, "resolver_params": {"api_url": LATEST, "asset_match": "fw.bin"}},
     "no file", "resolver_params.asset_match"),
    ({**GITHUB, "resolver_params": "all of them"}, "no file", "resolver_params"),
    ({**GITHUB, "resolver_params": {"api_url": LATEST, "chip_map": {"x": "y"}}},
     "no file", "resolver_params.chip_map"),
    ({**GITHUB, "resolver_params": {"api_url": "https://api.github.com/repos/<owner>/r"}},
     "not published", "resolver_params.api_url"),
    ({"resolver": "pinned_release", "resolver_params": {
        "url_sources": {"a": "https://example.org/fw.bin"},
        "assets": [{"source": "a", "sha256": "<pinned-sha>"}]}},
     "not published", "resolver_params.assets[0].sha256"),
])
def test_a_profile_that_finds_no_file_gives_the_key_the_check_gives(
        tmp_path, monkeypatch, profile, why, key):
    row = _built(tmp_path, monkeypatch, fw=profile)["fw"]
    no_file = profile_loader.why_no_file(json.loads((tmp_path / "fw.json").read_text()))

    assert (row.why, row.key, row.reason) == (why, key, no_file.reason)
    assert no_file.key == key
    assert row.file == "none"


def test_only_a_profile_that_finds_no_file_has_a_key(shipped_rows):
    for row in shipped_rows.without_tools:
        assert bool(row.key) == (row.why in ("no file", "not published")), row


@pytest.mark.parametrize("pid, file", [
    ("marauder", "release"), ("sniffle", "release"), ("flipper_momentum", "release"),
    ("ble_collector", "pinned"), ("rtl8720", "pinned"),
    ("custom", "yours"), ("esp_at", "yours"),
    ("nrf802154_sniffer", "none"), ("bluestress", "none"), ("flock_you", "none"),
    ("pwnagotchi", "none"), ("rayhunter", "none"), ("kali_arm", "none"),
])
def test_a_row_says_where_its_file_comes_from(shipped_rows, pid, file):
    by_id = {row.id.replace("-", "_"): row for row in shipped_rows.without_tools}

    assert by_id[pid].file == file


def test_a_resolver_the_app_does_not_know_finds_no_file(tmp_path, monkeypatch):
    built = _built(tmp_path, monkeypatch, a={"resolver": ["github_release"]},
                   b={"resolver": "carrier_pigeon"})

    assert (built["a"].file, built["b"].file) == ("none", "none")
    assert (built["a"].why, built["b"].why) == ("", "")


NO_IMAGE = "The app has no single image of this firmware to write, so there is nothing to flash."


@pytest.mark.parametrize("pid", ["kali-arm", "raspyjack"])
def test_a_firmware_with_no_image_says_so_before_its_backend(shipped_rows, pid):
    for listing in shipped_rows:
        row = _by_id(listing)[pid]

        assert (row.why, row.reason, row.key, row.file) == ("no image", NO_IMAGE, "", "none")
        assert row.backend == "sd"


def test_an_id_is_known_whatever_its_case_and_its_dash(tmp_path, monkeypatch):
    built = _built(tmp_path, monkeypatch, **{"Kali-ARM": {"backend": "sd"},
                                             "RASPYJACK": {"backend": "sd"}})

    assert (built["Kali-ARM"].why, built["RASPYJACK"].why) == ("no image", "no image")


def test_an_sd_image_backend_is_said_as_an_sd_card(tmp_path, monkeypatch):
    row = _built(tmp_path, monkeypatch, fw={"backend": "sd-image"})["fw"]

    assert (row.why, row.reason) == ("sd card", flash_badges.SD_CARD)


def test_each_check_goes_before_the_next(tmp_path, monkeypatch):
    """Report the first failing check. Only the unverified backend warning can be
    acknowledged.
    """
    not_fixed = {"resolver": "github_release",
                 "resolver_params": {"api_url": "https://api.github.com/repos/<o>/r"}}
    source_only = {"resolver": "github_release",
                   "resolver_params": {"api_url": LATEST, "on_error": "source_only_empty"}}
    built = _built(tmp_path, monkeypatch,
                   raspyjack={**not_fixed, "backend": "sd"},
                   kali_arm={**source_only, "backend": "teleport"},
                   a={**source_only, "backend": "teleport"},
                   e={"resolver": "local", "backend": "teleport"},
                   f={"resolver": "local", "backend": "adb"},
                   b={**source_only, "resolver": "local", "backend": "qflipper"},
                   c={"resolver": "local", "backend": "qflipper"},
                   d={"resolver": "github_release", "resolver_params": {"api_url": LATEST},
                      "backend": "qflipper"},
                   g={"resolver": "local", "backend": "cc2538_bsl"},
                   h={"resolver": "github_release", "resolver_params": {"api_url": LATEST},
                      "backend": "cc2538_bsl"},
                   i={"resolver": "github_release", "resolver_params": {"api_url": LATEST},
                      "backend": "uf2"})
    no_tool = _by_id(rows(_no_tools))

    assert built["raspyjack"].why == "not published"
    assert built["kali_arm"].why == "no image"
    assert built["a"].why == "source only"
    assert built["e"].why == "unknown tool"
    assert built["f"].why == "own flow"
    assert built["b"].why == "source only"
    assert (built["c"].why, no_tool["c"].why) == ("your file", "your file")
    assert (built["d"].why, no_tool["d"].why) == ("", "no tool")
    assert (built["g"].why, no_tool["g"].why) == ("your file", "your file")
    assert (built["h"].why, no_tool["h"].why) == ("not shown", "no tool")
    assert (built["i"].why, no_tool["i"].why) == ("not shown", "not shown")


def _not_shown(tool):
    return (f"No board has shown this firmware flashed with {tool} yet, so the workspace does "
            "not offer it. The app can get its file and the command ready.")


NOT_SHOWN_TOOLS = pytest.mark.parametrize("pid, tool", [
    ("sniffle", "cc2538-bsl"), ("zstack_coordinator", "cc2538-bsl"),
    ("catsniffer", "cc2538-bsl"), ("mayhem", "the hackrf tools"),
    ("whad_butterfly", "adafruit-nrfutil"), ("rnode_nrf", "adafruit-nrfutil"),
])


@NOT_SHOWN_TOOLS
def test_a_firmware_whose_tool_no_board_has_shown_says_so_with_its_tool(shipped_rows, pid, tool):
    row = _by_id(shipped_rows.with_tools)[pid]

    assert (row.why, row.reason, row.tool) == ("not shown", _not_shown(tool), tool)


@NOT_SHOWN_TOOLS
def test_a_firmware_no_board_has_shown_says_first_that_its_tool_is_not_here(
        shipped_rows, pid, tool):
    row = _by_id(shipped_rows.without_tools)[pid]

    assert (row.why, row.tool, row.tool_found) == ("no tool", tool, False)
    assert row.reason == f"Needs {tool}, which was not found on this computer."


def test_a_backend_with_no_tool_of_its_own_is_said_as_what_it_does(tmp_path, monkeypatch):
    github = {"resolver": "github_release", "resolver_params": {"api_url": LATEST}}
    built = _built(tmp_path, monkeypatch, a={**github, "backend": "uf2"},
                   b={**github, "backend": "dfu"})

    assert built["a"].reason == _not_shown("a copy to a UF2 drive")
    assert built["b"].reason == _not_shown("dfu-util")


YOUR_FILE = ("Needs a firmware file from this computer. It is flashed as a file of your own, "
             "not from this list.")


def test_a_firmware_of_ones_own_says_where_it_is_flashed(shipped_rows):
    for listing in shipped_rows:
        by_id = _by_id(listing)
        for pid in ("custom", "esp_at"):
            assert (by_id[pid].why, by_id[pid].reason) == ("your file", YOUR_FILE)


def _qflipper(monkeypatch, cli, gui):
    from src.core import qflipper_tool

    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda directory=None: qflipper_tool.QFlipperTools(cli, gui, "PATH"))
    return _by_id(rows())["flipper_momentum"]


def test_qflipper_cli_missing_with_the_app_with_a_window_found_names_qflipper_cli(monkeypatch):
    row = _qflipper(monkeypatch, None, "C:/qFlipper/qFlipper.exe")

    assert (row.why, row.tool_found) == ("no tool", False)
    assert row.reason == ("Needs qFlipper-cli, which was not found on this computer. The qFlipper "
                          "app with a window is here, and it can install the package by hand.")


def test_qflipper_with_neither_found_says_qflipper_is_not_installed(monkeypatch):
    row = _qflipper(monkeypatch, None, None)

    assert row.why == "no tool"
    assert row.reason == ("Needs qFlipper, which is not installed. Get it from the Flipper Zero "
                          "card on the Dashboard.")


def test_qflipper_with_both_found_can_be_flashed(monkeypatch):
    row = _qflipper(monkeypatch, "C:/qFlipper/qFlipper-cli.exe", "C:/qFlipper/qFlipper.exe")

    assert (row.why, row.reason, row.tool_found) == ("", "", True)


@pytest.mark.parametrize("pid, reason", [
    ("pwnagotchi", "Writing SD card images is not available in the workspace yet."),
    ("rayhunter", "Not flashed from this list. Use the Orbic / rayhunter card on the Dashboard."),
    ("rtl8720", "Needs the Realtek AmebaD ImageTool, which was not found on this computer."),
    ("flock_you", "The project publishes source code only, so there is no firmware file to "
                  "flash."),
    ("nrf802154_sniffer", "The firmware is not published as a fixed version yet, so there is "
                          "nothing to download."),
])
def test_the_sentences_that_were_true_stay(shipped_rows, pid, reason):
    assert _by_id(shipped_rows.without_tools)[pid].reason == reason


def test_every_reason_is_a_plain_sentence_with_no_long_dash(shipped_rows, monkeypatch):
    listings = list(shipped_rows)
    listings.append([_qflipper(monkeypatch, None, "C:/qFlipper/qFlipper.exe")])
    for listing in listings:
        for row in listing:
            if row.reason:
                assert row.reason[0].isupper() and row.reason.endswith("."), row
                assert chr(0x2014) not in row.reason and chr(0x2013) not in row.reason, row
                assert "_" not in row.reason, row
                # Only the SD card images wait for work that is planned.
                assert row.reason.endswith("yet.") == (row.why == "sd card"), row


#: The backends whose tool the app brings or does not need.
NEED_NOTHING = {"esptool", "uf2", "sd", "sd-image"}


def _tools(monkeypatch, there):
    """Every tool on this computer, or none, as the four ways the app looks for them see it."""
    from src.core import qflipper_tool
    from src.core.backends import adb_backend, rtl8720_backend

    found = {name: f"/bin/{name}" for record in BACKENDS.values() for name in record.programs}
    asked = []

    def which(name, *_args, **_kwargs):
        asked.append(name)
        return found.get(name) if there else None

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda directory=None: (
        qflipper_tool.QFlipperTools("/bin/qFlipper-cli" if there else None, None, "")))
    monkeypatch.setattr(rtl8720_backend, "ambd_tool_available", lambda explicit=None: there)
    monkeypatch.setattr(adb_backend, "find_adb", lambda: "/bin/adb" if there else None)
    return asked


def test_every_backend_says_whether_its_tool_is_here(monkeypatch):
    _tools(monkeypatch, there=False)
    without = {name: flash_badges.tool_installed(name) for name in BACKENDS}
    _tools(monkeypatch, there=True)
    with_all = {name: flash_badges.tool_installed(name) for name in BACKENDS}

    assert without == {name: name in NEED_NOTHING for name in BACKENDS}
    assert with_all == {name: True for name in BACKENDS}


def test_each_backend_is_looked_for_in_its_own_way(monkeypatch):
    from src.core import qflipper_tool
    from src.core.backends import adb_backend, rtl8720_backend

    _tools(monkeypatch, there=True)
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda directory=None: (
        qflipper_tool.QFlipperTools(None, "/bin/qFlipper", "")))
    monkeypatch.setattr(rtl8720_backend, "ambd_tool_available", lambda explicit=None: False)
    monkeypatch.setattr(adb_backend, "find_adb", lambda: None)

    assert {name: flash_badges.tool_installed(name) for name in ("qflipper", "rtl8720", "adb")} \
        == {"qflipper": False, "rtl8720": False, "adb": False}
    assert flash_badges.tool_installed("cc2538_bsl") is True


def test_a_backend_the_app_does_not_know_has_no_tool(tmp_path, monkeypatch):
    asked = _tools(monkeypatch, there=True)

    assert flash_badges.tool_installed("teleport") is False
    assert flash_badges.tool_installed("") is False
    assert asked == []
    assert _odd(tmp_path, monkeypatch).tool_found is None


def test_a_program_is_looked_for_by_the_name_asked_first_and_then_by_the_records(monkeypatch):
    found = {"nrfutil": "/bin/nrfutil", "cc2538-bsl.py": "/bin/cc2538-bsl.py",
             "mine": "/opt/mine"}
    asked = []
    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_k: asked.append(name) or
                        found.get(name))

    assert flash_backends.program("nrf_dfu", first="mine") == "/opt/mine"
    assert flash_backends.program("nrf_dfu", first="gone") == "/bin/nrfutil"
    assert asked == ["mine", "gone", "adafruit-nrfutil", "nrfutil"]
    assert flash_backends.program("nrf_dfu") == "/bin/nrfutil"
    assert flash_backends.program("cc2538_bsl") == "/bin/cc2538-bsl.py"
    assert flash_backends.program("dfu") is None
    assert flash_backends.program("esptool") is None
    assert "" not in asked, "no empty name is looked up"


def test_a_profile_that_names_its_own_program_is_looked_for_as_its_flash_looks(
        tmp_path, monkeypatch):
    """The list must follow the same DFU lookup order as the flash. Check the profile's tool
    before backend defaults.
    """
    found = {"my-nrfutil": "/opt/my-nrfutil"}

    def which(name, *_args, **_kwargs):
        if not isinstance(name, str):
            raise TypeError("as shutil.which, a name that is no text is refused")
        return found.get(name)

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setitem(BACKENDS, "nrf_dfu",
                        dataclasses.replace(BACKENDS["nrf_dfu"], offered=True))
    github = {"resolver": "github_release", "resolver_params": {"api_url": LATEST}}
    for pid, more in (("own", {"backend": "nrf_dfu", "nrf_dfu_tool": "my-nrfutil"}),
                      ("none", {"backend": "nrf_dfu", "nrf_dfu_tool": None}),
                      ("gone", {"backend": "nrf_dfu", "nrf_dfu_tool": "not-here"}),
                      ("number", {"backend": "nrf_dfu", "nrf_dfu_tool": 7}),
                      ("other", {"backend": "cc2538_bsl", "nrf_dfu_tool": "my-nrfutil"})):
        (tmp_path / f"{pid}.json").write_text(json.dumps({"id": pid, "name": pid, **github,
                                                          **more}), encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)
    asked = []

    def installed(backend):
        asked.append(backend)
        return flash_badges.tool_installed(backend)

    by_id = _by_id(rows(installed))

    assert flash_backends.program("nrf_dfu", "my-nrfutil") == "/opt/my-nrfutil"
    assert (by_id["own"].why, by_id["own"].tool_found) == ("", True)
    for pid in ("none", "gone", "number"):
        assert (by_id[pid].why, by_id[pid].tool_found) == ("no tool", False), pid
    assert by_id["other"].tool_found is False
    assert sorted(asked) == ["cc2538_bsl", "nrf_dfu"]


def test_a_backend_with_a_tool_and_no_way_to_look_for_it_has_no_tool(monkeypatch):
    """A record that names a tool and no program the app could look it up by is not taken to
    have its tool: a backend added so is not offered with its tool unknown."""
    _tools(monkeypatch, there=True)
    monkeypatch.setitem(BACKENDS, "teleport", flash_backends.Backend("Teleport", "a teleporter"))

    assert flash_badges.tool_installed("teleport") is False


def test_the_tool_check_starts_nothing_and_opens_no_socket(monkeypatch):
    import socket
    import subprocess

    def refuse(*_args, **_kwargs):
        raise AssertionError("the tool check must not start a process or open a socket")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    for name in (*BACKENDS, "teleport"):
        assert flash_badges.tool_installed(name) in (True, False)
    assert all(row.tool_found in (True, False, None) for row in rows())


def test_a_profile_that_cannot_tell_which_file_says_so_before_its_backend(tmp_path, monkeypatch):
    chip_map = {"resolver": "github_release",
                "resolver_params": {"api_url": LATEST, "chip_map": {"cc2652p1": "fw.hex"}}}
    built = _built(tmp_path, monkeypatch, a={**chip_map, "backend": "esptool"},
                   b={**chip_map, "backend": "cc2538_bsl"})

    assert (built["a"].why, built["b"].why) == ("no file", "no file")


def test_the_list_is_the_one_answer_to_whether_a_firmware_can_be_flashed():
    """The badges by board, with their emoji and their empty list of pairs shown on a board,
    were read by nothing, and gave a second answer."""
    import re

    src = PROFILES_DIR.parents[1]
    gone = re.compile(r"\b(Badge|BadgeResult|BADGE_EMOJI|HIL_PROVEN|badge_for|build_board_index|"
                      r"STAGED_UNPUBLISHED|BACKEND_TOOL|WORKSPACE_BACKENDS|"
                      r"workspace_flash_reason)\b")
    left = [f"{path.relative_to(src)}:{number}"
            for path in sorted(src.rglob("*.py"))
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if gone.search(line)]

    assert left == []


def test_rayhunter_says_it_installs_over_the_network_with_its_own_installer():
    profile = json.loads((PROFILES_DIR / "rayhunter.json").read_text(encoding="utf-8"))

    assert "over the network, with the project's own installer" in profile["description"]
    assert "ADB" not in profile["description"]
    assert "ADB push" not in profile["note"] and "platform-tools" not in profile["note"]
    assert profile["backend"] == "adb"
    assert BACKENDS["adb"].tool == "Android platform-tools (adb)"
