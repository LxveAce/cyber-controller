"""The plan of a flash against the record of what the old path hands its tools
(``tests/golden/flash``), field by field, and what else a plan has to hold to.

Three things of the record are not a plan's: the first read of the board, which comes before a
plan can be made, the environment, which the runner sets, and the words ``mode`` and ``not_read``
of a refusal, which ``pipeline.Result`` holds.
"""
from __future__ import annotations

import builtins
import collections
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import fields, is_dataclass, replace
from functools import cache
from pathlib import Path

import pytest

from src.core import firmware_file, flash_core, flash_engine
from src.core.backends.sd_backend import DriveTarget
from src.core.firmware import registry
from src.core.firmware.backend import NoOptions, Planned, Program
from src.core.firmware.backends import esptool
from src.core.firmware.outcome import Refused
from src.core.firmware.pipeline import Result
from src.core.firmware.plan import (
    BoardRead,
    Build,
    CopyToVolume,
    File,
    FileRef,
    FromBoard,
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
    Backup,
    Confirm,
    Erase,
    Firmware,
    FoundByTool,
    OnDrive,
    OnPort,
    OnUf2Volume,
    OwnFile,
    PiImage,
    Probe,
    Restore,
    SystemImage,
    TailsImage,
    ask,
)
from src.core.firmware.resolvers import builds
from src.core.firmware.schema import How, NotFixed
from tests.golden.flash import cases as rules
from tests.golden.flash import record

FLASH = Path(__file__).parent / "golden" / "flash"
FOLDERS = {"marauder": FLASH / "marauder", **{
    name: FLASH / "esptool" / name
    for name in ("kept", "nested", "madeone", "madetwo", "held", "heldmade")}}
#: What no case of the record asks for and the plan answers in another way than the old path.
OF_THEIR_OWN = {"kept": [rules.case_of(
    "airtag_scanner", "airtag-scanner", rules.Board("esp32s3", 8),
    rules.Request(build="Scanner"))]}
INTENDED = json.loads((FLASH / "intended" / "plan.json").read_text(encoding="utf-8"))
#: The differences that many cases share. ``old`` and ``new`` are patterns for what ``_told`` gives of
#: each side, ``cases`` how many there are in each of ``FOLDERS``, and ``owed`` what is still to
#: be built, where the plan is the one that has to change.
CLASSES = json.loads((FLASH / "intended" / "resolvers.json").read_text(encoding="utf-8"))
MARAUDER_C5 = "esp32_marauder_v1_21_1_20261201_dual_mini_c5.bin"
MARAUDER_CYD = "esp32_marauder_v1_21_1_20261206_cyd_2432S024_guition.bin"

#: What the old path refuses only after it has fetched, read or kept something, by the input of
#: the case that brings it about: the words it then says, and how many cases there are in each
#: folder.
FOUND_OUT_LATER = {
    "what a file holds": (
        "Its SHA-256 differs|was built for an|is empty or cannot be read|is not an app alone"
        "|does not match the SHA-256", 7, 12, 12, 13, 10, 53, 32),
    "what is kept on this computer": ("GitHub could not be reached", 2, 10, 6, 5, 10, 14, 12),
    "what the board's table holds": (
        "partition table of the board on PORTX could not be read", 1, 0, 1, 1, 0, 5, 1),
    "how large the app is": ("and the partition .* of the board holds", 1, 0, 1, 1, 0, 5, 1),
    "how much flash the image asks for": (
        "This build needs 4MB of flash and the board has 2MB", 20, 19, 34, 12, 32, 36, 14),
    "where a file may be fetched from": (
        "refusing URL to non-allowlisted host", 0, 2, 0, 0, 0, 0, 0),
}


@cache
def _registry() -> registry.Registry:
    return registry.registry()


@cache
def _cases(folder: str) -> tuple[list, dict, dict]:
    cases = [case for case in record.cases_of(FOLDERS[folder])
             if case.request.job == "flash" and not case.request.file]
    stored, listings = record.read(FOLDERS[folder])[1], record.listings_of(FOLDERS[folder], cases)
    for case in OF_THEIR_OWN.get(folder, ()):
        cases.append(case)
        stored[case.key] = record.run(case, rules.STORED, listings[case.listing])
    return cases, stored, listings


@cache
def _release(profile: str, listing: str, folder: str) -> Release:
    listings = _cases(folder)[2]
    listed = (listings[listing] if listing in listings else record._another_release(
        listings[listing.removesuffix(rules.LATER)]))
    served = record._release_of(profile, listed)
    address = (served.cfg.get("resolver_params") or {}).get("api_url")
    rows = json.loads(served.answers[address])["assets"] if listed.files else []
    return builds(_registry().profiles[profile], listed.tag, rows)


def _builds(profile: str, listing: str, folder: str) -> tuple[Build, ...]:
    return _release(profile, listing, folder).builds


def _facts(folder: str, case, variant=rules.STORED):
    """The request of *case* and what is known when its board has been read."""
    asked, board = case.request, case.board
    kept_later = case.computer.network == rules.KEPT_FROM_ANOTHER
    release = _release(case.profile, case.listing + rules.LATER * kept_later, folder)
    place = None
    if board.chip and asked.mode == "app" and board.table != "unreadable":
        place = firmware_file.app_place(
            record._BOARD_TABLES[board.table],
            board.flash_mb * record.MIB if board.flash_mb else None)
    there, number = record._UF2_DRIVES[asked.uf2_drive]
    drives = record._DRIVES[case.computer.platform]
    chosen = None if number is None else drives[number]
    request = ask(
        Firmware(case.profile, asked.build.strip(), mode=asked.mode,
                 erase_first=asked.erase_first, pre_backup=asked.backup_first),
        OnUf2Volume(chosen) if asked.uf2_drive else OnPort(record.PORT), work_id="w1",
        baud=asked.baud, consent=[Confirm.UNPROVEN_TOOL])
    start = rules.PACKAGED_ESPTOOL if variant.packaged else rules.ESPTOOL
    return request, Known(
        _registry(),
        board=BoardRead(board.chip, board.flash_mb, "" if board.chip else "no answer",
                        place=place),
        release=release,
        programs={"esptool": Program(start, "bundled", f"{variant.major}.7.0")},
        volumes={drives[one]: f"{drives[one]} (Model: Stand-in, Board-ID: STAND-IN-{at})"
                 for at, one in enumerate(there)})


def _starts(told: dict) -> list[dict]:
    touches = {"reads board": "board read", "writes board": "board write"}
    steps = [step for step in (*told["reads"], told["write"]) if step["kind"] == "RunTool"]
    return [{"program": step["program"]["start"], "args": step["argv"],
             "touches": touches[step["touches"]]} for step in steps]


def _handed(request, known) -> dict:
    """What a run hands over by the plan of *request*, as the record holds it."""
    answer = resolve(request, known)
    if isinstance(answer, Refused):
        starts = []
        if known.board.place:
            # The table was read by the plan that was made without it.
            before = resolve(request, replace(known, board=replace(known.board, place=None)))
            starts = _starts(before.describe())[:-1] if isinstance(before, Plan) else []
        return {"starts": starts, "files": [], "refused": {
            "message": answer.reason, "choose_from": [b.name for b in answer.choose_from],
            "try_mode": answer.try_mode}}
    told = answer.describe()
    if isinstance(answer.write, Refused):
        return {"starts": _starts(told), "files": told["files"], "refused": {
            "message": answer.write.reason, "choose_from": [], "try_mode": answer.write.try_mode}}
    if isinstance(answer.write, CopyToVolume):
        places = [answer.write.volume]
    else:
        argv = told["write"]["argv"]
        places = [argv[argv.index(f"<{file['role']}>") - 1] for file in told["files"]]
    return {
        "starts": _starts(told),
        "files": [{"place": place, "role": file["role"], "name": file["name"],
                   "source": file["url"], "pin": file["expect"]["sha256"] or ""}
                  for place, file in zip(places, told["files"], strict=True)],
        "refused": None}


def _recorded(handed) -> dict:
    refused = handed.refused
    return {
        "starts": [{"program": list(start.program), "args": list(start.args),
                    "touches": start.touches} for start in handed.starts
                   if not {"flash_id", "flash-id"} & set(start.args)],
        "files": [file._asdict() for file in handed.files],
        "refused": None if refused is None else {
            "message": refused.get("message") or "",
            "choose_from": list(refused.get("choose_from") or ()),
            "try_mode": refused.get("try_mode") or ""}}


def _unlike(old, new, path: str = ""):
    """Each place where *new* is not *old*, with both values."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in dict.fromkeys((*old, *new)):
            yield from _unlike(old.get(key), new.get(key), f"{path}.{key}" if path else key)
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for at, (one, other) in enumerate(zip(old, new)):
            yield from _unlike(one, other, f"{path}[{at}]")
    elif old != new:
        yield path, old, new


def _later(case) -> str:
    """Which of ``FOUND_OUT_LATER`` *case* is about."""
    if case.computer.served != "as listed":
        return "what a file holds"
    if case.computer.network in ("only the list kept", "nothing kept"):
        return "what is kept on this computer"
    if case.board.table == "unreadable":
        return "what the board's table holds"
    if case.board.table == "slots too small":
        return "how large the app is"
    if "example" in case.listing:
        return "where a file may be fetched from"
    if case.board.flash_mb == rules.TOO_SMALL_MB:
        return "how much flash the image asks for"
    return ""


def _told(old: dict, new: dict, unlike: list[tuple]) -> tuple[list[str], list[str]]:
    """What each side says where they differ. Where one alone refuses, that is its message, and "a
    write" or "a plan" for the other. Else it is a line for each field that is not the same, and
    the message of a refusal also where it is, so that no class takes a refusal it does not name."""
    if (old["refused"] is None) != (new["refused"] is None):
        return tuple([side["refused"]["message"] if side["refused"] else goes_on]
                     for side, goes_on in ((old, "a write"), (new, "a plan")))
    return tuple(
        ([each["refused"]["message"]] if each["refused"] else [])
        + [f"{found[0]}: {found[side]}" for found in unlike if found[0] != "refused.message"]
        for side, each in ((1, old), (2, new)))


def _class_of(told: tuple[list[str], list[str]]) -> dict | None:
    return next((one for one in CLASSES if all(
        re.fullmatch(one[side], line) for side, lines in zip(("old", "new"), told)
        for line in lines)), None)


def _known_for_another_chip(names, known: Known) -> bool:
    chips = {build.name: build.chip for build in known.release.builds}
    return all(chips[name] in flash_core.CHIP_IDS and chips[name] != known.board.chip
               for name in names)


def _compared(folder: str, variant) -> tuple[collections.Counter, list[str]]:
    """What each case of *folder* is, counted, and those that are nothing that is meant."""
    cases, stored, _listings = _cases(folder)
    counts, faults = collections.Counter(), []
    listed = collections.defaultdict(dict)
    for one in INTENDED:
        listed[one["case"]][one["field"]] = one["old"], one["new"]
    for case in cases:
        request, known = _facts(folder, case, variant)
        old = _recorded(rules.as_variant(stored[case.key], variant))
        why = _later(case)
        if why and old["refused"] and isinstance(resolve(request, known), Plan):
            said = old["refused"]["message"]
            assert re.search(FOUND_OUT_LATER[why][0], said), f"{case.key}: {said}"
            counts[why] += 1
            continue
        new = _handed(request, known)
        unlike = list(_unlike(old, new))
        meant = listed.get(case.key)
        if meant:
            found = {path: (before, now) for path, before, now in unlike}
            # The words of the stored variant are those that are written down.
            same = found == meant if variant == rules.STORED else found.keys() == meant.keys()
            counts["listed"] += 1
            if not same:
                faults.append(f"{case.key}: listed, and it is {found}")
        elif not unlike:
            counts["equal"] += 1
        elif one := _class_of(_told(old, new, unlike)):
            counts[one["class"]] += 1
            if old["refused"] and new["refused"]:
                gone = set(old["refused"]["choose_from"]) - set(new["refused"]["choose_from"])
                if not _known_for_another_chip(gone, known):
                    faults.append(f"{case.key}: no longer offers {gone}")
        else:
            faults += [f"{case.key}: {path}: {before!r} is now {now!r}"
                       for path, before, now in unlike]
    return counts, faults


#: How many cases of each folder are what the old path did, field by field, and how many are in
#: ``intended/plan.json``.
EQUAL = (525, 362, 407, 273, 522, 880, 393)
LISTED = (2, 9, 0, 0, 0, 0, 0)


@pytest.mark.parametrize("variant", rules.VARIANTS, ids=str)
@pytest.mark.parametrize("folder", FOLDERS)
def test_a_plan_is_what_the_old_path_hands_over(folder, variant):
    counts, faults = _compared(folder, variant)
    assert not faults, "\n".join(faults[:40])
    at = list(FOLDERS).index(folder)
    expected = {"equal": EQUAL[at], "listed": LISTED[at],
                **{why: held[at] for why, (_words, *held) in FOUND_OUT_LATER.items()},
                **{one["class"]: one["cases"][at] for one in CLASSES}}
    assert +counts == +collections.Counter(expected)
    assert sum(counts.values()) == len(_cases(folder)[0])


def test_the_cases_with_a_file_of_the_person_are_counted():
    """No plan is made of them here: the job that carries such a file has no plan function."""
    counts = [sum(case.request.job == "flash" and bool(case.request.file)
                  for case in record.cases_of(folder)) for folder in FOLDERS.values()]
    assert dict(zip(FOLDERS, counts)) == {
        "marauder": 0, "kept": 0, "nested": 0, "madeone": 17, "madetwo": 0, "held": 5,
        "heldmade": 1}


def test_each_class_of_differences_has_cases_and_says_why():
    assert len({one["class"] for one in CLASSES}) == len(CLASSES)
    for one in CLASSES:
        assert set(one) == {"class", "old", "new", "reason", "owed", "cases"}, one["class"]
        assert one["class"] and one["reason"] and len(one["cases"]) == len(FOLDERS)
        assert sum(one["cases"]) > 0, one["class"]


def test_each_intended_difference_says_why():
    assert INTENDED
    known = {case.key for folder in FOLDERS for case in _cases(folder)[0]}
    for one in INTENDED:
        assert set(one) == {"case", "field", "old", "new", "reason"}
        assert one["case"] in known and one["reason"] and one["old"] != one["new"]


def _work_in(value) -> list:
    if isinstance(value, (Plan, Planned, RunTool, WriteDrive, CopyToVolume, FileRef)):
        return [value]
    if is_dataclass(value):
        return [each for field in fields(value) for each in _work_in(getattr(value, field.name))]
    return [found for each in value for found in _work_in(each)] if isinstance(
        value, (tuple, list)) else []


def test_a_refusal_carries_nothing_that_could_run():
    refused = 0
    for folder in FOLDERS:
        for case in _cases(folder)[0]:
            answer = resolve(*_facts(folder, case))
            if isinstance(answer, Refused):
                refused += 1
                assert not _work_in(answer), case.key
                assert answer.reason and answer.why, case.key
    assert refused > 300


def _marauder(build=MARAUDER_CYD, *, chip="esp32", flash_mb=4, port="COM7", read=True, place=None,
              release=None, known=None, asks=None, **job):
    builds = _builds("marauder", "v1.21.1", "marauder") if release is None else release
    request = ask(Firmware("marauder", build, **job), OnPort(port), work_id="w1", **(asks or {}))
    return request, replace(Known(
        _registry(), BoardRead(chip, flash_mb, place=place) if read else None, Release(builds),
        programs={"esptool": Program(rules.ESPTOOL, "bundled", "5.3.0")}), **(known or {}))


def _words(plan: Plan) -> list:
    return plan.describe()["write"]["argv"]


SLOTS = firmware_file.AppPlace("app0", 0x20000, 0x1E0000, 0xF000)
ONE_APP = firmware_file.AppPlace("factory", 0x10000, 0x3F0000, None)


@pytest.mark.parametrize("job", [
    {}, {"pre_backup": True}, {"board": 'ESP32 CYD 2.4" Guition'}, {"flash_mb": None}],
    ids=["app", "backup first", "a named board", "no flash size"])
def test_the_boards_table_changes_the_places_of_the_write_and_nothing_else(job):
    before = resolve(*_marauder(mode="app", **job))
    told = before.write.argv
    assert told[-4:] == (FromBoard("slot data place"), File("boot data"),
                         FromBoard("app place"), File("app"))

    def by(place):
        return resolve(*_marauder(mode="app", place=place, **job))
    slots = ("0xf000", File("boot data"), "0x20000", File("app"))
    assert by(SLOTS) == replace(before, write=replace(before.write, argv=(*told[:-4], *slots)))
    # With one app there is no choice of a slot to empty.
    assert [file.role for file in before.files] == ["boot data", "app"]
    assert by(ONE_APP) == replace(before, files=before.files[1:], write=replace(
        before.write, argv=(*told[:-4], "0x10000", File("app"))))
    none = by(firmware_file.NoPlace("its table has no app"))
    assert isinstance(none, Refused) and none.why == "no place" and not _work_in(none)


def test_a_backup_before_an_unread_board_waits_for_its_size():
    before = resolve(*_marauder(read=False, pre_backup=True))
    assert before.describe()["reads"][0]["argv"][-3:] == ["0x0", "<flash size>", "<backup>"]
    after = resolve(*_marauder(pre_backup=True))
    assert after.describe()["reads"][0]["argv"][-3:] == ["0x0", "0x400000", "<backup>"]
    assert replace(after, reads=before.reads) == before


@pytest.mark.parametrize("job", [{}, {"mode": "app"}], ids=["full", "app"])
def test_a_backup_with_no_flash_size_saves_the_first_4_mb_and_then_stops(job):
    plan = resolve(*_marauder(flash_mb=None, pre_backup=True, **job))
    assert isinstance(plan, Plan)
    assert [step.argv for step in plan.reads] == [(
        "--chip", "esp32", "--port", Port("COM7"), "--baud", "921600", "read-flash", "0x0",
        "0x400000", File("first 4 MB of the flash"))]
    assert plan.reads[0].touches == "reads board" and plan.files == ()
    stop = plan.write
    assert isinstance(stop, Refused) and not _work_in(stop)
    assert stop.why == "no flash size" and stop.chip == "esp32"
    assert "4 MB were read" in stop.reason and stop.reason.endswith("Nothing was written.")
    told = plan.describe()
    assert told["reads"][0]["argv"][-1] == "<first 4 MB of the flash>"
    assert told["write"]["kind"] == "Refused" and told["write"]["reason"] == stop.reason


def _of(changed_images=None, **changes) -> dict:
    """The registry with marauder's profile changed."""
    profile = _registry().profiles["marauder"]
    if changed_images:
        changes["images"] = replace(profile.images, **changed_images)
    return {"registry": registry.Registry(
        {profile.id: replace(profile, **changes)}, (), frozenset())}


def _refusals() -> dict[str, dict]:
    images = _registry().profiles["marauder"].images
    boots = replace(images.support_files, boot_app0_offset=None)
    return {
        "app and erase": {"mode": "app", "erase_first": True},
        "another build": {"build": "no_such.bin"},
        "no build named": {"build": ""},
        "no release": {"known": {"release": Release(not_asked="GitHub is busy.")}},
        "no tool": {"known": {"programs": {}}},
        "no tool for an app alone": {"mode": "app", "known": {"programs": {}}},
        "no tool for a whole image": {
            "known": {"programs": {}, **_of({"model": "merged-single-bin"})}},
        "no chip of the boot files": {"build": "", "chip": "esp32c61",
                                      "release": (Build("one.bin", "esp32c61"),)},
        "a whole image as an app": {"mode": "app",
                                    "known": _of({"model": "merged-single-bin"})},
        "a boot file with no place": {"known": _of({"support_files": boots})},
        "a place to be confirmed": {"known": _of({"app_offset": NotFixed("verify: 0x10000")})},
        "no app in the table": {"mode": "app", "place": firmware_file.NoPlace("it has no app")}}


#: The refusals that a full flash with no backup first does not get to on a board that tells no
#: size: they are about the build, and no build gets past that board.
AFTER_THE_SIZE = ("another build", "no build named", "no release", "a boot file with no place",
                  "a place to be confirmed")


@pytest.mark.parametrize("backup", [True, False], ids=["backup first", "no backup"])
@pytest.mark.parametrize("why", _refusals())
def test_a_flash_that_is_refused_reads_nothing_on_a_board_that_tells_no_size(why, backup):
    sized, unsized = (resolve(*_marauder(flash_mb=size, pre_backup=backup, **_refusals()[why]))
                      for size in (4, None))
    assert isinstance(sized, Refused) and sized.why != "no flash size"
    assert isinstance(unsized, Refused) and not _work_in(unsized)
    if why.startswith("no tool"):
        assert sized.why == unsized.why == "no tool"
    if why in AFTER_THE_SIZE and not backup:
        assert unsized == Refused(flash_engine._NO_SIZE_FOR_A_FULL_FLASH, "no flash size",
                                  try_mode="app", chip="esp32")
    else:
        assert unsized == sized


def test_the_record_tells_the_missing_size_before_the_build():
    """What a 4 MB board is told in the place of each board that tells no size, where the two are
    told different things and no backup comes first."""
    def told(request, known) -> str:
        answer = resolve(request, known)
        return answer.why if isinstance(answer, Refused) else "planned"
    in_its_place, firmwares, asked = collections.Counter(), set(), 0
    for folder in FOLDERS:
        for case in _cases(folder)[0]:
            if not case.board.chip or case.board.flash_mb or case.request.backup_first:
                continue
            asked += 1
            request, known = _facts(folder, case)
            unsized = told(request, known)
            sized = told(request, replace(known, board=replace(known.board, flash_mb=4)))
            if unsized != sized:
                assert (unsized, case.request.mode) == ("no flash size", "full"), case.key
                firmwares.add(case.profile)
                in_its_place[sized] += 1
    assert asked == 856
    assert in_its_place == {"choose a build": 36, "too small": 9, "planned": 32,
                            "no boot files": 16, "no build": 14, "no release": 2}
    # Each of them is written in files, and none as one whole image.
    assert all(_registry().profiles[name].images.model == "multi-file-offsets"
               for name in firmwares)


def _digest(**asked) -> str:
    return resolve(*_marauder(**asked)).digest()


def test_a_look_before_the_read_is_the_plan_of_a_flash_that_the_read_does_not_change():
    assert _digest(read=False) == _digest() == _digest(flash_mb=16)
    app = _digest(mode="app", read=False)
    assert app == _digest(mode="app") == _digest(mode="app", flash_mb=None)
    assert len({app, *(_digest(mode="app", place=place) for place in (SLOTS, ONE_APP))}) == 3


@pytest.mark.parametrize("mode", ["full", "app"])
def test_a_backup_first_is_another_plan_for_each_size_the_board_can_tell(mode):
    job = {"mode": mode, "pre_backup": True}
    looks = [_digest(read=False, **job), *(_digest(flash_mb=size, **job) for size in (4, 16, None))]
    assert len(set(looks)) == 4


@pytest.mark.parametrize("size", [4, None])
def test_a_second_press_with_a_backup_first_is_a_yes_to_the_same_plan(size):
    first, known = _marauder(flash_mb=size, pre_backup=True)
    again = ask(first.job, OnPort("COM7", same_board=lambda: True), work_id="w2",
                reviewed=resolve(first, known).digest())
    assert resolve(again, known).digest() == again.reviewed


def test_the_end_of_the_short_backup_is_told_as_a_flash_that_was_not_done():
    plan = resolve(*_marauder(flash_mb=None, pre_backup=True))
    told = Result("flash", plan.write, plan, backup_name="short.bin").as_event()
    assert (told["success"], told["wrote"], told["backup_name"]) == (False, False, "short.bin")
    assert told["message"] == plan.write.reason


def test_a_flash_with_no_flash_size_and_no_backup_reads_nothing():
    assert resolve(*_marauder(flash_mb=None)).why == "no flash size"
    assert isinstance(resolve(*_marauder(flash_mb=None, mode="app")).write, RunTool)


def test_a_named_board_bounds_each_file_by_the_flash_it_declares():
    board = 'ESP32 CYD 2.4" Guition'
    declared = next(each for each in _registry().profiles["marauder"].boards
                    if each.name == board).flash_chip
    named, unnamed = (resolve(*_marauder(board=name)) for name in (board, ""))
    assert [file.expect.fits_mb for file in named.files] == [declared.size_mb] * 4
    assert [file.expect.fits_mb for file in unnamed.files] == [None] * 4
    assert unnamed.declared is None and named.declared.flash_chip == declared
    assert named.declared.size_bounds_image and named.declared.sent_to_tool == ()
    # What the board declares is not sent to the tool: it finds the size itself.
    assert _words(named) == _words(unnamed)
    assert _words(named)[_words(named).index("--flash-size") + 1] == "detect"


def test_a_board_that_is_not_the_named_one_is_refused():
    answer = resolve(*_marauder(MARAUDER_C5, chip="esp32c5", flash_mb=8,
                                board='ESP32 CYD 2.4" Guition'))
    assert answer.why == "another board" and "ESP32-C5" in answer.reason
    assert resolve(*_marauder(board="No such board")).why == "no board"


def _with(build: Build, **changes) -> tuple[Build, ...]:
    return tuple(replace(each, **changes) if each == build else each
                 for each in _builds("marauder", "v1.21.1", "marauder"))


CYD = next(build for build in _builds("marauder", "v1.21.1", "marauder")
           if build.name == MARAUDER_CYD)
CHANGES = {
    "the file's digest": {"release": _with(CYD, digest="sha256:" + "0" * 64)},
    "the file's size": {"release": _with(CYD, size=1)},
    "the file's address": {"release": _with(CYD, url="https://github.com/a/b.bin")},
    "the file's pin": {"release": _with(CYD, pin="0" * 64)},
    "the release": {"release": _with(CYD, release="v2")},
    "another build": {"build": "esp32_marauder_v1_21_1_20261206_mini.bin"},
    "the port": {"port": "COM8"},
    "the mode": {"mode": "app"},
    "the erase": {"erase_first": True},
    "the backup": {"pre_backup": True},
    "the speed": {"asks": {"baud": 460800}},
    "the network": {"asks": {"network": False}},
    "the board": {"board": 'ESP32 CYD 2.4" Guition'},
    "the tool": {"known": {"programs": {
        "esptool": Program(rules.ESPTOOL, "bundled", "5.3.1")}}},
}


@pytest.mark.parametrize("change", CHANGES)
def test_one_change_alone_is_another_plan(change):
    before, after = resolve(*_marauder()), resolve(*_marauder(**CHANGES[change]))
    assert isinstance(after, Plan)
    assert after.describe() != before.describe()
    assert after.digest() != before.digest()


SHAPES = {
    "full": {},
    "backup first": {"pre_backup": True},
    "short backup, full": {"pre_backup": True, "flash_mb": None},
    "short backup, app": {"pre_backup": True, "flash_mb": None, "mode": "app"},
    "app, table not read": {"mode": "app"},
    "app, two slots": {"mode": "app", "place": SLOTS},
    "app, one app": {"mode": "app", "place": ONE_APP},
}


@pytest.mark.parametrize("shape", SHAPES)
def test_the_digest_is_of_all_that_is_described(shape):
    plan = resolve(*_marauder(**SHAPES[shape]))
    told = json.dumps(plan.describe(), sort_keys=True, separators=(",", ":"))
    assert plan.digest() == hashlib.sha256(told.encode()).hexdigest()


def test_a_plan_has_these_fields_and_shows_each():
    """A field for what a board may still change would be a second plan in the one that is looked
    at. A board that changes the plan gives another plan, and the person looks at that one."""
    names = ["job", "target", "network", "backend", "files", "reads", "write", "declared",
             "profile", "board", "chip", "build", "mode", "danger"]
    assert [field.name for field in fields(Plan)] == names
    for asked in SHAPES.values():
        assert list(resolve(*_marauder(**asked)).describe()) == names


@pytest.mark.parametrize("mode", ["full", "app"])
def test_one_change_of_the_short_backup_is_another_plan(mode):
    plan = resolve(*_marauder(flash_mb=None, pre_backup=True, mode=mode))
    read, = plan.reads
    assert read.argv[-2] == "0x400000"
    longer = replace(read, argv=(*read.argv[:-2], "0x800000", read.argv[-1]))
    others = [replace(plan, reads=(longer,)), *(
        replace(plan, write=replace(plan.write, **{word: "another"}))
        for word in ("reason", "why", "try_mode", "chip"))]
    for other in others:
        assert other.describe() != plan.describe() and other.digest() != plan.digest()
    assert len({other.digest() for other in others}) == 5


def test_two_jobs_that_come_to_the_same_step_are_two_plans(monkeypatch):
    for name in ("plan_erase", "plan_probe"):
        monkeypatch.setattr(esptool, name, lambda asked: Planned((), None), raising=False)
    erase, probe = (resolve(
        ask(job, OnPort("COM7"), work_id="w1", consent=list(Confirm)), Known(_registry()))
        for job in (Erase(), Probe()))
    assert erase.describe()["job"] == {"kind": "Erase"} and erase.digest() != probe.digest()


def test_a_second_press_is_a_yes_to_the_same_plan():
    first, known = _marauder()
    again = ask(first.job, OnPort("COM7", same_board=lambda: True), work_id="w2",
                consent=[Confirm.UNPROVEN_TOOL], reviewed=resolve(first, known).digest())
    assert resolve(again, known).describe() == resolve(first, known).describe()
    assert resolve(again, known).digest() == again.reviewed


def test_a_plan_shows_no_folder_of_this_computer():
    program = Program((r"C:\Users\someone\python.exe", "-m", "esptool"), "bundled", "5.3.0")
    plan = resolve(*_marauder(known={"programs": {"esptool": program}}))
    assert plan.write.program.start == program.start
    assert plan.describe()["write"]["program"]["start"] == ["python.exe", "-m", "esptool"]
    assert "someone" not in json.dumps(plan.describe())


DRIVE = DriveTarget(
    device="drive one", name="A card", size=32_000_000_000, bus="USB", removable=True,
    identity="one", medium_id="m", disk_id="d", system=False, boot=False, fixed=False, labels=(),
    labels_known=True)
SHA = "a" * 64


@pytest.fixture
def images():
    """The plan of a job that writes an image to a drive."""
    def planned(job, target=DRIVE, consent=(Confirm.ERASES_DRIVE,), **image):
        request = ask(job, OnDrive(target), work_id="w1", consent=list(consent))
        return resolve(request, Known(
            _registry(), file=Build(**{"name": "tails.img", "pin": SHA, **image})))
    return planned


def test_the_same_image_prepared_another_way_is_another_plan(images):
    path = r"C:\Users\someone\tails.img"
    catalogue, feed = images(SystemImage("tails", local=path)), images(TailsImage(local=path))
    assert catalogue.files == feed.files and catalogue.write == feed.write
    assert catalogue.describe() != feed.describe() and catalogue.digest() != feed.digest()
    assert "someone" not in json.dumps((catalogue.describe(), feed.describe()))


@pytest.mark.parametrize("changed", [
    {"target": replace(DRIVE, identity="two")}, {"pin": "b" * 64},
    {"job": TailsImage(read_back=False)}], ids=["the drive", "the file", "the check"])
def test_one_change_of_an_image_is_another_plan(images, changed):
    before = images(TailsImage())
    after = images(changed.pop("job", TailsImage()), **changed)
    assert before.write.drive == DRIVE and before.write.read_back
    assert after.describe() != before.describe() and after.digest() != before.digest()


def test_a_missing_yes_is_asked_for_and_can_be_given(images):
    unsure = {"not_checked": "Nobody signed this image."}
    given: list[Confirm] = []
    for word in (Confirm.ERASES_DRIVE, Confirm.UNVERIFIED_IMAGE):
        answer = images(TailsImage(), consent=given, **unsure)
        assert answer.ask is word and answer.reason
        given.append(word)
    assert answer.reason == "Nobody signed this image."
    assert isinstance(images(TailsImage(), consent=given, **unsure), Plan)


def test_an_image_of_a_release_goes_by_its_name():
    request = ask(PiImage("pwnagotchi", "one.img"), OnDrive(DRIVE), work_id="w1",
                  consent=[Confirm.ERASES_DRIVE])
    known = Known(_registry(), release=Release((Build("two.img"), Build("one.img"))))
    assert resolve(request, known).build.name == "one.img"
    answer = resolve(request, replace(known, release=Release((Build("two.img"),))))
    assert [image.name for image in answer.choose_from] == ["two.img"]


def test_erasing_a_board_is_asked_for_and_can_be_confirmed(monkeypatch):
    monkeypatch.setattr(esptool, "plan_erase", lambda asked: Planned((), RunTool(
        asked.program, ("--port", Port(), "erase-flash"), "writes board")), raising=False)
    known = Known(_registry(), BoardRead("esp32", 4))
    asked, yes = (resolve(ask(Erase(), OnPort("COM7"), work_id="w1", consent=consent), known)
                  for consent in ([], [Confirm.ERASES_BOARD]))
    assert asked.ask is Confirm.ERASES_BOARD and "COM7" in asked.reason
    assert yes.write.argv == ("--port", Port("COM7"), "erase-flash")


def _copied(volumes, volume=None, consent=(Confirm.UNPROVEN_TOOL,), target=None):
    """A firmware that is copied to a UF2 drive."""
    profile = replace(_registry().profiles["marauder"], flash=How("uf2", NoOptions()), chip="")
    shelf = registry.Registry({profile.id: profile}, (), frozenset())
    return resolve(
        ask(Firmware("marauder"), target or OnUf2Volume(volume), work_id="w1",
            consent=list(consent)),
        Known(shelf, release=Release((Build("one.uf2", "rp2040"),)), volumes=volumes))


def test_a_copy_goes_to_the_one_drive_or_the_chosen_one():
    one, two = {"E:\\": "E:\\ (Board-ID: RP2)"}, {"E:\\": "E:\\ (a)", "F:\\": "F:\\ (b)"}
    assert _copied(one).write == CopyToVolume(File("firmware"), "E:\\")
    chosen = [_copied(two, drive_) for drive_ in two]
    assert [plan.write.volume for plan in chosen] == list(two)
    assert chosen[0].digest() != chosen[1].digest()
    assert _copied({}).reason == flash_engine.NO_UF2_BOARD
    assert "E:\\ (a), F:\\ (b)" in _copied(two).reason
    assert "no longer" in _copied(one, "F:\\").reason


def test_a_tool_no_board_has_shown_is_asked_for_and_can_be_confirmed():
    asked = _copied({"E:\\": ""}, consent=())
    assert (asked.ask, asked.why) == (Confirm.UNPROVEN_TOOL, "not shown")
    assert isinstance(_copied({"E:\\": ""}), Plan)


def test_a_label_refuses_nothing():
    profile = _registry().profiles["marauder"]
    shelf = registry.Registry(
        {profile.id: replace(profile, danger="illegal-tx")}, (), frozenset())
    plan = resolve(*_marauder(known={"registry": shelf}))
    assert plan.danger == "illegal-tx" and _words(plan) == _words(resolve(*_marauder()))


def test_a_boot_file_with_no_place_is_refused():
    support = replace(_registry().profiles["marauder"].images.support_files,
                      boot_app0_offset=None)
    answer = resolve(*_marauder(known=_of({"support_files": support})))
    assert "does not say where" in answer.reason and answer.try_mode == "app"
    assert isinstance(resolve(*_marauder(mode="app", known=_of({"support_files": support}))), Plan)


def test_a_build_of_another_chip_is_not_offered():
    builds = (Build("nautilus-s3.bin", "esp32s3"), Build("nautilus.bin", "esp32"))
    for rule in ("all", "by_chip_else_all"):
        known = _of({"variants_for_chip": rule})
        assert resolve(*_marauder("", release=builds, known=known)).build.chip == "esp32"
        answer = resolve(*_marauder("", release=builds[:1], known=known))
        assert "no build for an ESP32," in answer.reason and not answer.choose_from


def test_an_unread_board_is_planned_by_the_build():
    plan = resolve(*_marauder(read=False))
    assert plan.chip == "esp32" and _words(plan)[:2] == ["--chip", "esp32"]
    answer = resolve(*_marauder("", read=False))
    assert len(answer.choose_from) == len(_builds("marauder", "v1.21.1", "marauder"))


@pytest.mark.parametrize("why, said", [
    (flash_core.NO_ANSWER, ""), (flash_core.NO_PORT, "Access is denied."),
    (flash_core.NO_PORT, ""), (flash_core.NO_TOOL, "No module named esptool"),
    (flash_core.UNKNOWN_CHIP, "Unknown"), (flash_core.NOT_READ, "a line"),
    (flash_core.ENDED, "The app ended it."), (flash_core.CANCELLED, "")])
def test_an_unread_board_is_told_in_the_words_of_today(why, said):
    answer = resolve(*_marauder(known={"board": BoardRead("", None, why, said)}))
    board = flash_core.Board(None, None, why, said)
    assert answer.reason == flash_engine._board_not_read("COM7", board)


def test_what_is_not_known_is_said():
    assert resolve(*_marauder(known={"release": None})).why == "no release"
    not_asked = resolve(*_marauder(known={"release": Release(not_asked="GitHub is busy.")}))
    assert not_asked.reason == "Nothing was written. GitHub is busy."
    assert resolve(*_marauder(known={"programs": {}})).reason == (
        flash_core.tool_not_started("esptool"))
    known = _marauder()[1]
    for name, words in (("no_such", "goes by no_such"), ("custom", "Choose a firmware file")):
        assert words in resolve(ask(Firmware(name), OnPort("COM7"), work_id="w"), known).reason
    by_tool = resolve(ask(Firmware("marauder", MARAUDER_CYD), FoundByTool(), work_id="w"), known)
    assert "serial port" in by_tool.reason


class _Opened(AssertionError):
    pass


@pytest.mark.parametrize("held", [False, True], ids=["unread", "read"])
def test_a_dry_run_opens_nothing(monkeypatch, held):
    request, known = _marauder(mode="app", read=held)
    refused, _known = _marauder("no_such.bin", read=held)
    facts = {"board": known.board, "release": known.release, "programs": known.programs}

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
        told = dry_run(request, known.registry, **facts)
        not_told = dry_run(refused, known.registry, **facts)
    finally:
        monkeypatch.undo()
    expected = resolve(request, known)
    assert told == {"refused": False, **expected.describe(), "digest": expected.digest()}
    assert not_told["refused"] and not_told["choose_from"][0]["label"]
    json.dumps((told, not_told))


#: What a process does that has just started: it plans, and each thing that Python tells its audit
#: hooks of the plan is printed. No hook is told of a lookup that a cache of this test run has
#: already answered, so it is a process of its own.
A_FIRST_PLAN = """
import json, sys
from src.core.firmware import backend, plan, registry
from src.core.firmware.request import Backup, Firmware, OnPort, ask
from src.core.resources import resource_path

firmwares = registry.load(resource_path("src", "config", "profiles"))
backend.backends.cache_clear()
known = {
    "board": plan.BoardRead("esp32", 4),
    "release": plan.Release((plan.Build("one.bin", "esp32", url="https://github.com/a/one.bin"),)),
    "programs": {"esptool": backend.Program(("python", "-m", "esptool"), "bundled", "5.3.0")}}
seen, watch, refused = [], True, []
sys.addaudithook(lambda event, args: watch and seen.append(event))
for job in (Firmware("marauder"), Backup()):
    told = plan.dry_run(ask(job, OnPort("COM7"), work_id="w1"), firmwares, **known)
    refused.append(told["refused"])
watch = False
assert refused == [False, True], refused
looked = ("open", "import", "os.", "socket.", "subprocess.", "winreg.", "ctypes.", "glob.")
print(json.dumps([event for event in seen if event.startswith(looked)]))
"""


#: The same with no firmware read before it, which would have loaded the backends.
WITH_NO_FIRMWARE = """
import json, sys
from src.core.firmware import plan
from src.core.firmware.registry import Registry
from src.core.firmware.request import Backup, OnPort, ask

seen, watch = [], True
sys.addaudithook(lambda event, args: watch and seen.append(event))
told = plan.dry_run(ask(Backup(), OnPort("COM7"), work_id="w1"), Registry({}, ()))
watch = False
assert told["refused"], told
looked = ("open", "import", "os.", "socket.", "subprocess.", "winreg.", "ctypes.", "glob.")
print(json.dumps([event for event in seen if event.startswith(looked)]))
"""


@pytest.mark.parametrize("script", [A_FIRST_PLAN, WITH_NO_FIRMWARE],
                         ids=["firmwares read", "no firmware read"])
def test_the_first_dry_run_of_a_process_opens_nothing(script):
    done = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).parents[1],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == []


@pytest.mark.parametrize("packaged", [False, True])
def test_the_installed_tool_is_named_without_a_start(monkeypatch, packaged):
    monkeypatch.setattr("sys.frozen", packaged, raising=False)
    monkeypatch.setattr(subprocess, "Popen", None)
    program = esptool.installed()
    assert program.version == flash_core.esptool_version()
    assert [*program.start, "x"] == flash_core.esptool_argv("x")


def test_a_boot_file_is_looked_for_on_each_branch():
    boots = resolve(*_marauder()).files[:-1]
    assert [len(file.else_from) for file in boots] == [1, 1, 1]
    assert boots[0].else_from[0] == boots[0].url.replace("/master/", "/main/")


def test_the_speed_of_the_flash_goes_with_the_chip():
    how = How("esptool", esptool.Options(freq_by_chip={"esp32": "40m"}))
    argv = _words(resolve(*_marauder(known=_of(flash=how))))
    assert argv[argv.index("--flash-freq") + 1] == "40m"
    other = _marauder(MARAUDER_C5, chip="esp32c5", flash_mb=8, known=_of(flash=how))
    assert "--flash-freq" not in _words(resolve(*other))


def test_a_build_in_an_archive_brings_its_own_boot_files():
    whole = Build(
        "board", "esp32c61", url="https://github.com/a/parts.zip", member="b/app.bin",
        offset=0x20000,
        support_members=(("b/bootloader.bin", 0), ("partitions.bin", 0x8000)))
    plan = resolve(*_marauder("", chip="esp32c61", release=(whole,),
                              known=_of({"support_files": None})))
    assert _words(plan)[-6:] == ["0x0", "<bootloader>", "0x8000", "<partition table>", "0x20000",
                                 "<app>"]
    assert [(file.name, file.member) for file in plan.files] == [
        ("parts_bootloader.bin", "b/bootloader.bin"), ("parts_partitions.bin", "partitions.bin"),
        ("parts_app.bin", "b/app.bin")]


def test_a_place_that_is_still_to_come_is_no_place():
    answer = resolve(*_marauder(known=_of({"app_offset": NotFixed("verify: 0x10000")})))
    assert "still to be confirmed" in answer.reason


def test_a_backup_first_needs_a_board_esptool_reads():
    request, known = _marauder(pre_backup=True, asks={"consent": [Confirm.UNPROVEN_TOOL]},
                               known=_of(flash=How("uf2", NoOptions())))
    assert resolve(request, known).reason == (
        "A pre-flash backup needs an esptool serial port. Nothing was written.")


def test_a_build_with_a_way_of_its_own_is_flashed_that_way():
    plan = resolve(*_marauder("", release=(Build("one.uf2", "esp32", backend="uf2"),),
                              asks={"consent": [Confirm.UNPROVEN_TOOL]},
                              known={"volumes": {"E:\\": ""}}))
    assert (plan.backend, plan.write.volume, plan.mode) == ("uf2", "E:\\", "")


@pytest.mark.parametrize("job, others", [
    (Firmware("marauder"), []),
    (OwnFile("own.bin", SHA), []),
    (OwnFile("own.bin", SHA, 0x10000), [Confirm.WRITES_AT_A_PLACE]),
    (Restore("backup.bin", SHA), [Confirm.ERASES_BOARD]),
], ids=["a firmware", "an own file", "an own file at a place", "a backup"])
def test_what_was_not_checked_is_asked_of_every_job_that_writes_it(monkeypatch, job, others):
    for name in ("plan_file", "plan_restore"):
        monkeypatch.setattr(esptool, name, lambda asked: Planned((), RunTool(
            asked.program, ("--port", Port(), "write-flash"), "writes board")), raising=False)
    unsure = Build("a.bin", "esp32", not_checked="Nobody signed this file.")
    known = replace(_marauder(release=(unsure,))[1], file=unsure)

    def answer(*consent):
        return resolve(ask(job, OnPort("COM7"), work_id="w1", consent=list(consent)), known)
    asked = answer(*others)
    assert isinstance(asked, Refused) and asked.ask is Confirm.UNVERIFIED_IMAGE
    assert (asked.reason, asked.why) == ("Nobody signed this file.", "not confirmed")
    assert isinstance(answer(*others, Confirm.UNVERIFIED_IMAGE), Plan)


@pytest.mark.parametrize("job, planner, consent", [
    (Backup(), "plan_backup", []), (Erase(), "plan_erase", [Confirm.ERASES_BOARD])],
    ids=["a backup", "an erase"])
def test_a_job_that_writes_no_file_asks_nothing_about_one(monkeypatch, job, planner, consent):
    monkeypatch.setattr(esptool, planner, lambda asked: Planned((), None), raising=False)
    known = replace(_marauder()[1], file=Build("a.bin", not_checked="Nobody signed this file."))
    plan = resolve(ask(job, OnPort("COM7"), work_id="w1", consent=consent), known)
    assert isinstance(plan, Plan) and plan.build is None
