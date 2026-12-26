"""A profile of shape 2 is read into typed records, or refused with its file and the key's place.
No network, tools or devices are needed.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
import traceback
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, fields, is_dataclass
from pathlib import Path
from types import MappingProxyType, NoneType, UnionType
from typing import Any, Literal, NamedTuple, Union, get_args, get_origin, get_type_hints

import pytest
from conftest import PROFILES_DIR

from src.core.firmware import backend, schema
from src.core.firmware.schema import (
    AssetMatch,
    Board,
    BootFile,
    ChipMap,
    Control,
    FlashChip,
    How,
    NotAProfile,
    NotFixed,
    PartitionAt,
    PinnedBoot,
    Profile,
    TreeBoot,
    YourFile,
    parse,
    read_record,
    read_text,
)

FILE = Path("made_up.json")
DIGEST = "0123456789abcdef" * 4
SECRET = "a-made-up-secret"


@dataclass(frozen=True, slots=True)
class Package:
    version: int = 1


@dataclass(frozen=True, slots=True)
class WireOptions:
    trigger: Literal["usb", "bridge"] = "usb"
    wait: int | None = None
    speeds: Mapping[str, str] = MappingProxyType({})
    package: Package | None = None


@dataclass(frozen=True, slots=True)
class CopyOptions:
    pass


OPTIONS_OF = {"wire": WireOptions, "copy": CopyOptions}

ARCHIVES = {
    "zip_regex": r"^firmware-(\w+)-(.+)\.zip$", "chip_group": 2, "version_group": 1,
    "boards_by_chip": {"esp32": ["alpha", "beta"], "esp32c6": []},
    "asset_name_template": "{board}-{version}", "label_template": "{board}",
    "zip_name_template": "firmware-{chip}-{version}.zip", "member_template": "{board}.bin",
    "backend": "copy", "method": "drive"}

FROM_A_RELEASE = {
    "shape": 2, "id": "made_up", "name": "Made up", "aliases": ["made-up", "older"],
    "danger": "lab-only", "chip": "esp32",
    "flash": {"with": "wire", "trigger": "bridge", "wait": 0, "speeds": {"esp32c5": "80m"},
              "package": {"version": 7}},
    "source": {
        "kind": "github_release", "api_url": "https://example.invalid/releases/latest",
        "asset_match": {"include_regex": r"^made-(.+)\.bin$", "regex_flags": ["IGNORECASE"],
                        "include_suffixes": [".bin", ".img"],
                        "exclude_substrings": ["-debug"],
                        "expand": "dated_boards"},
        "chip_map": {"strategy": "fragments", "chip": "esp32", "source": "regex_group:1",
                     "rules": [["s3", "esp32s3"], ["c5", "esp32c5"]], "default": "esp32"},
        "emit": {"label_strategy": "longest_substring", "label_map": {"s3": "The S3"},
                 "label_template": "{env}", "label_group": 1,
                 "label_suffix_rules": [["_v2", " (v2)"]], "launcher_from_group": 2,
                 "launcher_label_suffix": " launcher", "offset": "0x0", "merged": True,
                 "zip_member": "app.bin", "zip_member_ending": ".bin",
                 "zip_member_map": {"a.zip": "a.bin"}, "flash_method": "sd"},
        "on_error": "source_only_empty",
        "per_board_zip": {
            "boards": [{"board": "alpha", "chip": "esp32", "name": "Alpha"}],
            "zip_template": "{board}.zip", "app_member_template": "{board}.bin",
            "offsets": {"app": "0x10000"}, "support_member_templates": {"bootloader": "b.bin"},
            "console_image": {"member": "console.bin", "offset": "0x210000"}},
        "chip_zip_boards": ARCHIVES,
        "chip_uf2_boards": {**ARCHIVES, "boards_by_chip": {"rp2040": ["pico"]}},
        "publishes_binaries": True},
    "boards": [
        {"name": "Alpha", "chip": "esp32", "asset": "alpha", "variant": "alpha-v2",
         "takes": r"alpha\.bin", "flash_chip": {"size_mb": 8, "mode": "dio", "freq": "80m"},
         "hardware": {"board_id": "alpha-1", "device": "Alpha", "has_display": False,
                      "display_type": "st7789", "has_keyboard": True, "dual_band": True,
                      "external_modules": ["GPS"], "arming_pin": 27, "arming_grove": "G2",
                      "lora_frequency": "915MHz", "factory_bin": "factory.bin",
                      "partitions": {"firmware": {"offset": "0x10000"}}},
         "flash": {"with": "copy"}, "note": "The first one."},
        {"name": "Beta"}],
    "images": {
        "model": "multi-file-offsets", "app_offset": "0x10000", "variants_for_chip": "all",
        "firmware_sha256": {"v1.0": DIGEST},
        "support_files": {
            "kind": "repo_tree", "raw_base": "https://example.invalid/{branch}",
            "bootloader_path": "{dir}/boot.bin", "partitions_path": "{dir}/parts.bin",
            "partitions_offset": "0x8000", "branches": ["trunk"],
            "support_dir_by_chip": {"esp32": "Alpha"}, "include_boot_app0": True,
            "boot_app0_path": "boot_app0.bin", "boot_app0_offset": "0xe000",
            "bootloader_offset_rule": "standard",
            "by_board": {
                "release": "v1.0", "member": "{board}.{part}.bin",
                "archive": {"name": "boots.zip", "url": "https://example.invalid/boots.zip",
                            "size": 4096, "digest": f"sha256:{DIGEST}"},
                "sets": [{"boards": ["alpha"], "chip": "esp32c5",
                          "flash_chip": {"size_mb": 8, "mode": "dio", "freq": "80m"},
                          "files": [{"part": "bootloader", "offset": "0x2000", "size": 20784,
                                     "sha256": DIGEST}]}]}}},
    "default_variant": {"strategy": "prefer_fragment", "prefer": ["alpha"],
                        "by_chip": {"esp32": "alpha"}},
    "control": {"type": "ap", "url": "http://192.0.2.1", "ap_ssid": "Made up",
                "ap_pass": "a made-up password", "modes": ["sweep"], "note": "Lab only."},
    "protocol": "made_up", "default_baud": 115200, "supports_suicide": True,
    "notes": {"label": "Made up", "description": "It does nothing.", "note": "Not real.",
              "repo": "example/made-up", "links": {"latest": "https://example.invalid"}}}

FROM_PINNED_FILES = {
    "shape": 2, "id": "made_up", "name": "Made up", "flash": {"with": "wire"},
    "source": {
        "kind": "pinned_release", "tag": "v1.0", "verify_sha256": True,
        "url_sources": {"repo": "https://example.invalid", "later": "https://<host>"},
        "assets": [{"name": "app.bin", "source": "repo", "chip": "esp32", "sha256": DIGEST,
                    "label": "The app", "offset": "0x10000", "merged": False, "bundle": True}]},
    "images": {
        "model": "multi-file-offsets",
        "support_files": {
            "kind": "pinned", "include_boot_app0": True, "verify_sha256": True,
            "pinned_files": {"boot.bin": {"source": "repo", "offset": "0x1000",
                                          "sha256": "verify: at the first build"}}}}}

FROM_A_PERSON = {
    "shape": 2, "id": "made_up", "name": "Made up", "flash": {"with": "copy"},
    "source": {"kind": "your_file"}}

FROM_NOWHERE = {
    "shape": 2, "id": "made_up", "name": "Made up", "flash": {"with": "copy"},
    "source": {"kind": "none", "no_image": True}}

FULL = {"github_release": FROM_A_RELEASE, "pinned_release": FROM_PINNED_FILES,
        "your_file": FROM_A_PERSON, "none": FROM_NOWHERE}
every_file = pytest.mark.parametrize("data", FULL.values(), ids=FULL)


def read(data: object) -> Profile:
    return parse(data, file=FILE, origin="bundled", options_of=OPTIONS_OF)


def refusal(data: object) -> NotAProfile | None:
    try:
        read(data)
    except NotAProfile as exc:
        return exc
    return None


def place_of(steps: tuple) -> str:
    return "".join(f"[{step}]" if isinstance(step, int) else f".{step}" for step in steps)[1:]


def steps_to(place: str) -> tuple:
    return tuple(int(index) if index else name
                 for name, index in re.findall(r"([^.\[\]]+)|\[(\d+)\]", place)
                 ) if place else ()


def changed(data: dict, steps: tuple, value: object = None, *, without: bool = False) -> dict:
    """A copy of *data* with *value* at *steps*, or with nothing there."""
    data = copy.deepcopy(data)
    holder = data
    for step in steps[:-1]:
        holder = holder[step]
    if without:
        del holder[steps[-1]]
    else:
        holder[steps[-1]] = value
    return data


class Spot(NamedTuple):
    """One value of a file: its place, every kind its field takes, and the kind it is."""

    steps: tuple
    takes: tuple
    kind: Any
    data: Any


def kinds_of(annotation: object) -> tuple:
    union = get_origin(annotation) in (Union, UnionType)
    return get_args(annotation) if union else (annotation,)


def of_that_kind(shapes: list, word: str) -> object:
    return next(shape for shape in shapes if word in get_args(get_type_hints(shape)["kind"]))


def spots(annotation: object, data: object, steps: tuple = ()) -> list[Spot]:
    """Every value of *data*, which is of *annotation*, with what the annotations say of it."""
    takes = kinds_of(annotation)
    kinds = [kind for kind in takes if kind not in (NoneType, NotFixed)]
    kind = kinds[0] if len(kinds) == 1 else of_that_kind(kinds, data["kind"])
    found = [Spot(steps, takes, kind, data)]
    if kind is How:
        shape = OPTIONS_OF[data["with"]]
    else:
        shape = kind
    if is_dataclass(shape):
        for name, hint in get_type_hints(shape).items():
            if name in data:
                found += spots(hint, data[name], (*steps, name))
    elif get_origin(kind) is Mapping:
        for name, item in data.items():
            found += spots(get_args(kind)[1], item, (*steps, name))
    elif get_origin(kind) is tuple:
        for index, item in enumerate(data):
            found += spots(get_args(kind)[0], item, (*steps, index))
    return found


def shape_at(spot: Spot) -> type | None:
    """The record an object is read into. None where it holds the firmware's own names."""
    if spot.kind is How:
        return OPTIONS_OF[spot.data["with"]]
    return spot.kind if is_dataclass(spot.kind) else None


def records_in(value: object) -> list:
    if is_dataclass(value):
        return [value] + [record for field in fields(value)
                          for record in records_in(getattr(value, field.name))]
    if isinstance(value, Mapping):
        return [record for item in value.values() for record in records_in(item)]
    if isinstance(value, tuple):
        return [record for item in value for record in records_in(item)]
    return []


def shapes_of_the_schema() -> set:
    return {shape for shape in vars(schema).values()
            if isinstance(shape, type) and is_dataclass(shape)}


def default_of(field: dataclasses.Field) -> object:
    return field.default if field.default_factory is MISSING else field.default_factory()


def test_the_made_up_files_set_every_field_of_every_record():
    set_somewhere = {(type(record), field.name)
                     for data in FULL.values() for record in records_in(read(data))
                     for field in fields(record)
                     if getattr(record, field.name) != default_of(field)}

    every = {(shape, field.name) for shape in shapes_of_the_schema() for field in fields(shape)}
    assert every - set_somewhere == set()


def test_a_key_that_is_left_out_reads_as_what_the_app_takes_without_it_today():
    defaults = {(shape.__name__, field.name): (get_type_hints(shape)[field.name], default)
                for shape in shapes_of_the_schema() for field in fields(shape)
                if (default := default_of(field)) is not MISSING}

    assert {place: default for place, (_, default) in defaults.items() if default} == {
        ("AssetMatch", "include_suffixes"): (".bin",),
        ("ChipMap", "strategy"): "fixed", ("ChipMap", "source"): "name",
        ("ChipArchives", "chip_group"): 1, ("ChipArchives", "version_group"): 2,
        ("PinnedRelease", "tag"): "pinned", ("TreeBoot", "branches"): ("main", "master"),
        ("Images", "variants_for_chip"): "by_chip", ("DefaultVariant", "strategy"): "first"}
    # An empty value says something of its own where a field can also say that nothing is told.
    assert {place for place, (hint, default) in defaults.items()
            if NoneType in kinds_of(hint) and default is not None} == set()
    for (_, name), (hint, default) in defaults.items():
        if isinstance(default, (str, int)):
            assert read_record(hint, default, file=FILE, key=name) == default


def test_a_release_that_names_no_ending_is_not_one_that_names_none_on_purpose():
    assert read_record(AssetMatch, {}, file=FILE, key="").include_suffixes == (".bin",)
    none = read_record(AssetMatch, {"include_suffixes": []}, file=FILE, key="")
    assert none.include_suffixes == ()


@pytest.mark.parametrize("name", ["mode", "freq", "size_mb"])
def test_a_boot_set_says_the_flash_its_files_were_built_for(name):
    place = f"images.support_files.by_board.sets[0].flash_chip.{name}"
    exc = refusal(changed(FROM_A_RELEASE, steps_to(place), without=True))

    assert (exc.key, exc.problem) == (place, "is missing")
    assert refusal(changed(FROM_A_RELEASE, steps_to(place), None)).key == place


def test_every_record_is_frozen_and_takes_no_other_field():
    for shape in shapes_of_the_schema():
        assert shape.__dataclass_params__.frozen, shape
        assert "__slots__" in vars(shape), shape


def test_a_file_becomes_typed_records():
    profile = read(FROM_A_RELEASE)

    assert (profile.id, profile.name, profile.origin) == ("made_up", "Made up", "bundled")
    assert profile.aliases == ("made-up", "older")
    assert profile.flash == How("wire", WireOptions("bridge", 0, {"esp32c5": "80m"}, Package(7)))
    assert profile.source.asset_match == AssetMatch(
        r"^made-(.+)\.bin$", ("IGNORECASE",), (".bin", ".img"), ("-debug",), "dated_boards")
    assert profile.source.chip_map == ChipMap(
        "fragments", "esp32", "regex_group:1", (("s3", "esp32s3"), ("c5", "esp32c5")), "esp32")
    assert profile.source.chip_zip_boards.boards_by_chip == {
        "esp32": ("alpha", "beta"), "esp32c6": ()}
    assert profile.source.per_board_zip.console_image.offset == 0x210000
    first, second = profile.boards
    assert first.flash_chip == FlashChip(8, "dio", "80m")
    assert first.hardware.partitions == {"firmware": PartitionAt(0x10000)}
    assert second == Board("Beta")
    assert type(profile.images.support_files) is TreeBoot
    assert profile.images.support_files.by_board.sets[0].files == (
        BootFile("bootloader", 0x2000, 20784, DIGEST),)
    assert profile.control == Control(
        "ap", "http://192.0.2.1", "Made up", "a made-up password", ("sweep",), "Lab only.")

    pinned = read(FROM_PINNED_FILES)
    assert type(pinned.images.support_files) is PinnedBoot
    assert pinned.source.url_sources == {"repo": "https://example.invalid",
                                         "later": NotFixed("https://<host>")}
    assert read(FROM_A_PERSON).source == YourFile("your_file")
    assert read(FROM_NOWHERE).source.no_image is True


def test_the_origin_is_the_callers():
    profile = parse(FROM_A_PERSON, file=FILE, origin="yours", options_of=OPTIONS_OF)

    assert profile.origin == "yours"


@every_file
def test_an_unknown_key_is_refused_at_every_level(data):
    wrong = {}
    for spot in spots(Profile, data):
        if shape_at(spot) is None:
            continue
        steps = (*spot.steps, "flash_cmd")
        exc = refusal(changed(data, steps, "a word for nobody"))
        if exc is None or exc.key != place_of(steps) or exc.file != FILE:
            wrong[place_of(steps)] = exc and exc.key

    assert wrong == {}


def test_the_walk_of_the_files_meets_every_record():
    met = {shape_at(spot) for data in FULL.values() for spot in spots(Profile, data)}

    # A `flash` is met as the options of its backend, and what is still to come is no object.
    assert shapes_of_the_schema() - met == {How, NotFixed}
    assert {WireOptions, CopyOptions, Package} <= met


@every_file
def test_an_object_of_the_firmwares_own_names_takes_any_name(data):
    wrong = [place_of(spot.steps) for spot in spots(Profile, data)
             if get_origin(spot.kind) is Mapping
             and refusal(changed(data, (*spot.steps, "flash_cmd"), next(iter(spot.data.values()))))]

    assert wrong == []


@every_file
def test_a_missing_key_whose_field_has_no_default_is_refused(data):
    wrong, tried = {}, 0
    for spot in spots(Profile, data):
        if spot.kind is How:
            needed = ["with"]
        elif is_dataclass(spot.kind):
            needed = [field.name for field in fields(spot.kind) if default_of(field) is MISSING
                      and field.name != "origin"]
        else:
            continue
        for name in needed:
            tried += 1
            steps = (*spot.steps, name)
            exc = refusal(changed(data, steps, without=True))
            if exc is None or (exc.key, exc.problem) != (place_of(steps), "is missing"):
                wrong[place_of(steps)] = str(exc)

    assert wrong == {}
    assert tried >= 5


def written_as(kind: object) -> type:
    """The type a value of *kind* has in a file."""
    if kind is NoneType or kind in (bool, int):
        return kind
    if kind is not NotFixed and (is_dataclass(kind) or get_origin(kind) is Mapping):
        return dict
    return list if get_origin(kind) is tuple else str


@every_file
def test_a_value_of_another_type_is_refused_at_its_place(data):
    """`true` is no number, `1` is no text and `null` stands only where a field takes none."""
    wrong = {}
    for spot in spots(Profile, data)[1:]:
        taken = {written_as(kind) for kind in spot.takes}
        for value in (True, 1, 1.0, SECRET, [SECRET], {"x": SECRET}, None):
            if type(value) not in taken:
                exc = refusal(changed(data, spot.steps, value))
                if exc is None or exc.key != place_of(spot.steps):
                    wrong[place_of(spot.steps), type(value).__name__] = exc and exc.key

    assert wrong == {}


@every_file
def test_a_problem_never_repeats_a_value_of_the_file(data):
    for spot in spots(Profile, data)[1:]:
        # `re` quotes the name of a group it does not know in its own message.
        for value in (SECRET, f"(?P={SECRET})", f"0x{SECRET}", [SECRET], [[SECRET]], {"x": SECRET}):
            exc = refusal(changed(data, spot.steps, value))
            if exc is not None:
                told = "".join(traceback.format_exception(exc))
                assert SECRET not in f"{exc} {exc!r} {told}", place_of(spot.steps)


@pytest.mark.parametrize("key, value", [
    ("ap_pass", [SECRET]), ("ap_pass", {"new": SECRET}), ("modes", SECRET), ("type", None),
    ("ap_password", SECRET)])
def test_a_refused_control_does_not_tell_its_password(key, value):
    data = changed(FROM_A_RELEASE, ("control", "ap_pass"), SECRET)
    exc = refusal(changed(data, ("control", key), value))

    assert exc.key == f"control.{key}"
    assert SECRET not in "".join(traceback.format_exception(exc))


@pytest.mark.parametrize("place, value", [
    ("danger", "harmless"),
    ("source.asset_match.expand", "every_board"),
    ("source.asset_match.regex_flags[0]", "MULTILINE"),
    ("source.chip_map.strategy", "guess"),
    ("source.on_error", "ignore"),
    ("boards[0].flash_chip.mode", "DIO"),
    ("boards[0].flash_chip.freq", "80MHz"),
    ("images.model", "zip"),
    ("images.variants_for_chip", ""),
    ("default_variant.strategy", "last"),
    ("flash.trigger", "button"),
    ("source.emit.offset", "0x00"),
    ("source.emit.offset", "0X10000"),
    ("source.emit.offset", "0xE000"),
    ("source.emit.offset", "65536"),
    ("source.emit.offset", "-0x1"),
    ("source.emit.offset", "0x"),
    ("source.emit.offset", "0x1000\n"),
    ("source.per_board_zip.offsets.app", "0x010000"),
    ("boards[0].hardware.partitions.firmware.offset", " 0x1000"),
    ("images.app_offset", "10000"),
    ("images.firmware_sha256.v1.0", DIGEST.upper()),
    ("images.firmware_sha256.v1.0", DIGEST[:-1]),
    ("images.firmware_sha256.v1.0", DIGEST + "0"),
    ("images.firmware_sha256.v1.0", DIGEST + "\n"),
    ("images.firmware_sha256.v1.0", "g" + DIGEST[1:]),
    ("images.support_files.by_board.archive.digest", ""),
    ("images.support_files.by_board.archive.digest", DIGEST),
    ("images.support_files.by_board.archive.digest", f"sha256:{DIGEST[:-1]}"),
    pytest.param("images.support_files.by_board.archive.digest", f"sha256:g{DIGEST[1:]}",
                 id="nonhex archive digest"),
    pytest.param("images.support_files.by_board.archive.digest", f"sha256:{DIGEST}+",
                 id="trailing sign after archive digest"),
    ("images.support_files.by_board.archive.digest", f"sha512:{DIGEST}"),
    ("images.support_files.by_board.sets[0].files[0].sha256", f"sha256:{DIGEST}"),
    ("source.asset_match.include_regex", "made-(.+"),
    ("source.asset_match.include_regex", "a{99999999999999999999}"),
    pytest.param("source.asset_match.include_regex", "(" * 2_000 + "a" + ")" * 2_000,
                 id="too deep a pattern"),
    pytest.param("source.asset_match.include_regex", "a{" + "9" * 5_000 + "}",
                 id="a pattern with too long a number"),
    ("source.chip_zip_boards.zip_regex", "*.zip"),
    ("boards[0].takes", "[alpha"),
    ("source.kind", "gitlab_release"),
    ("source.kind", ["github_release"]),
    ("images.support_files.kind", "local"),
    ("flash.with", "smoke"),
    ("flash.with", ["wire"]),
    ("boards[0].flash.with", ""),
    ("source.chip_map.rules[1]", ["c5"]),
    ("source.chip_map.rules[1]", ["c5", "esp32c5", "esp32c6"]),
    ("source.emit.label_suffix_rules[0][1]", 2),
    ("shape", 1), ("shape", "2"), ("shape", 2.0), ("shape", True), ("shape", None),
    ("id", "made-up"),
    ("origin", "bundled"),
])
def test_a_wrong_value_is_refused_at_its_place(place, value):
    steps = {"images.firmware_sha256.v1.0": ("images", "firmware_sha256", "v1.0")}.get(
        place, steps_to(place))
    exc = refusal(changed(FROM_A_RELEASE, steps, value))

    assert exc is not None, "it was read"
    assert (exc.file, exc.key) == (FILE, place)
    assert str(exc) == f"made_up.json: {place}: {exc.problem}"


@pytest.mark.parametrize("name, words", [
    ("mode", "qio qout dio dout"), ("freq", "80m 60m 48m 40m 30m 26m 24m 20m 16m 15m 12m")])
def test_every_word_that_esptool_takes_of_a_flash_chip_is_read(name, words):
    """A person's own board can need one that no shipped file holds."""
    for word in words.split():
        assert read_record(FlashChip, {name: word}, file=FILE, key="") == FlashChip(**{name: word})


def test_a_key_without_a_name_is_told_apart_from_the_whole_file():
    assert refusal({**FROM_A_RELEASE, "": 1}).key == '""'
    assert refusal(changed(FROM_A_RELEASE, ("control", ""), 1)).key == 'control.""'
    with pytest.raises(NotAProfile) as caught:
        read_text('{"": 1, "": 2}', file=FILE)
    assert caught.value.key == '""'


def test_a_file_without_a_shape_is_refused():
    assert refusal(changed(FROM_A_PERSON, ("shape",), without=True)).key == "shape"


@pytest.mark.parametrize("data", [None, [], "made_up", 2])
def test_what_is_no_object_is_refused_as_a_whole(data):
    exc = refusal(data)

    assert (exc.file, exc.key) == (FILE, "")
    assert str(exc) == f"made_up.json: {exc.problem}"


def test_a_misspelled_key_is_named_rather_than_the_one_it_was_meant_for():
    data = changed(FROM_A_PERSON, ("name",), without=True)

    assert refusal({**data, "nmae": "Made up"}).key == "nmae"


def test_a_word_that_is_to_be_one_of_some_is_told_which():
    assert refusal(changed(FROM_A_RELEASE, ("flash", "trigger"), "x")).problem == (
        'has to be one of: "usb", "bridge"')
    assert refusal(changed(FROM_A_RELEASE, ("flash", "with"), "x")).problem == (
        'has to be one of: "wire", "copy"')
    assert refusal(changed(FROM_A_RELEASE, ("images", "support_files", "kind"), "x")).problem == (
        'has to be one of: "repo_tree", "pinned"')


def test_what_is_still_to_come_is_read_only_where_a_field_takes_it():
    to_come = NotFixed("verify: some day")
    taken = set()
    for data in FULL.values():
        for spot in spots(Profile, data)[1:]:
            try:
                profile = read(changed(data, spot.steps, to_come.text))
            except NotAProfile as exc:
                assert exc.key == place_of(spot.steps)
                continue
            if to_come in records_in(profile):
                taken.add(place_of(spot.steps))

    assert taken == {
        "default_baud", "images.app_offset", "source.api_url", "source.tag",
        "source.url_sources.repo", "source.url_sources.later", "source.assets[0].sha256",
        "images.support_files.pinned_files.boot.bin.sha256"}


def test_what_is_read_cannot_be_changed():
    data = copy.deepcopy(FROM_A_RELEASE)
    profile = read(data)
    before = read(FROM_A_RELEASE)

    for record in records_in(profile):
        for field in fields(record):
            with pytest.raises(dataclasses.FrozenInstanceError):
                setattr(record, field.name, None)
            value = getattr(record, field.name)
            assert not isinstance(value, (dict, list)), field.name
            if isinstance(value, Mapping):
                with pytest.raises(TypeError):
                    value["another"] = None

    for spot in reversed(spots(Profile, data)):
        if isinstance(spot.data, (dict, list)):
            spot.data.clear()
    assert profile == before


def test_a_field_with_no_value_in_the_file_cannot_be_changed_either():
    for record in records_in(read(FROM_A_PERSON)) + [schema.Hardware(), schema.Emit()]:
        for field in fields(record):
            assert not isinstance(getattr(record, field.name), (dict, list)), field.name


def test_a_board_is_flashed_its_own_way_or_the_profiles():
    profile = read(FROM_A_RELEASE)
    own, without = profile.boards

    assert profile.how_for(own) == How("copy", CopyOptions())
    assert profile.how_for(without) is profile.flash
    assert profile.how_for(None) is profile.flash


def test_a_boards_own_way_takes_nothing_of_the_profiles():
    data = changed(FROM_A_RELEASE, ("boards", 0, "flash"), {"with": "wire", "wait": 9})
    profile = read(data)

    assert profile.how_for(profile.boards[0]) == How("wire", WireOptions(wait=9))


def test_a_record_read_alone_names_its_place_under_the_key_it_was_given():
    rules = {"strategy": "fragments", "rules": [["s3", "esp32s3"], ["c5", 5]]}

    with pytest.raises(NotAProfile) as caught:
        read_record(ChipMap, rules, file=FILE, key="source.chip_map")
    assert caught.value.key == "source.chip_map.rules[1][1]"

    with pytest.raises(NotAProfile) as caught:
        read_record(ChipMap, rules, file=FILE, key="")
    assert caught.value.key == "rules[1][1]"


@pytest.mark.parametrize("shape, data", [
    (Board, {"name": "Alpha", "flash": {"with": "wire"}}), (How, {"with": "wire"})])
def test_a_flash_read_without_the_options_of_the_backends_is_the_callers_mistake(shape, data):
    """The file is not to blame, so it is no refusal of the file."""
    with pytest.raises(TypeError, match="parse"):
        read_record(shape, data, file=FILE, key="boards[0]")


def test_a_text_is_read_into_the_object_it_holds():
    assert read_text(json.dumps(FROM_A_RELEASE), file=FILE) == FROM_A_RELEASE


@pytest.mark.parametrize("text", [
    "", "{", '{"a": 1,}', "[]", '"text"', "null", "2", '{"a": 1} {"b": 2}', '\ufeff{"a": 1}',
    '{"size": NaN}', '{"size": Infinity}', '{"size": -Infinity}',
    pytest.param("[" * 100_000, id="too deep"),
    pytest.param('{"size": 1' + "0" * 5_000 + "}", id="too long a number")])
def test_a_text_that_is_no_json_object_is_refused(text):
    with pytest.raises(NotAProfile) as caught:
        read_text(text, file=FILE)

    assert (caught.value.file, caught.value.key) == (FILE, "")
    assert "JSON" in caught.value.problem


def test_a_text_that_breaks_off_is_refused_with_the_line_and_without_its_words():
    with pytest.raises(NotAProfile) as caught:
        read_text(f'{{\n  "control": {{"ap_pass": "{SECRET}\\a"}}}}', file=FILE)

    assert "line 2" in caught.value.problem
    assert SECRET not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("text, twice", [
    ('{"id": "a", "name": "b", "id": "c"}', "id"),
    ('{"source": {"kind": "none", "no_image": true, "no_image": true}}', "no_image"),
    ('{"boards": [{"name": "a"}, {"name": "b", "chip": "c", "chip": "d"}]}', "chip"),
])
def test_a_key_written_twice_in_one_object_is_refused(text, twice):
    with pytest.raises(NotAProfile) as caught:
        read_text(text, file=FILE)

    assert (caught.value.file, caught.value.key) == (FILE, twice)


#: Where a key of the shipped files has another name or place in shape 2. ``[]`` is each item of a
#: list and ``*`` each name of an object that holds the firmware's own. A word in brackets is the
#: ``resolver`` or ``source`` of the old object, and the ``kind`` or ``with`` of the new one.
MOVED = {
    "id": "aliases", "core_id": "aliases",
    "label": "notes.label", "description": "notes.description", "note": "notes.note",
    "repo": "notes.repo", "firmware_urls": "notes.links",
    "backend": "flash.with",
    "flash_mode": "flash(esptool).mode",
    "flash_freq_by_chip": "flash(esptool).freq_by_chip",
    "bsl_trigger": "flash(cc2538_bsl).bsl_trigger",
    "nrf_dfu_tool": "flash(nrf_dfu).tool",
    "nrf_dfu_transport": "flash(nrf_dfu).transport",
    "nrf_dfu_baud": "flash(nrf_dfu).baud",
    "nrf_dfu_flow_control": "flash(nrf_dfu).flow_control",
    "nrf_dfu_pkg_generate": "flash(nrf_dfu).package",
    "nrf_dfu_pkg_generate.hw_version": "flash(nrf_dfu).package.hw_version",
    "nrf_dfu_pkg_generate.sd_req": "flash(nrf_dfu).package.sd_req",
    "image_model": "images.model", "app_offset": "images.app_offset",
    "variants_for_chip": "images.variants_for_chip", "firmware_sha256": "images.firmware_sha256",
    "support_files": "images.support_files",
    "support_files(repo_tree).source": "images.support_files(repo_tree).kind",
    "support_files(pinned).source": "images.support_files(pinned).kind",
    "support_files(repo_tree).by_board.sets[].flash_size":
        "images.support_files(repo_tree).by_board.sets[].flash_chip.size_mb",
    "support_files(repo_tree).by_board.sets[].flash_mode":
        "images.support_files(repo_tree).by_board.sets[].flash_chip.mode",
    "support_files(repo_tree).by_board.sets[].flash_freq":
        "images.support_files(repo_tree).by_board.sets[].flash_chip.freq",
    "resolver": "source.kind", "resolver_params": "source",
    "resolver_params(github_release).chip_uf2_boards.emit":
        "source(github_release).chip_uf2_boards",
    "resolver_params(github_release).chip_uf2_boards.emit.method":
        "source(github_release).chip_uf2_boards.method",
    "boards[].flash_size": "boards[].flash_chip.size_mb",
    "boards[].flash_mode": "boards[].flash_chip.mode",
    "boards[].flash_freq": "boards[].flash_chip.freq",
    "boards[].backend": "boards[].flash.with",
    "boards[].bsl_trigger": "boards[].flash(cc2538_bsl).bsl_trigger",
    "boards[].uf2_asset": "boards[].takes", "boards[].dfu_package": "boards[].takes",
}

#: The objects whose keys keep their names: the old place, the new one and the keys.
SAME_NAMES = [
    ("", "", "name danger protocol default_baud supports_suicide default_variant control boards"),
    ("boards[]", "boards[]", "name chip asset variant note"),
    ("boards[]", "boards[].hardware",
     "board_id device has_display display_type has_keyboard dual_band external_modules arming_pin "
     "arming_grove lora_frequency factory_bin partitions"),
    ("boards[].partitions.*", "boards[].hardware.partitions.*", "offset"),
    ("support_files(repo_tree)", "images.support_files(repo_tree)",
     "raw_base branches support_dir_by_chip bootloader_path partitions_path partitions_offset "
     "include_boot_app0 boot_app0_path boot_app0_offset bootloader_offset_rule by_board"),
    ("support_files(repo_tree).by_board", "images.support_files(repo_tree).by_board",
     "release member archive sets"),
    ("support_files(repo_tree).by_board.sets[]", "images.support_files(repo_tree).by_board.sets[]",
     "boards chip files"),
    ("support_files(repo_tree).by_board.sets[].files[]",
     "images.support_files(repo_tree).by_board.sets[].files[]", "part offset size sha256"),
    ("support_files(pinned)", "images.support_files(pinned)",
     "pinned_files include_boot_app0 verify_sha256"),
    ("support_files(pinned).pinned_files.*", "images.support_files(pinned).pinned_files.*",
     "source offset sha256"),
    ("resolver_params(github_release)", "source(github_release)",
     "api_url asset_match chip_map emit on_error per_board_zip chip_zip_boards chip_uf2_boards"),
    ("resolver_params(github_release).per_board_zip.boards[]",
     "source(github_release).per_board_zip.boards[]", "board chip name"),
    ("resolver_params(github_release).per_board_zip.console_image",
     "source(github_release).per_board_zip.console_image", "member offset"),
    ("resolver_params(github_release).chip_uf2_boards", "source(github_release).chip_uf2_boards",
     "zip_regex chip_group version_group boards_by_chip asset_name_template label_template "
     "zip_name_template member_template backend"),
    ("resolver_params(pinned_release)", "source(pinned_release)",
     "tag url_sources assets verify_sha256"),
]

#: Those that are read as they stand.
SAME_SHAPE = [
    ("resolver_params(github_release).asset_match", "source(github_release).asset_match",
     "include_regex regex_flags include_suffixes exclude_substrings expand"),
    ("resolver_params(github_release).chip_map", "source(github_release).chip_map",
     "strategy chip source rules default"),
    ("resolver_params(github_release).emit", "source(github_release).emit",
     "label_strategy label_map label_template label_group label_suffix_rules launcher_from_group "
     "launcher_label_suffix offset merged zip_member zip_member_ending zip_member_map "
     "flash_method"),
    ("resolver_params(github_release).chip_zip_boards", "source(github_release).chip_zip_boards",
     "zip_regex chip_group version_group boards_by_chip asset_name_template label_template "
     "zip_name_template member_template"),
    ("resolver_params(github_release).per_board_zip", "source(github_release).per_board_zip",
     "boards zip_template app_member_template offsets support_member_templates console_image"),
    ("resolver_params(pinned_release).assets[]", "source(pinned_release).assets[]",
     "name source chip label offset merged bundle sha256"),
    ("support_files(repo_tree).by_board.archive",
     "images.support_files(repo_tree).by_board.archive", "name url size digest"),
    ("default_variant", "default_variant", "strategy prefer by_chip"),
    ("control", "control", "type url ap_ssid ap_pass modes note"),
]


#: The rows whose value is written in another way in shape 2: a size as a number, the name of a file
#: as a pattern, a name in the list of the aliases, and the resolver by its new word.
WRITTEN_ANEW = {
    "id", "core_id", "resolver", "boards[].flash_size", "boards[].uf2_asset",
    "boards[].dfu_package", "support_files(repo_tree).by_board.sets[].flash_size"}


def under(place: str, name: str) -> str:
    return f"{place}.{name}" if place else name


ROWS = MOVED | {under(old, name): under(new, name)
                for old, new, names in SAME_NAMES + SAME_SHAPE for name in names.split()}


def kind_at(place: str) -> object:
    """What the annotations say stands at *place* of a file of shape 2. None: there is no such
    field. A place with no word in brackets has to be there for every kind of object."""
    kinds = [Profile]
    for name, word, item in re.findall(r"(\w+|\*)(?:\((\w+)\))?|(\[\])", place):
        inside = []
        for kind in kinds:
            if item or name == "*":
                inside.append(get_args(kind)[0 if item else 1])
                continue
            hints = get_type_hints(kind) if is_dataclass(kind) else {}
            hint = hints.get("with_" if name == "with" else name)
            if hint is None:
                return None
            inside += [kind for kind in kinds_of(hint) if kind not in (NoneType, NotFixed)]
        if word:
            inside = [backend.options_of()[word] if inside == [How] else of_that_kind(inside, word)]
        kinds = inside
    return kinds[0]


def annotation_at(place: str) -> object:
    """All that the field at *place* takes, with what ``kind_at`` leaves out of it."""
    holder, _, name = place.rpartition(".")
    return get_type_hints(kind_at(holder))["with_" if name == "with" else name]


def places_in(profile: dict) -> list[tuple[str, object]]:
    """Every key of a shipped *profile* at its place, with what it holds."""
    brackets = {"resolver_params": profile.get("resolver"),
                "support_files": (profile.get("support_files") or {}).get("source")}

    def below(value: object, place: str) -> list:
        if isinstance(value, list):
            return [(f"{place}[]", item) for item in value] + [
                found for item in value for found in below(item, f"{place}[]")]
        if not isinstance(value, dict):
            return []
        if place in ROWS and get_origin(kind_at(ROWS[place])) is Mapping:
            return [found for item in value.values() for found in below(item, f"{place}.*")]
        if place in brackets:
            place = f"{place}({brackets[place]})"
        return [(under(place, name), item) for name, item in value.items()] + [
            found for name, item in value.items() for found in below(item, under(place, name))]

    return below(profile, "")


def shipped() -> dict[Path, dict]:
    return {path: read_text(path.read_text(encoding="utf-8"), file=path)
            for path in sorted(PROFILES_DIR.glob("*.json"))}


def keys_shipped() -> set:
    return {place for profile in shipped().values() for place, _ in places_in(profile)
            if not place.endswith("[]")}


def test_every_key_of_every_shipped_file_has_a_place_to_go():
    assert keys_shipped() - set(ROWS) == set()


def test_no_row_is_for_a_key_that_no_shipped_file_holds():
    assert set(ROWS) - keys_shipped() == set()


def test_every_place_a_key_goes_to_is_a_field():
    assert {new for new in ROWS.values() if kind_at(new) is None} == set()


def test_a_place_that_is_no_field_is_found():
    assert kind_at("boards[].flash_chip.size") is None
    assert kind_at("source.api_url") is None
    assert kind_at("source(github_release).api_url") is str
    assert kind_at("flash.bsl_trigger") is None
    assert kind_at("flash(esptool).bsl_trigger") is None


def test_the_options_of_a_backend_are_held_only_by_what_is_flashed_through_it():
    def reached(row: str) -> str:
        return "".join(re.findall(r"flash\((\w+)\)", row))

    elsewhere = set()
    for path, profile in shipped().items():
        ways = [("", profile, profile["backend"])] + [
            ("boards[]", board, board.get("backend") or profile["backend"])
            for board in profile.get("boards", [])]
        elsewhere |= {(path.stem, under(place, name)) for place, holder, way in ways
                      for name in holder if reached(ROWS[under(place, name)]) not in ("", way)}

    assert elsewhere == set()


def test_every_value_that_goes_over_as_it_stands_is_read_from_every_shipped_file():
    def has_rows_below(old: str) -> bool:
        return any(row.startswith((f"{old}.", f"{old}(", f"{old}[")) for row in ROWS)

    # An object with rows below it is written anew too, and its values are read by those rows.
    takes = {old: annotation_at(new) for old, new in ROWS.items()
             if old not in WRITTEN_ANEW and not has_rows_below(old)}
    refused = []
    for path, profile in shipped().items():
        for place, value in places_in(profile):
            if place in takes and value is not None:
                try:
                    read_record(takes[place], value, file=path, key=ROWS[place])
                except NotAProfile as exc:
                    refused.append(str(exc))

    assert refused == []


def test_every_object_that_keeps_its_shape_is_read_from_every_shipped_file():
    shapes = {old: kind_at(new) for old, new, _ in SAME_SHAPE}
    read_from = {old: 0 for old in shapes}
    for path, profile in shipped().items():
        for place, value in places_in(profile):
            if place in shapes:
                assert type(read_record(shapes[place], value, file=path, key=place)
                            ) is shapes[place]
                read_from[place] += 1

    assert [place for place, times in read_from.items() if not times] == []
