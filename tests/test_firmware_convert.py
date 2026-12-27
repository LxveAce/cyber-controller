"""A firmware file of the old shape is read as shape 2 with every value it holds, and is told of by
its own places. No network, tools or devices are needed.

A shipped file can hold the password of an access point, so a failure here names places and never
the values that stand at them.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import time
import traceback
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import asdict, is_dataclass
from functools import cache
from pathlib import Path
from typing import NamedTuple, get_origin

import pytest
from conftest import PROFILES_DIR
from test_firmware_schema import (
    ROWS,
    WRITTEN_ANEW,
    changed,
    kind_at,
    place_of,
    places_in,
    steps_to,
)

from src.core import firmware_file, flash_core, flash_engine, profile_loader
from src.core.firmware import convert
from src.core.firmware.backend import NoOptions, options_of
from src.core.firmware.schema import How, NotAProfile, Profile, read_text

ROOT = Path(__file__).resolve().parent.parent
FILE = Path("made_up.json")
SECRET = "a-made-up-secret"
MISSING = object()

STEMS = sorted(path.stem for path in PROFILES_DIR.glob("*.json"))
every_shipped_file = pytest.mark.parametrize("stem", STEMS)

#: Where a ``null`` says nothing, and the key is left out.
SAYS_NOTHING = {"protocol", "support_files", "app_offset", "repo", "nrf_dfu_tool", "boards[].chip",
                "boards[].arming_pin"}


def old_file(stem: str) -> tuple[Path, dict]:
    path = PROFILES_DIR / f"{stem}.json"
    return path, read_text(path.read_text(encoding="utf-8"), file=path)


def parsed(found: convert.Converted, file: Path = FILE) -> Profile:
    return convert.profile_of(found, file=file, origin="bundled", options_of=options_of())


def refusal(old: dict) -> NotAProfile | None:
    try:
        parsed(convert.to_shape_two(old, file=FILE))
    except NotAProfile as exc:
        return exc
    return None


def profile_of(found: convert.Converted, file: Path = FILE) -> Profile:
    """The profile, or a failure of the test without a traceback, which would show the values that
    each call was given."""
    try:
        return parsed(found, file)
    except NotAProfile as exc:
        pytest.fail(str(exc), pytrace=False)


# The census says where a key goes, with neither the index in a list nor a firmware's own name. The
# walk here keeps both, so that a value can be looked up at the one place where it has to stand.

class Value(NamedTuple):
    steps: tuple
    #: Its place as the census writes it.
    place: str
    data: object


@cache
def holds_own_names(place: str) -> bool:
    return place in ROWS and get_origin(kind_at(ROWS[place])) is Mapping


@cache
def has_rows_below(place: str) -> bool:
    return any(row.startswith((f"{place}.", f"{place}(", f"{place}[")) for row in ROWS)


def values_in(profile: dict) -> Iterator[Value]:
    kinds = {"resolver_params": profile.get("resolver"),
             "support_files": (profile.get("support_files") or {}).get("source")}

    def below(value: object, steps: tuple, place: str) -> Iterator[Value]:
        if isinstance(value, list):
            inside = [(index, f"{place}[]", item) for index, item in enumerate(value)]
        elif not isinstance(value, dict):
            return
        elif holds_own_names(place):
            inside = [(name, f"{place}.*", item) for name, item in value.items()]
        else:
            if place in kinds:
                place = f"{place}({kinds[place]})"
            inside = [(name, f"{place}.{name}" if place else name, item)
                      for name, item in value.items()]
        for step, its_place, item in inside:
            yield Value((*steps, step), its_place, item)
            yield from below(item, (*steps, step), its_place)

    return below(profile, (), "")


def pieces(place: str) -> list[str]:
    return re.findall(r"\w+|\*|\[\]", re.sub(r"\(\w+\)", "", place))


def goes_to(value: Value) -> tuple:
    """The steps to *value* in the new file, by the row of its key."""
    row, tail = value.place, []
    while row not in ROWS:  # an item of a list, or one under a name of the firmware's own
        row, mark = re.fullmatch(r"(.+?)(\[\]|\.\*)", row).groups()
        tail.insert(0, mark.lstrip("."))
    own = iter([step for step, piece in zip(value.steps, pieces(value.place), strict=True)
                if piece in ("[]", "*")])
    return tuple(next(own) if piece in ("[]", "*") else piece
                 for piece in pieces(ROWS[row]) + tail)


def at(data: object, steps: tuple) -> object:
    for step in steps:
        try:
            data = data[step]
        except (KeyError, IndexError, TypeError):
            return MISSING
    return data


def all_steps(data: object, steps: tuple = ()) -> Iterator[tuple]:
    inside = (data.items() if isinstance(data, dict)
              else enumerate(data) if isinstance(data, list) else ())
    for step, item in inside:
        yield (*steps, step)
        yield from all_steps(item, (*steps, step))


def same(one: object, other: object) -> bool:
    """``==`` takes true for 1 and 1 for 1.0."""
    return (MISSING not in (one, other)
            and json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True))


def takes_that_name_alone(pattern: object, name: str) -> bool:
    dots = [index for index, sign in enumerate(name) if sign == "."]
    others = [f"{name}x", f"x{name}"] + [f"{name[:dot]}x{name[dot + 1:]}" for dot in dots]
    return (isinstance(pattern, str) and bool(dots) and re.fullmatch(pattern, name) is not None
            and not any(re.fullmatch(pattern, other) for other in others))


def written_anew(value: Value, new: dict, stem: str) -> bool:
    stands = at(new, goes_to(value))
    if value.place in ("id", "core_id"):
        return value.data == stem or value.data in new.get("aliases", [])
    if value.place == "resolver":
        return stands == {"local": "your_file"}.get(value.data, value.data)
    if value.place.endswith(".flash_size"):
        return type(stands) is int and f"{stands}MB" == value.data
    return takes_that_name_alone(stands, value.data)


def told(steps: tuple) -> str:
    """The place of *steps* as a person is told it: a name with a dot in it stands in quotes."""
    return place_of(tuple(f'"{step}"' if "." in str(step) else step for step in steps))


def is_kept(value: Value, new: dict, stem: str) -> bool:
    stands = at(new, goes_to(value))
    if value.data is None and value.place in SAYS_NOTHING:
        return stands is MISSING
    if value.place in WRITTEN_ANEW:
        return written_anew(value, new, stem)
    if has_rows_below(value.place):
        return type(stands) is type(value.data) and (
            isinstance(stands, dict) or len(stands) == len(value.data))
    return same(stands, value.data)


@every_shipped_file
def test_the_walk_with_every_step_meets_what_the_census_lists(stem):
    _, old = old_file(stem)
    met = Counter((value.place, id(value.data)) for value in values_in(old)
                  if not value.place.endswith(".*"))

    assert met == Counter((place, id(data)) for place, data in places_in(old))


@every_shipped_file
def test_a_shipped_file_is_read_as_a_profile(stem):
    path, old = old_file(stem)

    assert profile_of(convert.to_shape_two(old, file=path), path).id == stem


@every_shipped_file
def test_no_value_of_a_shipped_file_is_lost(stem):
    path, old = old_file(stem)
    new = convert.to_shape_two(old, file=path).data

    assert [place_of(value.steps) for value in values_in(old)
            if not is_kept(value, new, stem)] == []


#: What the old files do not say, and the objects that values of theirs are put into.
ADDED = {"shape", "id", "aliases", "flash", "images", "notes", "boards[].flash_chip",
         "boards[].hardware", "boards[].flash",
         "images.support_files.by_board.sets[].flash_chip"}
#: What a file with no ``resolver`` does not say either.
ADDED_WITHOUT_A_RESOLVER = {"source", "source.kind"}


@every_shipped_file
def test_no_value_is_made_up_and_each_tells_where_it_stood(stem):
    path, old = old_file(stem)
    found = convert.to_shape_two(old, file=path)
    held = {told(value.steps): value for value in values_in(old)}
    added = ADDED if "resolver" in old else ADDED | ADDED_WITHOUT_A_RESOLVER

    def is_told(steps: tuple) -> bool:
        if re.sub(r"\[\d+\]", "[]", place_of(steps)) in added:
            return True
        value = held.get(found.place(place_of(steps)))
        if value is None:
            return False
        if steps[0] == "aliases":
            return value.place in ("id", "core_id") and same(at(found.data, steps), value.data)
        # A board's own way holds a copy of the profile's options.
        copied = steps[2:3] == ("flash",) and value.steps[0] != "boards"
        return goes_to(value) == (steps[2:] if copied else steps)

    assert [place_of(steps) for steps in all_steps(found.data) if not is_told(steps)] == []


@every_shipped_file
def test_what_is_converted_once_is_not_changed_by_a_second_time(stem):
    path, old = old_file(stem)
    text = convert.as_text(convert.to_shape_two(old, file=path).data)
    again = convert.to_shape_two(read_text(text, file=path), file=path)
    the_same = convert.as_text(again.data) == text

    assert the_same
    assert dict(again.stood_at) == {}


def test_every_shipped_default_variant_goes_over_as_it_is():
    kept = {}
    for stem in STEMS:
        path, old = old_file(stem)
        if "default_variant" in old:
            new = convert.to_shape_two(old, file=path).data
            kept[stem] = same(new.get("default_variant"), old["default_variant"])

    assert kept and all(kept.values()), kept


def test_a_shipped_file_keeps_how_a_person_reaches_its_firmware():
    path, old = old_file("bluejammer_bw16")
    found = convert.to_shape_two(old, file=path)
    kept = same(found.data["control"], old["control"])
    read = profile_of(found, path).control
    shown = all(getattr(read, name) == value for name, value in old["control"].items()
                if isinstance(value, str))

    assert kept and shown


# What a flash of a board gets.

WITH_A_WAY_OF_THEIR_OWN = [
    (stem, index) for stem in STEMS
    for index, board in enumerate(old_file(stem)[1].get("boards", []))
    if "backend" in board or "bsl_trigger" in board]


@pytest.fixture
def start_of(monkeypatch):
    """What today's engine starts for a backend and the keys of an old file: the arguments, the
    program it looks for first and whether it takes a bare hex file. No tool is started."""
    seen = []
    files = {"nrf_dfu": ("app.zip", firmware_file.NRF_DFU_PACKAGE),
             "cc2538_bsl": ("app.hex", firmware_file.INTEL_HEX)}

    def ready(self, backend, profile, progress, on_line, scratch, first="", also=frozenset()):
        name, kind = files[backend]
        seen.append((first, bool(also)))
        return flash_engine._Ready(first or f"adafruit-{backend}", name, name, kind)

    def writes(self, program, argv, on_line, progress):
        seen.append(argv)
        return flash_engine.FlashOutcome(True)

    monkeypatch.setattr(flash_engine.FlashEngine, "_tool_and_file", ready)
    monkeypatch.setattr(flash_engine.FlashEngine, "_tool_writes", writes)

    def start(backend: str, keys: dict) -> list:
        seen.clear()
        profile = flash_engine.FirmwareProfile(backend=backend, raw=keys)
        flash = {"nrf_dfu": "_flash_nrf_dfu", "cc2538_bsl": "_flash_cc2538_bsl"}[backend]
        assert getattr(flash_engine.FlashEngine(), flash)("a port", profile, None).ok
        return list(seen)

    return start


def as_an_old_file_says_it(how: How) -> dict:
    """The options of *how* under the keys that today's engine reads them by."""
    options = {}
    for old, new in ROWS.items():
        name = new.removeprefix(f"flash({how.with_}).")
        if name != new and "." not in name:
            value = getattr(how.options, name)
            options[old] = asdict(value) if is_dataclass(value) else value
    return options


#: The boards that a flash of the new design serves in another way than today's on purpose: the
#: first two get a copy to their UF2 drive, and the third its own trigger.
MEANT_TO_CHANGE = {("catsniffer", 1), ("whad_butterfly", 1), ("sniffle", 1)}


@pytest.mark.parametrize("stem, index", WITH_A_WAY_OF_THEIR_OWN)
def test_a_board_with_a_way_of_its_own_gets_the_options_it_gets_today(stem, index, start_of):
    path, old = old_file(stem)
    profile = profile_of(convert.to_shape_two(old, file=path), path)
    board = profile.boards[index]
    how = profile.how_for(board)
    today = start_of(old["backend"], old)

    assert board.flash is not None
    if how.with_ == "uf2":
        assert (stem, index) in MEANT_TO_CHANGE
        assert how.options == NoOptions()
        return
    new = start_of(how.with_, as_an_old_file_says_it(how))
    if (stem, index) in MEANT_TO_CHANGE:
        words = today[-1]
        assert "--bootloader-sonoff-usb" in words
        assert new[-1] == [word for word in words if word != "--bootloader-sonoff-usb"]
        assert new[:-1] == today[:-1]
    else:
        assert new == today


def test_the_boards_that_change_on_purpose_are_shipped():
    assert MEANT_TO_CHANGE <= set(WITH_A_WAY_OF_THEIR_OWN)


def test_a_nordic_board_with_a_way_of_its_own_keeps_the_flow_control_off(start_of):
    path, old = old_file("whad_butterfly")
    how = profile_of(convert.to_shape_two(old, file=path), path).boards[0].flash

    assert how.options.flow_control == 0
    argv = start_of("nrf_dfu", as_an_old_file_says_it(how))[-1]
    assert argv[argv.index("-fc") + 1] == "0"


# Files that nobody ships.

OLD = {
    "core_id": "older", "name": "Made up", "id": "made-up", "label": "A label",
    "description": "Ein Beispiel für Größe", "backend": "nrf_dfu", "danger": "lab-only",
    "protocol": None, "repo": None, "note": "A note",
    "firmware_urls": {"latest": "https://example.invalid/latest"},
    "nrf_dfu_pkg_generate": {"hw_version": 52, "sd_req": "0x00"}, "nrf_dfu_baud": 9600,
    "nrf_dfu_tool": None, "nrf_dfu_transport": "serial", "nrf_dfu_flow_control": 0,
    "boards": [
        {"note": "First", "chip": None, "name": "Alpha", "flash_freq": "80m", "flash_size": "8MB",
         "board_id": "alpha-1", "partitions": {"app": {"offset": "0x10000"}}, "arming_pin": None,
         "dfu_package": "alpha+1.zip", "backend": "nrf_dfu"},
        {"name": "Beta", "chip": "rp2040", "uf2_asset": "beta.uf2", "backend": "uf2"},
        {"name": "Gamma", "asset": "gamma", "variant": "gamma-2", "arming_pin": 4}],
    "app_offset": "0x10000", "image_model": "nrf_dfu_zip", "variants_for_chip": "all",
    "firmware_sha256": {"v1.0": "0123456789abcdef" * 4},
    "support_files": {
        "source": "repo_tree", "raw_base": "https://example.invalid/{branch}",
        "bootloader_path": "boot.bin", "partitions_path": "parts.bin",
        "partitions_offset": "0x8000",
        "by_board": {
            "release": "v1.0", "member": "{board}.{part}.bin",
            "archive": {"name": "boots.zip", "url": "https://example.invalid/boots.zip",
                        "size": 4096, "digest": "sha256:" + "0123456789abcdef" * 4},
            "sets": [{"boards": ["alpha"], "chip": "esp32c5", "flash_size": "4MB",
                      "flash_mode": "dio", "flash_freq": "80m",
                      "files": [{"part": "bootloader", "offset": "0x2000", "size": 20784,
                                 "sha256": "0123456789abcdef" * 4}]}]}},
    "resolver_params": {
        "api_url": "https://example.invalid/releases/latest",
        "asset_match": {"include_regex": r"^alpha\.zip$"},
        "chip_uf2_boards": {
            "backend": "uf2", "zip_regex": r"^firmware-(\w+)-(.+)\.zip$",
            "boards_by_chip": {"rp2040": ["pico"]}, "asset_name_template": "{board}",
            "label_template": "{board}", "zip_name_template": "{chip}.zip",
            "member_template": "{board}.uf2", "emit": {"method": "uf2"}}},
    "resolver": "github_release", "default_variant": {"strategy": "first"}}

WAY = {"with": "nrf_dfu", "transport": "serial", "baud": 9600, "flow_control": 0,
       "package": {"hw_version": 52, "sd_req": "0x00"}}

NEW = {
    "shape": 2, "id": "made_up", "aliases": ["made-up", "older"], "name": "Made up",
    "flash": WAY,
    "source": {
        "kind": "github_release", "api_url": "https://example.invalid/releases/latest",
        "asset_match": {"include_regex": r"^alpha\.zip$"},
        "chip_uf2_boards": {
            "backend": "uf2", "zip_regex": r"^firmware-(\w+)-(.+)\.zip$",
            "boards_by_chip": {"rp2040": ["pico"]}, "asset_name_template": "{board}",
            "label_template": "{board}", "zip_name_template": "{chip}.zip",
            "member_template": "{board}.uf2", "method": "uf2"}},
    "boards": [
        {"name": "Alpha", "note": "First", "takes": r"alpha\+1\.zip",
         "flash_chip": {"size_mb": 8, "freq": "80m"},
         "hardware": {"board_id": "alpha-1", "partitions": {"app": {"offset": "0x10000"}}},
         "flash": WAY},
        {"name": "Beta", "chip": "rp2040", "takes": r"beta\.uf2", "flash": {"with": "uf2"}},
        {"name": "Gamma", "asset": "gamma", "variant": "gamma-2", "hardware": {"arming_pin": 4}}],
    "images": {
        "model": "nrf_dfu_zip", "app_offset": "0x10000", "variants_for_chip": "all",
        "firmware_sha256": {"v1.0": "0123456789abcdef" * 4},
        "support_files": {
            "kind": "repo_tree", "raw_base": "https://example.invalid/{branch}",
            "bootloader_path": "boot.bin", "partitions_path": "parts.bin",
            "partitions_offset": "0x8000",
            "by_board": {
                "release": "v1.0", "member": "{board}.{part}.bin",
                "archive": {"name": "boots.zip", "url": "https://example.invalid/boots.zip",
                            "size": 4096, "digest": "sha256:" + "0123456789abcdef" * 4},
                "sets": [{"boards": ["alpha"], "chip": "esp32c5",
                          "files": [{"part": "bootloader", "offset": "0x2000", "size": 20784,
                                     "sha256": "0123456789abcdef" * 4}],
                          "flash_chip": {"size_mb": 4, "mode": "dio", "freq": "80m"}}]}}},
    "danger": "lab-only", "default_variant": {"strategy": "first"},
    "notes": {"label": "A label", "description": "Ein Beispiel für Größe", "note": "A note",
              "links": {"latest": "https://example.invalid/latest"}}}

BARE = {"name": "Made up"}


def test_an_old_file_becomes_one_of_shape_two():
    found = convert.to_shape_two(OLD, file=FILE)

    assert found.data == NEW
    assert list(found.data) == list(NEW)
    assert profile_of(found).name == "Made up"


def test_the_first_keys_have_one_order_and_the_kept_ones_that_of_the_file():
    kept = ["supports_suicide", "danger", "chip", "default_baud", "control"]
    values = {"supports_suicide": True, "danger": "lab-only", "chip": "esp32",
              "default_baud": 115200, "control": {"type": "ap"}}
    for order in (kept, kept[::-1]):
        old = {"label": "A label", **{name: values[name] for name in order}, "boards": [],
               "image_model": "intel_hex", "id": "older"}
        assert list(convert.to_shape_two(old, file=FILE).data) == [
            "shape", "id", "aliases", "name", "flash", "source", "boards", "images", *order,
            "notes"]


def test_the_file_that_is_handed_in_is_not_changed():
    old = copy.deepcopy(OLD)
    new = convert.to_shape_two(old, file=FILE).data
    new["source"]["asset_match"]["include_regex"] = "changed"
    new["images"]["support_files"]["by_board"]["archive"]["size"] = 1
    new["flash"]["package"]["hw_version"] = 1

    assert old == OLD
    assert new["boards"][0]["flash"]["package"]["hw_version"] == 52


def test_a_file_of_shape_two_comes_back_as_an_equal_copy():
    given = copy.deepcopy(NEW)
    found = convert.to_shape_two(given, file=FILE)
    assert found.data == NEW
    assert dict(found.stood_at) == {}
    assert found.place("source.kind") == "source.kind"

    found.data["notes"]["label"] = "changed"
    assert given == NEW


@pytest.mark.parametrize("shape", [1, 3, "2", None])
def test_a_file_that_names_another_shape_is_not_taken_for_an_old_one(shape):
    exc = refusal({**BARE, "shape": shape})

    assert (exc.key, exc.problem) == ("shape", "has to be 2")


def test_what_an_old_file_leaves_out_is_what_the_app_takes_today():
    assert convert.to_shape_two({}, file=FILE).data == {
        "shape": 2, "id": "made_up", "name": "made_up", "flash": {"with": "esptool"},
        "source": {"kind": "none"}}
    local = convert.to_shape_two({"resolver": "local"}, file=FILE)
    assert local.data["source"] == {"kind": "your_file"}
    assert local.data["images"] == {"model": "multi-file-offsets"}
    profile_of(local)


def test_a_file_of_the_old_shape_is_told_from_one_of_shape_two_even_where_nothing_moved():
    assert convert.to_shape_two(BARE, file=FILE).stood_at
    assert not convert.to_shape_two(NEW, file=FILE).stood_at


@pytest.mark.parametrize("ids, aliases", [
    ({"id": "made_up", "core_id": "made_up"}, None),
    ({"id": "Made_Up"}, ["Made_Up"]),
    ({"id": "made_up", "core_id": "made-up"}, ["made-up"]),
    ({"core_id": "second", "id": "first"}, ["first", "second"]),
    ({"id": "one", "core_id": "one"}, ["one"])])
def test_the_other_names_of_a_file_are_kept_once_and_in_one_order(ids, aliases):
    assert convert.to_shape_two(ids, file=FILE).data.get("aliases") == aliases


def test_a_usb_loader_is_told_which_memory_and_which_device():
    for alt in (0, 2):
        old = {"backend": "dfu", "dfu_id": "2e8a:0003", "dfu_alt": alt}
        found = convert.to_shape_two(old, file=FILE)

        assert found.data["flash"] == {"with": "dfu", "alt": alt, "device": "2e8a:0003"}
        assert found.place("flash.device") == "dfu_id"
        assert profile_of(found).flash.options.alt == alt


def test_a_file_that_takes_no_ending_is_not_one_that_names_none():
    def endings(match: dict) -> tuple[str, ...]:
        old = {"resolver": "github_release", "resolver_params": {
            "api_url": "https://example.invalid/releases/latest", "asset_match": match}}
        return profile_of(convert.to_shape_two(old, file=FILE)).source.asset_match.include_suffixes

    assert endings({"include_suffixes": []}) == ()
    assert endings({"exclude_substrings": ["sdk"]}) == (".bin",)


@pytest.mark.parametrize("key", ["uf2_asset", "dfu_package"])
def test_a_board_takes_the_file_it_names_and_any_where_it_names_none(key):
    names = ["board1.zip", "board[12].zip", " board[12].zip"]

    def taken_today(old: dict) -> list[str]:
        profile = flash_engine.FirmwareProfile(boards=old["boards"])
        return [name for name in names
                if flash_engine._boards_of({"name": name, "chip": "nrf52840"}, profile)[0]]

    def taken(old: dict) -> list[str]:
        pattern = parsed(convert.to_shape_two(old, file=FILE)).boards[0].takes
        return [name for name in names if not pattern or re.fullmatch(pattern, name)]

    board = {"name": "Alpha", "chip": "nrf52840"}
    for its, takes in ((board, names), ({**board, key: names[1]}, [names[1]]),
                       ({**board, key: names[2]}, [names[2]])):
        assert taken({"boards": [its]}) == taken_today({"boards": [its]}) == takes
    empty = {"boards": [{**board, key: ""}]}
    assert taken_today(empty) == []
    assert refusal(empty).key == f"boards[0].{key}"


def test_a_large_flash_size_keeps_every_digit():
    old = {"boards": [{"name": "Alpha", "flash_size": "1024MB"}]}
    assert parsed(convert.to_shape_two(old, file=FILE)).boards[0].flash_chip.size_mb == 1024


def test_a_package_is_made_where_the_file_says_what_it_needs(start_of):
    def is_made_today(old: dict) -> bool:
        return start_of("nrf_dfu", old)[0][1]

    def is_made(old: dict) -> bool:
        return parsed(convert.to_shape_two(old, file=FILE)).flash.options.package is not None

    key, plain = "nrf_dfu_pkg_generate", {"backend": "nrf_dfu"}
    for old, made in ((plain, False), ({**plain, key: None}, False),
                      ({**plain, key: {"hw_version": 52}}, True)):
        assert is_made(old) is is_made_today(old) is made
    empty = {**plain, key: {}}
    assert is_made_today(empty) is False
    assert refusal(empty).key == key


def test_a_file_names_the_program_to_look_for_first():
    found = convert.to_shape_two({"backend": "nrf_dfu", "nrf_dfu_tool": "nrfutil"}, file=FILE)

    assert found.place("flash.tool") == "nrf_dfu_tool"
    assert profile_of(found).flash.options.tool == "nrfutil"


def test_a_board_that_is_flashed_another_way_takes_nothing_of_the_profiles():
    old = {"backend": "nrf_dfu", "nrf_dfu_baud": 9600,
           "boards": [{"name": "Alpha", "backend": "cc2538_bsl", "bsl_trigger": "sonoff-usb"}]}
    found = convert.to_shape_two(old, file=FILE)

    assert found.data["boards"][0]["flash"] == {"with": "cc2538_bsl", "bsl_trigger": "sonoff-usb"}


@pytest.mark.parametrize("board, stood_at", [
    ({"backend": "cc2538_bsl"}, ("boards[0].backend", "bsl_trigger")),
    ({"bsl_trigger": "sonoff-usb"}, ("backend", "boards[0].bsl_trigger")),
    ({"backend": "cc2538_bsl", "bsl_trigger": "sonoff-usb"},
     ("boards[0].backend", "boards[0].bsl_trigger"))])
def test_a_board_that_is_flashed_as_the_profile_is_takes_its_options_along(board, stood_at):
    old = {"backend": "cc2538_bsl", "bsl_trigger": "catnip_rp2040_bridge",
           "boards": [{"name": "Alpha", **board}, {"name": "Beta"}]}
    found = convert.to_shape_two(old, file=FILE)

    assert found.data["boards"][0]["flash"] == {
        "with": "cc2538_bsl", "bsl_trigger": board.get("bsl_trigger", "catnip_rp2040_bridge")}
    assert "flash" not in found.data["boards"][1]
    assert (found.place("boards[0].flash.with"),
            found.place("boards[0].flash.bsl_trigger")) == stood_at


def test_a_board_names_its_own_trigger_in_a_file_that_names_no_backend():
    exc = refusal({"boards": [{"name": "Alpha", "bsl_trigger": "sonoff-usb"}]})

    assert (exc.key, exc.problem) == ("boards[0].bsl_trigger", "is not a known key")


# The places a refusal names.

def test_a_place_is_told_as_the_file_has_it():
    old = {**OLD, "boards": [{}, {}, {"flash_size": "8MB", "board_id": "x"}]}
    place = convert.to_shape_two(old, file=FILE).place

    assert place("boards[2].flash_chip.size_mb") == "boards[2].flash_size"
    assert place("boards[2].hardware.board_id") == "boards[2].board_id"
    assert place("boards[2].hardware.partitions.app.offset") == "boards[2].partitions.app.offset"
    assert place("source.kind") == "resolver"
    assert place("source.api_url") == "resolver_params.api_url"
    assert place("source.chip_uf2_boards.method") == "resolver_params.chip_uf2_boards.emit.method"
    assert place("source.chip_uf2_boards.zip_regex") == "resolver_params.chip_uf2_boards.zip_regex"
    assert place("images.support_files.by_board.sets[0].flash_chip.mode") == (
        "support_files.by_board.sets[0].flash_mode")
    assert place("images.firmware_sha256.v1.0") == 'firmware_sha256."v1.0"'
    assert place("aliases[0]") == "id"
    assert place("aliases[1]") == "core_id"
    assert place("notes.links.latest") == "firmware_urls.latest"


@pytest.mark.parametrize("key", ["", "danger", "boards[7].name", "sources.x", "source_api_url",
                                 "nothing.like.it"])
def test_a_place_that_nothing_is_known_of_is_given_back(key):
    assert convert.to_shape_two(OLD, file=FILE).place(key) == key


@pytest.mark.parametrize("old, key, problem", [
    ({"flash.mode": SECRET}, '"flash.mode"', "is not a known key"),
    ({"boards": [{"name": "Alpha"}], "boards[0]": SECRET}, '"boards[0]"', "is not a known key"),
    ({"boards": [{"name": "Alpha"}, {"name": "Beta", "flash.with": SECRET}]},
     'boards[1]."flash.with"', "is not a known key"),
    (changed(OLD, ("resolver_params", "chip_uf2_boards", "emit", "a.b"), SECRET),
     'resolver_params.chip_uf2_boards.emit."a.b"', "is not a known key"),
    ({"say \"hi\"].": SECRET}, r'"say \"hi\"]."', "is not a known key"),
    ({"image_model": "intel_hex", "firmware_sha256": {"v1": "0" * 64, "v1.0": SECRET}},
     'firmware_sha256."v1.0"', "has to be 64 small hex digits"),
    ({"image_model": "intel_hex", "support_files": {
        "source": "pinned", "pinned_files": {"boot.bin": {"source": "a", "offset": SECRET,
                                                          "sha256": "0" * 64}}}},
     'support_files.pinned_files."boot.bin".offset', "has to be a place in small hex digits"),
    ({"image_model": "intel_hex", "support_files": {
        "source": "pinned", "pinned_files": {"größe.bin": {"source": "a", "offset": "0x0"}}}},
     'support_files.pinned_files."größe.bin".sha256', "is missing"),
    ({"default_variant": {"by_chip": {"a.b": ""}}}, 'default_variant.by_chip."a.b"', "is empty"),
    (changed(NEW, ("flash.mode",), SECRET), '"flash.mode"', "is not a known key"),
    ({"": SECRET}, '""', "is not a known key"), ({"flash mode": SECRET}, "flash mode",
                                                 "is not a known key")])
def test_a_name_with_a_dot_or_a_bracket_is_told_as_one_name(old, key, problem):
    exc = refusal(old)

    assert exc.key == key
    assert exc.problem.startswith(problem)


def test_an_offset_is_not_the_file_beside_it():
    pin = {"source": "a", "offset": "0x0", "sha256": "0" * 64}
    files = {"boot": pin, "boot.offset": pin}
    old = {"image_model": "intel_hex", "support_files": {
        "source": "pinned", "pinned_files": files}}
    assert refusal(old) is None
    files["boot"] = {**pin, "offset": 2}
    assert refusal(old).key == "support_files.pinned_files.boot.offset"
    files["boot"] = pin
    files["boot.offset"] = 2
    assert refusal(old).key == 'support_files.pinned_files."boot.offset"'


def test_the_place_of_a_long_key_is_told_at_once():
    """A file of 1 MiB can hold a key of a million dots, and one refusal may not take minutes."""
    place = convert.to_shape_two(OLD, file=FILE).place
    key = "." * 200_000
    before = time.process_time()
    given_back = place(key) == key
    took = time.process_time() - before

    assert given_back
    assert took < 1


OPENED = {"resolver": "local", "resolver_params": {}}
A_SET = {"support_files": {"source": "repo_tree", "by_board": {"sets": [{}]}}}
FAMILY = {"resolver": "github_release", "resolver_params": {"chip_uf2_boards": {
    "zip_regex": "x", "emit": {"method": "uf2"}}}}


@pytest.mark.parametrize("old, key, problem", [
    *[({name: SECRET}, name, "is a key of shape 2")
      for name in ("flash", "source", "images", "notes", "aliases")],
    ({"resolver_params": {"kind": SECRET}}, "resolver_params.kind", "is a key of shape 2"),
    ({"support_files": {"kind": SECRET}}, "support_files.kind", "is a key of shape 2"),
    (changed(A_SET, ("support_files", "by_board", "sets", 0, "flash_chip"), SECRET),
     "support_files.by_board.sets[0].flash_chip", "is a key of shape 2"),
    (changed(FAMILY, ("resolver_params", "chip_uf2_boards", "emit", "zip_regex"), SECRET),
     "resolver_params.chip_uf2_boards.emit.zip_regex", 'stands in "chip_uf2_boards" too'),
    ({"resolver": SECRET}, "resolver", 'has to be one of: "github_release", "pinned_release"'),
    ({"resolver": [SECRET]}, "resolver", "has to be one of"),
    ({"resolver": None}, "resolver", "has to be one of"),
    ({"resolver": "your_file"}, "resolver", "has to be one of"),
    ({"id": [SECRET]}, "id", "has to be text"),
    ({"id": None}, "id", "has to be text"),
    ({"core_id": {"x": SECRET}}, "core_id", "has to be text"),
    ({"boards": [{}, {"uf2_asset": [SECRET]}]}, "boards[1].uf2_asset", "has to be text"),
    ({"boards": [{"dfu_package": 1}]}, "boards[0].dfu_package", "has to be text"),
    ({"boards": [{"uf2_asset": SECRET, "dfu_package": SECRET}]}, "boards[0].dfu_package",
     'stands beside "uf2_asset"'),
    ({"boards": [{}, {"uf2_asset": ""}]}, "boards[1].uf2_asset",
     "is empty. Name the file, or leave the key out if any build fits this board."),
    ({"boards": [{"dfu_package": ""}]}, "boards[0].dfu_package",
     "is empty. Name the file, or leave the key out if any build fits this board."),
    ({"nrf_dfu_pkg_generate": {}}, "nrf_dfu_pkg_generate",
     "is empty. Say what the package needs, or leave the key out."),
    ({"resolver_params": {"api_url": SECRET}}, "resolver", "is missing"),
    ({"resolver_params": [SECRET]}, "resolver_params", "has to be an object"),
    ({"resolver": "local", "resolver_params": None}, "resolver_params", "has to be an object"),
    (changed(FAMILY, ("resolver_params", "chip_uf2_boards", "emit"), SECRET),
     "resolver_params.chip_uf2_boards.emit", "has to be an object"),
    *[({"boards": [{"flash_size": size}]}, "boards[0].flash_size", 'has to be a size as "8MB"')
      for size in ("8", "8 MB", "8mb", "8MB\n", "08MB", "0MB", "-8MB", "1.5MB", "٨MB", SECRET, 8,
                   True, ["8MB"])],
    pytest.param({"boards": [{"flash_size": "9" * 5_000 + "MB"}]}, "boards[0].flash_size",
                 'has to be a size as "8MB"', id="a size of thousands of digits"),
    (changed(A_SET, ("support_files", "by_board", "sets", 0, "flash_size"), SECRET),
     "support_files.by_board.sets[0].flash_size", 'has to be a size as "8MB"')])
def test_what_cannot_be_written_anew_is_refused_at_its_place_in_the_old_file(old, key, problem):
    with pytest.raises(NotAProfile) as caught:
        convert.to_shape_two(old, file=FILE)

    exc = caught.value
    assert (exc.file, exc.key) == (FILE, key)
    assert exc.problem.startswith(problem)
    assert SECRET not in f"{exc!r} " + "".join(traceback.format_exception(exc))


@pytest.mark.parametrize("old, steps", [
    (BARE, ("flash_cmd",)),
    ({"boards": [{"name": "Alpha"}, {"name": "Beta"}]}, ("boards", 1, "flash_cmd")),
    ({"boards": [{"name": "Alpha"}]}, ("boards", 0, "flash_chip")),
    ({"boards": [{"name": "Alpha"}]}, ("boards", 0, "hardware")),
    ({"boards": [{"name": "Alpha"}]}, ("boards", 0, "takes")),
    (OPENED, ("resolver_params", "flash_cmd")),
    ({"image_model": "intel_hex", "support_files": {"source": "repo_tree"}},
     ("support_files", "flash_cmd")),
    (OLD, ("support_files", "by_board", "flash_cmd")),
    (OLD, ("resolver_params", "chip_uf2_boards", "emit", "flash_cmd")),
    (OLD, ("support_files", "by_board", "sets", 0, "flash_cmd")),
    (OLD, ("nrf_dfu_pkg_generate", "flash_cmd")),
    *[(BARE, (name,)) for name in (
        "files", "board", "baud", "flash_baud", "erase_first", "extra_args", "local_path",
        "variant", "uf2_target", "uf2_selected_drive", "app_offset_by_chip")]])
@pytest.mark.parametrize("value", [SECRET, None])
def test_a_key_that_shape_two_does_not_know_is_refused_by_its_name(old, steps, value):
    exc = refusal(changed(old, steps, value))

    assert (exc.key, exc.problem) == (place_of(steps), "is not a known key")
    assert SECRET not in str(exc)


def _default_build(old: dict) -> str:
    builds = [{"name": "app-lite.bin", "chip": "esp32"}, {"name": "app-main.bin", "chip": "esp32"}]
    return flash_core.GenericProfile({**old, "id": "made_up"}).default_variant(builds, "esp32")


def _has_boot_files(old: dict) -> bool:
    return flash_core.GenericProfile({**old, "id": "made_up"}).has_boot_chain("esp32")


@pytest.mark.parametrize("old, steps, empty, today, problem", [
    ({"name": "Alpha"}, ("name",), "",
     lambda old: flash_core.GenericProfile({**old, "id": "made_up"}).label,
     "is empty. Give the firmware a name, or leave the key out."),
    ({"default_baud": 9600}, ("default_baud",), 0, profile_loader.default_baud,
     "is 0. Give the speed of the serial monitor, or leave the key out."),
    ({"boards": [{"name": "Alpha", "chip": "esp32"}]}, ("boards", 0, "chip"), "",
     profile_loader.select_chip, "is empty. Name the chip, or leave the key out."),
    ({"default_variant": {"strategy": "prefer_fragment", "prefer": ["main"],
                          "by_chip": {"esp32": "lite"}}},
     ("default_variant", "by_chip", "esp32"), "", _default_build,
     "is empty. Name the build, or leave the chip out."),
    (changed(OLD, ("support_files", "support_dir_by_chip"), {"esp32": "wroom"}),
     ("support_files", "support_dir_by_chip", "esp32"), "", _has_boot_files,
     "is empty. Name the folder, or leave the chip out.")],
    ids=["name", "speed", "chip", "build of a chip", "folder of a chip"])
def test_an_empty_value_that_the_app_takes_for_none_is_no_choice(old, steps, empty, today, problem):
    told_empty, left_out = changed(old, steps, empty), changed(old, steps, without=True)
    exc = refusal(told_empty)

    assert today(told_empty) == today(left_out) != today(old)
    assert exc is not None, "it was read"
    assert (exc.key, exc.problem) == (place_of(steps), problem)
    assert refusal(old) is refusal(left_out) is None


def test_a_speed_that_is_no_number_is_not_told_as_none():
    assert refusal({"default_baud": False}).problem == "has to be a whole number"


def a_release(**params: object) -> dict:
    return {"resolver": "github_release", "resolver_params": {
        "api_url": "https://example.invalid/releases/latest",
        "asset_match": {"include_suffixes": [".bin"]}, **params}}


@pytest.mark.parametrize("old, key", [
    (a_release(chip_map=None), "resolver_params.chip_map"),
    (a_release(emit=None), "resolver_params.emit"),
    ({"default_variant": None}, "default_variant")])
def test_null_settings_are_not_omitted_settings(old, key):
    exc = refusal(old)
    assert exc is not None, "it was read"
    assert exc.key == key and "leave" in exc.problem
    assert refusal(changed(old, steps_to(key), without=True)) is None


@pytest.mark.parametrize("strategy", [{}, {"strategy": "fixed"}])
@pytest.mark.parametrize("setting", [{}, {"chip": ""}])
def test_a_fixed_map_names_its_chip(strategy, setting):
    chip_map = strategy | setting
    old = a_release(chip_map=chip_map)
    assert profile_loader.why_no_file(old).key == "resolver_params.chip_map"
    exc = refusal(old)
    assert exc is not None, "it was read"
    assert exc.key == "resolver_params.chip_map.chip"
    assert exc.problem.startswith("is empty" if setting else "is missing")
    assert refusal(a_release(chip_map={**chip_map, "chip": "esp32"})) is None


def test_the_chip_of_a_build_that_no_rule_fits_is_named_or_left_out():
    chip_map = {"strategy": "fragments", "rules": [["s3", "esp32s3"]]}
    empty = {**chip_map, "default": None}
    exc = refusal(a_release(chip_map=empty))

    assert flash_core._chip_from_spec(chip_map, "other.bin", None) == "esp32"
    assert flash_core._chip_from_spec(empty, "other.bin", None) is None
    assert exc is not None, "it was read"
    assert (exc.key, exc.problem) == (
        "resolver_params.chip_map.default",
        "is empty. Name the chip to use when no rule fits, or leave the key out for esp32.")
    assert refusal(a_release(chip_map=chip_map)) is None
    assert refusal(a_release(chip_map={**chip_map, "default": "esp32c3"})) is None


def with_chips(*rules: object) -> dict:
    return a_release(chip_map={"strategy": "fragments", "rules": [*rules]})


FITS_ALL = "is empty, and every file name has that in it."
NO_NAME = "names no part of a file name. Say which files of the release it takes, as"
ARCHIVES = "^firmware-(esp32|esp32s3)-(.+)[.]zip$"


@pytest.mark.parametrize("holder, key", [
    ("asset_match", "include_regex"), ("chip_zip_boards", "zip_regex"),
    ("chip_uf2_boards", "zip_regex")])
@pytest.mark.parametrize("pattern, accepted", [
    ("", False), (".*", False), ("^(.+)$", False), ("^.*$", False),
    ("^app[.]bin$|", False), ("^(?:.*)$", False), ("(?i).*", False),
    ("^.{0,}$", False), ("^(?:.+)$", False), (r"^([\s\S]+)$", False),
    ("^(.+)(.*)$", False), ("^(.*?)(.*)$", False), ("^(?:.+)(.*)$", False),
    ("^(.*)((?:.*))$", False), ("^app[.]bin$", True), ("^(.+)[.]bin$", True),
    (r"^firmware-(\w+)-(.+)\.zip$", True), ("(?:firmware|app)[.](?:bin|hex)$", True)])
def test_a_release_pattern_must_distinguish_file_names(holder, key, pattern, accepted):
    rule = {}
    if key == "zip_regex":
        rule = OLD["resolver_params"]["chip_uf2_boards"].copy()
        rule.pop("emit")
    rule[key] = pattern
    exc = refusal(a_release(**{holder: rule}))
    if accepted:
        assert exc is None
    else:
        assert exc is not None, "it was read"
        assert exc.key == f"resolver_params.{holder}.{key}"
        assert exc.problem.startswith(NO_NAME)


@pytest.mark.parametrize("old, key, problem, mended", [
    (a_release(asset_match={}), "resolver_params.asset_match",
     'is empty. Say which files of the release it takes, as {"include_suffixes": [".bin"]}.',
     {"include_suffixes": [".bin"]}),
    *[(a_release(asset_match=match), "resolver_params.asset_match", "names no file. Say which",
       {"include_suffixes": [".bin"]})
      for match in ({"expand": ""}, {"regex_flags": ["IGNORECASE"]},
                    {"exclude_substrings": [], "regex_flags": []},
                    {"exclude_substrings": [], "regex_flags": [], "expand": ""})],
    *[(a_release(asset_match={"include_regex": regex, "exclude_substrings": ["sdk"]}),
       "resolver_params.asset_match.include_regex",
       f'{NO_NAME} "^app-.+[.]bin$".', "^app-.+[.]bin$")
      for regex in ("", ".*", ".+", "^", "^.*$", "(.*)", "^(.+?)(.*)$", "..*")],
    *[(changed(OLD, ("resolver_params", "chip_uf2_boards", "zip_regex"), regex),
       "resolver_params.chip_uf2_boards.zip_regex", f'{NO_NAME} "{ARCHIVES}".', ARCHIVES)
      for regex in ("", "^(.*)(.*)$")],
    (a_release(chip_zip_boards={"zip_regex": "", "boards_by_chip": {}, "asset_name_template": "",
                                "label_template": "", "zip_name_template": "",
                                "member_template": ""}),
     "resolver_params.chip_zip_boards.zip_regex", f'{NO_NAME} "{ARCHIVES}".', ARCHIVES),
    (a_release(asset_match={"include_suffixes": [".zip", ""]}),
     "resolver_params.asset_match.include_suffixes[1]", FITS_ALL, ".bin"),
    (a_release(asset_match={"include_suffixes": ["", ".bin"]}),
     "resolver_params.asset_match.include_suffixes[0]", FITS_ALL, ".zip"),
    (a_release(asset_match={"include_suffixes": [".bin", ".zip", ""]}),
     "resolver_params.asset_match.include_suffixes[2]", FITS_ALL, ".hex"),
    (a_release(asset_match={"include_suffixes": [".bin"], "exclude_substrings": [""]}),
     "resolver_params.asset_match.exclude_substrings[0]", FITS_ALL, "sdk"),
    (with_chips(), "resolver_params.chip_map.rules",
     "is empty, and so every build is for one chip.", [["s3", "esp32s3"]]),
    (changed(with_chips(), ("resolver_params", "chip_map", "rules"), without=True),
     "resolver_params.chip_map.rules", "is missing", [["s3", "esp32s3"]]),
    (with_chips(["s3", "esp32s3"], ["", "esp32"]), "resolver_params.chip_map.rules[1][0]",
     FITS_ALL, "c3"),
    ({"default_variant": {"strategy": "prefer_fragment", "prefer": ["main", ""]}},
     "default_variant.prefer[1]", FITS_ALL, "lite")])
def test_a_rule_that_names_nothing_is_not_one_that_takes_everything(old, key, problem, mended):
    exc = refusal(old)

    assert exc is not None, "it was read"
    assert exc.key == key
    assert exc.problem.startswith(problem)
    assert refusal(changed(old, steps_to(key), mended)) is None


@pytest.mark.parametrize("old", [
    a_release(asset_match={"include_regex": r"^(.*)\.bin$"}),
    a_release(asset_match={"include_regex": "app"}),
    a_release(asset_match={"include_suffixes": []}),
    a_release(asset_match={"expand": "dated_boards"}),
    a_release(chip_map={"strategy": "fixed", "chip": "esp32", "rules": []}),
    a_release(emit={"label_template": "{env}", "label_suffix_rules": [["", " (other)"]]}),
    {"default_variant": {"strategy": "prefer_fragment", "prefer": []}}])
def test_a_rule_that_names_a_file_or_takes_none_goes_over(old):
    assert refusal(old) is None


@pytest.mark.parametrize("old, key, problem", [
    (a_release(asset_match=5), "asset_match", "has to be an object"),
    (a_release(asset_match={"include_regex": 5}), "asset_match.include_regex", "has to be text"),
    (a_release(asset_match={"include_suffixes": 5}), "asset_match.include_suffixes",
     "has to be a list"),
    (a_release(asset_match={"expand": 0}), "asset_match.expand", "has to be one of"),
    (a_release(chip_map=5), "chip_map", "has to be an object"),
    (a_release(chip_map={"strategy": "fragments", "rules": 5}), "chip_map.rules",
     "has to be a list"),
    (a_release(asset_match={"include_regex": []}), "asset_match.include_regex", "has to be text"),
    (a_release(asset_match={"expand": []}), "asset_match.expand", "has to be one of"),
    (with_chips([]), "chip_map.rules[0]", "has to be a list of 2"),
    (with_chips(""), "chip_map.rules[0]", "has to be a list"),
    ({**a_release(asset_match={}), "resolver": "pinned_release"}, "api_url",
     "is not a known key")])
def test_a_rule_of_a_wrong_type_or_of_another_source_is_told_as_such(old, key, problem):
    exc = refusal(old)

    assert exc.key == f"resolver_params.{key}"
    assert exc.problem.startswith(problem)


OF_THE_FAMILY = sorted(
    row.rpartition(".")[2] for row in ROWS
    if re.fullmatch(r"resolver_params\(github_release\)\.chip_uf2_boards\.(?!emit)\w+", row))


@pytest.mark.parametrize("name", OF_THE_FAMILY)
def test_a_key_beside_the_method_is_not_taken_for_one_of_the_object_around_it(name):
    """Today's reader looks for it one object higher, and takes its own default where it is not
    there."""
    steps = ("resolver_params", "chip_uf2_boards")
    value = {**at(OLD, steps), "chip_group": 1, "version_group": 2}[name]
    old = changed(OLD, (*steps, name), without=True) if name in at(OLD, steps) else OLD
    exc = refusal(changed(old, (*steps, "emit", name), value))

    assert exc is not None, "it was read"
    assert (exc.key, exc.problem) == (place_of((*steps, "emit", name)), "is not a known key")


@pytest.mark.parametrize("place, value", [
    ("boards", SECRET), ("boards[0]", SECRET), ("boards[0].flash_mode", SECRET),
    ("boards[2].has_display", SECRET), ("boards[0].partitions.app.offset", SECRET),
    ("backend", SECRET), ("boards[1].backend", SECRET), ("nrf_dfu_transport", SECRET),
    ("nrf_dfu_baud", SECRET), ("nrf_dfu_pkg_generate", SECRET), ("app_offset", SECRET),
    ("image_model", SECRET), ("variants_for_chip", SECRET), ("firmware_sha256", SECRET),
    ("support_files", SECRET), ("support_files.source", SECRET),
    ("support_files.by_board", SECRET), ("support_files.by_board.sets", SECRET),
    ("support_files.by_board.sets[0]", SECRET),
    ("support_files.by_board.sets[0].flash_freq", SECRET),
    # A text can be searched and counted through, and a number cannot.
    ("support_files.by_board.sets", 5), ("support_files.by_board.sets[0]", 5),
    ("resolver_params.chip_uf2_boards", 5),
    ("support_files.support_dir_by_chip", 5), ("default_variant", 5),
    ("resolver_params.api_url", 5), ("resolver_params.asset_match.expand", SECRET),
    ("resolver_params.chip_uf2_boards", SECRET),
    ("resolver_params.chip_uf2_boards.emit.method", 5),
    ("label", 5), ("firmware_urls", SECRET), ("firmware_urls.latest", 5), ("danger", SECRET),
    ("name", None), ("danger", None), ("label", None), ("image_model", None), ("backend", None),
    ("boards[0].name", None), ("resolver_params.api_url", None),
    ("support_files.by_board.sets[0].flash_size", None)])
def test_a_wrong_value_is_told_at_its_place_in_the_old_file(place, value):
    exc = refusal(changed(OLD, steps_to(place), value))

    assert exc is not None, "it was read"
    assert exc.key == place
    assert SECRET not in "".join(traceback.format_exception(exc))


@pytest.mark.parametrize("place, told", [
    ("resolver_params.api_url", "resolver_params.api_url"),
    ("boards[1].name", "boards[1].name"),
    ("support_files.raw_base", "support_files.raw_base"),
    ("support_files.by_board.sets[0].files", "support_files.by_board.sets[0].files"),
    ("support_files.source", "support_files.source"),
    ("support_files.by_board.sets[0].flash_freq",
     "support_files.by_board.sets[0].flash_freq"),
    ("nrf_dfu_pkg_generate", None), ("boards[0].flash_size", None)])
def test_a_key_that_is_not_there_is_told_as_the_old_file_would_have_it(place, told):
    exc = refusal(changed(OLD, steps_to(place), without=True))

    assert (exc and (exc.key, exc.problem)) == (told and (told, "is missing"))


@pytest.mark.parametrize("old, missing", [
    ({"resolver": "github_release"},
     ["resolver_params.api_url", "resolver_params.asset_match"]),
    ({"resolver_params": {}}, []),
    ({"resolver_params": {"asset_match": {"include_suffixes": [".bin"]}}},
     ["resolver", "resolver_params.api_url"]),
    ({"app_offset": "0x10000"}, ["image_model"]),
    ({"resolver": "local", "support_files": {"by_board": {"sets": [{}]}}},
     ["support_files.source", "support_files.raw_base", "support_files.bootloader_path",
      "support_files.partitions_path", "support_files.partitions_offset",
      "support_files.by_board.release", "support_files.by_board.member",
      "support_files.by_board.archive", "support_files.by_board.sets[0].boards",
      "support_files.by_board.sets[0].chip", "support_files.by_board.sets[0].flash_size",
      "support_files.by_board.sets[0].files", "support_files.by_board.sets[0].flash_mode",
      "support_files.by_board.sets[0].flash_freq"])])
def test_who_adds_what_is_said_to_be_missing_ends_with_a_firmware(old, missing):
    old, told = copy.deepcopy(old), []
    while (exc := refusal(old)) is not None:
        assert (exc.problem, exc.key in told) == ("is missing", False), (str(exc), told)
        told.append(exc.key)
        *above, name = steps_to(exc.key)
        holder = old
        for step in above:
            holder = holder[step] if isinstance(step, int) else holder.setdefault(step, {})
        holder[name] = at(OLD, steps_to(exc.key))

    assert told == missing


@every_shipped_file
def test_a_key_taken_out_of_a_shipped_file_is_missed_by_its_own_name(stem):
    path, old = old_file(stem)
    of_each_key = {value.place: value.steps for value in values_in(old)
                   if isinstance(value.steps[-1], str)}

    def is_told(steps: tuple) -> bool:
        exc = refusal(changed(old, steps, without=True))
        # A file that does not name its source or its backend is read as one that has none and one
        # for esptool, and what it says of another is then a key that nobody knows.
        if exc is None or steps in (("resolver",), ("backend",)):
            return True
        # What is left of a match without the one thing it named is told as a whole.
        if exc.key == "resolver_params.asset_match" == place_of(steps[:-1]):
            return "Say which files of the release it takes" in exc.problem
        return exc.problem == "is missing" and f"{exc.key}.".startswith(f"{told(steps)}.")

    assert [place_of(steps) for steps in of_each_key.values() if not is_told(steps)] == []


@pytest.mark.parametrize("steps", [
    ("control",), ("default_baud",), ("boards", 0, "flash_size"),
    ("resolver_params", "chip_uf2_boards"), ("support_files", "by_board")])
def test_a_null_that_shape_two_takes_goes_over(steps):
    found = convert.to_shape_two(changed(OLD, steps, None), file=FILE)
    where = {("boards", 0, "flash_size"): ("boards", 0, "flash_chip", "size_mb"),
             ("resolver_params", "chip_uf2_boards"): ("source", "chip_uf2_boards"),
             ("support_files", "by_board"): ("images", "support_files", "by_board")}

    assert at(found.data, where.get(steps, steps)) is None
    profile_of(found)


def test_a_file_with_too_many_objects_in_one_another_is_refused():
    deep = read_text('{"x": ' + "[" * 900 + "]" * 900 + "}", file=FILE)

    with pytest.raises(NotAProfile) as caught:
        convert.to_shape_two(deep, file=FILE)
    assert (caught.value.file, caught.value.key) == (FILE, "")


def test_a_file_of_any_depth_is_read_or_refused():
    """The profile's options are copied once more for a board with a way of its own, and that copy
    can go too deep where the first one did not."""
    deep: list = []
    problems = []
    for _ in range(sys.getrecursionlimit() // 2):
        deep = [deep]
        exc = refusal({"backend": deep, "boards": [{"name": "Alpha", "bsl_trigger": "x"}]})
        problems.append(exc.problem)

    assert problems[0].startswith("has to be one of")
    assert problems[-1] == "has too many objects inside one another"


# The file on the disk, and the command.

def test_a_text_is_written_with_its_own_letters_and_in_its_own_order():
    text = convert.as_text({"b": "Größe — é", "a": [1, {"c": None}]})

    assert text == ('{\n  "b": "Größe — é",\n  "a": [\n    1,\n    {\n      "c": null\n    }\n'
                    '  ]\n}\n')


def test_the_reading_of_a_file_says_what_was_wrong_with_the_file(tmp_path):
    file = tmp_path / "made_up.json"
    file.write_bytes(b"\xef\xbb\xbf" + json.dumps(OLD).encode())
    assert convert.read(file).data == NEW

    file.write_bytes(b'{"name": "\xff"}')
    with pytest.raises(NotAProfile, match="is not UTF-8") as caught:
        convert.read(file)
    assert (caught.value.file, caught.value.key) == (file, "")

    with pytest.raises(NotAProfile, match="cannot be read") as caught:
        convert.read(tmp_path / "none.json")
    assert caught.value.key == ""


def run(folder: Path, *words: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", "-m", "src.core.firmware.convert", *words], cwd=folder,
        capture_output=True, timeout=120,
        env={**os.environ, "PYTHONPATH": str(ROOT), "HOME": str(folder),
             "USERPROFILE": str(folder)})


def test_the_command_prints_the_new_file_and_writes_none(tmp_path):
    file = tmp_path / "made_up.json"
    file.write_text(json.dumps(OLD), encoding="utf-8")
    done = run(tmp_path, file.name)

    assert (done.returncode, done.stderr) == (0, b"")
    assert done.stdout == convert.as_text(NEW).encode("utf-8")
    assert "Größe".encode() in done.stdout and b"\r" not in done.stdout
    assert os.listdir(tmp_path) == [file.name]
    assert file.read_text(encoding="utf-8") == json.dumps(OLD)


def test_who_follows_the_example_of_the_command_ends_with_a_file_that_is_read(tmp_path):
    given, made = re.search(r"convert (\S+) > (\S+)", convert.__doc__).groups()
    (tmp_path / given).write_text(json.dumps(OLD), encoding="utf-8")
    (tmp_path / made).parent.mkdir(exist_ok=True)
    (tmp_path / made).write_bytes(run(tmp_path, given).stdout)

    assert profile_of(convert.read(tmp_path / made), tmp_path / made).name == "Made up"
    assert (tmp_path / given).read_text(encoding="utf-8") == json.dumps(OLD)


@pytest.mark.parametrize("text, told", [
    ('{"resolver": "elsewhere"}', "made_up.json: resolver: has to be one of"),
    ('{"flash_cmd": 1}', "made_up.json: flash_cmd: is not a known key"),
    ('{"resolver": "github_release", "resolver_params": {}}',
     "made_up.json: resolver_params.api_url: is missing"),
    ('{"name": "\\ud800"}', "made_up.json: holds half of a letter"),
    (r'{"\ud800": 1, "\ud800": 2}', "made_up.json: holds half of a letter"),
    (r'{"name": "\ud800", "default_baud": 0}', "made_up.json: holds half of a letter"),
    ("{", "made_up.json: is not JSON")])
def test_the_command_prints_nothing_for_a_file_that_is_refused(tmp_path, text, told):
    (tmp_path / "made_up.json").write_text(text, encoding="utf-8")
    done = run(tmp_path, "made_up.json")

    assert (done.returncode, done.stdout) == (2, b"")
    said = done.stderr.decode()
    assert said.startswith(told) and len(said.splitlines()) == 1
    assert os.listdir(tmp_path) == ["made_up.json"]
