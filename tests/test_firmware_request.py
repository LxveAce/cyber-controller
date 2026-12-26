"""A request says once what a person asked for. Each value is kept as it was given or refused by the
name of its field, and what ``ask`` gave cannot be changed or made again.
"""
from __future__ import annotations

import builtins
import copy
import dataclasses
import json
import logging
import os
import pickle
import socket
import subprocess
import sys
import traceback
from dataclasses import FrozenInstanceError, fields, replace
from itertools import product
from pathlib import Path
from typing import Any, NamedTuple, get_args

import pytest

from src.core import flash_core, flash_engine
from src.core.backends.sd_backend import DriveTarget
from src.core.firmware import request as module
from src.core.firmware.request import (
    Backup,
    Confirm,
    DriveImage,
    Erase,
    Firmware,
    FoundByTool,
    Job,
    NotAsked,
    OnDrive,
    OnPort,
    OnUf2Volume,
    OwnFile,
    PiImage,
    Probe,
    Request,
    Restore,
    SystemImage,
    TailsImage,
    Target,
    ask,
)

ROOT = Path(__file__).resolve().parent.parent

DIGEST = "3f" * 32
PLAN = "a0" * 32
#: One entry of the drive picker.
CARD = {"device": r"\\.\PhysicalDrive3", "name": "SD card", "size": 32 << 30, "bus": "USB",
        "identity": "USB\\VID_1&PID_2\\3", "medium_id": "m", "disk_id": "d", "removable": True,
        "system": False, "boot": False, "fixed": False, "labels": ["BOOT"], "labels_known": True}
DRIVE = DriveTarget.from_card(CARD)


def same_board() -> bool:
    raise AssertionError("ask looked at the board")


COM7 = OnPort("COM7", same_board)
PI = PiImage("pwnagotchi", name="pwnagotchi-64bit.img.xz")


class Asks(NamedTuple):
    job: Any
    target: Any
    rest: dict[str, Any] = {}

    def request(self, **changed) -> Request:
        return ask(self.job, self.target, **{"work_id": "4f1c22aa", **self.rest, **changed})


ASKS = {
    "a firmware on a port": Asks(
        Firmware("marauder", build="esp32s3", mode="app"), COM7,
        {"baud": 460800, "reviewed": PLAN}),
    "a firmware on a UF2 drive": Asks(
        Firmware("meshtastic", build="rak4631"), OnUf2Volume("E:\\", left_alone="COM7")),
    "a firmware whose tool finds the board": Asks(
        Firmware("mayhem", build="hackrf"), FoundByTool(), {"consent": {Confirm.UNPROVEN_TOOL}}),
    "a file at a place": Asks(
        OwnFile("mine.bin", sha256=DIGEST, place=0x10000), COM7,
        {"consent": {Confirm.WRITES_AT_A_PLACE}}),
    "a backup": Asks(Backup("before the trip"), COM7),
    "a restore": Asks(
        Restore("board.bin", sha256=DIGEST), COM7, {"consent": {Confirm.ERASES_BOARD}}),
    "an erase": Asks(Erase(), COM7, {"consent": {Confirm.ERASES_BOARD}}),
    "a probe": Asks(Probe(), COM7, {"consent": {Confirm.REPLACES_FIRMWARE}}),
    "a Pi image": Asks(PI, OnDrive(DRIVE), {"consent": {Confirm.ERASES_DRIVE}}),
    "an operating system from this computer": Asks(
        SystemImage("tails", local="C:/images/tails.img", sha256=DIGEST,
                    signature="C:/images/tails.img.sig"),
        OnDrive(DRIVE), {"consent": {Confirm.ERASES_DRIVE}}),
    # One for each route and option that asks for a job today, with what it can say of it.
    "/api/flash, every choice": Asks(
        Firmware("marauder", build="cyd_2432S028", mode="full", pre_backup=True), COM7,
        {"consent": {Confirm.UNPROVEN_TOOL}, "baud": 921600}),
    "/api/flash, nothing chosen": Asks(Firmware("marauder"), COM7),
    "/api/flash, the one UF2 drive": Asks(Firmware("meshtastic", build="t-echo"), OnUf2Volume()),
    "/api/flash, a port left alone": Asks(
        Firmware("mayhem"), FoundByTool(left_alone="/dev/ttyUSB0")),
    "/api/flash-file": Asks(OwnFile("mine.bin", DIGEST), COM7, {"baud": 921600}),
    "/api/backup": Asks(Backup(), COM7, {"baud": 921600}),
    "/api/restore": Asks(
        Restore("esp32-20260101.bin", DIGEST), COM7,
        {"consent": [Confirm.ERASES_BOARD], "baud": 921600}),
    "/api/erase": Asks(Erase(), COM7, {"consent": (Confirm.ERASES_BOARD,)}),
    "/api/board/cyd": Asks(Probe(), COM7, {"consent": frozenset({Confirm.REPLACES_FIRMWARE})}),
    "/api/sd/write": Asks(
        PiImage("raspyjack", name="raspyjack.img.gz"), OnDrive(DRIVE),
        {"consent": {Confirm.ERASES_DRIVE}}),
    "/api/os/work, resolved": Asks(
        SystemImage("kali"), OnDrive(DRIVE), {"consent": {Confirm.ERASES_DRIVE}}),
    "/api/os/work, pinned": Asks(
        SystemImage("arch", pinned=True), OnDrive(DRIVE),
        {"consent": {Confirm.ERASES_DRIVE}}),
    "/api/os/work, local": Asks(
        SystemImage("parrot", pinned=True, local="/home/me/parrot.iso"), OnDrive(DRIVE),
        {"consent": {Confirm.ERASES_DRIVE, Confirm.UNVERIFIED_IMAGE}}),
    "--flash-os": Asks(
        SystemImage("kali", pinned=True, local="kali.iso", signature="kali.iso.sig"),
        OnDrive(DRIVE), {"consent": {Confirm.ERASES_DRIVE, Confirm.UNVERIFIED_IMAGE}}),
    "--flash-os, Tails of the catalogue": Asks(
        SystemImage("tails", pinned=True), OnDrive(DRIVE),
        {"consent": {Confirm.ERASES_DRIVE}}),
    "--flash-tails": Asks(
        TailsImage(), OnDrive(DRIVE), {"consent": {Confirm.ERASES_DRIVE}}),
    "--flash-tails, an image from this computer": Asks(
        TailsImage(local="tails.img", sha256=DIGEST, signature="tails.img.sig"),
        OnDrive(DRIVE), {"consent": {Confirm.ERASES_DRIVE}}),
    "a batch": Asks(Firmware("marauder", mode="app", erase_first=True), OnPort("COM8")),
}


@pytest.mark.parametrize("asks", ASKS.values(), ids=ASKS)
def test_a_request_holds_what_was_asked(asks):
    made = asks.request()

    assert made.job is asks.job and made.target is asks.target
    assert made.work_id == "4f1c22aa"
    assert type(made.consent) is frozenset
    assert made.consent == frozenset(asks.rest.get("consent", ()))
    # The text of a word equals it.
    assert all(type(word) is Confirm for word in made.consent)
    assert made.baud == asks.rest.get("baud")
    assert made.network is True
    assert made.reviewed == asks.rest.get("reviewed")


def test_only_a_kept_copy_can_be_asked_for():
    made = ASKS["a firmware on a port"].request(network=False)

    assert made.network is False and made.reviewed == PLAN


def test_ask_opens_nothing_and_logs_nothing(monkeypatch, caplog):
    def opened(*args, **kwargs):
        raise AssertionError("ask went outside")

    caplog.set_level(logging.DEBUG)
    with monkeypatch.context() as closed:
        for owner, name in ((builtins, "open"), (os, "stat"), (socket, "socket"),
                            (subprocess, "Popen")):
            closed.setattr(owner, name, opened)
        made = [asks.request() for asks in ASKS.values()]

    assert len(made) == len(ASKS)
    assert not caplog.records


JOBS = {Firmware: Firmware("marauder"), OwnFile: OwnFile("mine.bin", DIGEST), Backup: Backup(),
        Restore: Restore("board.bin", DIGEST), Erase: Erase(), Probe: Probe(),
        PiImage: PI, SystemImage: SystemImage("tails"), TailsImage: TailsImage()}
TARGETS = {OnPort: COM7, OnDrive: OnDrive(DRIVE), OnUf2Volume: OnUf2Volume(),
           FoundByTool: FoundByTool()}
TOGETHER = {(Firmware, OnPort), (Firmware, OnUf2Volume), (Firmware, FoundByTool),
            (OwnFile, OnPort), (Backup, OnPort), (Restore, OnPort), (Erase, OnPort),
            (Probe, OnPort), (PiImage, OnDrive), (SystemImage, OnDrive), (TailsImage, OnDrive)}


def refused(job, target, **rest) -> NotAsked:
    with pytest.raises(NotAsked) as why:
        ask(job, target, **{"work_id": "4f1c22aa", **rest})
    return why.value


def test_there_are_nine_jobs_and_four_targets():
    assert get_args(DriveImage) == (PiImage, SystemImage, TailsImage)
    assert get_args(Job) == tuple(JOBS)
    assert get_args(Target) == tuple(TARGETS)


@pytest.mark.parametrize(("job", "target"), product(JOBS, TARGETS))
def test_a_job_goes_to_its_own_targets_only(job, target):
    """Without a word of consent, which is never what is refused."""
    if (job, target) in TOGETHER:
        assert ask(JOBS[job], TARGETS[target], work_id="4f1c22aa").consent == frozenset()
    else:
        why = refused(JOBS[job], TARGETS[target])
        assert why.field == "target"
        if job is Firmware:
            assert why.problem == (
                "Choose a serial port or a UF2 drive, or let the tool find the board.")
        elif (job, OnDrive) in TOGETHER:
            assert why.problem == "Choose a drive for this job."
        else:
            assert why.problem == "Choose a serial port for this job."


class MyErase(Erase):
    pass


class MyPort(OnPort):
    pass


class MyDrive(DriveTarget):
    pass


class Word(str):
    """A text that equals a plain one and is another type."""


class MyWords(list):
    pass


@pytest.mark.parametrize("job", [MyErase(), Erase, {"job": "erase"}, "erase", None, COM7])
def test_a_job_is_exactly_one_of_the_nine(job):
    assert refused(job, COM7).field == "job"


@pytest.mark.parametrize("target", [MyPort("COM7"), OnPort, {"port": "COM7"}, "COM7", None,
                                    Erase()])
def test_a_target_is_exactly_one_of_the_four(target):
    assert refused(Erase(), target).field == "target"


def test_the_job_the_target_and_their_pair_are_looked_at_before_their_values():
    wrong = OwnFile("", "")

    assert refused(None, None, work_id="").field == "job"
    assert refused(wrong, None, work_id="").field == "target"
    assert refused(wrong, OnDrive(CARD), work_id="").field == "target"
    assert refused(wrong, OnPort(""), work_id="").field == "job.name"


FLASH = ASKS["a firmware on a port"]
UF2 = ASKS["a firmware on a UF2 drive"]
FOUND = ASKS["a firmware whose tool finds the board"]
FILE = ASKS["a file at a place"]
BACKUP = ASKS["a backup"]
RESTORE = ASKS["a restore"]
IMAGE = ASKS["a Pi image"]
SYSTEM = ASKS["an operating system from this computer"]
TAILS = ASKS["--flash-tails, an image from this computer"]

#: No text, or a text that is not a plain one.
NO_TEXT = [None, 7, b"COM7", ["COM7"], Confirm.ERASES_BOARD]
NO_NAME = [*NO_TEXT, "", " ", " COM7", "COM7 ", "COM7\n", "CO\tM7", "CO\x00M7", "CO\u200bM7"]
NO_HASH = [7, DIGEST.encode(), "", DIGEST.upper(), DIGEST[1:], DIGEST + "0", DIGEST + "\n",
           " " + DIGEST[1:], "g" * 64, "\u0663" * 64]
NO_FLAG = [None, 0, 1, "true", ""]
NO_NUMBER = [True, False, 1.0, "4096", "0x1000"]
#: It raises an error of its own when it is read.
RELEASED = memoryview(b"")
RELEASED.release()
#: Each field by the request it is looked at in: what is kept, and what is refused.
HELD_TO = [
    ("job.profile", FLASH, ["marauder", "flock-you", "a b"], NO_NAME),
    ("job.build", FLASH, ["", "Flipper Zero WiFi", "x" * 255],
     [value for value in NO_NAME if value != ""] + ["x" * 256]),
    ("job.board", FLASH, ["", "CatSniffer V3", "x" * 255],
     [value for value in NO_NAME if value != ""] + ["x" * 256]),
    ("job.mode", FLASH, [None, "app", "full"], ["", "App", "app ", Word("app"), 1, True, ["app"]]),
    ("job.erase_first", FLASH, [True, False], NO_FLAG),
    ("job.pre_backup", FLASH, [True, False], NO_FLAG),
    ("target.port", FLASH, ["COM7", "com7", "/dev/ttyUSB0", "/dev/cu.My Board"], NO_NAME),
    ("target.same_board", FLASH, [None, same_board, lambda: True], [True, False, "yes", 1]),
    ("target.volume", UF2, [None, "E:\\", "/Volumes/RPI RP2", " "],
     [*NO_TEXT[1:], "", "E:\\\x00"]),
    ("target.left_alone", UF2, ["", "COM7", " COM7 "], [*NO_TEXT, "COM7\nDone.", "\t"]),
    ("target.left_alone", FOUND, ["", "COM7", " COM7 "], [*NO_TEXT, "COM7\nDone.", "\t"]),
    ("job.name", FILE, ["mine.bin", "my file.bin", "a\\b.bin", " "],
     [*NO_TEXT, "", "a/b.bin", "/", "mine\x00.bin"]),
    ("job.sha256", FILE, [DIGEST, "0" * 64], [None, *NO_HASH]),
    ("job.place", FILE, [None, 0, 0x1000, 0x10000, 0x3F0000],
     [*NO_NUMBER, 1, 0xFFF, 0x1001, 0x10800, -1, -0x1000]),
    ("job.label", BACKUP, ["", "before the trip", "two\nlines", " ", "x" * 80],
     [*NO_TEXT, "x" * 81]),
    ("job.name", RESTORE, ["board.bin", " "], [*NO_TEXT, "", "a/b.bin", "board\x00.bin"]),
    ("job.sha256", RESTORE, [DIGEST], [None, *NO_HASH]),
    ("target.drive", IMAGE, [DRIVE], [CARD, None, DRIVE.device, MyDrive.from_card(CARD)]),
    ("job.of", IMAGE, ["pwnagotchi"], NO_NAME),
    ("job.name", IMAGE, ["a.img.xz", "x" * 255], [*NO_NAME, "x" * 256]),
    ("job.read_back", IMAGE, [True, False], NO_FLAG),
    ("job.of", SYSTEM, ["tails", "kali"], NO_NAME),
    ("job.local", SYSTEM, ["", "C:/images/a b.img", " ", "tails.img"], [*NO_TEXT, "a\x00.img"]),
    ("job.pinned", SYSTEM, [True, False], NO_FLAG),
    ("job.read_back", SYSTEM, [True, False], NO_FLAG),
    ("job.sha256", SYSTEM, [None, DIGEST], NO_HASH),
    ("job.signature", SYSTEM, ["", "a.sig"], [*NO_TEXT, "a\x00.sig"]),
    ("job.local", TAILS, ["", "tails.img"], [*NO_TEXT, "a\x00.img"]),
    ("job.read_back", TAILS, [True, False], NO_FLAG),
    ("job.sha256", TAILS, [None, DIGEST], NO_HASH),
    ("job.signature", TAILS, ["", "a.sig"], [*NO_TEXT, "a\x00.sig"]),
    ("work_id", FLASH, ["4f1c22aa", "a b"], [*NO_TEXT, "", "a\nb"]),
    ("baud", FLASH, [None, 1, 921600], [*NO_NUMBER, 0, -1, "921600"]),
    ("network", FLASH, [True, False], NO_FLAG),
    ("reviewed", FLASH, [None, PLAN], NO_HASH),
    ("consent", FLASH, [frozenset(), frozenset(Confirm)],
     [None, 7, "erases-board", ["erases-board"], {Confirm.ERASES_BOARD, None}, [[]],
      Confirm.ERASES_BOARD, Confirm, {Confirm.ERASES_BOARD: False},
      {Confirm.ERASES_BOARD: False}.keys(), {}.keys(), iter([Confirm.ERASES_BOARD]),
      MyWords([Confirm.ERASES_BOARD]), "", b"", range(0), RELEASED]),
]


#: Everything that a refusal can say. A route shows it to the person as it stands here.
SENTENCES = {
    "Choose a job that the app has.",
    "Choose a serial port or a UF2 drive, or let the tool find the board.",
    "Choose a serial port for this job.",
    "Choose a drive for this job.",
    "Choose a drive from the list.",
    "Choose an image of the release.",
    "Choose a serial port for the backup, or turn the backup off.",
    "Choose a serial port for this job and its backup. Leave out the drive.",
    "Use text.",
    "Do not leave this empty.",
    "Use at most 255 characters.",
    "Use at most 80 characters.",
    "Remove the characters that cannot be printed, such as a line break.",
    "Remove the space at the start or the end.",
    "Remove the null character.",
    "Use the name alone, without a slash.",
    "Use 64 lowercase hexadecimal digits.",
    "Use true or false.",
    "Use a whole number above 0.",
    "Use 0 or a higher multiple of 0x1000.",
    "Use a function, or leave this out.",
    "Use one of these words: app, full.",
    "Give a list of the confirmations that the app asks for.",
}
#: What is refused beside the values of HELD_TO, by its field.
NOT_TOGETHER = [
    ("job", Asks(None, COM7)),
    ("target", Asks(Erase(), OnDrive(DRIVE))),
    ("target", Asks(PI, COM7)),
    ("target", Asks(Firmware("marauder"), OnDrive(DRIVE))),
    ("job.pre_backup", Asks(Firmware("marauder", pre_backup=True), OnUf2Volume())),
    ("job.name", Asks(replace(PI, name=""), OnDrive(DRIVE))),
    ("target", Asks(Firmware("marauder", pre_backup=True), OnDrive(DRIVE))),
]


def asked_with(field: str, asks: Asks, value: Any) -> Request:
    part, _, name = field.rpartition(".")
    if not part:
        return asks.request(**{name: value})
    return asks._replace(**{part: replace(getattr(asks, part), **{name: value})}).request()


def value_of(made: Request, field: str) -> Any:
    for name in field.split("."):
        made = getattr(made, name)
    return made


@pytest.mark.parametrize(("field", "asks", "value"), [
    (field, asks, value) for field, asks, kept, _ in HELD_TO for value in kept])
def test_a_value_of_its_form_is_kept_as_it_is(field, asks, value):
    made = asked_with(field, asks, value)
    held = value_of(made, field)

    assert held == value and type(held) is type(value)
    beside = {one.name for one in fields(Request)} - {field.split(".")[0]}
    assert {name: getattr(made, name) for name in beside} == {
        name: getattr(asks.request(), name) for name in beside}


@pytest.mark.parametrize(("field", "asks", "value"), [
    (field, asks, value) for field, asks, _, wrong in HELD_TO for value in wrong])
def test_a_value_of_another_form_is_refused_by_its_field(field, asks, value):
    with pytest.raises(NotAsked) as why:
        asked_with(field, asks, value)

    assert why.value.field == field
    assert why.value.problem in SENTENCES and str(why.value) == f"{field}: {why.value.problem}"


def test_a_refusal_says_one_of_its_own_sentences_and_nothing_else():
    said = set()
    for field, asks in NOT_TOGETHER:
        why = refused(asks.job, asks.target)
        assert why.field == field
        said.add(why.problem)
    for field, asks, _, wrong in HELD_TO:
        for value in wrong:
            with pytest.raises(NotAsked) as why:
                asked_with(field, asks, value)
            said.add(why.value.problem)

    assert said == SENTENCES


def test_every_value_is_held_to_something():
    records = (*get_args(Job), *get_args(Target))

    assert set(module._HELD_TO) == set(records)
    for record in records:
        assert list(module._HELD_TO[record]) == [field.name for field in fields(record)]
    looked_at = {(type(getattr(asks, field.split(".")[0])), field.split(".")[1])
                 for field, asks, *_ in HELD_TO if "." in field}
    assert looked_at == {(record, field.name) for record in records for field in fields(record)}


@pytest.mark.parametrize("target", [OnUf2Volume(), FoundByTool()])
def test_a_backup_comes_first_only_on_a_port(target):
    why = refused(Firmware("meshtastic", pre_backup=True), target)
    assert why.field == "job.pre_backup"
    assert why.problem == "Choose a serial port for the backup, or turn the backup off."


def test_a_drive_cannot_take_a_firmware_backup():
    why = refused(Firmware("meshtastic", pre_backup=True), OnDrive(DRIVE))
    assert why.field == "target"
    assert why.problem == "Choose a serial port for this job and its backup. Leave out the drive."


@pytest.mark.parametrize(("job", "field", "value"), [
    (PI, "local", "a.img"), (PI, "pinned", False), (PI, "sha256", "bad"),
    (PI, "sha256", DIGEST), (PI, "signature", "a.sig"), (SYSTEM.job, "name", "a.img"),
    (TAILS.job, "of", "tails"), (TAILS.job, "name", " tails.img"), (TAILS.job, "pinned", False)])
def test_an_unexpected_field_is_refused_before_its_value_is_checked(job, field, value):
    with pytest.raises(TypeError, match=field):
        replace(job, **{field: value})


@pytest.mark.parametrize(("image", "required", "defaults"), [
    (PiImage, ("pi", "pi.img"), {"read_back": True}),
    (SystemImage, ("tails",), {"local": "", "pinned": False, "sha256": None,
                              "signature": "", "read_back": True}),
    (TailsImage, (), {"local": "", "sha256": None, "signature": "", "read_back": True})])
def test_image_options_are_keyword_only(image, required, defaults):
    job = image(*required)
    assert {f.name: getattr(job, f.name) for f in fields(job) if f.kw_only} == defaults
    assert job.read_back is True
    with pytest.raises(TypeError):
        image(*required, False)


def test_a_pi_image_needs_a_release_name():
    with pytest.raises(TypeError, match="name"):
        PiImage("pi")
    assert refused(PiImage("pi", ""), OnDrive(DRIVE)).problem == "Choose an image of the release."


@pytest.mark.parametrize(("local", "sha256", "signature", "read_back"), product(
    ["", "tails.img"], [None, DIGEST], ["", "a.sig"], [True, False]))
def test_the_two_ways_to_a_tails_stick_are_two_requests(local, sha256, signature, read_back):
    options = dict(local=local, sha256=sha256, signature=signature, read_back=read_back)
    target = OnDrive(DRIVE)
    catalogue = ask(SystemImage("tails", **options), target, work_id="4f1c22aa")
    feed = ask(TailsImage(**options), target, work_id="4f1c22aa")

    assert type(catalogue.job) is SystemImage and type(feed.job) is TailsImage
    assert catalogue != feed


def test_a_place_is_held_to_what_the_engine_takes():
    assert module._SECTOR_BYTES == flash_core.SECTOR_BYTES
    for at in (0, 1, 0x800, 0xFFF, 0x1000, 0x1001, 0x2000, 0x10000, 0x10001, -0x1000):
        try:
            taken = flash_engine.place_named(at) == at
        except flash_engine.NotAPlace:
            taken = False
        if taken:
            assert asked_with("job.place", FILE, at).job.place == at
        else:
            assert refused(replace(FILE.job, place=at), COM7).field == "job.place"


@pytest.mark.parametrize("value", [DIGEST, "0123456789abcdef" * 4, *NO_HASH])
def test_a_hash_is_held_to_what_the_flash_core_takes(value):
    if flash_core.valid_sha256(value):
        assert asked_with("job.sha256", RESTORE, value).job.sha256 == value
    else:
        assert refused(Restore("board.bin", value), COM7).field == "job.sha256"


SECRET = "hunter2"


@pytest.mark.parametrize(("field", "asks", "value"), [
    ("job.profile", FLASH, SECRET + " "),
    ("job.build", FLASH, SECRET + " "),
    ("job.board", FLASH, SECRET + " "),
    ("job.mode", FLASH, SECRET),
    ("target.port", FLASH, f"/dev/{SECRET}\n"),
    ("target.volume", UF2, f"/Volumes/{SECRET}\x00"),
    ("target.left_alone", UF2, f"{SECRET}\n"),
    ("target.drive", IMAGE, {"device": SECRET}),
    ("job.name", FILE, f"C:/Users/{SECRET}/mine.bin"),
    ("job.sha256", FILE, SECRET.ljust(64, "0")),
    ("job.label", BACKUP, SECRET * 80),
    ("job.of", IMAGE, SECRET + " "),
    ("job.local", SYSTEM, f"C:/Users/{SECRET}/a.img\x00"),
    ("job.signature", SYSTEM, f"C:/Users/{SECRET}/a.sig\x00"),
    ("work_id", FLASH, f"{SECRET}\n"),
    ("baud", FLASH, SECRET),
    ("reviewed", FLASH, SECRET),
    ("consent", FLASH, [SECRET]),
])
def test_a_refusal_never_repeats_the_value(field, asks, value):
    with pytest.raises(NotAsked) as why:
        asked_with(field, asks, value)

    assert why.value.field == field
    assert not told(why.value)


def told(why: NotAsked) -> list[str]:
    """Each form of *why* that has the secret in it."""
    said = [str(why), repr(why), "".join(traceback.format_exception(why))]
    return [words for words in said if SECRET in words]


#: The name of a type can be a person's too, as that of a record made from their own file.
THEIRS = dataclasses.make_dataclass(SECRET, [])()


@pytest.mark.parametrize(("field", "ask_it"), [
    ("job", lambda: ask(THEIRS, COM7, work_id="4f1c22aa")),
    *(("target", lambda job=job: ask(job, THEIRS, work_id="4f1c22aa")) for job in JOBS.values()),
    *((field, lambda field=field, asks=asks: asked_with(field, asks, THEIRS))
      for field, asks, *_ in HELD_TO),
    ("consent", lambda: ask(Erase(), COM7, work_id="4f1c22aa", consent=[THEIRS])),
])
def test_a_refusal_never_names_a_type(field, ask_it):
    with pytest.raises(NotAsked) as why:
        ask_it()

    assert why.value.field == field and why.value.problem in SENTENCES
    assert not told(why.value)


def test_a_refusal_has_no_earlier_error_behind_it():
    try:
        raise ValueError(SECRET)
    except ValueError:
        why = refused(Restore("board.bin", sha256=""), COM7)

    assert why.__context__ is None and why.__cause__ is None
    assert not told(why)


def test_the_words_of_consent():
    assert {word.name: word.value for word in Confirm} == {
        "ERASES_BOARD": "erases-board",
        "WRITES_AT_A_PLACE": "writes-at-a-place",
        "ERASES_DRIVE": "erases-drive",
        "REPLACES_FIRMWARE": "replaces-firmware",
        "UNPROVEN_TOOL": "unproven-tool",
        "UNVERIFIED_IMAGE": "unverified-image",
    }


def test_a_word_goes_into_json_as_its_text():
    made = ASKS["/api/os/work, local"].request()

    assert json.dumps(sorted(made.consent)) == '["erases-drive", "unverified-image"]'


@pytest.mark.parametrize("words", [
    [Confirm.ERASES_BOARD, "erases-board"], ["erases-board", Confirm.ERASES_BOARD]])
def test_a_text_does_not_pass_beside_the_word_it_equals(words):
    assert refused(Erase(), COM7, consent=words).field == "consent"


@pytest.mark.parametrize("kind", [list, set])
def test_what_the_caller_does_to_its_words_afterwards_changes_nothing(kind):
    words = kind([Confirm.ERASES_BOARD])
    made = ask(Erase(), COM7, work_id="4f1c22aa", consent=words)

    words.clear()

    assert made.consent == {Confirm.ERASES_BOARD}


class MyRequest(Request):
    __slots__ = ()


#: It can be pickled, so that a refusal is not one of the function it holds.
PLAIN = ask(Erase(), OnPort("COM7"), work_id="4f1c22aa", consent={Confirm.ERASES_BOARD})
VALUES = {field.name: getattr(PLAIN, field.name) for field in fields(Request)}


@pytest.mark.parametrize("make", [
    lambda: Request(),
    lambda: Request(**VALUES),
    lambda: Request(*VALUES.values()),
    lambda: MyRequest(),
    lambda: MyRequest(**VALUES),
    lambda: copy.copy(PLAIN),
    lambda: copy.deepcopy(PLAIN),
    lambda: replace(PLAIN),
    lambda: replace(PLAIN, consent=frozenset()),
    lambda: PLAIN.__setstate__(list(VALUES.values())),
    *(lambda protocol=protocol: pickle.loads(pickle.dumps(PLAIN, protocol))
      for protocol in range(pickle.HIGHEST_PROTOCOL + 1)),
], ids=["with nothing", "by name", "in order", "a subclass", "a subclass by name", "copy",
        "deepcopy", "replace", "replace with a change", "a state set again",
        *(f"pickle {protocol}" for protocol in range(pickle.HIGHEST_PROTOCOL + 1))])
def test_a_request_is_made_by_ask_only(make):
    with pytest.raises(TypeError, match="ask"):
        make()


def test_a_request_made_around_ask_says_nothing():
    empty = object.__new__(Request)

    for name in VALUES:
        with pytest.raises(AttributeError):
            getattr(empty, name)


@pytest.mark.parametrize("record", [
    PLAIN, *JOBS.values(), *TARGETS.values(), DRIVE], ids=lambda record: type(record).__name__)
def test_nothing_of_a_request_can_be_changed(record):
    assert dataclasses.is_dataclass(record) and not hasattr(record, "__dict__")
    for field in fields(record):
        before = getattr(record, field.name)
        with pytest.raises(FrozenInstanceError):
            setattr(record, field.name, before)
        with pytest.raises(FrozenInstanceError):
            delattr(record, field.name)
        assert getattr(record, field.name) is before


def test_the_module_brings_neither_the_flash_core_nor_the_engine():
    done = subprocess.run(
        [sys.executable, "-c",
         "import sys, src.core.firmware.request; "
         "print(*sorted({'src.core.flash_core', 'src.core.flash_engine'} & set(sys.modules)))"],
        cwd=ROOT, capture_output=True, text=True, timeout=120)

    assert (done.returncode, done.stdout.strip()) == (0, ""), done.stderr
