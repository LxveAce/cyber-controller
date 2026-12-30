"""The builds of a firmware's release, and the way a build that is asked for is flashed.

Both are read from the firmware's profile and from the files of the release as GitHub lists them.
Nothing is opened, asked or started here.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from src.core import downloads
from src.core.firmware.schema import (
    Board,
    ChipArchives,
    ChipMap,
    Emit,
    GithubRelease,
    NotFixed,
    PerBoardZip,
    PinnedRelease,
    Profile,
    Sha256,
)
from src.core.flash_core import _DATED_BUILD, _bootloader_offset
from src.core.profile_loader import NOT_FIXED


@dataclass(frozen=True, slots=True)
class Build:
    """One file that can be written, as its release lists it or as it was found on this
    computer."""

    name: str
    #: Empty where its release and its profile do not tell it.
    chip: str = ""
    label: str = ""
    url: str = ""
    #: The tag it is of. A kept copy has its own, which the newest release need not have.
    release: str = ""
    #: The board it is for, by the word its name has for it.
    board: str = ""
    #: How it is flashed, where that is not its profile's way.
    backend: str = ""
    offset: int | None = None
    #: Of what lies at ``url``: the file, or the archive that ``member`` is in.
    size: int | None = None
    digest: str = ""
    updated_at: str = ""
    pin: Sha256 | None = None
    member: str = ""
    #: The files beside it in the archive that the board starts from, each with its place.
    support_members: tuple[tuple[str, int], ...] = ()
    older_builds: int = 0
    #: A sentence on what could not be checked of it. The person is asked before it is written.
    not_checked: str = ""


@dataclass(frozen=True, slots=True)
class Release:
    builds: tuple[Build, ...] = ()
    #: Whole sentences on why there is no list of builds.
    not_asked: str = ""


#: What an ESP32 is where neither a name nor its profile says which.
_UNSAID = "esp32"
#: The pieces of a name that say its chip. "esp32" alone is none of them: projects are called by
#: it, and their builds for an ESP32-S3 too.
_CHIP_WORDS = {word: f"esp32{family}"
               for family in ("s2", "s3", "s31", "c2", "c3", "c5", "c6", "c61", "h2", "p4")
               for word in (family, f"esp32{family}")}


def builds(profile: Profile, tag: str = "",
           listed: Sequence[Mapping[str, object]] = ()) -> Release:
    """The builds of the release *tag* of *profile*, whose files GitHub gave as the rows *listed*.
    A firmware that pins its files needs neither."""
    source = profile.source
    if isinstance(source, PinnedRelease):
        return _pinned(source)
    if not isinstance(source, GithubRelease):
        return Release()
    if isinstance(source.api_url, NotFixed):
        return Release(not_asked=NOT_FIXED)
    files = [_listed(row, tag) for row in listed]
    own = _of_boards_with_their_own_way(profile, files)
    names = {build.name for build in own}
    files = [file for file in files if file.name not in names]
    match source.asset_match.expand:
        case "chip_zip_boards":
            found = [*_of_chip_archives(source.chip_zip_boards, files, offset=0),
                     *_of_chip_archives(source.chip_uf2_boards, files, backend="uf2")]
        case "per_board_zip":
            found = _of_board_archives(source.per_board_zip, files)
        case "dated_boards":
            found = _newest_of_each_board(profile.boards, _matched(source, files))
        case _:
            found = _matched(source, files)
    made = (*found, *own)
    pin = profile.images.firmware_sha256.get(tag) if profile.images else None
    if pin and len(made) == 1:
        # The profile has one digest for a release, so it cannot say which of several it is of.
        made = (replace(made[0], pin=pin),)
    return Release(made)


def way(profile: Profile, build: str = "") -> tuple[str, str]:
    """The backend that *profile* is flashed through where *build* is asked for, and the chip that
    decides it: the profile's own and no chip, or "uf2" and the chip where *build* names that chip
    or one of its boards that take a UF2 file."""
    source, asked_for = profile.source, build.strip().lower()
    boards = source.chip_uf2_boards if isinstance(source, GithubRelease) else None
    for chip, names in (boards.boards_by_chip if boards else {}).items():
        if asked_for == chip or any(name and stands_in(name, asked_for) for name in names):
            return "uf2", chip
    return profile.flash.with_, ""


def stands_in(word: str, name: str) -> bool:
    """Whether *word* is a whole piece of *name*, or several in a row, in any case. A piece ends
    at ``_``, ``-``, ``.`` or an end of the name, so "pico" does not stand in "pico2"."""
    return re.search(rf"(?:^|[_.-]){re.escape(word.lower())}(?:[_.-]|$)", name.lower()) is not None


def _listed(row: Mapping[str, object], tag: str) -> Build:
    """The file of *row*, with nothing yet that a profile says of it."""
    name = str(row.get("name") or "")
    return Build(name, label=name, url=str(row.get("browser_download_url") or ""), release=tag,
                 **downloads.what_a_release_lists(row))


def _of_boards_with_their_own_way(profile: Profile, files: Iterable[Build]) -> list[Build]:
    """The files that a board takes which is flashed another way than *profile*. The profile's
    rule for its files is about the others and lets none of these through."""
    boards = [board for board in profile.boards
              if board.takes and profile.how_for(board).with_ != profile.flash.with_]
    return list(dict.fromkeys(
        replace(file, chip=board.chip or "") for file in files for board in boards
        if re.fullmatch(board.takes, file.name)))


def _matched(source: GithubRelease, files: Iterable[Build]) -> Iterator[Build]:
    rule, emit = source.asset_match, source.emit or Emit()
    flags = re.IGNORECASE if "IGNORECASE" in rule.regex_flags else 0
    wanted = re.compile(rule.include_regex, flags) if rule.include_regex else None
    left_out = [word.lower() for word in rule.exclude_substrings]
    for file in files:
        name = file.name
        match = wanted.match(name) if wanted else None
        if not (match if wanted else name.endswith(rule.include_suffixes)):
            continue
        if any(word in name.lower() for word in left_out):
            continue
        build = replace(file, chip=_chip_of(source.chip_map, name, match),
                        label=_label(emit, name, match), backend=emit.flash_method,
                        offset=emit.offset)
        if not name.endswith(".zip"):
            yield build
            continue
        stem = name.removesuffix(".zip")
        if not emit.zip_member_map:
            by_ending = f"{stem}{emit.zip_member_ending}" if emit.zip_member_ending else ""
            yield replace(build, member=emit.zip_member or by_ending)
        for word, member in emit.zip_member_map.items():
            of_word = f"{stem}-{word}"
            yield replace(build, name=of_word, label=_label(emit, of_word, match), member=member)


def _chip_of(rules: ChipMap | None, name: str, match: re.Match | None) -> str:
    """The chip that the file *name* is for, or "" where its name says two."""
    if rules is None:
        return _UNSAID
    if rules.strategy == "fixed":
        return rules.chip
    if match and rules.source.startswith("regex_group:"):
        name = match.group(int(rules.source.partition(":")[2])) or ""
    name = name.lower()
    said = {_CHIP_WORDS[piece] for piece in re.split("[_.-]", name) if piece in _CHIP_WORDS}
    if said:
        return said.pop() if len(said) == 1 else ""
    return next((chip for fragment, chip in rules.rules if fragment in name),
                rules.default or _UNSAID)


def _label(emit: Emit, name: str, match: re.Match | None) -> str:
    if emit.label_strategy == "longest_substring":
        found = [fragment for fragment in emit.label_map if fragment in name]
        return emit.label_map[max(found, key=len)] if found else name
    if not emit.label_template:
        return name

    def group(number: int | None) -> str:
        return (match.group(number) or "") if match and number is not None else ""
    label = emit.label_template.format(name=name, env=group(emit.label_group))
    label += next((ending for fragment, ending in emit.label_suffix_rules
                   if fragment.upper() in name.upper()), "")
    return label + (emit.launcher_label_suffix if group(emit.launcher_from_group) else "")


def _newest_of_each_board(boards: Iterable[Board], found: Iterable[Build]) -> list[Build]:
    """Of the builds whose names have a board and a date, the newest of each board. The chip is
    the board's, and a board that the profile does not have gets none: nothing tells its chip."""
    chips = {board.asset: board.chip or "" for board in boards if board.asset}
    undated: list[Build] = []
    newest: dict[str, tuple[tuple[str, str], Build]] = {}
    for build in found:
        match = _DATED_BUILD.fullmatch(build.name)
        if not match:
            undated.append(build)
            continue
        date, board = match.groups()
        if board not in chips:
            continue
        rank = date, build.updated_at
        build = replace(build, chip=chips[board], board=board)
        if board in newest:
            best, winner = newest[board]
            older = winner.older_builds + 1
            if best >= rank:
                rank, build = best, winner
            build = replace(build, older_builds=older)
        newest[board] = rank, build
    return [*undated, *(build for _rank, build in newest.values())]


def _of_chip_archives(rule: ChipArchives | None, files: Iterable[Build],
                      **way_of_all: object) -> Iterator[Build]:
    for file in files if rule else ():
        match = re.match(rule.zip_regex, file.name)
        if not match:
            continue
        chip, version = match.group(rule.chip_group), match.group(rule.version_group)
        for board in rule.boards_by_chip.get(chip, ()):
            words = {"board": board, "chip": chip, "version": version}
            yield replace(
                file, name=rule.asset_name_template.format(**words), chip=chip, board=board,
                label=rule.label_template.format(**words),
                member=rule.member_template.format(**words), **way_of_all)


def _of_board_archives(rule: PerBoardZip, files: Iterable[Build]) -> Iterator[Build]:
    by_name = {file.name: file for file in files}
    for board in rule.boards:
        file = by_name.get(rule.zip_template.format(board=board.board))
        if file is None:
            continue
        boots = {"bootloader": int(_bootloader_offset(board.chip), 16),
                 "partitions": rule.offsets.get("partitions", 0x8000),
                 "boot_app0": rule.offsets.get("boot_app0", 0xE000)}
        beside = [(rule.support_member_templates[part].format(board=board.board), at)
                  for part, at in boots.items()]
        if rule.console_image:
            beside.append((rule.console_image.member, rule.console_image.offset))
        yield replace(
            file, chip=board.chip, label=board.name or board.board, board=board.board,
            member=rule.app_member_template.format(board=board.board),
            offset=rule.offsets.get("app", 0x10000), support_members=tuple(beside))


def _pinned(source: PinnedRelease) -> Release:
    tag = source.tag.text if isinstance(source.tag, NotFixed) else source.tag
    made = []
    for asset in source.assets:
        base = source.url_sources[asset.source]
        if isinstance(base, NotFixed) or isinstance(asset.sha256, NotFixed):
            return Release(not_asked=NOT_FIXED)
        made.append(Build(
            asset.name, asset.chip, asset.label or asset.name,
            f"{base.rstrip('/')}/{asset.name}", tag, offset=asset.offset, pin=asset.sha256))
    return Release(tuple(made))
