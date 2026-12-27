"""Reads a firmware file of the old shape as an object of shape 2.

The code here names what moves, and only that. A key that keeps its name goes along unnamed, so a
new key of shape 2 needs no line here, and ``schema.parse`` refuses a key that is none by its name.

    py -3.12 -m src.core.firmware.convert old.json > converted/old.json

The new file keeps the name of the old one, since a firmware goes by the name of its file.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn

from src.core.firmware.schema import (
    _AN_OBJECT,
    _MISSING,
    _PLAIN,
    NotAProfile,
    Origin,
    Profile,
    _one_of,
    _pattern,
    _under,
    parse,
    read_text,
)

#: The most that is read of a file. The largest that the app brings has 13 KB.
_MOST_BYTES = 1024 * 1024
#: ``int`` raises for a number of thousands of digits, so the pattern takes a few.
_SIZE = re.compile(r"([1-9][0-9]{0,4})MB")
_UNRELATED_NAMES = ("a", "0.zip", "README.md", "checksums.txt")
_KIND_OF_RESOLVER = {"github_release": "github_release", "pinned_release": "pinned_release",
                     "local": "your_file"}
_OF_SHAPE_TWO = 'is a key of shape 2, and a file that has it has to say "shape": 2'


@dataclass(frozen=True, slots=True)
class Converted:
    """An object of shape 2, and where its values stood in the file they were read from."""

    data: dict[str, Any]
    #: A place in ``data``, and the place in the old file that it came from with all that is below
    #: it, or would have come from: a key that is missing is told by its old name. The file as a
    #: whole is one, "", so this is empty for a file of shape 2 and no other.
    stood_at: Mapping[str, str]

    def place(self, key: str) -> str:
        """Where *key*, a place in ``data``, stood in the file as it is written, or where it would
        stand if the file had it. A name with a dot or a bracket in it stands in quotes."""
        return self._original(_with_whole_names(self.data, key))

    def _original(self, key: str) -> str:
        above = _start_of(key, self.stood_at)
        return self.stood_at.get(above, "") + key[len(above):]


def _start_of(key: str, places: Iterable[str]) -> str:
    """The longest of *places* that *key* is or stands below. Empty: none."""
    return max((place for place in places if key.startswith(place)
                and key[len(place):len(place) + 1] in ("", ".", "[")), key=len, default="")


def _whole(name: str) -> str:
    """*name* as a place tells it, in quotes where it could be read as several names."""
    return json.dumps(name, ensure_ascii=False) if re.search(r"[.\[\]]", name) else name


def _with_whole_names(data: Any, key: str) -> str:
    """For an unquoted path, prefer the longest matching name at each step."""
    if isinstance(data, list):
        inside, told = {f"[{index}]": item for index, item in enumerate(data)}, str
    else:
        inside, told = data if isinstance(data, dict) else {}, _whole
    if not (step := _start_of(key, inside)):
        return key
    below = key[len(step):]
    dot = "." if below.startswith(".") else ""
    return told(step) + dot + _with_whole_names(inside[step], below[len(dot):])


def _inside(data: Any, *names: str) -> Any:
    """What stands under *names* in *data*. None: one of them is not there."""
    for name in names:
        data = data.get(name) if isinstance(data, dict) else None
    return data


def to_shape_two(data: Mapping[str, Any], *, file: Path) -> Converted:
    """*data*, the object of a *file* of either shape, as one of shape 2. A value of a wrong type
    goes to its new place, where ``schema.parse`` refuses it. Only what has to be written anew and
    cannot be is refused here."""
    try:
        holds = copy.deepcopy(dict(data))
        if "shape" in holds:
            return Converted(holds, MappingProxyType({}))
        old = _OldFile(file)
        return Converted(old.profile(holds), MappingProxyType(old.stood_at))
    except RecursionError:  # `own_way` copies too, and is called deeper than the copy above
        raise NotAProfile(file, "", "has too many objects inside one another") from None


def read(file: Path) -> Converted:
    """What *file* holds, as an object of shape 2."""
    try:
        with open(file, "rb") as stream:
            raw = stream.read(_MOST_BYTES + 1)
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
        raise NotAProfile(file, "", f"cannot be read: {why}") from exc
    if len(raw) > _MOST_BYTES:
        raise NotAProfile(file, "", "is larger than 1 MiB")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NotAProfile(file, "", "is not UTF-8 text") from None
    return to_shape_two(read_text(text, file=file), file=file)


def profile_of(found: Converted, *, file: Path, origin: Origin,
               options_of: Mapping[str, type]) -> Profile:
    """``schema.parse`` of what was *found* in *file*. A refusal names the place in the file as it
    is written."""
    try:
        return parse(found.data, file=file, origin=origin, options_of=options_of, name_of=_whole)
    except NotAProfile as exc:
        raise NotAProfile(file, found._original(exc.key), exc.problem) from None


def as_text(data: Mapping[str, Any]) -> str:
    """*data* as a file holds it, in the order it has."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


@dataclass(slots=True)
class _Object:
    """An object that is taken apart or put together, and its place."""

    at: str
    holds: dict[str, Any]


class _OldFile:
    """Takes the objects of one old file apart, and writes down where each value stood as it is
    moved. It changes the objects that it is given.

    Some empty values say one thing in the old shape and another in shape 2: a package that needs
    nothing is no package in the one, and one with the usual settings in the other. They are refused
    where they stand, or the file would change what it means and nobody would be told."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.stood_at = {"": ""}

    def refuse(self, place: str, problem: str) -> NoReturn:
        raise NotAProfile(self.file, place, problem)

    def expect(self, right: bool, place: str, problem: str) -> None:
        if not right:
            self.refuse(place, problem)

    def move(self, old: _Object, name: str, new: _Object, to: str = "",
             write: Callable[[Any, str], Any] | None = None) -> None:
        """The value of *name* goes from *old* to *new*, under the name *to* where it has another
        one there, and as *write* makes it from the value and its old place. The place of a name
        that is not there is written down too, where no other value has come to the new one."""
        place, goes_to = _under(old.at, name), _under(new.at, to or name)
        if name not in old.holds:
            self.stood_at.setdefault(goes_to, place)
            return
        value = old.holds.pop(name)
        new.holds[to or name] = write(value, place) if write else value
        self.stood_at[goes_to] = place

    def expect_named(self, holds: Any, name: str, place: str, what: str) -> None:
        """An empty text under a chip in the object *name* of *holds* is no name of a *what*."""
        by_chip = _inside(holds, name)
        for chip, its in by_chip.items() if isinstance(by_chip, dict) else ():
            self.expect(its != "", _under(f"{place}.{name}", _whole(chip)),
                        f"is empty. Name the {what}, or leave the chip out.")

    def expect_looked_for(self, parts: Any, place: str) -> None:
        """Each of *parts* is a part of a file's name, and stands at *place*, with its number."""
        for index, part in enumerate(parts if isinstance(parts, list) else ()):
            self.expect(part != "", place.format(index), "is empty, and every file name has that "
                        "in it. Say what to look for, or leave the entry out.")

    def leave_out_null(self, old: _Object, *names: str) -> None:
        for name in names:
            if name in old.holds and old.holds[name] is None:
                del old.holds[name]

    def profile(self, holds: dict[str, Any]) -> dict[str, Any]:
        for name in ("flash", "source", "images", "notes", "aliases"):
            self.expect(name not in holds, name, _OF_SHAPE_TWO)
        old, stem = _Object("", holds), self.file.stem
        self.expect(holds.get("name") != "", "name",
                    "is empty. Give the firmware a name, or leave the key out.")
        speed = holds.get("default_baud")
        self.expect(type(speed) is not int or speed != 0, "default_baud",
                    "is 0. Give the speed of the serial monitor, or leave the key out.")
        self.expect(holds.get("default_variant", {}) is not None, "default_variant",
                    "is null. Give a build selection rule, or leave the key out.")
        self.expect_named(holds.get("default_variant"), "by_chip", "default_variant", "build")
        self.expect_looked_for(_inside(holds, "default_variant", "prefer"),
                               "default_variant.prefer[{}]")
        self.leave_out_null(old, "protocol", "support_files", "app_offset", "repo", "nrf_dfu_tool")

        new: dict[str, Any] = {"shape": 2, "id": stem}
        if aliases := self.aliases(old, stem):
            new["aliases"] = aliases
        new["name"] = holds.pop("name", stem)
        flash = self.flash(old)
        new["flash"] = flash.holds
        images = self.images(old)  # asks for the resolver, which `source` takes away
        new["source"] = self.source(old)
        if "boards" in holds:
            new["boards"] = self.boards(holds.pop("boards"), flash)
        if images:
            new["images"] = images
        notes = self.notes(old)
        new |= holds
        if notes:
            new["notes"] = notes
        return new

    def aliases(self, old: _Object, stem: str) -> list[str]:
        aliases: list[str] = []
        for name in ("id", "core_id"):
            if name not in old.holds:
                continue
            known_as = old.holds.pop(name)
            self.expect(isinstance(known_as, str), name, _PLAIN[str])
            if known_as != stem and known_as not in aliases:
                self.stood_at[f"aliases[{len(aliases)}]"] = name
                aliases.append(known_as)
        return aliases

    def flash(self, old: _Object) -> _Object:
        flash = _Object("flash", {"with": "esptool"})
        self.move(old, "backend", flash, "with")
        self.move(old, "flash_mode", flash, "mode")
        self.move(old, "flash_freq_by_chip", flash, "freq_by_chip")
        self.move(old, "bsl_trigger", flash)
        self.move(old, "nrf_dfu_tool", flash, "tool")
        self.move(old, "nrf_dfu_transport", flash, "transport")
        self.move(old, "nrf_dfu_baud", flash, "baud")
        self.move(old, "nrf_dfu_flow_control", flash, "flow_control")
        self.expect(old.holds.get("nrf_dfu_pkg_generate") != {}, "nrf_dfu_pkg_generate",
                    "is empty. Say what the package needs, or leave the key out.")
        self.move(old, "nrf_dfu_pkg_generate", flash, "package")
        self.move(old, "dfu_alt", flash, "alt")
        self.move(old, "dfu_id", flash, "device")
        return flash

    def images(self, old: _Object) -> dict[str, Any]:
        images = _Object("images", {})
        if "resolver" in old.holds:  # and with no model the app takes it for one of several files
            images.holds["model"] = "multi-file-offsets"
        self.move(old, "image_model", images, "model")
        self.move(old, "app_offset", images)
        self.move(old, "variants_for_chip", images)
        self.move(old, "firmware_sha256", images)
        self.move(old, "support_files", images, write=self.boot_files)
        return images.holds

    def boot_files(self, holds: Any, place: str) -> Any:
        if not isinstance(holds, dict):
            return holds
        self.expect("kind" not in holds, f"{place}.kind", _OF_SHAPE_TWO)
        self.expect_named(holds, "support_dir_by_chip", place, "folder")
        boot = _Object("images.support_files", {})
        self.move(_Object(place, holds), "source", boot, "kind")
        by_board = holds.get("by_board")
        if isinstance(by_board, dict) and isinstance(by_board.get("sets"), list):
            for index, one in enumerate(by_board["sets"]):
                self.boot_set(one, f"{place}.by_board.sets[{index}]")
        return boot.holds | holds

    def boot_set(self, holds: Any, place: str) -> None:
        if isinstance(holds, dict):
            self.expect("flash_chip" not in holds, f"{place}.flash_chip", _OF_SHAPE_TWO)
            self.flash_chip(_Object(place, holds), _Object(f"images.{place}", holds))

    def flash_chip(self, old: _Object, new: _Object) -> None:
        chip = _Object(f"{new.at}.flash_chip", {})
        self.move(old, "flash_size", chip, "size_mb", self.size)
        self.move(old, "flash_mode", chip, "mode")
        self.move(old, "flash_freq", chip, "freq")
        if chip.holds:
            new.holds["flash_chip"] = chip.holds
        else:  # a boot set needs all three, and the first of them is told
            self.stood_at[chip.at] = _under(old.at, "flash_size")

    def size(self, text: Any, place: str) -> int | None:
        if text is None:
            return None
        found = _SIZE.fullmatch(text) if isinstance(text, str) else None
        if found is None:
            self.refuse(place, 'has to be a size as "8MB"')
        return int(found[1])

    def source(self, old: _Object) -> dict[str, Any]:
        source = _Object("source", {"kind": "none"})
        self.move(old, "resolver", source, "kind", self.kind)
        self.stood_at["source"] = "resolver_params"
        if "resolver_params" not in old.holds:
            return source.holds
        holds = old.holds.pop("resolver_params")
        self.expect(isinstance(holds, dict), "resolver_params", _AN_OBJECT)
        self.expect("kind" not in holds, "resolver_params.kind", _OF_SHAPE_TWO)
        self.expect(not holds or source.holds["kind"] != "none", "resolver", _MISSING)
        if source.holds["kind"] == "github_release":
            self.rules(holds)
        source.holds |= holds
        family = source.holds.get("chip_uf2_boards")
        if isinstance(family, dict) and "emit" in family:
            self.emit(_Object("source.chip_uf2_boards", family))
        return source.holds

    def rules(self, release: dict[str, Any]) -> None:
        """A rule that names nothing fits every file of a release, a text or a list of digests as
        well as a build, and no rule at all gives every build one chip."""
        archives = "^firmware-(esp32|esp32s3)-(.+)[.]zip$"
        for holder, name, example in (("asset_match", "include_regex", "^app-.+[.]bin$"),
                                      ("chip_zip_boards", "zip_regex", archives),
                                      ("chip_uf2_boards", "zip_regex", archives)):
            pattern = _inside(release, holder, name)
            if not isinstance(pattern, str):
                continue
            place = f"resolver_params.{holder}.{name}"
            flags = _inside(release, holder, "regex_flags") if holder == "asset_match" else None
            ignore_case = isinstance(flags, list) and "IGNORECASE" in flags
            rule = _pattern(pattern, self.file, place, re.IGNORECASE if ignore_case else 0)
            self.expect(not rule.match("") and not all(map(rule.match, _UNRELATED_NAMES)),
                        place, "names no part of a file name. Say "
                        f'which files of the release it takes, as "{example}".')

        match, place = release.get("asset_match"), "resolver_params.asset_match"
        for name in ("include_suffixes", "exclude_substrings"):
            self.expect_looked_for(_inside(match, name), f"{place}.{name}[{{}}]")
        # A list of no endings takes no file, so that one may be empty.
        nothing = {"expand": "", "exclude_substrings": []}
        says_something = not isinstance(match, dict) or any(
            name != "regex_flags" and (name not in nothing or said != nothing[name])
            for name, said in match.items())
        self.expect(says_something, place, ("names no file" if match else "is empty") + ". Say "
                    'which files of the release it takes, as {"include_suffixes": [".bin"]}.')

        for name in ("chip_map", "emit"):
            self.expect(release.get(name, {}) is not None, f"resolver_params.{name}",
                        "is null. Give an object, or leave the key out.")
        chip_map, place = release.get("chip_map"), "resolver_params.chip_map"
        if not isinstance(chip_map, dict):
            return
        # Left out it is "esp32", and shape 2 holds None for both.
        self.expect(chip_map.get("default", "") is not None,
                    f"{place}.default", "is empty. Name the chip to use when no rule fits, or "
                    "leave the key out for esp32.")
        if chip_map.get("strategy", "fixed") == "fixed":
            if "rules" in chip_map and "chip" not in chip_map:
                self.expect("strategy" in chip_map, f"{place}.strategy", _MISSING)
            self.expect("chip" in chip_map, f"{place}.chip", _MISSING)
            self.expect(chip_map["chip"] != "", f"{place}.chip",
                        "is empty. Name the chip for these builds.")
        elif chip_map.get("strategy") == "fragments":
            self.expect("rules" in chip_map, f"{place}.rules", _MISSING)
            self.expect(chip_map["rules"] != [], f"{place}.rules", "is empty, and so every build "
                        'is for one chip. Give a rule, as ["s3", "esp32s3"], or make the '
                        'chip_map {"strategy": "fixed", "chip": "esp32"}.')
        rules = chip_map.get("rules")
        self.expect_looked_for([rule[0] if isinstance(rule, list) and rule else None
                                for rule in (rules if isinstance(rules, list) else ())],
                               f"{place}.rules[{{}}][0]")

    def kind(self, resolver: Any, place: str) -> str:
        # A list cannot be looked up in a dict.
        self.expect(resolver in list(_KIND_OF_RESOLVER), place, _one_of(_KIND_OF_RESOLVER))
        return _KIND_OF_RESOLVER[resolver]

    def emit(self, family: _Object) -> None:
        old = _Object("resolver_params.chip_uf2_boards.emit", family.holds.pop("emit"))
        self.expect(isinstance(old.holds, dict), old.at, _AN_OBJECT)
        for name in list(old.holds):
            place = _under(old.at, _whole(name))
            self.expect(name not in family.holds, place, 'stands in "chip_uf2_boards" too')
            # In the old shape the others count in "chip_uf2_boards" itself, and not in here.
            self.expect(name == "method", place, "is not a known key")
            self.move(old, name, family)

    def notes(self, old: _Object) -> dict[str, Any]:
        notes = _Object("notes", {})
        self.move(old, "label", notes)
        self.move(old, "description", notes)
        self.move(old, "note", notes)
        self.move(old, "repo", notes)
        self.move(old, "firmware_urls", notes, "links")
        return notes.holds

    def boards(self, boards: Any, flash: _Object) -> Any:
        if not isinstance(boards, list):
            return boards
        return [self.board(board, f"boards[{index}]", flash) if isinstance(board, dict) else board
                for index, board in enumerate(boards)]

    def board(self, holds: dict[str, Any], place: str, flash: _Object) -> dict[str, Any]:
        self.expect(not {"uf2_asset", "dfu_package"} <= holds.keys(), f"{place}.dfu_package",
                    'stands beside "uf2_asset", and a board takes one file')
        old, new = _Object(place, holds), _Object(place, {})
        self.leave_out_null(old, "chip", "arming_pin")
        self.expect(holds.get("chip") != "", f"{place}.chip",
                    "is empty. Name the chip, or leave the key out.")
        for name in ("name", "chip", "asset", "variant", "note"):
            if name in holds:
                new.holds[name] = holds.pop(name)
        self.move(old, "uf2_asset", new, "takes", self.this_name_alone)
        self.move(old, "dfu_package", new, "takes", self.this_name_alone)
        self.flash_chip(old, new)
        own_way = self.own_way(old, flash)
        if holds:
            new.holds["hardware"] = holds
            self.stood_at[f"{place}.hardware"] = place
        if own_way:
            new.holds["flash"] = own_way
        return new.holds

    def this_name_alone(self, name: Any, place: str) -> str:
        self.expect(isinstance(name, str), place, _PLAIN[str])
        self.expect(name != "", place, "is empty. Name the file, or leave the key out if any build "
                                       "fits this board.")
        return re.escape(name)

    def own_way(self, old: _Object, flash: _Object) -> dict[str, Any]:
        """How a board is flashed that says something of it itself. Empty for the others."""
        way = _Object(f"{old.at}.flash", {})
        if old.holds.keys().isdisjoint(("backend", "bsl_trigger")):
            return way.holds
        if old.holds.get("backend", flash.holds["with"]) == flash.holds["with"]:
            # `Profile.how_for` gives a board's own way with nothing of the profile's.
            for name, value in flash.holds.items():
                way.holds[name] = copy.deepcopy(value)
                self.stood_at[_under(way.at, name)] = self.stood_at[_under(flash.at, name)]
        self.move(old, "backend", way, "with")
        self.move(old, "bsl_trigger", way)
        return way.holds


def main(argv: Sequence[str]) -> int:
    """Prints the one file it is given as shape 2, and writes no file."""
    from src.core.firmware.backend import options_of

    parser = argparse.ArgumentParser(
        prog="py -3.12 -m src.core.firmware.convert",
        description="Print a firmware file of the old shape as one of shape 2.")
    parser.add_argument("file", type=Path, help="the .json file of the firmware")
    file = parser.parse_args(argv).file
    try:
        found = read(file)
        profile_of(found, file=file, origin="yours", options_of=options_of())
    except NotAProfile as exc:
        print(exc, file=sys.stderr)
        return 2
    out = sys.stdout.buffer  # its text layer ends a line with two signs on Windows
    out.write(as_text(found.data).encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
