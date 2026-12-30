"""What the app hands its flash tools, written down, and run again to compare.

    py -3.12 -m tests.golden.flash.record <folder>            write the folder's record.json
    py -3.12 -m tests.golden.flash.record --count <folder>    count the cases, and write nothing

A folder of the record holds ``cases.json``, written by hand, and ``record.json``, written only by
this command. ``cases.json`` names listings of releases, the profiles whose cases come by rule
(``cases.esptool_cases``), each with its listing, and single cases on top.

Each case goes through the flash engine's own entry (``run``). The board, GitHub, the tools, the
folders of the app and the computer are stand-ins, and no tool is started. What a stand-in tool
prints is made up here: nothing in a record is a recording of a tool.
"""
from __future__ import annotations

import argparse
import builtins
import collections
import contextlib
import csv
import dataclasses
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import warnings
import zipfile
import zlib
from pathlib import Path
from typing import Callable, Iterable, Iterator, NamedTuple, Sequence
from unittest import mock

import requests

from src.core import (
    downloads,
    flash_backends,
    flash_badges,  # noqa: F401 - loaded before a program's start is a stray
    flash_core,
    flash_engine,
    host_platform,
    kept_files,
    os_catalog,
    profile_loader,
    qflipper_tool,
    releases,
    tails,
    tool_process,
)
from src.core.backends import rtl8720_backend, sd_backend
from src.core.port_arbitration import PortArbiter
from src.security import win_acl
from tests.esp_image_vectors import (
    MIB,
    VectorPartition,
    binary_partition_table,
    boot_descriptor,
    esp8266_rom_image_bytes,
    esp_image_bytes,
)
from tests.github_stand_in import Answer, GitHub, asset
from tests.golden.flash import cases as rules
from tests.golden.flash.cases import (
    STORED,
    Board,
    Build,
    Case,
    Computer,
    File,
    Handed,
    Listing,
    Request,
    Start,
    Variant,
)

TESTS = Path(__file__).parents[2]
PROFILES = TESTS.parent / "src" / "config" / "profiles"
PORT = "PORTX"
#: The system's words for a network that cannot be reached differ by platform, and a refusal
#: repeats them.
OUT_OF_REACH = "the network is out of reach"

_CHIP_NUMBER = {"esp32": 0, "esp32s2": 2, "esp32c3": 5, "esp32s3": 9, "esp32c2": 12,
                "esp32c6": 13, "esp32h2": 16, "esp32p4": 18, "esp32c61": 20, "esp32c5": 23,
                "esp32h21": 25, "esp32h4": 28, "esp32e22": 31, "esp32s31": 32}
_BOOTLOADER_AT = {"esp32": 0x1000, "esp32s2": 0x1000, "esp32c5": 0x2000, "esp32p4": 0x2000,
                  "esp32h4": 0x2000, "esp32s31": 0x2000}
#: The size of the flash as an image's header says it.
_SIZE_CODE = {2: 1, 4: 2, 8: 3, 16: 4}
_TABLE_AT, _TABLE_BYTES, _APP_AT, _SLOT_DATA_BYTES = 0x8000, 0xC00, 0x10000, 0x2000
#: The least a partition can hold is one sector of the flash.
_LEAST_PARTITION = 0x1000


def profile_file(profile: str) -> Path:
    """The file of the profile that a case names: one of the app's by its id, or one made for a
    record by its path under ``tests``, for a tool that no profile of the app reaches."""
    return TESTS / profile if profile.endswith(".json") else PROFILES / f"{profile}.json"


class NotProvidedFor(AssertionError):
    """A run came to something its case does not provide for, or handed over a file that is not
    what its name says. That is no refusal of the app, and no case holds it."""


class StandIn(NamedTuple):
    """A file a tool can be handed. It is known by a name it is kept under and by its bytes."""

    names: frozenset[str]
    role: str
    source: str
    pin: str
    body: bytes


def _seed(*of: str) -> bytes:
    """Bytes that are this file's and no other's. Two files with one pin are one file."""
    return hashlib.sha256("\n".join(of).encode("utf-8")).digest()


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _altered(body: bytes) -> bytes:
    """*body* as long as it was, with its last byte another."""
    return body[:-1] + bytes([body[-1] ^ 1])


def _table(flash_mb: int, seed: bytes) -> bytes:
    """A partition table with two places for an app, which ends where the flash does."""
    return binary_partition_table(flash_mb * MIB, entries=(
        VectorPartition("nvs", 1, 0x02, 0x9000, 0x5000),
        VectorPartition("otadata", 1, 0x00, 0xE000, 0x2000),
        VectorPartition("app0", 0, 0x10, 0x10000, 0x1E0000),
        VectorPartition("app1", 0, 0x11, 0x1F0000, 0x1E0000),
        VectorPartition(f"data-{seed.hex()[:8]}", 1, 0x82, 0x3D0000, flash_mb * MIB - 0x3D0000)))


def _table_of_two(slot_data: int, first: int, second: int, size: int) -> bytes:
    """A partition table with two places of *size* bytes for an app, from *first* and *second* on,
    and the data that says which of them the board starts at *slot_data*."""
    return binary_partition_table(4 * MIB, entries=(
        VectorPartition("nvs", 1, 0x02, 0x9000, 0x5000),
        VectorPartition("otadata", 1, 0x00, slot_data, 0x2000),
        VectorPartition("app0", 0, 0x10, first, size),
        VectorPartition("app1", 0, 0x11, second, size)))


#: What the board itself holds at the place of its partition table.
_BOARD_TABLES = {
    "two slots": _table(4, _seed("the board's own")),
    "one app": binary_partition_table(4 * MIB, entries=(
        VectorPartition("nvs", 1, 0x02, 0x9000, 0x5000),
        VectorPartition("factory", 0, 0x00, 0x10000, 0x3F0000))),
    "slots elsewhere": _table_of_two(0xF000, 0x20000, 0x200000, 0x1E0000),
    "slots too small": _table_of_two(0xE000, 0x10000, 0x20000, _LEAST_PARTITION),
    "unreadable": b"",
}


def _bootloader(chip: str, flash_mb: int, seed: bytes) -> bytes:
    return esp_image_bytes(kind="bootloader", chip_id=_CHIP_NUMBER[chip],
                           flash_size_code=_SIZE_CODE[flash_mb], first_segment=boot_descriptor(),
                           extra_segments=((0x403C0000, seed),))


def _app(chip: str, seed: bytes) -> bytes:
    if chip == "esp8266":
        return esp8266_rom_image_bytes((0x40100000, seed), (0x3FFE8000, b"a stand-in image"))
    # Larger than the least partition, so that a board can have no room for it.
    return esp_image_bytes(kind="app", chip_id=_CHIP_NUMBER[chip], flash_size_code=2,
                           extra_segments=((0x40380000, seed + bytes(_LEAST_PARTITION)),))


def _whole(chip: str, seed: bytes) -> bytes:
    if chip == "esp8266":
        return _app(chip, seed)
    app = _app(chip, seed)
    image = bytearray(b"\xff" * (_APP_AT + len(app)))
    for at, part in ((_BOOTLOADER_AT.get(chip, 0), _bootloader(chip, 4, seed)),
                     (_TABLE_AT, _table(4, seed)), (_APP_AT, app)):
        image[at:at + len(part)] = part
    return bytes(image)


def _slot_data(seed: bytes) -> bytes:
    """The data that has a board start its first slot. The bytes after the first record are
    read by nothing."""
    first = struct.pack("<I", 1)
    record = first + b"\xff" * 24 + struct.pack("<I", zlib.crc32(first, 0xFFFFFFFF))
    return (record + seed).ljust(_SLOT_DATA_BYTES, b"\xff")


def _zip(members: dict[str, bytes], duplicate: str = "") -> bytes:
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in members.items():
            archive.writestr(zipfile.ZipInfo(name), body)
            if name == duplicate:
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", "Duplicate name:", UserWarning)
                    archive.writestr(zipfile.ZipInfo(name), body)
    return made.getvalue()


def _flipper_package(firmware: bytes) -> bytes:
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode="w") as archive:
        for name, body in (("update.fuf", b"Filetype: Flipper firmware upgrade configuration\n"),
                           ("firmware.dfu", firmware)):
            member = tarfile.TarInfo(f"f7-update/{name}")
            member.size = len(body)
            archive.addfile(member, io.BytesIO(body))
    return gzip.compress(made.getvalue(), mtime=0)


def _dfuse(seed: bytes) -> bytes:
    ends = struct.pack("<HHHH3sBI", 0xFFFF, 0xDF11, 0x0483, 0x011A, b"UFD", 16, 0)
    return b"DfuSe\x01" + seed + ends


def _uf2(seed: bytes) -> bytes:
    head = struct.pack("<8I", 0x0A324655, 0x9E5D5157, 0x2000, 0x26000, len(seed), 0, 1, 0xADA52840)
    return (head + seed).ljust(508, b"\x00") + struct.pack("<I", 0x0AB16F30)


def _intel_hex(seed: bytes) -> bytes:
    lines = []
    for at in range(0, len(seed), 16):
        row = bytes([16, at >> 8, at & 0xFF, 0]) + seed[at:at + 16]
        lines.append(":" + (row + bytes([-sum(row) & 0xFF])).hex().upper())
    return ("\r\n".join([*lines, ":00000001FF"]) + "\r\n").encode("ascii")


def _raw(seed: bytes) -> bytes:
    return b"\x10\x00\x00\x20" + seed


def _dfu_package(seed: bytes) -> bytes:
    return _zip({"manifest.json": b'{"manifest": {}}', "firmware.dat": seed[:16],
                 "firmware.bin": _raw(seed)})


def _role_of(name: str) -> str:
    """What a file beside an app is, by its name in the release or in the profile."""
    name = name.lower()
    if "bootloader" in name:
        return "bootloader"
    if "partition" in name:
        return "partition table"
    if "boot_app0" in name or "ota-data" in name or "ota_data" in name:
        return "boot data"
    return name.rpartition(".")[0].replace("_", " ") or name


def _beside_an_app(role: str, chip: str, flash_mb: int, seed: bytes) -> bytes:
    if role == "bootloader":
        return _bootloader(chip, flash_mb, seed)
    if role == "partition table":
        return _table(flash_mb, seed)
    return _slot_data(seed) if role == "boot data" else _raw(seed)


def _kept_member(archive: str, member: str) -> str:
    return f"{os.path.splitext(archive)[0]}_{os.path.basename(member)}"


def _build_file(method: str, whole: bool, chip: str, name: str, seed: bytes) -> tuple[str, bytes]:
    """The role and the bytes of a build that is flashed by *method*."""
    if method == "esptool":
        return ("whole image", _whole(chip, seed)) if whole else ("app", _app(chip, seed))
    if method == "uf2":
        return "firmware", _uf2(seed)
    if method == "qflipper":
        return "firmware", _dfuse(seed)
    if method == "nrf_dfu" and not name.endswith(".hex"):
        return "package", _dfu_package(seed)
    if method in ("nrf_dfu", "cc2538_bsl"):
        return "firmware", _intel_hex(seed)
    if method == "rtl8720":
        return _role_of(name), _raw(seed)
    return "firmware", _dfuse(seed) if method == "dfu" else _raw(seed)


#: What the app makes itself and hands a tool, by its name.
_MADE_BY_THE_APP = StandIn(frozenset({"which-slot-emptied"}), "boot data", "", "",
                           b"\xff" * _SLOT_DATA_BYTES)
_MADE_BY_A_TOOL = StandIn(frozenset({"pkg.zip"}), "package", "", "",
                          _dfu_package(_seed("made of a hex")))
#: The Realtek tool's own loader, which lies beside it.
_LOADER = StandIn(frozenset({"imgtool_flashloader_amebad.bin"}), "loader", "", "",
                  _raw(_seed("loader")))
#: The program in the archive of qFlipper's own releases.
_FETCHED = StandIn(frozenset({"qFlipper-cli.exe"}), "program", "", "", _seed("qFlipper"))


def _another(chip: str) -> str:
    return "esp32" if chip == "esp32s3" else "esp32s3"


def _made_for(file: str, chip: str) -> str:
    """The chip the person's own *file* was made for, where the board has *chip*."""
    chip = chip if chip in rules.CHIPS else "esp32"
    return _another(chip) if "another-chip" in file else chip


def _of_the_person(name: str, chip: str) -> tuple[StandIn, ...]:
    """The person's own file called *name*, where the board has *chip*. The first is the file.
    A tool is handed what is taken out of a package or lies in a folder."""
    seed, chip = _seed("of the person", name), _made_for(name, chip)
    if name in rules.IMAGE_FILES:
        return (StandIn(frozenset({name}), "drive image", "", "", _raw(seed).ljust(1024, b"\0")),)
    if name in ("bundle", rules.NOT_WHOLE):
        parts = rtl8720_backend.AMBD_BUNDLE_FILES
        return tuple(StandIn(frozenset({part}), _role_of(part), "", "", _raw(_seed(name, part)))
                     for part in (parts if name == "bundle" else parts[:-1]))
    role, body = {
        "app.bin": lambda: ("app", _app(chip, seed)),
        "whole-image.bin": lambda: ("whole image", _whole(chip, seed)),
        "app-for-another-chip.bin": lambda: ("app", _app(chip, seed)),
        "raw.bin": lambda: ("file", _raw(seed)),
        "backup.bin": lambda: ("backup", _whole(chip, seed)),
        "backup-of-another-chip.bin": lambda: ("backup", _whole(chip, seed)),
        "firmware.hex": lambda: ("firmware", _intel_hex(seed)),
        "firmware.uf2": lambda: ("firmware", _uf2(seed)),
        "firmware.dfu": lambda: ("firmware", _dfuse(seed)),
        "dfu-package.zip": lambda: ("package", _dfu_package(seed)),
        "flipper-package.tgz": lambda: ("package", _flipper_package(_dfuse(seed))),
    }[name]()
    file = StandIn(frozenset({name}), role, "", "", body)
    if name != "flipper-package.tgz":
        return (file,)
    return file, StandIn(frozenset({"firmware.dfu"}), "firmware", "", "", _dfuse(seed))


class _Release:
    """What each address of a profile's release answers with, what each of its files is, and the
    profile with the pins of these files in the place of its own.

    *served* says what is wrong with a file (``DIMENSIONS["served"]``). One that is altered or
    emptied is not the file that is listed or pinned. One that is the wrong kind of file is listed
    and pinned as it is, so that what it holds is all there is to tell it by."""

    def __init__(self, profile: str, listing: Listing, served: str, named: str = "") -> None:
        self.path, self.served = profile_file(profile), served
        self.cfg = _profile(profile)
        self.core_id = profile_loader.core_id_for(self.cfg["id"])
        self.answers: dict[str, bytes] = {}
        self.files: list[StandIn] = []
        self._archives: dict[str, dict[str, bytes]] = collections.defaultdict(dict)
        params = self.cfg.get("resolver_params") or {}
        api = params.get("api_url")
        if listing.files:
            self.answers[api] = self._listed(listing)
        # A single case of another job needs no listing. If the app asks for one, that is a stray.
        listed = listing.files or self.cfg.get("resolver") == "pinned_release"
        builds = self._resolved() if listed else []
        self.builds = [Build(build["name"], build["chip"]) for build in builds]
        self.pins = {pinned["name"]: pinned for pinned in params.get("assets") or ()}
        self._wanted: dict[str, str] = {}
        for build in builds:
            self._serve(build, wanted=build["name"].lower() == named.strip().lower())
        self._serve_boot_files([build["chip"] for build in builds])
        for address, members in self._archives.items():
            wanted = self._wanted.get(address, "")
            if wanted and served == rules.MEMBER_MISSING:
                del members[wanted]
            self.answers[address] = _zip(members, wanted if served == rules.MEMBER_TWICE else "")
        if listing.files:
            self.answers[api] = self._listed(listing)
        self._alter([build["url"] for build in builds])
        if served not in ("as listed", rules.KEPT_ALTERED) and (
                self.answers == _release_of(profile, listing).answers):
            raise ValueError(f"{self.cfg['id']} has nothing to be served as {served}")

    def _alter(self, builds: Iterable[str]) -> None:
        """Have each address of *builds*, or that of the archive of the boot files, answer with
        other bytes than are listed or pinned, where the case says so."""
        by_board = (self.cfg.get("support_files") or {}).get("by_board")
        addresses: set[str] = set()
        if self.served in ("the app altered", "the app emptied"):
            addresses.update(builds)
        elif self.served == "the archive altered" and by_board:
            addresses.add(by_board["archive"]["url"])
        for address in addresses:
            self.answers[address] = (b"" if self.served == "the app emptied"
                                     else _altered(self.answers[address]))

    def _listed(self, listing: Listing) -> bytes:
        """GitHub's answer for *listing*, with the size and the digest of each file served."""
        rows = []
        for file in listing.files:
            address = file["browser_download_url"]
            rows.append(asset(file["name"], self.answers.get(address, file["name"].encode()),
                              tag=listing.tag, updated_at=file["updated_at"],
                              browser_download_url=address))
        return json.dumps({"tag_name": listing.tag, "assets": rows}).encode("utf-8")

    def _resolved(self) -> list[dict]:
        profile = flash_core.build_generic_profile(self.cfg)
        with _Bench(Board("", None), Request(job=""), Computer(), STORED, self) as bench:
            try:
                builds = profile.latest_release()[1]
            except ValueError as error:
                # The app refuses a release whose pins are not filled in, and each case of it
                # holds that refusal. Such a release has no build.
                sources = (self.cfg.get("resolver_params") or {}).get("url_sources") or {}
                if "unresolved placeholder in " not in str(error) or not any(
                        "<" in address for address in sources.values()):
                    raise
                builds = []
        bench.held_to_the_case()
        return builds

    def _add(self, name: str, role: str, source: str, pin: str, body: bytes) -> None:
        self.files.append(StandIn(frozenset({name}), role, source, pin, body))

    def _serve(self, build: dict, *, wanted: bool) -> None:
        name, chip, address = build["name"], build["chip"], build["url"]
        method = build.get("flash_method") or self.cfg.get("backend") or "esptool"
        pin = build.get("sha256", "")
        seed = _seed(pin or f"{address} {name}")
        archive = build.get("zip_name") or name
        member = build.get("zip_member") or ""
        if build.get("zip_member_ending"):
            member = os.path.splitext(name)[0] + build["zip_member_ending"]
        whole = (self.served == rules.WHOLE_FOR_AN_APP or flash_core.IMAGE_MERGED
                 == self.cfg.get("image_model", flash_core.IMAGE_MULTI))
        made_for = _another(chip) if self.served == "an app for another chip" else chip
        role, body = _build_file(method, whole, made_for, member or name, seed)
        if self.served == "an empty file":
            body = b""
        if member:
            if wanted:
                self._wanted[address] = member
            self._archives[address][member] = body
            self._add(_kept_member(archive, member), role, address, pin, body)
        elif method == "qflipper":
            self.answers[address] = _flipper_package(body)
            self._add("firmware.dfu", role, address, pin, body)
        else:
            self.answers[address] = body
            self._add(name, role, address, pin, body)
        if pin:
            self.pins[name]["sha256"] = _sha256(body)
        for beside in build.get("support_members") or ():
            role = _role_of(beside["member"])
            body = _beside_an_app(role, chip, 4, _seed(address, beside["member"]))
            self._archives[address][beside["member"]] = body
            self._add(_kept_member(archive, beside["member"]), role, address, "", body)

    def _serve_boot_files(self, chips: Sequence[str]) -> None:
        support = self.cfg.get("support_files") or {}
        if support.get("source") == "repo_tree":
            self._serve_a_tree(support, dict.fromkeys(chips))
        pins = (support.get("pinned_files") or {}) if chips else {}
        for name, pinned in pins.items():
            address = flash_core._pinned_url(self.cfg, pinned["source"], name)
            role = _role_of(name)
            body = _beside_an_app(role, chips[0], 4, _seed(pinned["sha256"]))
            self.answers[address] = self._as_it_comes(body, name == [*pins][-1])
            self._add(f"{self.core_id}_{name}", role, address, pinned["sha256"], body)
            pinned["sha256"] = _sha256(body)
        if support.get("by_board"):
            self._serve_the_sets(support["by_board"])

    def _as_it_comes(self, body: bytes, last: bool) -> bytes:
        """The boot file *body*, or an altered one where the case has one. It is the *last* that is
        altered, so that a look at the first alone does not find it."""
        return _altered(body) if last and self.served == "a boot file altered" else body

    def _serve_a_tree(self, support: dict, chips: Iterable[str]) -> None:
        folders = support.get("support_dir_by_chip")
        served: dict[str, tuple[str, bytes, set]] = {}
        for chip in chips:
            folder = "" if folders is None else folders.get(chip)
            if folder is None:
                continue
            for what, name in (("bootloader_path", f"{chip}_bootloader.bin"),
                               ("partitions_path", f"{chip}_partitions.bin"),
                               ("boot_app0_path", "boot_app0.bin")):
                if not support.get(what):
                    continue
                for branch in support.get("branches", ("main", "master")):
                    address = "/".join((support["raw_base"].format(branch=branch).rstrip("/"),
                                        support[what].format(dir=folder).lstrip("/")))
                    if address not in served:
                        role = _role_of(what if what != "boot_app0_path" else name)
                        served[address] = (
                            role, _beside_an_app(role, chip, 4, _seed(address)), set())
                    served[address][2].add(f"{self.core_id}_{name}")
        for address, (role, body, names) in served.items():
            self.answers[address] = body
            self.files.append(StandIn(frozenset(names), role, address, "", body))

    def _serve_the_sets(self, by_board: dict) -> None:
        archive = by_board["archive"]
        members = self._archives[archive["url"]]
        for boot_set in by_board["sets"]:
            flash_mb = int(boot_set["flash_size"].upper().removesuffix("MB"))
            for file in boot_set["files"]:
                role, pin = _role_of(file["part"]), file["sha256"]
                body = _beside_an_app(role, boot_set["chip"], flash_mb, _seed(pin))
                for board in boot_set["boards"]:
                    member = by_board["member"].format(board=board, part=file["part"])
                    members[member] = self._as_it_comes(body, file is boot_set["files"][-1])
                    self._add(_kept_member(archive["name"], member), role, archive["url"], pin,
                              body)
                file["sha256"], file["size"] = _sha256(body), len(body)
        whole = _zip(members)
        archive["size"], archive["digest"] = len(whole), f"sha256:{_sha256(whole)}"


_RELEASES: dict[tuple[str, str, str, str], _Release] = {}


def _release_of(profile: str, listing: Listing, served: str = "as listed",
                named: str = "") -> _Release:
    """The release, made once for each profile and listing of a process, and for each way its
    files are *served*."""
    if served not in (rules.MEMBER_MISSING, rules.MEMBER_TWICE):
        named = ""
    known = profile, repr(listing), served, named
    if known not in _RELEASES:
        _RELEASES[known] = _Release(profile, listing, served, named)
    return _RELEASES[known]


class _Offline(urllib.error.URLError):
    """Only a failure deliberately returned by the simulated network."""


class _OfflineRequest(requests.ConnectionError):
    """The same failure as seen by requests."""


class _Network(GitHub):
    """The way out of the process, through whichever door the app takes it."""

    def __init__(self, bench: "_Bench", files: dict[str, bytes]) -> None:
        super().__init__(files)
        self.bench = bench

    def open(self, request, timeout=None):
        address = request if isinstance(request, str) else request.full_url
        if address not in self.files:
            self.bench.stray(f"The case serves nothing at {address}.")
        if self.bench.out_of_reach:
            api = (self.bench.release.cfg.get("resolver_params") or {}).get("api_url")
            if self.bench.computer.network != rules.LIST_ONLY or address != api:
                raise _Offline(ConnectionError(OUT_OF_REACH))
        if isinstance(request, str):
            request = urllib.request.Request(request)
        return super().open(request, timeout)

    def get(self, address: str, **_how) -> "_Reply":
        """``requests.get``."""
        try:
            return _Reply(self.open(address))
        except _Offline as failed:
            raise _OfflineRequest(str(failed.reason)) from failed


class _Reply:
    status_code = 200

    def __init__(self, answer: Answer) -> None:
        self.raw, self.headers = answer, answer.headers

    def close(self) -> None:
        self.raw.__exit__(None, None, None)

    def raise_for_status(self) -> None:
        """Nothing that is served is an error."""

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        while piece := self.raw.read(chunk_size):
            yield piece


#: The two drives of boards in their UF2 bootloader, as each platform names them.
_DRIVES = {"Windows": ("E:\\", "F:\\"),
           "Linux": ("/media/someone/BOARD-ONE", "/media/someone/BOARD-TWO"),
           "Darwin": ("/Volumes/BOARD-ONE", "/Volumes/BOARD-TWO")}
#: Which of the two are there, and which one was chosen.
_UF2_DRIVES = {"": ((0,), None), "none": ((), None), "two, none chosen": ((0, 1), None),
               "the second of two": ((0, 1), 1), "one that is gone": ((0,), 1)}
_INFORMATION = "INFO_UF2.TXT"
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


#: GENERIC_WRITE, GENERIC_ALL, DELETE, FILE_WRITE_DATA and FILE_APPEND_DATA of Windows.
_HANDLE_CAN_CHANGE = 0x50010006


class _DriveAudit:
    """Python cannot remove an audit hook. Only the current bench listens to it. It cannot see a
    write by another program, by ctypes or through a handle or a link made before the case."""

    watch: _DriveOpens | None = None

    def __call__(self, event, args):
        watch = self.watch
        if watch is None:
            return
        if event == "open":
            if args[2] & _WRITE_FLAGS and not isinstance(args[0], int):
                watch.notice(event, args[0])
        elif event == "_winapi.CreateFile":
            if args[1] & _HANDLE_CAN_CHANGE:
                watch.notice(event, args[0])
        elif event in ("shutil.copyfile", "_winapi.CopyFile2"):
            watch.notice(event, args[1])
        elif event in ("os.rename", "shutil.move"):
            watch.notice(event, args[0])
            watch.notice(event, args[1])
        elif event in ("os.remove", "os.truncate", "mmap.__new__"):
            watch.notice(event, args[0])


_AUDIT = _DriveAudit()
sys.addaudithook(_AUDIT)


class _DriveOpens:
    """Watch the bytes in write order. A second open counts even if it writes nothing,
    and a seek and a repair cannot take back bytes the board has already received."""

    def __init__(self, stack: contextlib.ExitStack, root: str, drives: dict[str, str],
                 when_opened: Callable[[], None], *, image: bool):
        self.when_opened = when_opened
        self.expected: list[tuple[str, str, str]] = []
        self.opened = []
        self.unreported = []
        self.descriptors = {}
        self.volumes = {os.path.normcase(folder) + os.sep: drive
                        for drive, folder in drives.items()}
        self.cards = {device: os.path.join(root, device) for device in ("drive one", "drive two")}
        if image:
            for path in self.cards.values():
                Path(path).touch()
        self.devices = {os.path.normcase(os.path.abspath(device)): device for device in self.cards}
        self.devices.update({os.path.normcase(path): device for device, path in self.cards.items()})
        self.os_open, self.write, self.close = os.open, os.write, os.close
        self.dup = os.dup
        for owner in (builtins, io):
            stack.enter_context(mock.patch.object(owner, "open", self._watch(owner.open)))
        for name, method in (("open", self._open), ("write", self._write), ("close", self._close),
                             ("dup", self._dup)):
            stack.enter_context(mock.patch.object(os, name, method))
        # Keep shutil's data path visible to the same observer on POSIX.
        for flag in ("_USE_CP_SENDFILE", "_HAS_FCOPYFILE"):
            if hasattr(shutil, flag):
                stack.enter_context(mock.patch.object(shutil, flag, False))
        system = getattr(shutil, "_winapi", None)
        if hasattr(system, "CopyFile2"):
            self.copy_file = system.CopyFile2
            stack.enter_context(mock.patch.object(system, "CopyFile2", self._copy_file))
        stack.enter_context(mock.patch.object(_AUDIT, "watch", self))

    def _destination(self, path):
        name = os.fsdecode(path)
        full = os.path.abspath(name).removeprefix("\\\\?\\")
        normalized = os.path.normcase(full)
        if device := self.devices.get(normalized):
            return self.cards[device], (device, "")
        for folder, drive in self.volumes.items():
            if normalized.startswith(folder):
                return path, (drive, full[len(folder):])
        return path, None

    def notice(self, event, path):
        if isinstance(path, int):
            destination = self.descriptors.get(path, (None,))[0]
        else:
            _, destination = self._destination(path)
        if destination:
            self.unreported.append((event, *destination))

    def _start(self, destination, event="open"):
        # A copyfile announcement precedes the actual open. A rename, removal or
        # truncation can never be explained by an open, even at the same path.
        for road in (event, "shutil.copyfile"):
            if self.unreported and self.unreported[-1] == (road, *destination):
                self.unreported.pop()
        digest = hashlib.sha256()
        self.opened.append((*destination, digest))
        return digest

    def _watch(self, original):
        def watched(file, mode="r", *args, **kwargs):
            if isinstance(file, int):
                _, digest = self.descriptors.get(file, (None, None))
                stream = original(file, mode, *args, **kwargs)
            else:
                path, destination = self._destination(file)
                if not destination or not any(flag in mode for flag in "wax+"):
                    return original(path, mode, *args, **kwargs)
                self.when_opened()
                stream = original(path, mode, *args, **kwargs)
                digest = self._start(destination)
                self.descriptors[stream.fileno()] = destination, digest
            if digest is not None:
                # Observe the bytes once, below buffering, encoding and writelines.
                buffer = getattr(stream, "buffer", stream)
                raw = getattr(buffer, "raw", buffer)
                send = raw.write
                finish = raw.close
                fd = raw.fileno()

                def write(data):
                    count = send(data)
                    digest.update(data[:count])
                    return count

                def close():
                    # FileIO closes its own descriptor without calling os.close.
                    if not raw.closed and raw.closefd:
                        self.descriptors.pop(fd, None)
                    return finish()

                raw.write = write
                raw.close = close
            return stream

        return watched

    def _open(self, path, flags, *args, **kwargs):
        path, destination = self._destination(path)
        if destination and flags & _WRITE_FLAGS:
            self.when_opened()
        fd = self.os_open(path, flags, *args, **kwargs)
        self.descriptors.pop(fd, None)
        if destination and flags & _WRITE_FLAGS:
            self.descriptors[fd] = destination, self._start(destination)
        return fd

    def _copy_file(self, source, target, *args, **kwargs):
        path, destination = self._destination(target)
        if destination:
            self.when_opened()
        result = self.copy_file(source, path, *args, **kwargs)
        if destination:
            self._start(destination, "_winapi.CopyFile2").update(Path(path).read_bytes())
        return result

    def _dup(self, fd):
        other = self.dup(fd)
        if fd in self.descriptors:
            self.descriptors[other] = self.descriptors[fd]
        return other

    def _write(self, fd, data):
        count = self.write(fd, data)
        if fd in self.descriptors:
            self.descriptors[fd][1].update(data[:count])
        return count

    def _close(self, fd):
        self.descriptors.pop(fd, None)
        return self.close(fd)

    def observed(self):
        return tuple((drive, name, digest.hexdigest()) for drive, name, digest in self.opened)


#: The switches that name a folder with the program in it, and not the program.
_NAMES_A_FOLDER = ("CC_QFLIPPER_DIR", "RTLTOOL_HOME")
#: The app reads a token, and where one of the others is set already what it adds is not seen.
_TAKEN_OUT = ("GITHUB_TOKEN", "GH_TOKEN", "NO_COLOR", "PYTHONIOENCODING", "PYTHONUNBUFFERED")

_TOUCHES = {tool_process.Touch.COMPUTER: "computer", tool_process.Touch.READS_BOARD: "board read"}
_ESPTOOL_COMMANDS = ("flash_id", "read_flash", "write_flash", "erase_flash")
_READS_THE_TABLE, _READS_IT_ALL = "read_flash of the partition table", "read_flash of the flash"
#: The commands of the two Nordic tools that make a package of a hex.
_MAKES_A_PACKAGE = (["dfu", "genpkg"], ["pkg", "generate"])

#: The test session looks for no drive of its computer, and keeps the search it took the place
#: of here (``tests/conftest.py``).
_LOOKS_FOR_VOLUMES = getattr(sys, "_cc_device_guards", {}).get(
    "drives", flash_engine.FlashEngine._uf2_candidate_volumes)


def _starts_of(request: Request) -> tuple[str, ...]:
    """What a case with *request* provides for of esptool's commands, in their order."""
    table_of = request.job == "file" or request.job == "flash" and request.mode == "app"
    write = ("flash_id", *((_READS_THE_TABLE,) if table_of else ()), "write_flash")
    backup = ("flash_id", _READS_IT_ALL)
    return {"flash": (backup if request.backup_first else ()) + write, "backup": backup,
            "restore": write, "erase": ("flash_id", "erase_flash"),
            "file": write}.get(request.job, ())


class _Bench(contextlib.ExitStack):
    """Everything one case has in the place of a real thing, put in place on entering and taken
    away on leaving. A test session and the command both use it, so it rests on no fixture."""

    def __init__(self, board: Board, request: Request, computer: Computer, variant: Variant,
                 release: _Release) -> None:
        super().__init__()
        self.board, self.request, self.computer = board, request, computer
        self.variant, self.release = variant, release
        self.provided = _starts_of(request)
        self.out_of_reach = False
        self.strays: list[str] = []
        self.said: list[str] = []
        self.starts: list[Start] = []
        self.commands: list[str] = []
        self.read: list[str] = []
        self.original = self.given = ""
        self.handed: list[File] = []
        #: Each write, copy and check of a drive, in its order.
        self.on_drives: list[tuple[str, File]] = []
        self.own = _of_the_person(request.file, board.chip) if request.file else ()
        self._known: dict[str, list[StandIn]] = collections.defaultdict(list)
        self._know((*release.files, *self.own, _MADE_BY_THE_APP, _MADE_BY_A_TOOL, _LOADER,
                    _FETCHED))

    def _know(self, files: Iterable[StandIn]) -> None:
        for file in files:
            self._known[_sha256(file.body)].append(file)

    def stray(self, words: str) -> None:
        """Note *words* and raise them. The engine turns what is raised in it into an outcome
        that reads like a refusal, so ``held_to_the_case`` raises them again."""
        self.strays.append(words)
        raise NotProvidedFor(words)

    def hold(self, what: str, known, now) -> None:
        """Fail the case wherever *now* is not what the case *known* for *what*. This is for all
        that a record does not hold."""
        if found := _unlike(what, known, now):
            self.stray(f"{'; '.join(found)}.")

    def held_to_the_case(self) -> None:
        if self.strays:
            raise NotProvidedFor(" ".join(dict.fromkeys(self.strays)))

    # Putting the stand-ins in place.

    def _answers(self, name: str, does: Callable) -> Callable:
        """*does* in the place of *name*. A fault of its own is a stray too: the engine would
        answer it with an outcome, and a record would hold that."""
        def answers(*args, **how):
            try:
                return does(*args, **how)
            except (NotProvidedFor, _Offline, _OfflineRequest, flash_engine._StoppedBeforeTheDrive):
                raise
            except Exception as fault:
                self.strays.append(f"The stand-in for {name} failed: {fault!r}.")
                raise

        return answers

    def put(self, owner, name: str, value) -> None:
        if callable(value):
            value = self._answers(name, value)
        self.enter_context(mock.patch.object(owner, name, value, create=True))

    def __enter__(self) -> "_Bench":
        super().__enter__()
        try:
            self._put_all()
        except BaseException:
            self.close()
            raise
        return self

    def _put_all(self) -> None:
        # The whole environment is as it was after the case, with all that the app set in it.
        self.enter_context(mock.patch.dict(os.environ))
        root = os.path.realpath(tempfile.mkdtemp(prefix="flash-record-"))
        self.callback(shutil.rmtree, root, ignore_errors=True)
        self.root = root
        self.home, self.temp, self.programs = (
            os.path.join(root, name) for name in ("home", "temp", "programs"))
        # The app's two stores by their names, so that one it moved is seen.
        self.backups, self.files = (os.path.join(self.home, ".cyber-controller", name)
                                    for name in ("backups", "firmware-files"))
        for folder in (self.home, self.temp, self.programs):
            os.mkdir(folder)
        os.environ.update(HOME=self.home, USERPROFILE=self.home,
                          TMP=self.temp, TEMP=self.temp, TMPDIR=self.temp)
        self.put(tempfile, "tempdir", self.temp)
        for name in (*_TAKEN_OUT, *rules.SWITCHES):
            os.environ.pop(name, None)
        self._put_the_tools()
        self._put_the_network()
        self._put_the_drives()
        for name in ("owner_only", "secure_dir"):
            self.put(win_acl, name,
                     lambda path, **_how: win_acl.Protection(str(path), False, False))
        if self.release.cfg.get("resolver"):
            profile = flash_core.build_generic_profile(self.release.cfg)
            self.put(flash_core, "PROFILES",
                     {**flash_core.PROFILES, self.release.core_id: profile})
        self.put(flash_core, "_ESPTOOL_VERSION_WARNED", True)
        self.put(qflipper_tool, "_RUNNING", "")
        self.put(sd_backend, "_CACHES_ANNOUNCED", set())
        self.put(kept_files, "_KEPT_TO_THE_ACCOUNT", set())
        self.put(flash_core, "_downloaded_paths", {})
        self.put(releases, "_held_until", 0.0)
        self.put(releases, "_held_named", None)
        # Before the app runs, so that what it sets for itself counts as handed to a tool.
        self.environment = dict(os.environ)

    def _put_the_tools(self) -> None:
        self.put(tool_process, "run", self.run)
        self.put(os, "system", self._no_program)
        for name in ("Popen", "run"):
            self.put(subprocess, name, self._no_program)
        self.put(flash_core, "esptool_major", lambda: self.variant.major)
        self.put(flash_core, "esptool_version", lambda: f"{self.variant.major}.9.9")
        self.put(sys, "frozen", self.variant.packaged)
        found = {name: self._program("path", name) for name in self.computer.programs}
        self.put(shutil, "which", lambda name, *_more, **_how: found.get(name))
        for name, value in self.computer.switches:
            if name != "CC_QFLIPPER_AUTOFETCH":
                program = self._program(name, value)
                value = os.path.join(self.programs, name) if name in _NAMES_A_FOLDER else program
            os.environ[name] = value
        self.put(qflipper_tool, "_STD_INSTALL_DIRS", ())
        # The app's own list, without the folders of this computer, where a tool may lie.
        looks_in = rtl8720_backend._bundled_tools_dirs
        self.put(rtl8720_backend, "_bundled_tools_dirs",
                 lambda: [folder for folder in looks_in() if self._where(folder)])

    def _program(self, folder: str, name: str) -> str:
        """A program that is there to be found and is never started, and the Realtek tool's
        loader beside it, but for what the folder in *name* says is not there."""
        path = Path(self.programs, folder, name)
        if name.startswith(rules.GONE):
            return str(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        program = StandIn(frozenset({path.name}), "program", "", "",
                          _seed("program", folder, name))
        self._know([program])
        for file in (program,) if name.startswith(rules.NO_LOADER) else (program, _LOADER):
            path.with_name(*file.names).write_bytes(file.body)
        return str(path)

    def _no_program(self, command, *_more, **_how):
        """``subprocess.Popen`` and ``subprocess.run``. What the app starts it starts by
        ``tool_process.run``."""
        words = [command] if isinstance(command, str) else list(map(str, command))
        self.stray(f"A program was started past the runner: {os.path.basename(words[0])}.")

    def _put_the_network(self) -> None:
        github = _Network(self, self.release.answers)
        self.put(flash_core, "_OPENER", github)
        self.put(github, "open", github.open)
        other: dict[str, bytes] = {}
        if dict(self.computer.switches).get("CC_QFLIPPER_AUTOFETCH"):
            other = _qflipper_index()
        if self.request.job == "drive":
            image = _drive_image(self.request.build)
            other[_image_address(self.request.build)] = _packed(self.request.build, image.body)
            self._know([image])
        network = _Network(self, other)
        self.put(urllib.request, "urlopen", network.open)
        self.put(requests, "get", network.get)

        def asked_for_a_host(host, *_more, **_how):
            self.stray(f"The case serves no address of {host}.")

        # Every way out of the process that no other stand-in has comes by here for its host.
        self.put(socket, "getaddrinfo", asked_for_a_host)

    def _put_the_drives(self) -> None:
        self.put(host_platform, "system", lambda: self.computer.platform)
        there, chosen = _UF2_DRIVES[self.request.uf2_drive]
        names = _DRIVES[self.computer.platform]
        self.drives = {names[one]: os.path.join(self.root, "drives", str(one)) for one in there}
        for number, folder in enumerate(self.drives.values()):
            os.makedirs(folder)
            with open(os.path.join(folder, _INFORMATION), "wb") as file:
                file.write(b"UF2 Bootloader v2.0\r\nModel: Stand-in\r\n"
                           b"Board-ID: STAND-IN-%d\r\n" % number)
        self.information = self._information_now()
        self.chosen = None if chosen is None else self.drives.get(names[chosen], names[chosen])
        self.put(flash_engine.FlashEngine, "_uf2_candidate_volumes", self._volumes)
        self.put(sd_backend, "detect_sd_cards", lambda on_line: [_card(self.request.place)])
        self.put(sd_backend, "write_image", self._write_image)
        self.put(sd_backend, "verify_write", self._verify_write)
        if hasattr(os, "sync"):
            self.put(os, "sync", lambda: None)
        image = self.request.job == "drive" or self.request.job in rules.LOCAL_IMAGES
        self.writes = _DriveOpens(self, self.root, self.drives, self._opened, image=image)
        if self.computer.platform != "Windows" and os.name == "nt":
            # Asked only where the app takes the computer for one with accounts of this kind.
            self.put(os, "geteuid", lambda: 1000)
            self.put(sd_backend, "_private_dir_problem", lambda _mode, _owner, _account: "")

    def _volumes(self, engine) -> list[str]:
        """The app's own search, on the platform of the case. Of what it looks at, only a drive
        the case has is given, as the folder that stands in for it."""
        def listdir(folder: str) -> list[str]:
            inside = folder.replace("\\", "/").rstrip("/") + "/"
            found = {name[len(inside):].split("/")[0] for name in self.drives
                     if name.startswith(inside)}
            if not found:
                raise FileNotFoundError(folder)
            return sorted(found)

        name = "nt" if self.computer.platform == "Windows" else "posix"
        with mock.patch.multiple(os, name=name, listdir=listdir):
            looked_at = _LOOKS_FOR_VOLUMES(engine)
        if self.computer.platform != "Windows":
            looked_at = [volume.replace("\\", "/") for volume in looked_at]
        return [self.drives[volume] for volume in looked_at if volume in self.drives]

    # What the stand-ins do.

    def run(self, command, on_line: Callable[[str], None], *, echo: str, name: str,
            silence: float, env=None, whole: float | None = None) -> int:
        """``tool_process.run``. It is noted, starts nothing, and answers as the case says.

        The two limits, *silence* and *whole*, are not noted, since no tool comes to one here. The
        words for a tool that the app ended name its limit, and the folder ``endings`` beside this
        file holds those."""
        touches = getattr(command, "touches", None)
        if touches is None:
            self.stray(f"A start of {name} does not say what it touches.")
        try:
            tool_process._refuse_a_stale_mark(command)
            tool_process.check_port()
            on_line(tool_process.CommandEcho(echo))
            tool_process.check_port()
            if mark := tool_process._mark_of(command):
                mark._spend()
        except tool_process.StaleMark as stale:
            self.stray(f"A mark started a tool a second time, or late. {stale}")
        program, args, answer = self._tool(list(map(str, command)))
        writes = isinstance(touches, tool_process.WriteMark)
        shown, files = self._stood_for(args)
        self.starts.append(Start(program, shown, "board write" if writes else _TOUCHES[touches],
                                 self._added(env)))
        if writes:
            self.handed += files
        code, lines = answer(args)
        for line in lines:
            on_line(line)
        return code

    def _added(self, env) -> dict[str, str]:
        """What *env* has that the case's own environment has not. Nothing else of it is kept:
        it holds a person's tokens and paths."""
        env = os.environ if env is None else env
        gone = [name for name in self.environment if name not in env]
        if gone:
            self.stray(f"{len(gone)} variables of the environment were kept from a tool.")
        return {name: value for name, value in sorted(env.items())
                if self.environment.get(name) != value}

    def _tool(self, words: list[str]) -> tuple[tuple[str, ...], list[str], Callable]:
        """The program of a command as the record names it, its arguments, and what answers."""
        if words[0] == sys.executable:
            me = "<app>" if self.variant.packaged else "<python>"
            for ours in (rules.ESPTOOL[1:], rules.PACKAGED_ESPTOOL[1:]):
                if tuple(words[1:len(ours) + 1]) == ours:
                    return (me, *ours), words[len(ours) + 1:], self._esptool
            self.stray(f"The case does not provide for a start of {self._plain(words[1])} by {me}.")
        # The case has put its programs in the one folder, and the app installs into the other.
        if self._where(words[0]) not in ("programs", "home"):
            self.stray(f"The case does not provide for a start of {self._plain(words[0])}.")
        self._file("", words[0])
        return (f"<{os.path.basename(words[0])}>",), words[1:], self._other_tool

    def _where(self, path: str) -> str:
        """The folder of the case that *path* lies in, by its name, or "" where it is in none."""
        inside = os.path.normcase(self.root) + os.sep
        path = os.path.normcase(os.path.abspath(path)) if os.path.isabs(path) else ""
        return path[len(inside):].split(os.sep)[0] if path.startswith(inside) else ""

    def _stood_for(self, args: list[str]) -> tuple[tuple[str, ...], list[File]]:
        """*args* with a stand-in for each path, and the files they name."""
        shown, files = [], []
        for before, word in zip(("", *args), args):
            if not self._where(word):
                if os.path.isabs(word) or self.root.casefold() in word.casefold():
                    self.stray(f"An argument holds a path that is none of the case's files: "
                               f"{self._plain(word)}.")
                if re.fullmatch("<.*>", word):
                    self.stray(f"An argument reads like a file of the case and is none: {word}.")
                shown.append(word)
                continue
            place = before if before.startswith("0x") else ""
            in_temp = self._where(word) == "temp"
            if os.path.exists(word) and not in_temp and word != self.given:
                self.stray(f"{self._plain(word)} was handed over itself, and not a copy of it.")
            if os.path.isdir(word):
                files += [self._file("", os.path.join(word, name))
                          for name in sorted(os.listdir(word))]
                shown.append("<folder of the files>")
            elif os.path.exists(word):
                files.append(self._file(place, word))
                shown.append(f"<{files[-1].role}>")
            elif in_temp and args[-4:-2] in (["read_flash", hex(_TABLE_AT)],
                                             ["read-flash", hex(_TABLE_AT)]):
                shown.append("<the board's partition table>")
            elif os.path.dirname(word) == self.backups and (
                    "read_flash" in args or "read-flash" in args):
                shown.append("<backup>")
            elif in_temp and args[:2] in _MAKES_A_PACKAGE and word == args[-1]:
                shown.append("<package>")
            elif word == self.missing_package:
                shown.append("<missing package>")
            else:
                self.stray(f"{self._plain(word)} is no file, and not where a tool writes one.")
        return tuple(shown), files

    def _file(self, place: str, path: str) -> File:
        """The file at *path* as the record holds it. It is known by its bytes and by its name,
        and the two have to name one file."""
        name = os.path.basename(path)
        if not os.path.isfile(path):
            self.stray(f"{self._plain(path)} is not there.")
        return self._known_as(place, name, _digest(path))

    def _known_as(self, place: str, name: str, digest: str) -> File:
        same = self._known.get(digest, ())
        for known in same:
            if name in known.names:
                if known.pin and not known.body:
                    # The record shows the profile's own pin, and no empty file has that one.
                    self.stray(f"{name} was handed over empty, with a pin of a file that is not.")
                return File(place, known.role, name, known.source, known.pin)
        whose = f"the bytes of {min(same[0].names)}" if same else "bytes of no file of the case"
        self.stray(f"{name} was handed over with {whose}.")

    def _esptool(self, args: list[str]) -> tuple[int, list[str]]:
        words = [word.replace("-", "_") for word in args]
        at = next((at for at, word in enumerate(words) if word in _ESPTOOL_COMMANDS), None)
        if at is None:
            self.stray(f"The case does not provide for esptool {' '.join(args[:1])}.")
        command, after = words[at], args[at + 1:]
        if command == "read_flash":
            of_the_table = after[:2] == [hex(_TABLE_AT), hex(_TABLE_BYTES)]
            command = _READS_THE_TABLE if of_the_table else _READS_IT_ALL
        if command not in self.provided:
            self.stray(f"The case does not provide for esptool {command}.")
        self.commands.append(command)
        if command == "flash_id":
            return self._says_what_it_is()
        if command == _READS_THE_TABLE and self.board.table == "unreadable":
            return 2, ["A fatal error occurred: Failed to read the flash."]
        if command in (_READS_THE_TABLE, _READS_IT_ALL):
            self._read_into(after[2], int(after[0], 16), int(after[1], 16))
            if command == _READS_IT_ALL:
                self.read.append(_digest(after[2]))
            return 0, [f"Read {int(after[1], 16)} bytes at {after[0]}."]
        return 0, [line for place in after if place.startswith("0x")
                   for line in (f"Wrote 16 bytes at {int(place, 16):#010x}.",
                                "Hash of data verified.")]

    def _says_what_it_is(self) -> tuple[int, list[str]]:
        chip, flash_mb = self.board.chip, self.board.flash_mb
        if self.original:
            # A kept file can change once the app has looked at it. A tool that is then handed
            # that file, or a copy made only now, gets bytes that are none of the case's.
            Path(self.original).write_bytes(_altered(self.own[0].body))
        if not chip:
            return 2, ["A fatal error occurred: Failed to connect to ESP32: "
                       "No serial data received."]
        family = f"ESP32-{chip[5:]}" if chip.startswith("esp32") and chip != "esp32" else chip
        return 0, [f"Detecting chip type... {family.upper()}",
                   f"Detected flash size: {f'{flash_mb}MB' if flash_mb else 'Unknown'}"]

    def _read_into(self, path: str, begins: int, length: int) -> None:
        table = _BOARD_TABLES[self.board.table]
        with open(path, "wb") as file:
            file.truncate(length)
            if begins <= _TABLE_AT and _TABLE_AT + len(table) <= begins + length:
                file.seek(_TABLE_AT - begins)
                file.write(table)

    def _other_tool(self, args: list[str]) -> tuple[int, list[str]]:
        if args[:2] in _MAKES_A_PACKAGE:
            self.package_ran = True
            if self.computer.package == "failed":
                return 1, []
            if self.computer.package == "not seen gone":
                return 0, [tool_process.RunnerNotice(tool_process.NOT_SEEN_END)]
            if self.computer.package == "ended well with no file":
                self.missing_package = args[-1]
                return 0, []
            with open(args[-1], "wb") as file:
                file.write(_MADE_BY_A_TOOL.body)
        elif self.missing_package in args:
            # Exit 1 is the stand-in's answer. The app decides to start this command
            # with no package, and that start is what the record must show.
            return 1, []
        # The words by which the app knows that the Realtek tool ended well.
        return 0, ["verifying km0 km4 and app blocks....ok.", "done."]

    def _write_image(self, path: str, target, on_line, on_progress=None, *, confirmed=False,
                     on_open=None, before_open=None) -> int:
        """The app holds the drive against the whole of *target* before it opens it, so all of
        that is what the drive is chosen by."""
        if self.request.job in rules.LOCAL_IMAGES:
            opened = self.request.job == "os" and self.request.image_check != "no open callback"
            self.hold("the target", {**_card(self.request.place), "confirmed": True,
                                     "before_open": False, "on_open": opened},
                      {**dataclasses.asdict(target), "confirmed": confirmed, "before_open": callable(before_open),
                       "on_open": callable(on_open)})
            if on_open:
                on_open()
        else:
            self.hold("the target",
                      {**_card(self.request.place), "confirmed": True, "before_open": True},
                      {**dataclasses.asdict(target), "confirmed": confirmed, "before_open": callable(before_open)})
            before_open()
        self.writes.expected.append((target.device, "", _digest(path)))
        if target.device not in self.writes.cards:
            self.stray(f"No stand-in for {target.device!r}.")
        Path(target.device).write_bytes(Path(path).read_bytes())
        self.on_drives.append(("write", self._file(target.device, path)))
        return 0

    def _verify_write(self, path: str, device: str, on_line, on_progress=None) -> bool:
        self.on_drives.append(("check", self._file(device, path)))
        return True

    # Asking the engine, and what came of it.

    def ask(self, profile: str):
        """Do the case's job through the engine's own entry, in a new run of the app."""
        self.starts.clear()
        self.commands.clear()
        self.package_ran = False
        self.missing_package = None
        self.handed.clear()
        self.on_drives.clear()
        self.writes.expected.clear()
        self.writes.opened.clear()
        self.writes.descriptors.clear()
        # Only the bench clears a previous preparation before the next run.
        with mock.patch.object(_AUDIT, "watch", None):
            for copied in self._on_the_drives():
                os.remove(copied)
        flash_core._downloaded_paths.clear()
        kept_files._KEPT_TO_THE_ACCOUNT.clear()
        engine = flash_engine.FlashEngine(arbiter=PortArbiter())
        self.engine = engine
        asked = self.request
        # The usual speed is not handed on: it is the app's own default that has to give it.
        speed = {} if asked.baud == Request().baud else {"baud": asked.baud}

        def heard(_percent: int, message: str) -> None:
            self.said.append(message)

        if asked.job == "flash":
            firmware = self._firmware()
            tool = flash_backends.BACKENDS[engine._backend_for(firmware)]
            return engine.flash_outcome("" if tool.port == "none" else PORT, firmware, heard,
                                        pre_backup=asked.backup_first)
        if asked.job == "backup":
            return engine.backup_outcome(PORT, heard, **speed)
        if asked.job == "erase":
            return engine.erase_outcome(PORT, heard)
        if asked.job in rules.LOCAL_IMAGES:
            return self._local_image()
        if asked.job == "drive":
            image = {"name": asked.build, "url": _image_address(asked.build)}
            return engine.flash_sd_image(profile, image, asked.place, heard, confirmed=True,
                                         expected_target=_card(asked.place))
        store = {"restore": self.backups, "file": self.files}[asked.job]
        body, digest = self.own[0].body, _sha256(self.own[0].body)
        os.makedirs(store, exist_ok=True)
        self.original = os.path.join(store, asked.file)
        Path(self.original).write_bytes(body)
        if asked.job == "file":
            return engine.flash_file_outcome(PORT, asked.file, heard, place=asked.place,
                                             sha256=digest, **speed)
        Path(f"{self.original}.meta").write_text("\n".join(_beside_a_backup(
            _made_for(asked.file, self.board.chip), 4, digest, "20260102_030405")) + "\n")
        return engine.restore_outcome(PORT, asked.file, heard, sha256=digest, **speed)

    def _local_image(self) -> bool:
        """Both local writers return zero on success and raise on a refused image."""
        asked = self.request
        path = Path(self.home, asked.file)
        body = self.own[0].body
        check = asked.image_check
        if check != "missing file":
            path.write_bytes(body)
        digest = _sha256(_altered(body) if check == "wrong digest" else body)
        card = _card(asked.place)
        line = self.said.append
        try:
            if asked.job == "os":
                entry = os_catalog.get_image(path.stem)
                resolved = os_catalog.Resolved(entry.id, "1", "", entry.image_type,
                                               entry.verify_model)
                size = len(body) + 1 if check == "wrong size" else len(body)
                prepared = os_catalog.PreparedImage(entry, resolved, str(path), digest, size,
                                                    "sha256")
                device = "another drive" if check == "another drive" else asked.place
                return os_catalog.write_prepared_image(
                    prepared, device, line, expected_target=card,
                    on_open=None if check == "no open callback" else lambda: line("opened")) == 0
            return tails.flash_local_image(
                str(path), sd_backend.DriveTarget.from_card(card), line,
                expected_sha256=None if check == "no checksum" else digest,
                sig_path=f"{path}.sig" if check == "signature unavailable" else None,
                confirmed=check != "no confirmation") == 0
        except (ValueError, FileNotFoundError) as refused:
            line(str(refused))
            return False

    def prepare(self, profile: str, release: _Release) -> Handed:
        """Do the case's job with *release* as the one GitHub has, so that its files are kept.
        No record holds what this starts, so it is held here to what the job has to start, and
        to the first of it where the app refuses."""
        self._know(release.files)
        with mock.patch.object(flash_core._OPENER, "files", release.answers):
            handed = self.what_was_handed(self.ask(profile))
        known = _starts_of(self.request) if self.commands else ("board write",)
        now = tuple(self.commands) or tuple(
            start.touches for start in self.starts if start.touches != "computer")
        if handed.refused or not self.starts and handed.files:
            known = known[:len(now)]
        self.hold("started to prepare the case", known, now)
        return handed

    def alter_what_is_kept(self) -> None:
        kept = [Path(downloads.folder(), name) for name, _record in downloads.kept()]
        if not kept:
            raise ValueError(f"the case keeps no file that could be altered. {self.said[-1]}")
        for path in kept:
            path.write_bytes(_altered(path.read_bytes()))

    def _firmware(self) -> "flash_engine.FirmwareProfile":
        """The profile with the case's request, made as the app's own route makes it."""
        asked = self.request
        firmware = flash_engine.FirmwareProfile.from_file(self.release.path)
        firmware.variant, firmware.flash_mode = asked.build, asked.mode
        if asked.baud != Request().baud:
            firmware.baud = asked.baud
        firmware.erase_first = firmware.erase_first or asked.erase_first
        chip = flash_backends.backend_of(firmware.raw, asked.build)[1]
        if chip:
            firmware.chip = chip
        if self.chosen:
            firmware.raw = {**firmware.raw, "uf2_selected_drive": self.chosen}
        if asked.file:
            self.given = firmware.local_path = os.path.join(self.home, asked.file)
            if asked.file in ("bundle", rules.NOT_WHOLE):
                os.makedirs(firmware.local_path, exist_ok=True)
                files = {os.path.join(firmware.local_path, *part.names): part for part in self.own}
            else:
                files = {firmware.local_path: self.own[0]}
            for path, file in files.items():
                with open(path, "wb") as out:
                    out.write(file.body)
        return firmware

    def _on_the_drives(self) -> dict[str, str]:
        """Each file that was copied to a drive, with the drive."""
        return {os.path.join(folder, name): drive for drive, folder in self.drives.items()
                for name in sorted(os.listdir(folder)) if name != _INFORMATION}

    def _information_now(self) -> dict[str, str]:
        paths = {drive: os.path.join(folder, _INFORMATION) for drive, folder in self.drives.items()}
        return {drive: _digest(path) if os.path.isfile(path) else "gone"
                for drive, path in paths.items()}

    def _opened(self) -> None:
        """A drive is opened only by work that has passed its last check."""
        if self.request.job not in rules.LOCAL_IMAGES:
            work = self.engine.close_work()
            self.hold("writing", True, bool(work) and work[0]["writing"])

    def _hold_the_drives(self) -> None:
        """Check every open first. A rename can also leave a file without opening it here."""
        self.hold("unreported drive operations", (), tuple(self.writes.unreported))
        opened = self.writes.observed()
        if self.request.job == "drive" or self.request.job in rules.LOCAL_IMAGES:
            self.hold("drive opens", tuple(self.writes.expected), opened)
        else:
            self.on_drives[:] = [("copy", self._known_as(*one)) for one in opened]
        self.hold("the identification files", self.information, self._information_now())
        lies = (self._file(drive, path) for path, drive in self._on_the_drives().items())
        self.hold("the files on the drives",
                  tuple(sorted({file for does, file in self.on_drives if does == "copy"})),
                  tuple(sorted(lies)))

    def _hold_the_backups(self) -> None:
        """Each read of the whole flash is one backup in the store, under the name and with the
        lines beside it that a restore goes by."""
        label = "before flash" if self.request.backup_first else ""
        flash_mb = self.board.flash_mb
        name = "_".join([self.board.chip, _WHEN, *label.split()]) + ".bin"
        known = tuple(file for digest in self.read for file in (
            (name, (flash_mb or 4) * MIB, digest),
            (f"{name}.meta", *_beside_a_backup(self.board.chip, flash_mb, digest, _WHEN, label))))
        now = []
        for path in sorted(Path(self.backups).glob("*")):
            if path.name.removesuffix(".meta") != self.request.file:
                holds = (path.stat().st_size, _digest(path)) if path.suffix != ".meta" else (
                    _at_any_time(line) for line in path.read_text(encoding="utf-8").splitlines())
                now.append((_at_any_time(path.name), *holds))
        self.hold("the backups", known, tuple(now))

    def _plain(self, text: str) -> str:
        """*text* with a name in the place of each folder of the case, and what lies in one named
        as on every platform."""
        names = [(folder, drive) for drive, folder in self.drives.items()]
        names += [(self.home, "<home>"), (self.temp, "<temp>"), (self.root, "<computer>")]
        for folder, name in names:
            for path in (folder, folder.replace("\\", "/"), repr(folder)[1:-1]):
                text = text.replace(path, name)
        # Each flash has a folder of its own, and two recordings are the same.
        text = re.sub(rf"(<temp>[\\/]+{flash_engine._A_BUILD})\w{{8}}", r"\1<any>", text)
        return re.sub(r"<(?:home|temp|computer)>[^\s\"']+", lambda it: it[0].replace("\\", "/"),
                      text)

    def what_was_handed(self, outcome) -> Handed:
        """What the last ``ask`` handed over, by its *outcome*, or what it came to that the case
        does not provide for."""
        self.held_to_the_case()
        self._hold_the_backups()
        self._hold_the_drives()
        refused = None
        if not getattr(outcome, "ok", outcome):
            message = getattr(outcome, "message", self.said[-1] if self.said else "")
            refused = {"message": self._plain(message),
                       "choose_from": tuple(build["name"]
                                            for build in getattr(outcome, "choose_from", ())),
                       **{name: getattr(outcome, name, "")
                          for name in ("mode", "try_mode", "not_read")}}
        # An image is written once and checked once. A flash that starts no tool is one copy.
        does = () if refused or self.starts else (
            "write", "check") if self.request.job == "drive" else ("copy",)
        first = self.on_drives[0][1] if self.on_drives else None
        if self.request.job in rules.LOCAL_IMAGES:
            self.hold("tool starts for a local image", (), tuple(self.starts))
            does = () if refused else ("write", "check")
        self.hold("done to the drives", tuple((step, first) for step in does),
                  tuple(self.on_drives))
        self.handed += [file for step, file in self.on_drives if step != "check"]
        return Handed(tuple(self.starts), tuple(self.handed), refused)


def _digest(path: str | Path) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


#: What stands for the time a backup was taken at.
_WHEN = "<when>"


def _at_any_time(text: str) -> str:
    """*text* without a time, and without the number of a second backup within that second."""
    return re.sub(r"_\d+(?=\.bin)", "", re.sub(r"\d{8}_\d{6}", _WHEN, text))


def _beside_a_backup(chip: str, flash_mb: int | None, digest: str, when: str,
                     label: str = "") -> list[str]:
    """The lines beside a backup, as releases of the app have written them. They are spelled out,
    since the app's own writer and reader could change together, and a backup that is kept already
    could then not be restored."""
    return [f"chip={chip}", f"port={PORT}", f"flash_size={hex((flash_mb or 4) * MIB)}",
            f"size_detected={flash_mb is not None}", f"sha256={digest}", f"timestamp={when}",
            *([f"label={label}"] if label else [])]


def _qflipper_index() -> dict[str, bytes]:
    """The index of qFlipper's own releases, and the archive it names."""
    address = "https://update.flipperzero.one/builds/qFlipper/9.9.9/qFlipper-64bit-9.9.9.zip"
    archive = _zip({min(_FETCHED.names): _FETCHED.body})
    index = {"channels": [{"id": "release", "versions": [{"version": "9.9.9", "files": [
        {"target": "windows/amd64", "type": "portable", "url": address,
         "sha256": _sha256(archive)}]}]}]}
    return {qflipper_tool._DIRECTORY_URL: json.dumps(index).encode("utf-8"), address: archive}


def _image_address(name: str) -> str:
    return f"https://github.com/someone/image/releases/download/v1/{name}"


def _drive_image(name: str) -> StandIn:
    """The image of a drive in the file of a release called *name*, as it is written."""
    unpacked = name[:-3] if name.endswith((".xz", ".gz")) else name.removesuffix(".zip")
    unpacked = unpacked if unpacked.endswith(".img") else f"{unpacked}.img"
    return StandIn(frozenset({unpacked}), "drive image", _image_address(name), "",
                   _raw(_seed(name)).ljust(1024, b"\x00"))


def _packed(name: str, body: bytes) -> bytes:
    if name.endswith(".xz"):
        return lzma.compress(body)
    if name.endswith(".gz"):
        return gzip.compress(body, mtime=0)
    return _zip({min(_drive_image(name).names): body}) if name.endswith(".zip") else body


def _card(device: str | None) -> dict:
    """A drive as the app lists the ones an image can be written to."""
    return {"device": device or "", "name": "a card", "size": 32 * 1024 * MIB, "bus": "USB",
            "removable": True, "identity": f"card {device}", "medium_id": "medium",
            "disk_id": "disk", "system": False, "boot": False, "fixed": False, "labels": (),
            "labels_known": True}


def run(case: Case, variant: Variant, listing: Listing) -> Handed:
    """What the app hands its tools for *case*, and what it refuses.

    Raises:
        NotProvidedFor: the run came to something the case does not provide for, or a check of
            what a record does not hold failed, or the case could not be prepared.
        ValueError: the case holds a value that is not declared, or would show nothing.
    """
    if undeclared := rules.not_declared(case):
        raise ValueError("; ".join(undeclared))
    network, served = case.computer.network, case.computer.served
    release = _release_of(case.profile, listing, served, case.request.build)
    if network == rules.LIST_ONLY and not (release.cfg.get("resolver_params") or {}).get("api_url"):
        raise ValueError(f"{case.profile} has no list address")
    keeps = []
    if network in ("kept", rules.KEPT_FROM_ANOTHER) or served == rules.KEPT_ALTERED:
        keeps.append(release)
    if network == rules.KEPT_FROM_ANOTHER:
        # What was kept of the listed release stays, but for the app: its boot files are there
        # to be written with an app they are not for.
        keeps.append(_release_of(case.profile, _another_release(listing)))
    with _Bench(case.board, case.request, case.computer, variant, release) as bench:
        prepared = [bench.prepare(case.profile, one) for one in keeps]
        if network in ("only the list kept", rules.KEPT_FROM_ANOTHER):
            flash_core.get_profile(release.core_id).latest_release()
        if served == rules.KEPT_ALTERED:
            bench.alter_what_is_kept()
        bench.out_of_reach = network != "asked"
        handed = bench.what_was_handed(bench.ask(case.profile))
        if case.computer.package != "made" and not bench.package_ran:
            raise ValueError(f"{case.profile} ran no package step")
    for one in prepared:
        # What the app refuses in any case, as a build that has no app alone, it refuses here too.
        if one.refused not in (None, handed.refused):
            raise NotProvidedFor(f"The case could not be prepared. {one.refused['message']}")
    return handed._replace(label=release.cfg.get("danger") or "")


def run_each(cases: Iterable[Case], variant: Variant,
             listings: dict[str, Listing]) -> tuple[dict[str, Handed], list[str]]:
    """What each of *cases* hands over by its key, and for each that came to something it does not
    provide for, or could not be run, its key and what that was."""
    handed, faults = {}, []
    for case in cases:
        try:
            handed[case.key] = run(case, variant, listings[case.listing])
        except NotProvidedFor as fault:
            faults.append(f"{case.key}: {fault}")
        except Exception as fault:
            faults.append(f"{case.key}: {fault!r}")
    return handed, faults


def builds_of(profile: str, listing: Listing) -> list[Build]:
    """The builds the app finds in *listing* and the chip it takes each for, asked of the
    profile's own look at its release (``flash_core.GenericProfile.latest_release``)."""
    return list(_release_of(profile, listing).builds)


def folders(root: Path) -> list[Path]:
    """Every folder of the record under *root*, at any depth."""
    return sorted(path.parent for path in Path(root).rglob("cases.json"))


class NoRecord(Exception):
    """A folder has cases and no record of what they hand over."""


def _asked_in(folder: Path) -> dict:
    return json.loads((Path(folder) / "cases.json").read_text(encoding="utf-8"))


def _another_release(listing: Listing) -> Listing:
    """The files of *listing* under a tag that came after its own, or under the one before where
    *listing* is of such a tag."""
    if not listing.files:
        raise ValueError("a release that is not listed has none that came after")
    tag = (listing.tag.removesuffix(".later") if listing.tag.endswith(".later")
           else f"{listing.tag}.later")
    return Listing(tag, tuple(
        {**file, "browser_download_url": file["browser_download_url"].replace(
            f"/{listing.tag}/", f"/{tag}/")} for file in listing.files))


def listing_of(folder: Path, name: str) -> Listing:
    """The listing that ``cases.json`` of *folder* calls *name*. One with no name has no files:
    a profile that pins its builds asks for no listing."""
    if not name:
        return Listing("", ())
    if name.endswith(rules.LATER):
        return _another_release(listing_of(folder, name.removesuffix(rules.LATER)))
    said = _asked_in(folder)["listings"][name]
    files = said.get("files")
    if files is None:
        with (TESTS / said["file"]).open(encoding="utf-8", newline="") as source:
            files = list(csv.DictReader(source))
    at = f"https://github.com/{said.get('repo')}/releases/download/{said['tag']}"
    return Listing(said["tag"], tuple(
        {"name": file["name"], "updated_at": file.get("updated_at", ""),
         "browser_download_url": file.get("browser_download_url") or f"{at}/{file['name']}"}
        for file in files))


def listings_of(folder: Path, cases: Iterable[Case]) -> dict[str, Listing]:
    """Each listing that *cases* of *folder* name."""
    return {name: listing_of(folder, name) for name in {case.listing for case in cases}}


def _single(said: dict) -> Case:
    """A case that ``cases.json`` writes out, with what is as usual left out."""
    computer = {**said.get("computer", {})}
    if "programs" in computer:
        computer["programs"] = tuple(computer["programs"])
    if "switches" in computer:
        computer["switches"] = tuple(sorted(computer["switches"].items()))
    board = {"chip": "", "flash_mb": None, **said.get("board", {})}
    case = rules.case_of(said["profile"], said.get("listing", ""), Board(**board),
                         Request(**said.get("request", {})), Computer(**computer))
    return case._replace(key=said.get("key", case.key))


def _cases(folder: Path, builds: dict[str, list[Build]]) -> list[Case]:
    asked = _asked_in(folder)
    found = [case for profile, listing in asked.get("profiles", {}).items()
             for case in rules.esptool_cases(_profile(profile), listing, builds[profile])]
    found += map(_single, asked.get("cases", ()))
    twice = [key for key, times in collections.Counter(case.key for case in found).items()
             if times > 1]
    if twice:
        raise ValueError(f"{folder}: more than one case is called {', '.join(twice)}")
    return sorted(found)


def _profile(profile: str) -> dict:
    return json.loads(profile_file(profile).read_text(encoding="utf-8"))


def builds_now(folder: Path) -> dict[str, list[Build]]:
    """The builds the app finds now for each profile of *folder* whose cases come by rule."""
    return {profile: builds_of(profile, listing_of(folder, listing))
            for profile, listing in _asked_in(folder).get("profiles", {}).items()}


def cases_of(folder: Path) -> list[Case]:
    """The cases of *folder*: those its ``cases.json`` writes out, and those the rule gives for
    the builds that were found when it was recorded."""
    return _cases(folder, read(folder)[0])


def _slim(told: dict) -> dict:
    """*told* without what is empty."""
    return {name: value for name, value in told.items() if value not in ("", (), [], None, {})}


def _written(handed: Handed) -> dict:
    said = {"starts": [_slim(start._asdict()) for start in handed.starts],
            "files": [_slim(file._asdict()) for file in handed.files]}
    said = _slim(said)
    if handed.refused is not None:
        said["refused"] = _slim(handed.refused)
    if handed.label:
        said["label"] = handed.label
    return said


def _read(said: dict) -> Handed:
    refused = said.get("refused")
    if refused is not None:
        refused = {**dict.fromkeys(("message", "choose_from", "mode", "try_mode", "not_read"), ""),
                   **refused, "choose_from": tuple(refused.get("choose_from", ()))}
    return Handed(
        tuple(Start(tuple(start["program"]), tuple(start.get("args", ())), start["touches"],
                    start.get("environment", {})) for start in said.get("starts", ())),
        tuple(File(**{**dict.fromkeys(File._fields, ""), **file})
              for file in said.get("files", ())), refused, said.get("label", ""))


def text_in(folder: Path) -> str:
    """The record of *folder* as it is written."""
    path = Path(folder) / "record.json"
    if not path.is_file():
        raise NoRecord(f"{path.parent.name} has cases and no record.json. Make it with "
                       "py -3.12 -m tests.golden.flash.record <the folder>.")
    return path.read_text(encoding="utf-8")


def read(folder: Path) -> tuple[dict[str, list[Build]], dict[str, Handed]]:
    """The record of *folder*: the builds each profile had, and what each case hands over."""
    said = json.loads(text_in(folder))
    return ({profile: [Build(*build) for build in builds]
             for profile, builds in said["builds"].items()},
            {key: _read(handed) for key, handed in said["cases"].items()})


def text_of(builds: dict[str, list[Build]], handed: dict[str, Handed]) -> str:
    """A record as it is written: one build and one case on a line, so that a case that changed
    is one line that changed."""
    def line(what) -> str:
        return json.dumps(what, ensure_ascii=False)

    def block(name: str, rows: list[str], ends: str = "}") -> str:
        return f"{line(name)}: {'{' if ends == '}' else '['}\n" + ",\n".join(rows) + f"\n{ends}"

    named = [block(profile, [line(build) for build in sorted(found)], "]")
             for profile, found in sorted(builds.items())]
    return "{\n" + ",\n".join((
        block("builds", named),
        block("cases", [f"{line(key)}: {line(_written(handed[key]))}" for key in sorted(handed)]),
    )) + "\n}\n"


def _shown(value) -> str:
    if value is None:
        return "nothing"
    return repr(tuple(value) if isinstance(value, tuple) else value)


def _unlike(at: str, old, new) -> list[str]:
    """Where *new* is not *old*, each as the path to it, from *at* on, with both values."""
    if old == new:
        return []
    if hasattr(old, "_asdict") and hasattr(new, "_asdict"):
        old, new = old._asdict(), new._asdict()
    pairs: list[tuple] = []
    if isinstance(old, dict) and isinstance(new, dict):
        pairs = [(f"{at}.{name}".lstrip("."), old.get(name), new.get(name))
                 for name in dict.fromkeys((*old, *new))]
    elif isinstance(old, tuple) and isinstance(new, tuple):
        pairs = [(f"{at}[{number}]", *(side[number] if number < len(side) else None
                                       for side in (old, new)))
                 for number in range(max(len(old), len(new)))]
    return [found for pair in pairs for found in _unlike(*pair)] or [
        f"{at} {_shown(old)} is now {_shown(new)}"]


def differences(key: str, stored: Handed, now: Handed) -> list[str]:
    """Where *now* is not *stored*, each as the path to it with both values."""
    return [f"{key}: {found}" for found in _unlike("", stored, now)]


def _rows(profile: dict) -> tuple[list[Build], str]:
    """The builds a profile's own rows name, and which rows those are."""
    params = profile.get("resolver_params") or {}
    if profile.get("resolver") == "pinned_release":
        return [Build(row["name"], row["chip"]) for row in params["assets"]], "its pinned builds"
    if "chip_zip_boards" in params:
        by_chip = params["chip_zip_boards"]["boards_by_chip"]
        return [Build(board, chip) for chip, boards in by_chip.items() for board in boards], (
            "the boards in its resolver")
    if "per_board_zip" in params:
        return [Build(row["board"], row["chip"]) for row in params["per_board_zip"]["boards"]], (
            "the boards in its resolver")
    if profile.get("resolver") == "local":
        return [], "no release to list"
    return [Build(row.get("asset") or row["name"], row["chip"])
            for row in profile.get("boards") or ()], "its board rows"


def _count_the_others(recorded: Iterable[str]) -> list[str]:
    lines, total = [], 0
    for path in sorted(PROFILES.glob("*.json")):
        profile = json.loads(path.read_text(encoding="utf-8"))
        core = flash_core.PROFILES.get(profile_loader.core_id_for(profile["id"]))
        if profile["id"] in recorded or core is None or (
                profile.get("backend") or "esptool") != "esptool":
            continue
        builds, rows = _rows(profile)
        count = len(rules.esptool_cases(profile, "", builds)) if builds else 0
        total += count
        lines.append(f"  {count:5}  {profile['id']}: {len(builds)} builds, from {rows}")
    return [f"{len(lines)} other esptool profiles, by their own rows:", *lines,
            f"  {total:5}  in all"]


def _by_dimension(cases: Sequence[Case], listings: dict[str, Listing]) -> list[str]:
    held = collections.defaultdict(collections.Counter)
    builds = {}
    for case in cases:
        key = case.profile, case.listing
        if case.request.build and key not in builds:
            builds[key] = builds_of(case.profile, listings[case.listing])
        for name, values in rules.values_of(case, builds.get(key, ())).items():
            held[name].update(values)
    lines = []
    for name, values in rules.DIMENSIONS.items():
        others = [value for value in held[name] if value not in values]
        lines.append(f"{name}:")
        lines += [f"  {held[name][value]:5}  {value!r}" + ("" if held[name][value] else ", no case")
                  for value in (*values, *others)]
    return lines


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="tests.golden.flash.record", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--count", action="store_true",
                        help="count the cases, those of the other esptool profiles too, and "
                             "write nothing")
    asked = parser.parse_args(argv)
    builds = builds_now(asked.folder)
    cases = _cases(asked.folder, builds)
    errors = [f"{case.key}: {ValueError('; '.join(issues))!r}" for case in cases
              if (issues := rules.not_declared(case))]
    if errors:
        print("\n".join(errors))
        return 1
    listings = listings_of(asked.folder, cases)
    print("\n".join((*_by_dimension(cases, listings), f"{len(cases)} cases in all")))
    if asked.count:
        print("\n".join(_count_the_others(builds)))
    alone = [name for name, values in rules.DIMENSIONS.items() if len(values) < 2]
    if alone:
        print(f"One value only is declared for {', '.join(alone)}, so nothing shows that the "
              "record depends on it. Nothing was written.")
        return 1
    if asked.count:
        return 0
    handed, faults = run_each(cases, STORED, listings)
    if faults:
        print("\n".join((*faults, f"{len(faults)} cases came to something they do not provide "
                                  "for, or could not be run. Nothing was written.")))
        return 1
    with (asked.folder / "record.json").open("w", encoding="utf-8", newline="\n") as file:
        file.write(text_of(builds, handed))
    print(f"{asked.folder / 'record.json'} is written")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
