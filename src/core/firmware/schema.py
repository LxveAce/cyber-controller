"""The one shape of a firmware profile. A file is read into the records below, or refused with its
name, the place of the key and what is wrong with it. A record cannot be changed: what a person
asks of one flash is no part of a profile.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import MISSING, dataclass, fields, is_dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType, NoneType, UnionType
from typing import (
    Any,
    Literal,
    NamedTuple,
    NewType,
    NoReturn,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from src.core.profile_loader import not_fixed

#: The stem of the profile's file.
ProfileId = NewType("ProfileId", str)
#: A place in flash. A file writes it as ``hex()`` does, "0x10000".
Offset = NewType("Offset", int)
#: 64 small hex digits.
Sha256 = NewType("Sha256", str)
#: The digest of a file as the listing of its release gives it: "sha256:" and 64 small hex digits.
ListedDigest = NewType("ListedDigest", str)
#: A regular expression that compiles.
Pattern = NewType("Pattern", str)
#: A label for people. Nothing is refused for it.
Danger = Literal["", "lab-only", "illegal-tx"]
#: What esptool takes for the flash chip.
FlashMode = Literal["qio", "qout", "dio", "dout"]
FlashFreq = Literal["80m", "60m", "48m", "40m", "30m", "26m", "24m", "20m", "16m", "15m", "12m"]
Origin = Literal["bundled", "yours"]

_NOTHING: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class NotFixed:
    """An address, a digest or a number that is still to come: "verify:..." or "<...>"."""

    text: str


@dataclass(frozen=True, slots=True)
class FlashChip:
    """What a board declares of its flash chip."""

    size_mb: int | None = None
    mode: FlashMode | None = None
    freq: FlashFreq | None = None


@dataclass(frozen=True, slots=True)
class PartitionAt:
    offset: Offset


@dataclass(frozen=True, slots=True)
class Hardware:
    """What a page shows of a board."""

    board_id: str = ""
    device: str = ""
    has_display: bool | None = None
    display_type: str = ""
    has_keyboard: bool | None = None
    dual_band: bool | None = None
    external_modules: tuple[str, ...] = ()
    arming_pin: int | None = None
    arming_grove: str = ""
    lora_frequency: str = ""
    factory_bin: str = ""
    partitions: Mapping[str, PartitionAt] = _NOTHING


@dataclass(frozen=True, slots=True)
class How:
    """A way of flashing: the backend, "with" in a file, and that backend's own options."""

    with_: str
    options: object


@dataclass(frozen=True, slots=True)
class Board:
    name: str
    chip: str | None = None
    asset: str = ""
    variant: str = ""
    #: The name of the file of a release that is this board's. Empty: any build for its chip.
    takes: Pattern = Pattern("")
    flash_chip: FlashChip | None = None
    hardware: Hardware | None = None
    #: The board's own way, whole. None: the profile's.
    flash: How | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class AssetMatch:
    include_regex: Pattern = Pattern("")
    regex_flags: tuple[Literal["IGNORECASE"], ...] = ()
    #: The endings of a file to flash. Asked only where there is no regex. Empty: no file.
    include_suffixes: tuple[str, ...] = (".bin",)
    exclude_substrings: tuple[str, ...] = ()
    expand: Literal["", "dated_boards", "chip_zip_boards", "per_board_zip"] = ""


@dataclass(frozen=True, slots=True)
class ChipMap:
    strategy: Literal["fixed", "fragments"] = "fixed"
    chip: str = ""
    #: What a rule's fragment is looked for in: "name", or "regex_group:" and its number.
    source: str = "name"
    rules: tuple[tuple[str, str], ...] = ()
    default: str | None = None


@dataclass(frozen=True, slots=True)
class Emit:
    """How a file of a release becomes a build."""

    label_strategy: str = ""
    label_map: Mapping[str, str] = _NOTHING
    label_template: str = ""
    label_group: int | None = None
    label_suffix_rules: tuple[tuple[str, str], ...] = ()
    launcher_from_group: int | None = None
    launcher_label_suffix: str = ""
    offset: Offset | None = None
    merged: bool | None = None
    zip_member: str = ""
    zip_member_ending: str = ""
    zip_member_map: Mapping[str, str] = _NOTHING
    flash_method: str = ""


@dataclass(frozen=True, slots=True)
class ChipArchives:
    """A release with one archive for each chip, which holds a file for each of its boards."""

    zip_regex: Pattern
    boards_by_chip: Mapping[str, tuple[str, ...]]
    asset_name_template: str
    label_template: str
    zip_name_template: str
    member_template: str
    chip_group: int = 1
    version_group: int = 2
    backend: str = ""
    method: str = ""


@dataclass(frozen=True, slots=True)
class ZipBoard:
    board: str
    chip: str
    name: str


@dataclass(frozen=True, slots=True)
class ConsoleImage:
    member: str
    offset: Offset


@dataclass(frozen=True, slots=True)
class PerBoardZip:
    """A release with one archive for each board, which holds all the files of a full flash."""

    boards: tuple[ZipBoard, ...]
    zip_template: str
    app_member_template: str
    offsets: Mapping[str, Offset]
    support_member_templates: Mapping[str, str]
    console_image: ConsoleImage | None = None


@dataclass(frozen=True, slots=True)
class GithubRelease:
    kind: Literal["github_release"]
    api_url: str | NotFixed
    asset_match: AssetMatch
    chip_map: ChipMap | None = None
    emit: Emit | None = None
    #: "source_only_empty": a release with no file to flash is one of a project that publishes its
    #: source alone.
    on_error: Literal["", "source_only_empty"] = ""
    per_board_zip: PerBoardZip | None = None
    chip_zip_boards: ChipArchives | None = None
    chip_uf2_boards: ChipArchives | None = None
    #: The project is known to publish files to flash too, whatever ``on_error`` says of it.
    publishes_binaries: bool = False


@dataclass(frozen=True, slots=True)
class PinnedAsset:
    name: str
    #: The name of one of ``PinnedRelease.url_sources``.
    source: str
    chip: str
    sha256: Sha256 | NotFixed
    label: str = ""
    offset: Offset | None = None
    merged: bool | None = None
    bundle: bool = False


@dataclass(frozen=True, slots=True)
class PinnedRelease:
    kind: Literal["pinned_release"]
    url_sources: Mapping[str, str | NotFixed]
    assets: tuple[PinnedAsset, ...]
    tag: str | NotFixed = "pinned"
    verify_sha256: bool = False


@dataclass(frozen=True, slots=True)
class YourFile:
    """No release: the person hands the file."""

    kind: Literal["your_file"]


@dataclass(frozen=True, slots=True)
class NoSource:
    kind: Literal["none"]
    #: The project publishes no image that can be flashed.
    no_image: bool = False


Source = GithubRelease | PinnedRelease | YourFile | NoSource


@dataclass(frozen=True, slots=True)
class PinnedFile:
    source: str
    offset: Offset
    sha256: Sha256 | NotFixed


@dataclass(frozen=True, slots=True)
class Archive:
    name: str
    url: str
    size: int
    digest: ListedDigest


@dataclass(frozen=True, slots=True)
class BootFile:
    part: str
    offset: Offset
    size: int
    sha256: Sha256


@dataclass(frozen=True, slots=True)
class BuiltForFlash:
    """The flash that boot files were built for. All three go into their write."""

    size_mb: int
    mode: FlashMode
    freq: FlashFreq


@dataclass(frozen=True, slots=True)
class BootSet:
    """The files that some boards of one chip start from."""

    boards: tuple[str, ...]
    chip: str
    flash_chip: BuiltForFlash
    files: tuple[BootFile, ...]


@dataclass(frozen=True, slots=True)
class BootsByBoard:
    release: str
    #: The name of a file inside the archive, with ``{board}`` and ``{part}``.
    member: str
    archive: Archive
    sets: tuple[BootSet, ...]


@dataclass(frozen=True, slots=True)
class TreeBoot:
    """Boot files that lie in the firmware's own repository."""

    kind: Literal["repo_tree"]
    raw_base: str
    bootloader_path: str
    partitions_path: str
    partitions_offset: Offset
    branches: tuple[str, ...] = ("main", "master")
    #: None: the files are the same for every chip. A chip that is not in it has none.
    support_dir_by_chip: Mapping[str, str] | None = None
    include_boot_app0: bool = False
    boot_app0_path: str = ""
    boot_app0_offset: Offset | None = None
    bootloader_offset_rule: str = ""
    by_board: BootsByBoard | None = None


@dataclass(frozen=True, slots=True)
class PinnedBoot:
    """Boot files that are fetched as the assets of a pinned release are."""

    kind: Literal["pinned"]
    pinned_files: Mapping[str, PinnedFile]
    include_boot_app0: bool = False
    verify_sha256: bool = False


@dataclass(frozen=True, slots=True)
class Images:
    """What the firmware's file is, where it goes and what goes with it."""

    model: Literal["merged-single-bin", "multi-file-offsets", "intel_hex", "nrf_dfu_zip",
                   "raw_hex_to_dfu_pkg"]
    app_offset: Offset | NotFixed | None = None
    variants_for_chip: Literal["by_chip", "all", "by_chip_else_all"] = "by_chip"
    support_files: TreeBoot | PinnedBoot | None = None
    #: By the release's tag.
    firmware_sha256: Mapping[str, Sha256] = _NOTHING


@dataclass(frozen=True, slots=True)
class DefaultVariant:
    strategy: Literal["first", "prefer_fragment", "prefer_non_launcher"] = "first"
    prefer: tuple[str, ...] = ()
    by_chip: Mapping[str, str] = _NOTHING


@dataclass(frozen=True, slots=True)
class Control:
    """How a person reaches the firmware once it runs. It is shown and is no part of a flash."""

    type: str
    url: str = ""
    ap_ssid: str = ""
    ap_pass: str = ""
    modes: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class Notes:
    """Words for people."""

    label: str = ""
    description: str = ""
    note: str = ""
    repo: str = ""
    links: Mapping[str, str] = _NOTHING


@dataclass(frozen=True, slots=True)
class Profile:
    id: ProfileId
    name: str
    flash: How
    source: Source
    #: Whose the file is. The caller says it, and never the file.
    origin: Origin
    #: The other names the profile is known by.
    aliases: tuple[str, ...] = ()
    danger: Danger = ""
    chip: str = ""
    boards: tuple[Board, ...] = ()
    images: Images | None = None
    default_variant: DefaultVariant | None = None
    control: Control | None = None
    protocol: str = ""
    #: The speed of the serial monitor, which is not the speed of a flash.
    default_baud: int | NotFixed | None = None
    supports_suicide: bool = False
    notes: Notes | None = None

    def how_for(self, board: Board | None) -> How:
        """The way *board* is flashed: its own where it has one, with nothing of the profile's."""
        return self.flash if board is None or board.flash is None else board.flash


class NotAProfile(ValueError):
    """Why *file* is no profile. *key* is the place in it, as ``boards[2].flash.bsl_trigger``, and
    empty for the file as a whole. *problem* never repeats a value of the file, which can hold the
    password of an access point."""

    def __init__(self, file: Path, key: str, problem: str) -> None:
        super().__init__(file, key, problem)
        self.file = file
        self.key = key
        self.problem = problem

    def __str__(self) -> str:
        return ": ".join(part for part in (self.file.name, self.key, self.problem) if part)


def read_text(text: str, *, file: Path) -> dict[str, Any]:
    """The object that *text* holds as JSON. A key written twice in one object is refused here,
    since the object that is read keeps the last of the two and no trace of the first."""
    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for name, value in pairs:
            if name in found:
                name.encode("utf-8")  # A duplicate is reported before the object is complete.
                raise NotAProfile(file, _under("", name), "is written twice in one object")
            found[name] = value
        return found

    def no_number(word: str) -> NoReturn:
        raise ValueError(word)  # Python reads NaN and Infinity, and JSON has neither

    try:
        data = json.loads(text, object_pairs_hook=once, parse_constant=no_number)
        if r"\u" in text:  # Even UTF-8 input can escape an unpaired surrogate.
            json.dumps(data, ensure_ascii=False).encode("utf-8")
    except NotAProfile:
        raise
    except UnicodeEncodeError:
        problem = "holds half of a letter, which UTF-8 cannot say"
    except json.JSONDecodeError as exc:
        problem = f"is not JSON from line {exc.lineno}, column {exc.colno}"
    except (ValueError, RecursionError):  # or a number of thousands of digits, or as many brackets
        problem = "is not JSON that can be read"
    else:
        if isinstance(data, dict):
            return data
        problem = "has to be a JSON object"
    raise NotAProfile(file, "", problem)


def read_record[T](shape: type[T], data: object, *, file: Path, key: str) -> T:
    """*data*, which stands at *key* of *file*, as the record *shape*, by the record's own fields
    and their annotations. What holds a ``flash`` is read by ``parse``."""
    return _Reader(file, None).value(shape, data, key)


def parse(data: Mapping[str, object], *, file: Path, origin: Origin,
          options_of: Mapping[str, type], name_of: Callable[[str], str] = str) -> Profile:
    """The profile in *data*, the object of a *file* of shape 2. *options_of* gives the record that
    a ``flash`` is read into, by the name of its backend. Format user keys before joining
    them to their paths so a file called "boot.offset" can be told from the offset of "boot"."""
    reader = _Reader(file, options_of, name_of)
    reader.expect(isinstance(data, Mapping), "", _AN_OBJECT)
    reader.expect("shape" in data, "shape", _MISSING)
    reader.expect(type(data["shape"]) is int and data["shape"] == 2, "shape", "has to be 2")
    rest = {name: value for name, value in data.items() if name != "shape"}
    profile = reader.record(Profile, rest, "", origin=origin)
    reader.expect(profile.id == file.stem, "id", "has to be the file's name without its ending")
    return profile


_MISSING = "is missing"
_AN_OBJECT = "has to be an object"
#: What a value has to be, by the type it is read as.
_PLAIN = {str: "has to be text", int: "has to be a whole number", bool: "has to be true or false"}
_PLACE = re.compile(r"0x(?:0|[1-9a-f][0-9a-f]*)")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_LISTED = re.compile(r"sha256:[0-9a-f]{64}")


class _Field(NamedTuple):
    kind: Any
    needed: bool


@cache
def _fields_of(shape: type) -> Mapping[str, _Field]:
    kinds = get_type_hints(shape)
    return {field.name: _Field(kinds[field.name],
                               field.default is MISSING and field.default_factory is MISSING)
            for field in fields(shape)}


def _under(key: str, name: str) -> str:
    name = name or '""'  # an empty key stands for the whole file
    return f"{key}.{name}" if key else name


def _one_of(words: Iterable[str]) -> str:
    return f"has to be one of: {', '.join(map(json.dumps, words))}"


def _pattern(text: str, file: Path, key: str, flags: int = 0) -> re.Pattern[str]:
    try:
        return re.compile(text, flags)
    except (re.error, ValueError, OverflowError, RecursionError):
        raise NotAProfile(file, key, "has to be a regular expression that compiles") from None


class _Reader:
    """Reads the values of one file by the annotations of the fields they are for."""

    def __init__(self, file: Path, options_of: Mapping[str, type] | None,
                 name_of: Callable[[str], str] = str) -> None:
        self.file = file
        self.options_of = options_of
        self.name_of = name_of

    def refuse(self, key: str, problem: str) -> NoReturn:
        # A cause would carry the file's words into a traceback, as the message of `re.error` does.
        raise NotAProfile(self.file, key, problem) from None

    def expect(self, right: bool, key: str, problem: str) -> None:
        if not right:
            self.refuse(key, problem)

    def record(self, shape: type, data: Any, key: str, **given: Any) -> Any:
        """*data* as a *shape*. A field in *given* is the caller's, and no key of the file."""
        self.expect(isinstance(data, Mapping), key, _AN_OBJECT)
        known = {name: field for name, field in _fields_of(shape).items() if name not in given}
        for name in data:
            if name not in known:
                self.refuse(_under(key, self.name_of(name)), "is not a known key")
        for name, field in known.items():
            self.expect(name in data or not field.needed, _under(key, name), _MISSING)
        return shape(**given, **{name: self.value(known[name].kind, value, _under(key, name))
                                 for name, value in data.items()})

    def value(self, kind: Any, data: Any, key: str) -> Any:
        if kind is How:
            return self.how(data, key)
        if is_dataclass(kind):
            return self.record(kind, data, key)
        if isinstance(kind, NewType):
            return self.named(kind, data, key)
        origin, inside = get_origin(kind), get_args(kind)
        if origin in (Union, UnionType):
            return self.any_of(inside, data, key)
        if origin is Literal:
            self.expect(data in inside, key, _one_of(inside))
            return data
        if origin is Mapping:
            self.expect(isinstance(data, Mapping), key, _AN_OBJECT)
            return MappingProxyType({name: self.value(inside[1], item, _under(key, self.name_of(name)))
                                     for name, item in data.items()})
        if origin is tuple:
            self.expect(isinstance(data, list), key, "has to be a list")
            each = inside[:1] * len(data) if inside[1:] == (...,) else inside
            self.expect(len(data) == len(each), key, f"has to be a list of {len(each)}")
            return tuple(self.value(item_kind, item, f"{key}[{index}]")
                         for index, (item_kind, item) in enumerate(zip(each, data)))
        # `isinstance` would take true for a whole number.
        self.expect(type(data) is kind, key, _PLAIN[kind])
        return data

    def named(self, kind: Any, data: Any, key: str) -> Any:
        text = self.value(str, data, key)
        if kind is Offset:
            self.expect(_PLACE.fullmatch(text) is not None, key,
                        'has to be a place in small hex digits, as "0x10000"')
            return int(text, 16)
        if kind is Sha256:
            self.expect(_DIGEST.fullmatch(text) is not None, key, "has to be 64 small hex digits")
        if kind is ListedDigest:
            self.expect(_LISTED.fullmatch(text) is not None, key,
                        'has to be "sha256:" and 64 small hex digits')
        if kind is Pattern:
            _pattern(text, self.file, key)
        return text

    def any_of(self, kinds: tuple[Any, ...], data: Any, key: str) -> Any:
        if data is None and NoneType in kinds:
            return None
        if NotFixed in kinds and not_fixed(data):
            return NotFixed(data)
        kinds = tuple(kind for kind in kinds if kind not in (NoneType, NotFixed))
        if len(kinds) == 1:
            return self.value(kinds[0], data, key)
        self.expect(isinstance(data, Mapping), key, _AN_OBJECT)
        place = _under(key, "kind")
        self.expect("kind" in data, place, _MISSING)
        words = [get_args(_fields_of(shape)["kind"].kind)[0] for shape in kinds]
        self.expect(data["kind"] in words, place, _one_of(words))
        return self.record(kinds[words.index(data["kind"])], data, key)

    def how(self, data: Any, key: str) -> How:
        if self.options_of is None:
            raise TypeError(f"{key} is read by parse, which is given the options of each backend")
        self.expect(isinstance(data, Mapping), key, _AN_OBJECT)
        place = _under(key, "with")
        self.expect("with" in data, place, _MISSING)
        name = data["with"]
        self.expect(name in list(self.options_of), place, _one_of(self.options_of))
        options = {word: value for word, value in data.items() if word != "with"}
        return How(name, self.record(self.options_of[name], options, key))
