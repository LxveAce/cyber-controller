"""The plans of the two ways to flash that start no tool: a copy to the drive of a board's UF2
bootloader, and an image written to a drive. They are held to what the old path does
(``tests/golden/flash``), and each difference stands in ``intended/doorplans.json`` with its
reason.
"""
from __future__ import annotations

import builtins
import collections
import io
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import replace
from functools import cache
from pathlib import Path

import pytest

from src.core import firmware_file, flash_badges
from src.core.backends.sd_backend import DriveTarget
from src.core.firmware import registry
from src.core.firmware.backend import NoOptions, Planned, Program
from src.core.firmware.backends import cc2538, drive, esptool, nrfutil, uf2
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import (
    Build,
    CopyToVolume,
    Expect,
    File,
    Known,
    Plan,
    Port,
    Release,
    RunTool,
    WriteDrive,
    dry_run,
    resolve,
)
from src.core.firmware.request import (
    Confirm,
    Erase,
    Firmware,
    OnDrive,
    OnPort,
    OnUf2Volume,
    PiImage,
    Restore,
    SystemImage,
    TailsImage,
    ask,
)
from src.core.firmware.schema import How
from tests.golden.flash import cases as rules
from tests.golden.flash import record
from tests.test_plan_equals_record import DRIVE, FLASH, SHA, _recorded, _registry, _unlike, _work_in

JOBS, BSL, NORDIC, DFU = (
    FLASH / "jobs", FLASH / "tools" / "bsl", FLASH / "tools" / "nordic", FLASH / "tools" / "dfu")
E_DRIVE = {"E:\\": "E:\\ (Model: Stand-in, Board-ID: STAND-IN-0)"}


def _with_profile(name: str, **changes) -> registry.Registry:
    """A registry with the one firmware *name*, changed."""
    profile = replace(_registry().profiles[name], **changes)
    return registry.Registry({profile.id: profile}, (), frozenset())


@pytest.mark.parametrize("job, backend, planner, word", [
    (Erase(), esptool, "plan_erase", Confirm.ERASES_BOARD),
    (Restore("backup.bin", SHA), esptool, "plan_restore", Confirm.ERASES_BOARD),
    (Firmware("marauder"), uf2, "plan_flash", Confirm.UNPROVEN_TOOL),
], ids=["an erase", "a restore", "a firmware of a way that is not offered"])
def test_a_question_is_asked_only_of_a_job_that_a_yes_would_start(
        monkeypatch, job, backend, planner, word):
    known = Known(
        _with_profile("marauder", flash=How("uf2", NoOptions()), chip=""),
        release=Release((Build("one.bin", "esp32"),)), file=Build("backup.bin"))
    request = ask(job, OnPort("COM7"), work_id="w1")

    monkeypatch.setattr(backend, planner, lambda asked: Refused("It cannot be done.", "no way"),
                        raising=False)
    assert resolve(request, known) == Refused("It cannot be done.", "no way")

    monkeypatch.setattr(backend, planner, lambda asked: Planned((), RunTool(
        Program(("tool",)), (Port(),), "writes board")), raising=False)
    asked = resolve(request, known)
    assert isinstance(asked, Refused) and asked.ask is word and not _work_in(asked)
    yes = ask(job, OnPort("COM7"), work_id="w1", consent=[word])
    assert isinstance(resolve(yes, known), Plan)


INTENDED = json.loads((FLASH / "intended" / "doorplans.json").read_text(encoding="utf-8"))


@cache
def _stored(folder: Path) -> dict:
    return record.read(folder)[1]


def _single_cases(folder: Path) -> list:
    return [record._single(said) for said in record._asked_in(folder)["cases"]]


def _unlike_the_record(folder: Path, key: str, answer: Plan | Refused) -> dict:
    """Where *answer* is not what the old path did in the case *key*: each field, with both."""
    if isinstance(answer, Refused):
        files, refused = [], {
            "message": answer.reason, "choose_from": [each.name for each in answer.choose_from],
            "try_mode": answer.try_mode}
    else:
        write = answer.write
        place = write.volume if isinstance(write, CopyToVolume) else write.drive.device
        files, refused = [{"place": place, "role": file.role, "name": file.name,
                           "source": file.url} for file in answer.files], None
    old = _recorded(_stored(folder)[key])
    for file in old["files"]:
        file.pop("pin")
    assert not old["starts"], key
    return {field: (before, now) for field, before, now in _unlike(
        {"files": old["files"], "refused": old["refused"]}, {"files": files, "refused": refused})}


def _meant(key: str) -> dict:
    return {one["field"]: (one["old"], one["new"]) for one in INTENDED if one["case"] == key}


def _counted(folder: Path, answers: dict, later: dict[str, str]) -> collections.Counter:
    """How many of *answers*, each by its case, are what the old path did, are meant to differ, or
    are a plan where the old path refused what it had fetched or read. *later* has the words of
    those refusals by the end of the case's key."""
    counts = collections.Counter()
    for key, answer in answers.items():
        words = next((words for end, words in later.items() if key.endswith(end)), "")
        if words:
            assert isinstance(answer, Plan) and not _meant(key), key
            assert re.search(words, _stored(folder)[key].refused["message"]), key
            counts["later"] += 1
            continue
        found = _unlike_the_record(folder, key, answer)
        assert found == _meant(key), key
        counts["intended" if found else "equal"] += 1
    return counts


def _mesh_builds(listing_name: str) -> tuple[Build, ...]:
    listing = record.listing_of(JOBS, listing_name)
    return tuple(
        Build(found["name"], found["chip"], found.get("label", ""), found["url"], listing.tag,
              backend=found.get("flash_method", ""), size=found.get("size"),
              digest=found.get("digest", ""), member=found.get("zip_member", ""))
        for found in record._release_of("meshtastic", listing)._resolved())


def test_the_uf2_builds_of_a_release_are_planned_as_the_old_path_copied_them():
    cases = [case for case in _single_cases(JOBS) if case.profile == "meshtastic"]
    # A person's own file for a UF2 drive is no job that a request can name.
    listed = [case for case in cases if not case.request.file]
    assert (len(cases), len(listed)) == (24, 11)
    answers = {}
    for case in listed:
        request = ask(Firmware("meshtastic", case.request.build, mode=case.request.mode),
                      OnUf2Volume(), work_id="w1", consent=[Confirm.UNPROVEN_TOOL])
        answers[case.key] = resolve(request, Known(
            _registry(), release=Release(_mesh_builds(case.listing)), volumes=E_DRIVE,
            programs={"esptool": Program(rules.ESPTOOL, "bundled", "5.3.0")}))
    assert _counted(JOBS, answers, {
        "/nothing kept": "GitHub could not be reached",
        "/only the list kept": "GitHub could not be reached",
        "/the app altered": "Its SHA-256 differs",
        "/an empty file": "is empty or cannot be read",
    }) == {"equal": 4, "later": 4, "intended": 3}


def test_a_uf2_file_is_held_to_its_kind_its_chip_and_its_pin():
    build = replace(next(build for build in _mesh_builds("mesh") if "pico2-" in build.name),
                    pin=SHA)
    plan = resolve(
        ask(Firmware("meshtastic", build.name), OnUf2Volume(), work_id="w1",
            consent=[Confirm.UNPROVEN_TOOL]),
        Known(_registry(), release=Release((build,)), volumes=E_DRIVE,
              programs={"esptool": Program(rules.ESPTOOL, "bundled", "5.3.0")}))
    file, = plan.files
    assert file.expect == Expect(firmware_file.UF2, "rp2350", SHA)
    assert (file.member, file.size, file.digest) == (build.member, build.size, build.digest)
    assert plan.write == CopyToVolume(File("firmware"), "E:\\")


def test_a_copy_that_is_asked_to_erase_first_is_refused():
    job = Firmware("whad_butterfly", board=MDK.board, erase_first=True)
    answer = resolve(ask(job, OnUf2Volume(), work_id="w1"), Known(
        _registry(), release=MDK.release(MDK.file), volumes=E_DRIVE))
    assert answer == Refused(
        "Nothing was written. A copy to a UF2 drive erases nothing first. Leave the erase out.",
        "mode", chip="nrf52840")


class _Uf2Board:
    """A board that takes a UF2 file, of a firmware whose other board takes another file."""

    def __init__(self, profile, board, chip, file, others, listed_as, label, at) -> None:
        self.profile, self.board, self.chip, self.file = profile, board, chip, file
        self.others, self.listed_as, self.label, self.at = others, listed_as, label, at

    def release(self, *names: str) -> Release:
        """Its listing with the files *names*, each for the chip that the profile gives them all."""
        return Release(tuple(
            Build(name, self.listed_as, url=f"https://github.com/{self.at}/{name}")
            for name in names))

    def planned(self, *names: str, board: str | None = None, build: str = "") -> Plan | Refused:
        job = Firmware(self.profile, build, board=self.board if board is None else board)
        return resolve(ask(job, OnUf2Volume(), work_id="w1", consent=[Confirm.UNPROVEN_TOOL]),
                       Known(_registry(), release=self.release(*names), volumes=E_DRIVE))


BRIDGE = _Uf2Board("catsniffer", "CatSniffer V3 (RP2040 USB bridge)", "rp2040",
                   "catsniffer-v3.1.0.1.uf2", "sniffer_fw_Catsniffer_v3.x.hex", "cc1352p7", "",
                   "ElectronicCats/CatSniffer-Firmware/releases/download/v3.1.0.1")
MDK = _Uf2Board("whad_butterfly", "Makerdiary nRF52840 MDK USB Dongle", "nrf52840",
                "butterfly-mdk-fwupgrade.uf2", "butterfly-fwupgrade.zip", "nrf52840", "lab-only",
                "whad-team/butterfly/releases/download/fixture")
UF2_BOARDS = pytest.mark.parametrize("one", [BRIDGE, MDK], ids=["catsniffer", "whad_butterfly"])


@UF2_BOARDS
def test_a_named_uf2_board_gets_its_own_file(one):
    plan = one.planned(one.file)
    assert (plan.backend, plan.board, plan.chip, plan.danger) == (
        "uf2", one.board, one.chip, one.label)
    assert plan.write == CopyToVolume(File("firmware"), "E:\\")
    file, = plan.files
    assert (file.name, file.expect.kind, file.expect.chip) == (
        one.file, firmware_file.UF2, one.chip)
    for names in ((one.others, one.file), (one.file, one.others)):
        assert one.planned(*names) == plan
    assert one.planned(one.others, one.file, build=one.file).files == plan.files


@UF2_BOARDS
@pytest.mark.parametrize("change", [
    lambda one: (), lambda one: (one.others,), lambda one: (one.file + "2",),
    lambda one: ("a" + one.file,), lambda one: ("catsniffer-v3.2.0.0.uf2",)],
    ids=["nothing", "the other board's", "a longer end", "a longer start", "another version"])
def test_a_named_board_without_its_file_gets_no_other(one, change):
    answer = one.planned(*change(one))
    assert answer == Refused(
        "Nothing was written. The latest release of this firmware has no file for "
        f"{one.board}.", "no build", chip=one.chip)
    assert not _work_in(answer)


def _tool(monkeypatch, *modules) -> None:
    """A plan function for backends whose own is not what is looked at."""
    for module in modules:
        monkeypatch.setattr(module, "plan_flash", lambda asked: Planned((), RunTool(
            Program(("tool",)), ("write",), "writes board")), raising=False)


@pytest.mark.parametrize("one, board, backend", [
    (BRIDGE, "CatSniffer V3 (CC1352P7 radio)", "cc2538_bsl"),
    (MDK, "Nordic nRF52840 Dongle (PCA10059)", "nrf_dfu")], ids=["catsniffer", "whad_butterfly"])
def test_the_other_board_keeps_its_own_way(monkeypatch, one, board, backend):
    _tool(monkeypatch, cc2538, nrfutil)
    plan = one.planned(one.others, board=board)
    assert (plan.backend, plan.board, plan.build.name) == (backend, board, one.others)


def test_a_board_of_another_way_gets_its_own_file_too(monkeypatch):
    _tool(monkeypatch, nrfutil)
    dongle = "Nordic nRF52840 Dongle (PCA10059)"
    assert MDK.planned(MDK.file, MDK.others, board=dongle).build.name == MDK.others
    assert "has no file for Nordic nRF52840 Dongle" in MDK.planned(MDK.file, board=dongle).reason


def test_with_no_board_named_the_choice_is_as_it_was(monkeypatch):
    _tool(monkeypatch, cc2538)
    plan = BRIDGE.planned(BRIDGE.others, board="")
    assert (plan.build.name, plan.backend) == (BRIDGE.others, "cc2538_bsl")
    assert BRIDGE.planned(BRIDGE.file, board="").build.name == BRIDGE.file
    both = BRIDGE.planned(BRIDGE.others, BRIDGE.file, board="")
    assert both.why == "choose a build" and "has 2 builds." in both.reason
    assert [build.name for build in both.choose_from] == [BRIDGE.others, BRIDGE.file]


def test_the_file_of_one_of_two_boards_of_a_chip_is_not_written_for_no_board(monkeypatch):
    _tool(monkeypatch, nrfutil)
    for names in ((MDK.others,), (MDK.others, MDK.file)):
        answer = MDK.planned(*names, board="")
        assert (answer.reason, answer.why) == (
            "Nothing was written. This firmware's one build here is for Nordic nRF52840 Dongle "
            "(PCA10059). Name it to flash it.", "choose a build")
        assert [build.name for build in answer.choose_from] == [MDK.others]
    alone = MDK.planned(MDK.file, board="")
    assert (alone.why, alone.choose_from) == ("no board", ())
    assert alone.reason == (
        f"Nothing was written. {MDK.file} is for {MDK.board}. Choose that board to flash it.")


@pytest.mark.parametrize("folder, key, one", [
    (BSL, "catsniffer/chip not read/full/catsniffer-v3.1.0.1.uf2/cc2538-bsl", BRIDGE),
    (BSL, "catsniffer/bridge only", BRIDGE),
    (NORDIC, "whad_butterfly/lab-only/uf2 only", MDK)])
def test_a_named_uf2_board_is_not_told_what_it_is_told_today(folder, key, one):
    case = next(case for case in _single_cases(folder) if case.key == key)
    names = [file["name"] for file in record.listing_of(folder, case.listing).files]
    found = _unlike_the_record(folder, key, one.planned(*names, build=case.request.build))
    assert found and found == _meant(key)


PI = "pwnagotchi"


@pytest.mark.parametrize("target", [OnPort("COM7"), OnUf2Volume()], ids=["a port", "a volume"])
@pytest.mark.parametrize("firmware, words, why", [
    (PI, "SD_CARD", "sd card"), ("raspyjack", "NO_IMAGE", "no image"),
    ("kali_arm", "NO_IMAGE", "no image")])
def test_a_flash_of_an_sd_card_firmware_is_refused_with_no_question(target, firmware, words, why):
    answer = resolve(ask(Firmware(firmware), target, work_id="w1"), Known(_registry()))
    assert (answer.reason, answer.why, answer.ask) == (
        f"Nothing was written. {getattr(drive, words)}", why, None)
    if firmware == PI:
        told = _stored(DFU)["sd-image/chip not read/full/no build named"].refused["message"]
        assert answer.reason == told


@pytest.mark.parametrize("name", ["SD_CARD", "NO_IMAGE", "NO_FLASHABLE_IMAGE"])
def test_the_firmware_list_and_the_plan_have_the_same_words(name):
    assert getattr(flash_badges, name) is getattr(drive, name)


def _image(job, *, card=DRIVE, consent=(Confirm.ERASES_DRIVE,), known=None, **facts):
    return resolve(ask(job, OnDrive(card), work_id="w1", consent=list(consent)),
                   Known(known or _registry(), **facts))


def _drive_case(case, *words: Confirm) -> Plan | Refused:
    """The drive case *case* of the record, asked as it was, with *words* said yes to as well."""
    asked, check = case.request, case.request.image_check
    card = DriveTarget.from_card(record._card(asked.place))
    consent = (*words, Confirm.ERASES_DRIVE) if check != "no confirmation" else words
    if asked.job == "drive":
        # The old writer took an image under the id of any firmware. A plan takes a Pi firmware's.
        listed = tuple(Build(name, url=record._image_address(name)) for name in (
            "one.img", "two.img.xz", "three.img.gz", "four.zip", "other.bin"))
        return _image(PiImage(PI, asked.build), card=card, consent=consent,
                      release=Release(listed))
    not_checked = {
        "no checksum": "This image was given with no SHA-256 to hold it to.",
        "signature unavailable": "The signature of this image could not be checked."}.get(check, "")
    path = f"C:\\Users\\someone\\{asked.file}"
    job = (SystemImage(asked.file.rpartition(".")[0], local=path) if asked.job == "os"
           else TailsImage(local=path))
    return _image(job, card=card, consent=consent, file=Build(
        asked.file, pin=None if check == "no checksum" else SHA, not_checked=not_checked))


def _drive_cases() -> list:
    return [case for case in _single_cases(JOBS) if case.request.job in ("drive", "os", "tails")]


def test_the_images_of_the_record_go_to_the_drive_they_went_to():
    cases = _drive_cases()
    assert collections.Counter(case.request.job for case in cases) == {
        "drive": 7, "os": 7, "tails": 9}
    assert _counted(JOBS, {case.key: _drive_case(case) for case in cases}, {
        "/other.bin/at drive one": "unsupported archive format",
        "/nothing kept": r"^\[sd\] flash failed: The download failed\. Check the connection\.$",
        "/another drive": "the chosen drive is 'drive one', not 'another drive'",
        "/wrong size": "image changed after verification",
        "/wrong digest": "image changed after verification|does not match the expected checksum",
        "/missing file": "image not found",
        "/tails.iso/at drive one": "must be a .img",
    }) == {"equal": 9, "later": 8, "intended": 6}


@pytest.mark.parametrize("check", ["no checksum", "signature unavailable"])
def test_an_unverified_image_goes_on_with_a_yes(check):
    case = next(case for case in _drive_cases() if case.request.image_check == check)
    assert _drive_case(case).ask is Confirm.UNVERIFIED_IMAGE
    assert not _unlike_the_record(JOBS, case.key, _drive_case(case, Confirm.UNVERIFIED_IMAGE))


ONE = Release((Build("one.img", pin=SHA),))


@pytest.mark.parametrize("job", [
    PiImage(PI, "one.img", read_back=False), SystemImage("tails"), TailsImage()],
    ids=["a Pi image", "a system image", "Tails"])
def test_a_drive_plan_has_the_image_its_pin_and_the_whole_drive(job):
    build = Build("one.img", url="https://github.com/a/one.img", size=5, digest="sha256:x", pin=SHA)
    plan = _image(job, release=Release((build,)), file=build)
    file, = plan.files
    assert (file.role, file.name, file.url, file.size, file.digest) == (
        "drive image", "one.img", build.url, 5, "sha256:x")
    assert file.expect == Expect("drive image", sha256=SHA)
    assert plan.write == WriteDrive(File("drive image"), DRIVE, job.read_back)


@pytest.mark.parametrize("kind", [lambda **given: SystemImage("tails", **given), TailsImage],
                         ids=["a system image", "Tails"])
def test_an_image_is_held_to_the_sha256_that_was_asked_for(kind):
    for pin in (None, SHA):
        plan = _image(kind(sha256=SHA), file=Build("tails.img", pin=pin))
        assert plan.files[0].expect.sha256 == SHA
    for consent in ((), (Confirm.ERASES_DRIVE,)):
        answer = _image(kind(sha256="b" * 64), consent=consent, file=Build("tails.img", pin=SHA))
        assert (answer.why, answer.ask) == ("another file", None) and not _work_in(answer)
        assert answer.reason == (
            "Nothing was written. The SHA-256 you gave is not the one that tails.img is known by.")


@pytest.mark.parametrize("job, facts, reason, why", [
    (PiImage("marauder", "one.img"), {"release": ONE},
     "No SD card image here goes by marauder.", "no firmware"),
    (PiImage("no_such", "one.img"), {"release": ONE},
     "No SD card image here goes by no_such.", "no firmware"),
    (SystemImage("tails"), {}, "The image to write is not known.", "no file"),
    (TailsImage(), {}, "The image to write is not known.", "no file"),
], ids=["not an SD card firmware", "no firmware", "a system image", "Tails"])
def test_a_drive_image_that_is_not_known_is_refused_with_no_question(job, facts, reason, why):
    for consent in ((), (Confirm.ERASES_DRIVE,)):
        answer = _image(job, consent=consent, **facts)
        assert answer == Refused(f"Nothing was written. {reason}", why)
        assert not _work_in(answer)


def test_an_image_the_release_has_not_is_told_with_its_list_before_the_question():
    answer = _image(PiImage(PI, "two.img"), consent=(), release=ONE)
    assert (answer.why, answer.ask) == ("choose a build", None)
    assert [image.name for image in answer.choose_from] == ["one.img"]


def test_a_pi_firmware_whose_file_cannot_be_read_is_told_so():
    error = registry.LoadError(Path("mine.json"), "flash", "is missing")
    shelf = registry.Registry({}, (error,), frozenset())
    assert _image(PiImage("mine", "one.img"), known=shelf, release=ONE) == Refused(
        f"Nothing was written. {error.words()}", "unreadable")


def test_a_pi_image_has_the_label_of_its_firmware_and_is_not_refused_for_it():
    plan = _image(PiImage(PI, "one.img"), release=ONE, known=_with_profile(PI, danger="lab-only"))
    assert isinstance(plan, Plan)
    assert (plan.profile, plan.danger) == (PI, "lab-only")


def test_the_image_of_a_firmware_that_deauthenticates_by_itself_has_its_label():
    assert _image(PiImage(PI, "one.img"), release=ONE).danger == "lab-only"


class _Opened(AssertionError):
    pass


OPENS_NOTHING = {
    "a copy": (Firmware("whad_butterfly", board=MDK.board), OnUf2Volume(), False),
    "a Pi image": (PiImage(PI, "one.img"), OnDrive(DRIVE), False),
    "a system image": (SystemImage("tails"), OnDrive(DRIVE), False),
    "Tails": (TailsImage(), OnDrive(DRIVE), False),
    "an SD card firmware": (Firmware(PI), OnPort("COM7"), True)}


@pytest.mark.parametrize("what", OPENS_NOTHING)
def test_a_dry_run_of_either_way_opens_nothing(monkeypatch, what):
    job, target, refused = OPENS_NOTHING[what]
    request = ask(job, target, work_id="w1", consent=list(Confirm))
    shelf = _registry()
    release = Release((*MDK.release(MDK.file).builds, *ONE.builds))

    def opened(*_args, **_kwargs):
        raise _Opened

    import serial
    for owner, names in {
            builtins: ("open",), io: ("open", "open_code"),
            os: ("open", "stat", "listdir", "scandir", "system", "startfile", "popen"),
            socket: ("socket", "create_connection", "getaddrinfo"),
            subprocess: ("Popen", "run"), serial: ("Serial",)}.items():
        for name in names:
            monkeypatch.setattr(owner, name, opened, raising=False)
    try:
        with pytest.raises(_Opened):
            open("a file")
        told = dry_run(request, shelf, release=release, file=Build("tails.img", pin=SHA),
                       volumes=E_DRIVE)
    finally:
        monkeypatch.undo()
    assert told["refused"] is refused, told
    json.dumps(told)


#: As ``A_FIRST_PLAN`` of the plan's own test does it: a process that has just started plans each
#: job, and what Python tells its audit hooks meanwhile is printed.
FIRST_PLANS = """
import json, sys
from src.core.backends.sd_backend import DriveTarget
from src.core.firmware import backend, plan, registry
from src.core.firmware.request import (
    Confirm, Firmware, OnDrive, OnPort, OnUf2Volume, PiImage, SystemImage, TailsImage, ask)
from src.core.resources import resource_path

firmwares = registry.load(resource_path("src", "config", "profiles"))
backend.backends.cache_clear()
card = OnDrive(DriveTarget(
    device="drive one", name="A card", size=1, bus="USB", removable=True, identity="one",
    medium_id="m", disk_id="d", system=False, boot=False, fixed=False, labels=(),
    labels_known=True))
known = {
    "release": plan.Release((plan.Build("butterfly-mdk-fwupgrade.uf2", "nrf52840"),
                             plan.Build("one.img"))),
    "file": plan.Build("tails.img"), "volumes": {"E:\\\\": ""}}
jobs = (
    (Firmware("whad_butterfly", board="Makerdiary nRF52840 MDK USB Dongle"), OnUf2Volume()),
    (PiImage("pwnagotchi", "one.img"), card), (SystemImage("tails"), card), (TailsImage(), card),
    (Firmware("pwnagotchi"), OnPort("COM7")))
seen, watch, refused = [], True, []
sys.addaudithook(lambda event, args: watch and seen.append(event))
for job, target in jobs:
    told = plan.dry_run(ask(job, target, work_id="w1", consent=list(Confirm)), firmwares, **known)
    refused.append(told["refused"])
watch = False
assert refused == [False, False, False, False, True], refused
looked = ("open", "import", "os.", "socket.", "subprocess.", "winreg.", "ctypes.", "glob.")
print(json.dumps([event for event in seen if event.startswith(looked)]))
"""


def test_the_first_dry_runs_of_a_process_open_nothing():
    done = subprocess.run([sys.executable, "-c", FIRST_PLANS], cwd=Path(__file__).parents[1],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == []


def test_each_intended_difference_is_of_one_case_and_says_why():
    """That each still is a difference is held where its case is compared."""
    compared = {case.key for case in _single_cases(JOBS)
                if case.profile == "meshtastic" and not case.request.file
                or case.request.job in ("drive", "os", "tails")}
    boards = {"catsniffer/chip not read/full/catsniffer-v3.1.0.1.uf2/cc2538-bsl",
              "catsniffer/bridge only", "whad_butterfly/lab-only/uf2 only"}
    for one in INTENDED:
        assert set(one) == {"case", "field", "old", "new", "reason"}
        assert one["case"] in compared | boards
        assert sum(one["case"] in _stored(folder) for folder in (JOBS, BSL, NORDIC)) == 1
        assert one["reason"] and one["old"] != one["new"]
    named = [(one["case"], one["field"]) for one in INTENDED]
    assert len(set(named)) == len(named)
