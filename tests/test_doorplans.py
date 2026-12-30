"""The plans of the two ways to flash that start no tool: a copy to the drive of a board's UF2
bootloader, and an image written to a drive. They are held to what the old path does
(``tests/golden/flash``), and each difference stands in ``intended/doorplans.json`` with its
reason.
"""
from __future__ import annotations

import collections
import json
import re
from dataclasses import replace
from functools import cache
from pathlib import Path

import pytest

from src.core import firmware_file
from src.core.firmware import registry
from src.core.firmware.backend import NoOptions, Planned, Program
from src.core.firmware.backends import cc2538, esptool, nrfutil, uf2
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
    resolve,
)
from src.core.firmware.request import (
    Confirm,
    Erase,
    Firmware,
    OnPort,
    OnUf2Volume,
    Restore,
    ask,
)
from src.core.firmware.schema import How
from tests.golden.flash import cases as rules
from tests.golden.flash import record
from tests.test_plan_equals_record import FLASH, SHA, _recorded, _registry, _unlike, _work_in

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


@UF2_BOARDS
def test_with_no_board_named_the_choice_is_as_it_was(monkeypatch, one):
    _tool(monkeypatch, cc2538, nrfutil)
    plan = one.planned(one.others, board="")
    assert (plan.build.name, plan.backend) == (
        one.others, "cc2538_bsl" if one is BRIDGE else "nrf_dfu")
    assert one.planned(one.file, board="").build.name == one.file
    both = one.planned(one.others, one.file, board="")
    assert both.why == "choose a build" and "has 2 builds." in both.reason
    assert [build.name for build in both.choose_from] == [one.others, one.file]


@pytest.mark.parametrize("folder, key, one", [
    (BSL, "catsniffer/chip not read/full/catsniffer-v3.1.0.1.uf2/cc2538-bsl", BRIDGE),
    (BSL, "catsniffer/bridge only", BRIDGE),
    (NORDIC, "whad_butterfly/lab-only/uf2 only", MDK)])
def test_a_named_uf2_board_is_not_told_what_it_is_told_today(folder, key, one):
    case = next(case for case in _single_cases(folder) if case.key == key)
    names = [file["name"] for file in record.listing_of(folder, case.listing).files]
    found = _unlike_the_record(folder, key, one.planned(*names, build=case.request.build))
    assert found and found == _meant(key)
