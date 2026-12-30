"""What the app hands its flash tools is what the record holds.

``tests/golden/flash`` holds the record, a folder for each group of firmware, and
``tests/golden/flash/record.py`` runs its cases and writes it. No test here writes it.
"""
from __future__ import annotations

import builtins
import dataclasses
import functools
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import types
import urllib.error
import zipfile
from pathlib import Path

import pytest

from src.core import backup, flash_backends, flash_core, flash_engine, tool_process
from src.core.backends import rtl8720_backend, sd_backend
from tests.golden.flash import cases as rules
from tests.golden.flash import record
from tests.golden.flash.cases import Board, Computer, File, Handed, Request, Start, Variant

ROOT = Path(__file__).parent / "golden" / "flash"
FOLDERS = record.folders(ROOT)
MARAUDER = ROOT / "marauder"

each_folder = pytest.mark.parametrize(
    "folder", FOLDERS, ids=[folder.relative_to(ROOT).as_posix() for folder in FOLDERS])


def _first(found: list[str], what: str) -> str:
    return "\n".join([f"{len(found)} {what}", *found[:12]])


@each_folder
@pytest.mark.parametrize("variant", rules.VARIANTS,
                         ids=lambda variant: f"esptool {variant.major}"
                                             + (" packaged" if variant.packaged else ""))
def test_each_case_hands_over_what_the_record_holds(folder: Path, variant: Variant) -> None:
    _builds, stored = record.read(folder)
    cases = [case for case in record.cases_of(folder) if case.key in stored]
    handed, found = record.run_each(cases, variant, record.listings_of(folder, cases))
    for key, now in handed.items():
        found += record.differences(key, rules.as_variant(stored[key], variant), now)
    assert not found, _first(found, "differences")


@each_folder
def test_the_record_holds_the_cases_of_its_folder(folder: Path) -> None:
    stored, asked = set(record.read(folder)[1]), {case.key for case in record.cases_of(folder)}
    assert not stored - asked, _first(sorted(stored - asked), "cases that cases.json gives no more")
    assert not asked - stored, _first(sorted(asked - stored), "cases the record does not hold")


@each_folder
def test_the_app_finds_the_builds_the_record_holds(folder: Path) -> None:
    now = {profile: sorted(builds) for profile, builds in record.builds_now(folder).items()}
    assert now == record.read(folder)[0]


@each_folder
def test_the_record_is_as_the_command_writes_it(folder: Path) -> None:
    """A record that was edited by hand, or that a merge put together, is not."""
    assert record.text_in(folder) == record.text_of(*record.read(folder))


def test_the_archive_of_the_boot_files_is_pinned_as_upstream_has_it() -> None:
    """A case runs with the size and the digest of a stand-in, so no record shows a wrong one."""
    support = json.loads(record.profile_file("marauder").read_text(encoding="utf-8"))
    archive = support["support_files"]["by_board"]["archive"]
    assert (archive["size"], archive["digest"]) == (
        33_555_155, "sha256:f512b02f5d566d354cd7118aa700c74207d946a67da054dfaffe409570dffc75")


def test_every_chip_of_the_app_is_a_chip_of_the_cases() -> None:
    assert rules.CHIPS == tuple(flash_core.CHIP_IDS)


# Of one computer, nothing gets into a record.

#: What the app adds to the environment of a tool.
ADDED = {"NO_COLOR": "1", "PYTHONIOENCODING": "utf-8:replace", "PYTHONUNBUFFERED": "1"}


def _strings(said) -> list[str]:
    if isinstance(said, dict):
        return [text for pair in said.items() for one in pair for text in _strings(one)]
    if isinstance(said, list):
        return [text for one in said for text in _strings(one)]
    return [said] if isinstance(said, str) else []


def _of_this_computer(said: dict) -> list[str]:
    """What the record *said* holds of the computer it was made on."""
    def plain(path) -> str:
        return str(path).replace("\\", "/").casefold().rstrip("/")

    folders = {plain(path) for path in (Path.home(), tempfile.gettempdir(), ROOT.parents[2])}
    persons = re.compile(rf"(^|/)(users|home)/|/{re.escape(getpass.getuser().casefold())}(/|$)")
    found = []
    for text in _strings(said):
        path = plain(text)
        # An address and the name of a case have slashes and are no paths.
        if any(folder in path for folder in folders) or (
                "://" not in path and text not in said["cases"] and persons.search(path)):
            found.append(text)
    for handed in said["cases"].values():
        for start in handed.get("starts", ()):
            found += sorted(set(start.get("environment", {})) - set(ADDED))
    return found


@each_folder
def test_the_record_holds_nothing_of_one_computer(folder: Path) -> None:
    found = _of_this_computer(json.loads(record.text_in(folder)))
    assert not found, _first(found, "texts of one computer")


@pytest.mark.parametrize("text", [
    r"D:\the-home\a.bin", "D:/the-home/a.bin", r"D:\the-temp\a.bin", "D:/the-temp/a.bin",
    r"D:\the-tree\src", "D:/the-tree/src", rf"D:\files\{getpass.getuser()}\a.bin",
    f"/mnt/{getpass.getuser()}/a.bin", r"C:\Users\someone\a.bin", "/home/someone/a.bin",
], ids=[f"{what} {slash}" for what in ("the home", "the temp folder", "the tree", "this person",
                                       "a person") for slash in ("backslashes", "slashes")])
def test_a_path_of_this_computer_is_seen(monkeypatch, text: str) -> None:
    # Off the folders of a person, whose name would give each of them away as well.
    monkeypatch.setattr(Path, "home", lambda: Path("D:/the-home"))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "D:/the-temp")
    monkeypatch.setitem(globals(), "ROOT", Path("D:/the-tree/tests/golden/flash"))
    said = {"builds": {}, "cases": {"one": {"refused": {"message": f"{text} is not there."}}}}
    assert _of_this_computer(said) == [f"{text} is not there."]


def test_another_name_in_the_environment_is_seen() -> None:
    start = {"environment": {"NO_COLOR": "1", "SOME_TOKEN": "secret"}}
    assert _of_this_computer({"builds": {}, "cases": {"one": {"starts": [start]}}}) == [
        "SOME_TOKEN"]


# What a case does not provide for fails it, and is never held for a refusal of the app.


def _a_case(mode: str = "full") -> tuple[rules.Case, rules.Listing]:
    """A build for a board with a boot set of its own, on that board."""
    listing = record.listing_of(MARAUDER, "v1.21.1")
    build = next(build for build in record.builds_of("marauder", listing)
                 if build.chip == "esp32c6")
    return rules.case_of("marauder", "v1.21.1", Board(build.chip, 16),
                         Request(build=build.name, mode=mode)), listing


A_BOARD = Board("esp32c6", 8)


def _fails(words: str, mode: str = "full") -> None:
    case, listing = _a_case(mode)
    with pytest.raises(record.NotProvidedFor, match=words):
        record.run(case, rules.STORED, listing)


def _fails_for(words: str, profile: str, request: Request, board: Board = Board("", None),
               computer: Computer = Computer()) -> None:
    """The same of a case that needs no release."""
    with pytest.raises(record.NotProvidedFor, match=words):
        record.run(rules.case_of(profile, "", board, request, computer), rules.STORED,
                   rules.Listing("", ()))


def _as_the_board_is_read(monkeypatch, do) -> None:
    """Have the app *do* one thing more, which is handed where the lines go. The engine answers
    what that raises, so a fault of it does not show by itself."""
    look = flash_core.read_board

    def and_do(port, on_line):
        do(on_line)
        return look(port, on_line)

    monkeypatch.setattr(flash_core, "read_board", and_do)


def _as_the_board_is_written(monkeypatch, do) -> None:
    """Have the app *do* one thing more with the file it is about to hand over last, and hand
    over what comes of that."""
    start = flash_core._run_stream

    def and_do(command, *args, **how):
        if isinstance(command.touches, tool_process.WriteMark):
            command[-1] = str(do(Path(command[-1])) or command[-1])
        return start(command, *args, **how)

    monkeypatch.setattr(flash_core, "_run_stream", and_do)


def test_the_case_the_checks_below_use_is_a_good_one() -> None:
    case, listing = _a_case()
    assert record.run(case, rules.STORED, listing).refused is None


def _on_the_computer(argv: list[str]) -> tool_process.Command:
    return tool_process.Command(argv, tool_process.Touch.COMPUTER)


@pytest.mark.parametrize("command, words", [
    (_on_the_computer(flash_core.esptool_argv("version")), "does not provide for esptool version"),
    (_on_the_computer(flash_core.esptool_argv("--port", "PORTX", "erase_flash")),
     "does not provide for esptool erase_flash"),
    (_on_the_computer([sys.executable, "-m", "pip"]),
     "does not provide for a start of -m by <python>"),
    (_on_the_computer([str(ROOT / "some-tool"), "--version"]),
     "does not provide for a start of .*some-tool"),
    (_on_the_computer(flash_core.esptool_argv("--port", "PORTX", "flash_id", str(ROOT))),
     "holds a path that is none of the case's files"),
    (_on_the_computer(flash_core.esptool_argv("--port", "PORTX", "flash_id", "<app>")),
     "reads like a file of the case and is none: <app>"),
    (flash_core.esptool_argv("--port", "PORTX", "flash_id"),
     "A start of esptool does not say what it touches"),
], ids=["another command", "an erase", "another module", "a program", "a path",
        "the name of a stand-in", "a plain list"])
def test_a_start_the_case_does_not_name_fails_it(monkeypatch, command: list[str],
                                                 words: str) -> None:
    _as_the_board_is_read(monkeypatch, lambda on_line: flash_core._run_stream(command, on_line))
    _fails(words)


@pytest.mark.parametrize("folder, words", [
    (tempfile.gettempdir, "does not provide for a start of <temp>/some-tool"),
    (Path.home, "<home>/some-tool is not there"),
], ids=["neither supplied nor installed", "not there"])
def test_a_program_is_one_the_case_has_and_exists(monkeypatch, folder, words: str) -> None:
    _as_the_board_is_read(monkeypatch, lambda on_line: flash_core._run_stream(
        _on_the_computer([os.path.join(folder(), "some-tool")]), on_line))
    _fails(words)


def test_what_the_app_sets_for_itself_is_handed_to_its_tools(monkeypatch) -> None:
    """And it is gone with the case, or no later case would show it."""
    _as_the_board_is_read(monkeypatch, lambda _on_line: os.environ.update(SOME_SWITCH="1"))
    case, listing = _a_case()
    handed = record.run(case, rules.STORED, listing)
    assert [start.environment for start in handed.starts] == [{**ADDED, "SOME_SWITCH": "1"}] * 2
    assert "SOME_SWITCH" not in os.environ


def test_a_tool_that_is_not_handed_the_whole_environment_fails_the_case(monkeypatch) -> None:
    monkeypatch.setattr(flash_core, "_tool_environment", lambda: {"NO_COLOR": "1"})
    _fails("variables of the environment were kept from a tool")


@pytest.mark.parametrize("owner, name, fault, words", [
    (record._Bench, "_says_what_it_is", ZeroDivisionError(), "for run failed: ZeroDivisionError"),
    (record.GitHub, "open", RuntimeError("broken"), "for open failed: RuntimeError"),
    (record.GitHub, "open", urllib.error.URLError("broken"), "for open failed: URLError"),
], ids=["a tool", "GitHub", "GitHub, as if it were out of reach"])
def test_a_fault_of_a_stand_in_is_no_refusal(monkeypatch, owner, name: str, fault: Exception,
                                             words: str) -> None:
    case, listing = _a_case()
    record._release_of(case.profile, listing)

    def fails(*_args, **_how):
        raise fault

    monkeypatch.setattr(owner, name, fails)
    _fails(f"The stand-in {words}")


def test_a_fault_of_the_resolver_is_no_release_without_builds(monkeypatch) -> None:
    case, listing = _a_case()
    assert record.builds_of("bluestress", rules.Listing("", ())) == []

    def fails(_profile):
        raise ValueError("broken")

    monkeypatch.setattr(record, "_RELEASES", {})
    monkeypatch.setattr(flash_core.GenericProfile, "latest_release", fails)
    assert record.run_each([case], rules.STORED, {case.listing: listing}) == (
        {}, [f"{case.key}: ValueError('broken')"])
    with pytest.raises(ValueError, match="broken"):
        record.builds_of("bluestress", rules.Listing("", ()))


def test_offline_does_not_hide_a_board_fault(monkeypatch) -> None:
    def fails(_bench):
        raise urllib.error.URLError("broken board")

    monkeypatch.setattr(record._Bench, "_says_what_it_is", fails)
    _fails_for("stand-in for run failed", "custom", Request(job="backup"),
               computer=Computer(network="nothing kept"))


def test_a_program_started_past_the_runner_fails_the_case(monkeypatch) -> None:
    _as_the_board_is_read(
        monkeypatch, lambda _on_line: tool_process.subprocess.Popen(["some-tool"]))
    _fails("started past the runner: some-tool")


def test_a_host_that_is_looked_up_fails_the_case(monkeypatch) -> None:
    _as_the_board_is_read(monkeypatch, lambda _on_line: socket.getaddrinfo("127.0.0.1", 9))
    _fails("serves no address of 127.0.0.1")


def test_an_address_the_case_does_not_serve_fails_it(monkeypatch) -> None:
    case, listing = _a_case()
    answers = record._release_of("marauder", listing).answers
    address = next(address for address in answers if address.endswith(case.request.build))
    monkeypatch.delitem(answers, address)
    _fails(f"serves nothing at {re.escape(address)}")


def test_an_address_is_no_less_a_stray_where_github_is_out_of_reach(monkeypatch) -> None:
    case, listing = _a_case()
    _as_the_board_is_read(monkeypatch, lambda _on_line: flash_core._OPENER.open(
        "https://github.com/someone/else"))
    with pytest.raises(record.NotProvidedFor, match="nothing at https://github.com/someone/else"):
        record.run(case._replace(computer=Computer(network="nothing kept")), rules.STORED, listing)


def test_what_prepares_a_case_starts_what_the_job_has_to_start(monkeypatch) -> None:
    """The files of a case are kept by a flash before it, which no record holds."""
    case, listing = _a_case()
    looks = []

    def once_more(on_line) -> None:
        looks.append(on_line)
        if len(looks) == 1:
            flash_core._run_stream(tool_process.Command(
                flash_core.esptool_argv("--port", "PORTX", "flash_id"),
                tool_process.Touch.READS_BOARD), on_line)

    _as_the_board_is_read(monkeypatch, once_more)
    with pytest.raises(record.NotProvidedFor, match=(
            r"started to prepare the case\[1\] 'write_flash' is now 'flash_id'")):
        record.run(case._replace(computer=Computer(network="kept")), rules.STORED, listing)


def test_two_starts_on_one_mark_fail_the_case(monkeypatch) -> None:
    start = flash_core._run_stream

    def twice(command, *args, **how):
        if isinstance(command.touches, tool_process.WriteMark):
            start(command, *args, **how)
        return start(command, *args, **how)

    monkeypatch.setattr(flash_core, "_run_stream", twice)
    _fails("A mark started a tool a second time")


def test_a_file_with_the_bytes_of_another_build_fails_the_case(monkeypatch) -> None:
    case, listing = _a_case("app")
    other = next(file for file in record._release_of("marauder", listing).files
                 if file.role == "app" and case.request.build not in file.names)
    _as_the_board_is_written(monkeypatch, lambda app: app.write_bytes(other.body) and app)
    _fails(f"{case.request.build} was handed over with the bytes of {min(other.names)}", "app")


def test_a_file_that_is_not_there_fails_the_case(monkeypatch) -> None:
    _as_the_board_is_written(monkeypatch, Path.unlink)
    _fails(f"{_a_case()[0].request.build} is no file, and not where a tool writes one")


@pytest.mark.parametrize("command", [
    lambda path: flash_core.esptool_argv("read_flash", "0x8000", "0xc00", path),
    lambda path: flash_core.esptool_argv("read_flash", "0x0", "0x400000", path),
    lambda path: [shutil.which("nrfutil"), "pkg", "generate", path],
], ids=["a partition table", "a backup", "a package"])
def test_what_a_tool_writes_has_its_place(monkeypatch, command) -> None:
    _as_the_board_is_read(monkeypatch, lambda on_line: flash_core._run_stream(
        _on_the_computer(command(str(Path.home() / "new.bin"))), on_line))
    _fails_for("<home>/new.bin is no file, and not where a tool writes one", "marauder",
               Request(job="backup"), A_BOARD, Computer(programs=("nrfutil",)))


@pytest.mark.parametrize("hands, words", [
    (lambda kept: kept, "was handed over itself, and not a copy of it"),
    (lambda kept: shutil.copy(kept, tempfile.mkdtemp()),
     "was handed over with bytes of no file of the case"),
], ids=["itself", "a copy made only now"])
@pytest.mark.parametrize("store, asked", [
    ("backups", Request(job="restore", file="backup.bin")),
    ("firmware-files", Request(job="file", file="app.bin")),
    ("firmware-files", Request(job="file", file="raw.bin", place="0x210000")),
], ids=["a backup", "a file", "a file at a place"])
def test_a_kept_file_is_handed_over_as_the_app_looked_at_it(monkeypatch, store: str, asked,
                                                            hands, words: str) -> None:
    _as_the_board_is_written(monkeypatch, lambda _copy: hands(
        Path.home() / ".cyber-controller" / store / asked.file))
    _fails_for(f"{asked.file} {words}", "marauder", asked, A_BOARD)


@pytest.mark.parametrize("name, change, words", [
    ("new_path", lambda new_path, _chip, label: new_path("esp32", label),
     "the backups[0][0] 'esp32c6_<when>.bin' is now 'esp32_<when>.bin'"),
    ("write_meta", lambda write_meta, path, **how: write_meta(path, **{**how, "chip": "esp32"}),
     "the backups[1][1] 'chip=esp32c6' is now 'chip=esp32'"),
    ("write_meta", lambda write_meta, path, **how: (
        os.truncate(path, 4096) or write_meta(path, **how)),
     "the backups[0][1] 8388608 is now 4096"),
    ("let_go", lambda let_go, path, **_how: let_go(path, made=False), "is now nothing"),
], ids=["its name", "what lies beside it", "its size", "gone"])
def test_a_backup_that_is_not_what_was_read_fails_the_case(monkeypatch, name: str, change,
                                                           words: str) -> None:
    monkeypatch.setattr(backup, name, functools.partial(change, getattr(backup, name)))
    _fails_for(re.escape(words), "marauder", Request(job="backup"), A_BOARD)


def test_a_backup_of_a_release_is_not_restored_by_another_form(monkeypatch) -> None:
    """The app's writer and its reader agree with each other where both are changed."""
    write, read = backup.write_meta, backup._read_meta

    def writes(path, **how) -> str:
        digest, beside = write(path, **how), Path(f"{path}.meta")
        beside.write_text(beside.read_text().replace("chip=", "model="))
        return digest

    def reads(path) -> dict:
        lines = read(path)
        return {**lines, "chip": lines.get("model", "")}

    monkeypatch.setattr(backup, "write_meta", writes)
    monkeypatch.setattr(backup, "_read_meta", reads)
    case = rules.case_of("marauder", "", A_BOARD, Request(job="restore", file="backup.bin"))
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert handed.refused["message"].startswith("Nothing was written. backup.bin has no record of")


WRONG_WRITES = {
    "idle last look": ("write_image", lambda write, *more, **how: write(
        *more, **{**how, "before_open": lambda: None}), "writing True is now False"),
    "another medium": ("write_image", lambda write, path, target, *more, **how: write(
        path, dataclasses.replace(target, medium_id="other"), *more, **how),
        "the target.medium_id 'medium' is now 'other'"),
    "not confirmed": ("write_image", lambda write, *more, **how: write(
        *more, **{**how, "confirmed": False}), "the target.confirmed True is now False"),
    "no last look": ("write_image", lambda write, *more, **how: write(
        *more, **{**how, "before_open": None}), "the target.before_open True is now False"),
    "written twice": ("write_image", lambda write, *more, **how: (
        write(*more, **how) or write(*more, **how)),
        "done to the drives[1][0] 'check' is now 'write'"),
    "not checked": ("verify_write", lambda _check, *_more: True, "is now nothing"),
    "checked twice": ("verify_write", lambda check, *more: check(*more) and check(*more),
                      "done to the drives[2] nothing is now ('check'"),
    "another drive checked": ("verify_write", lambda check, path, _device, *more: check(
        path, "drive two", *more), "done to the drives[1][1].place 'drive one' is now 'drive two'"),
}


@pytest.mark.parametrize("image", ["one.img", "two.img.xz"])
@pytest.mark.parametrize("name, change, words", WRONG_WRITES.values(), ids=WRONG_WRITES)
def test_a_drive_is_written_and_checked_once(monkeypatch, image: str, name: str, change,
                                             words: str) -> None:
    flash_sd = sd_backend.flash_sd

    def changed(*args, **how) -> int:
        with monkeypatch.context() as inside:
            inside.setattr(sd_backend, name, functools.partial(change, getattr(sd_backend, name)))
            return flash_sd(*args, **how)

    monkeypatch.setattr(sd_backend, "flash_sd", changed)
    _fails_for(re.escape(words), *_image(image, "drive one"))


def _put_altered(source: str, target: str) -> str:
    Path(target).write_bytes(record._altered(Path(source).read_bytes()))
    return target


def test_a_second_open_of_the_drive_counts(monkeypatch) -> None:
    write = record._Bench._write_image

    def twice(bench, path, target, *args, **kwargs):
        result = write(bench, path, target, *args, **kwargs)
        with open(target.device, "wb") as out:
            out.write(Path(path).read_bytes())
        return result

    monkeypatch.setattr(record._Bench, "_write_image", twice)
    _fails_for("drive opens", *_image("one.img", "drive one"))


def test_stop_at_the_drive_prevents_write_and_read_back(monkeypatch) -> None:
    write = record._Bench._write_image
    events = []

    def stop(bench, path, target, *args, **kwargs):
        events.append(bench.engine.cancel(target.device))
        try:
            return write(bench, path, target, *args, **kwargs)
        finally:
            events.extend(bench.on_drives)

    monkeypatch.setattr(record._Bench, "_write_image", stop)
    profile, asked = _image("two.img.xz", "drive one")
    case = rules.case_of(profile, "", Board("", None), asked)
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert events == [flash_engine.ASKED]
    assert not handed.files and handed.refused["message"] == flash_engine._cancelled("flash")


@pytest.mark.parametrize("job, name", [("os", "arch.iso"), ("tails", "tails.img")])
def test_a_local_image_reaches_the_chosen_drive(job: str, name: str) -> None:
    asked = Request(job=job, file=name, place="drive two")
    case = rules.case_of("custom", "", Board("", None), asked)
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    expected = _on("drive two", "drive image", name)
    assert not record.differences(case.key, expected, handed)


NOT_THE_FILE = "firmware.uf2 was handed over with bytes of no file of the case"


def test_a_stop_at_the_volume_copies_nothing(monkeypatch) -> None:
    look = record._Bench._volumes
    asked = []

    def stop(bench, engine):
        asked.append(engine.cancel(flash_backends.held_as("uf2")))
        return look(bench, engine)

    monkeypatch.setattr(record._Bench, "_volumes", stop)
    case = rules.case_of(UF2[0], "", Board("", None), UF2[1])
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert asked == [flash_engine.ASKED]
    assert not handed.files and handed.refused["message"] == flash_engine._cancelled("flash")


def test_the_app_can_write_the_file_itself(monkeypatch) -> None:
    def copy(source, target):
        with open(target, "wb") as out:
            out.write(Path(source).read_bytes())
        return target

    monkeypatch.setattr(flash_engine, "shutil", types.SimpleNamespace(
        **{**vars(shutil), "copyfile": copy}))
    test_each_input_reaches_the_old_path(*INPUTS["Windows"])


@pytest.mark.parametrize("road", ["copy2", "information", "removed", "move", "replace",
                                  "FileIO", "truncate",
                                  pytest.param("CreateFile", marks=pytest.mark.skipif(
                                      os.name != "nt", reason="a call of Windows"))])
def test_a_change_outside_the_usual_copy_is_seen(monkeypatch, road: str) -> None:
    def copy(source, target):
        shutil.copyfile(source, target)
        path = Path(target)
        info = path.with_name("INFO_UF2.TXT")
        piece = Path(source).with_suffix(".piece")
        piece.write_bytes(record._altered(path.read_bytes()))
        if road == "copy2":
            shutil.copy2(piece, target)
            shutil.copy2(source, target)
        if road == "information":
            shutil.copy2(piece, info)
        if road == "removed":
            info.unlink()
        if road == "move":
            other = path.parents[1] / "0" / "other.uf2"
            shutil.move(piece, other)
            other.unlink()
        if road == "replace":
            os.replace(piece, target)
            os.replace(source, target)
        if road == "FileIO":
            with io.FileIO(path, "r+") as stream:
                stream.write(piece.read_bytes())
                stream.seek(0)
                stream.write(Path(source).read_bytes())
        if road == "truncate":
            os.truncate(path, path.stat().st_size)
        if road == "CreateFile":
            import _winapi
            for data in (piece.read_bytes(), Path(source).read_bytes()):
                handle = _winapi.CreateFile(str(path), _winapi.GENERIC_WRITE, 0, 0,
                                            _winapi.OPEN_EXISTING, 0, 0)
                try:
                    _winapi.WriteFile(handle, data)
                finally:
                    _winapi.CloseHandle(handle)
        return target

    monkeypatch.setattr(flash_engine, "shutil", types.SimpleNamespace(
        **{**vars(shutil), "copyfile": copy}))
    _fails_for(r"INFO_UF2\.TXT|firmware\.uf2|other\.uf2", *_uf2("the second of two"))


def test_a_copy_fault_before_open_is_the_apps_to_answer(monkeypatch) -> None:
    def missing(source, target):
        raise FileNotFoundError("missing source")

    monkeypatch.setattr(flash_engine, "shutil", types.SimpleNamespace(
        **{**vars(shutil), "copyfile": missing}))
    case = rules.case_of(UF2[0], "", Board("", None), UF2[1])
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert not handed.files and handed.refused["message"] == flash_engine._uf2_copy_stopped(
        "E:\\", "missing source")


@pytest.mark.parametrize("copies, words", [
    (lambda *both: shutil.copyfile(*both) and shutil.copyfile(*both),
     "done to the drives[1] nothing is now ('copy'"),
    (lambda *both: _put_altered(*both) and shutil.copyfile(*both), NOT_THE_FILE),
    (lambda *both: shutil.copyfile(*both) and _put_altered(*both), NOT_THE_FILE),
    (lambda source, target: shutil.copyfile(_put_altered(source, f"{source}.other"), target),
     NOT_THE_FILE),
    (shutil.move, "shutil.move"),
], ids=["twice", "other bytes before", "other bytes after", "other bytes", "another way"])
def test_a_file_is_copied_to_a_drive_once(monkeypatch, copies, words: str) -> None:
    monkeypatch.setattr(flash_engine, "shutil", types.SimpleNamespace(
        **{**vars(shutil), "copyfile": copies}))
    _fails_for(re.escape(words), *UF2)


@pytest.mark.parametrize("extra", ["repair", "information", "temporary", "other", "repeat"])
def test_each_open_on_either_volume_counts(monkeypatch, extra: str) -> None:
    def copy(source, target):
        shutil.copyfile(source, target)
        path = Path(target)
        if extra == "repair":
            good = path.read_bytes()
            path.write_bytes(record._altered(good))
            path.write_bytes(good)
        if extra == "information":
            with open(path.with_name("INFO_UF2.TXT"), "wb") as out:
                out.write(b"wrong")
        if extra == "temporary":
            temporary = path.with_suffix(".tmp")
            temporary.touch()
            temporary.unlink()
        if extra == "other":
            shutil.copyfile(source, path.parents[1] / "0" / path.name)
        if extra == "repeat":
            fd = os.open(path, os.O_WRONLY | getattr(os, "O_BINARY", 0))
            try:
                os.write(fd, path.read_bytes())
            finally:
                os.close(fd)
        return target

    monkeypatch.setattr(flash_engine, "shutil", types.SimpleNamespace(
        **{**vars(shutil), "copyfile": copy}))
    words = {"repair": NOT_THE_FILE, "information": "INFO_UF2.TXT was handed over",
             "temporary": "os.remove", "other": "done to the drives[1]",
             "repeat": "done to the drives[1]"}
    _fails_for(re.escape(words[extra]), *_uf2("the second of two"))


def test_a_repair_in_one_open_cannot_undo_a_write(monkeypatch) -> None:
    def copy(source, target):
        good = Path(source).read_bytes()
        with open(target, "wb") as out:
            out.write(record._altered(good))
            out.seek(0)
            out.write(good)
        return target

    monkeypatch.setattr(shutil, "copyfile", copy)
    _fails_for(re.escape(NOT_THE_FILE), *UF2)


def test_the_audit_listens_only_inside_a_bench(tmp_path: Path) -> None:
    board = Board("", None)
    release = record._release_of(UF2[0], rules.Listing("", ()))
    bench = record._Bench(board, UF2[1], Computer(), rules.STORED, release)
    assert record._AUDIT.watch is None
    with pytest.raises(RuntimeError, match="leave the bench"), bench:
        path = Path(next(iter(bench.drives.values()))) / "extra.uf2"
        with io.FileIO(path, "w"):
            pass
        assert bench.writes.unreported == [("open", "E:\\", "extra.uf2")]
        raise RuntimeError("leave the bench")
    assert record._AUDIT.watch is None
    sys.audit("os.remove", str(path), -1)
    (tmp_path / "outside").write_bytes(b"outside")
    assert bench.writes.unreported == [("open", "E:\\", "extra.uf2")]


def test_a_copy_never_flushes_the_host(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(os, "sync", lambda: calls.append("sync"), raising=False)
    test_each_input_reaches_the_old_path(*INPUTS["Windows"])
    assert not calls


@pytest.mark.parametrize("profile, asked, words", [
    ("marauder", {"request": Request(job="eraze", file="backup.bin")}, "job can not be 'eraze'"),
    ("marauder", {"computer": Computer(switches=(("CC_NO_SWITCH", "1"),))},
     "switches can not be 'CC_NO_SWITCH'"),
    ("marauder", {"computer": Computer(served="slowly")}, "served can not be 'slowly'"),
    ("bruce", {"computer": Computer(served="the archive altered")},
     "bruce has nothing to be served as the archive altered"),
    ("bruce", {"computer": Computer(served=rules.KEPT_ALTERED)},
     "keeps no file that could be altered"),
    ("bruce", {"computer": Computer(network=rules.KEPT_FROM_ANOTHER)}, "has none that came after"),
], ids=["another job", "another switch", "another way to be served",
        "an archive the profile does not have", "a kept copy where none is kept",
        "another release where none is listed"])
def test_a_case_that_would_show_nothing_is_not_run(profile: str, asked: dict, words: str) -> None:
    """Each of these would hand over what another case does."""
    case = rules.case_of(profile, "", Board("", None), **asked)
    with pytest.raises(ValueError, match=words):
        record.run(case, rules.STORED, rules.Listing("", ()))


@pytest.mark.parametrize("profile, request_of_case", [
    ("custom", Request(job="erase")),
    ("meshtastic", Request(build="nrf52840", file="firmware.uf2")),
    ("rnode_nrf", Request(file="dfu-package.zip")),
])
def test_a_package_answer_needs_a_package_step(profile: str, request_of_case: Request) -> None:
    case = rules.case_of(profile, "", Board("", None), request_of_case,
                         Computer(programs=("nrfutil",), package="failed"))
    with pytest.raises(ValueError, match="no package step"):
        record.run(case, rules.STORED, rules.Listing("", ()))


def test_only_the_list_answers_needs_a_list_address() -> None:
    case = rules.case_of("hydra32", "", Board("", None), computer=Computer(network=rules.LIST_ONLY))
    with pytest.raises(ValueError, match="no list address"):
        record.run(case, rules.STORED, rules.Listing("", ()))


def test_a_fault_names_its_case_and_the_others_are_run(monkeypatch) -> None:
    first, listing = _a_case()
    second = first._replace(key="another", request=Request(build=rules.NO_SUCH_BUILD))
    answers = record._release_of("marauder", listing).answers
    address = next(address for address in answers if address.endswith(first.request.build))
    monkeypatch.delitem(answers, address)
    handed, faults = record.run_each([first, second], rules.STORED, {first.listing: listing})
    assert faults == [f"{first.key}: The case serves nothing at {address}."]
    assert list(handed) == [second.key]


def test_a_case_that_cannot_be_prepared_says_why_and_the_others_are_run(monkeypatch) -> None:
    first, listing = _a_case()
    kept, altered = (first._replace(key=key, computer=computer) for key, computer in (
        ("kept", Computer(network="kept")), ("altered", Computer(served=rules.KEPT_ALTERED))))
    last = rules.case_of("marauder", first.listing, first.board, Request(job="erase"))

    def fails(*_args, **_how):
        raise FileNotFoundError(2, "The system cannot find the path specified")

    monkeypatch.setattr(flash_core.downloads, "keep", fails)
    handed, faults = record.run_each([kept, altered, last], rules.STORED, {first.listing: listing})
    assert [fault.split(": ")[0] for fault in faults] == ["kept", "altered"]
    assert all("The system cannot find the path specified" in fault for fault in faults)
    assert list(handed) == [last.key]


def test_a_case_can_name_a_profile_made_for_a_record(tmp_path: Path) -> None:
    """No profile of the app goes to dfu-util, and a record can hold what it is handed."""
    made = tmp_path / "usb-dfu.json"
    made.write_text(json.dumps({"id": "usb_dfu", "name": "USB DFU", "backend": "dfu"}),
                    encoding="utf-8")
    case = rules.case_of(made.as_posix(), "", Board("", None), Request(file="firmware.dfu"),
                         Computer(programs=("dfu-util",)))
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert case.key == "usb-dfu/chip not read/full/firmware.dfu/dfu-util"
    assert not record.differences(case.key, _writes(
        "dfu-util", "-a", "0", "-D", "<firmware>", "-R", files=(DFU,)), handed)


@pytest.mark.parametrize("saved, speed", [(Request().baud, "230400"), (rules.SAVED_BAUD, "460800")],
                         ids=["none saved", "one saved"])
def test_a_profile_is_flashed_at_its_own_speed_where_none_is_saved(tmp_path: Path, saved,
                                                                   speed: str) -> None:
    made = tmp_path / "marauder.json"
    made.write_text(json.dumps({**json.loads(record.profile_file("marauder").read_text(
        encoding="utf-8")), "flash_baud": 230400}), encoding="utf-8")
    case, listing = _a_case()
    handed = record.run(case._replace(profile=made.as_posix(),
                                      request=case.request._replace(baud=saved)),
                        rules.STORED, listing)
    args = handed.starts[-1].args
    assert args[args.index("--baud") + 1] == speed


def test_what_a_case_put_in_place_is_taken_away(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "mine")
    seams = [(tool_process, "run"), (flash_core, "_OPENER"), (flash_core, "esptool_version"),
             (shutil, "which"), (tempfile, "tempdir"), (builtins, "open"), (io, "open"),
             (os, "open"), (os, "write"), (os, "close"), (shutil, "copyfile")]
    before = [getattr(owner, name) for owner, name in seams]
    environment, profile = dict(os.environ), flash_core.PROFILES["marauder"]
    case, listing = _a_case()
    record.run(case, Variant(5, True), listing)
    assert [getattr(owner, name) for owner, name in seams] == before
    assert dict(os.environ) == environment
    assert flash_core.PROFILES["marauder"] is profile
    assert not hasattr(sys, "frozen")


# Each input that no case of the first folder varies reaches the engine. A record would hold the
# same for each of its values if a stand-in ignored it.


def _writes(program: str, *args: str, files: tuple[File, ...], environment: dict = ADDED) -> Handed:
    return Handed((Start((f"<{program}>",), args, "board write", environment),), files, None)


def _on(drive: str, role: str, name: str, source: str = "") -> Handed:
    return Handed((), (File(drive, role, name, source, ""),), None)


def _refuses(message: str) -> Handed:
    return record._read({"refused": {"message": message}})


def _unavailable(tool: str) -> Handed:
    return _refuses(f"Nothing was written. This firmware is flashed with {tool}, "
                    "which this computer does not have.")


def _found(*programs: str) -> Computer:
    return Computer(programs=programs)


def _set(switch: str, value: str) -> Computer:
    return Computer(switches=((switch, value),))


NORDIC = ("rnode_nrf", Request(file="dfu-package.zip"))
FLIPPER = ("flipper_momentum", Request(file="flipper-package.tgz"))
REALTEK = ("rtl8720", Request(file="bundle"))
#: One of the boards of this firmware that take a UF2 file.
UF2 = ("meshtastic", Request(build="nrf52840", file="firmware.uf2"))
IMAGE_TOOL = "upload_image_tool_windows.exe"
#: The app adds nothing to the environment of this one.
WITH_IMAGE_TOOL = _writes(
    IMAGE_TOOL, "<folder of the files>", "PORTX", "--auto=1", "--verbose=1", environment={},
    files=tuple(File("", role, name, "", "") for role, name in (
        ("loader", "imgtool_flashloader_amebad.bin"), ("km0 boot all", "km0_boot_all.bin"),
        ("km0 km4 image2", "km0_km4_image2.bin"), ("km4 boot all", "km4_boot_all.bin"))))
PACKAGE = File("", "package", "dfu-package.zip", "", "")
DFU = File("", "firmware", "firmware.dfu", "", "")
WITH_QFLIPPER = _writes("qFlipper-cli", "-d", "1", "firmware", "<firmware>", files=(DFU,))
WITH_ADAFRUIT = _writes("adafruit-nrfutil", "dfu", "serial", "-pkg", "<package>", "-p", "PORTX",
                        "-b", "115200", "-fc", "0", files=(PACKAGE,))
WITH_NRFUTIL = _writes("nrfutil", "dfu", "usb-serial", "-pkg", "<package>", "-p", "PORTX",
                       files=(PACKAGE,))
ALL_PROGRAMS = _found("cc2538-bsl.py", "cc2538-bsl", "hackrf_spiflash", "nrfutil",
                      "adafruit-nrfutil", "dfu-util", "qFlipper", "qFlipper-cli", IMAGE_TOOL)


def _uf2(drive: str) -> tuple[str, Request]:
    return UF2[0], UF2[1]._replace(uf2_drive=drive)


def _image(name: str, target: str) -> tuple[str, Request]:
    return "pwnagotchi", Request(job="drive", build=name, place=target)


def _image_on(drive: str, name: str, packed: str = "") -> Handed:
    return _on(drive, "drive image", name,
               f"https://github.com/someone/image/releases/download/v1/{name}{packed}"
               )._replace(label="lab-only")


#: The profile and the request, the computer, and what is then handed over, or the refusal.
INPUTS = {
    "adafruit-nrfutil found": (NORDIC, _found("adafruit-nrfutil"), WITH_ADAFRUIT),
    "nrfutil found": (NORDIC, _found("nrfutil"), WITH_NRFUTIL),
    "neither found": (NORDIC, Computer(), _unavailable("adafruit-nrfutil")),
    "no switch for qFlipper": (FLIPPER, Computer(), _refuses(
        "Nothing was written. qFlipper-cli, which writes the firmware, was not found on this "
        "computer. Get qFlipper, on the Flipper Zero card of the Dashboard, fetches it.")),
    "CC_QFLIPPER": (FLIPPER, _set("CC_QFLIPPER", "qFlipper-cli"), WITH_QFLIPPER),
    "CC_QFLIPPER_DIR": (FLIPPER, _set("CC_QFLIPPER_DIR", "qFlipper-cli"), WITH_QFLIPPER),
    "no switch for the Realtek tool": (REALTEK, Computer(), _unavailable(
        "the Realtek AmebaD ImageTool")),
    "CYBERC_AMEBAD_TOOL": (REALTEK, _set("CYBERC_AMEBAD_TOOL", IMAGE_TOOL), WITH_IMAGE_TOOL),
    "CYBERC_AMEBAD_TOOL names nothing": (
        REALTEK, _set("CYBERC_AMEBAD_TOOL", rules.GONE + IMAGE_TOOL),
        _unavailable("the Realtek AmebaD ImageTool")),
    "RTLTOOL_HOME": (REALTEK, _set("RTLTOOL_HOME", IMAGE_TOOL), WITH_IMAGE_TOOL),
    "the folder realtek in RTLTOOL_HOME": (
        REALTEK, _set("RTLTOOL_HOME", f"realtek/{IMAGE_TOOL}"), WITH_IMAGE_TOOL),
    "a bundle with a file missing": ((REALTEK[0], Request(file=rules.NOT_WHOLE)), _found(
        IMAGE_TOOL), _refuses(
        "Nothing was written. AmebaD firmware bundle incomplete in <home>/bundle-not-whole: "
        "missing ['km0_km4_image2.bin']")),
    "a Realtek tool with no loader": (
        REALTEK, _set("CYBERC_AMEBAD_TOOL", rules.NO_LOADER + IMAGE_TOOL), _refuses(
            "Nothing was written. imgtool_flashloader_amebad.bin not found in <home>/bundle or "
            "beside the tool")),
    "Windows": (UF2, Computer(platform="Windows"), _on("E:\\", "firmware", "firmware.uf2")),
    "Linux": (UF2, Computer(platform="Linux"), _on(
        "/media/someone/BOARD-ONE", "firmware", "firmware.uf2")),
    "macOS": (UF2, Computer(platform="Darwin"), _on(
        "/Volumes/BOARD-ONE", "firmware", "firmware.uf2")),
    "two drives, the second chosen": (_uf2("the second of two"), Computer(), _on(
        "F:\\", "firmware", "firmware.uf2")),
    "UF2 with all programs installed": (_uf2("the second of two"), ALL_PROGRAMS, _on(
        "F:\\", "firmware", "firmware.uf2")),
    "two drives, none chosen": (_uf2("two, none chosen"), Computer(), _refuses(
        "Nothing was written. More than one board is in bootloader mode: "
        "E:\\ (Model: Stand-in, Board-ID: STAND-IN-0), "
        "F:\\ (Model: Stand-in, Board-ID: STAND-IN-1). Leave one plugged in and flash again.")),
    "the chosen drive is gone": (_uf2("one that is gone"), Computer(), _refuses(
        "Nothing was written. The selected UF2 drive is no longer an identified bootloader "
        "drive. Refresh the drive list and choose again.")),
    "no drive": (_uf2("none"), Computer(), _refuses(
        "Nothing was written. No board in bootloader mode was found. Put the board in bootloader "
        "mode, so that it shows up as a drive, and flash again.")),
    "one image to one drive": (_image("one.img", "drive one"), Computer(), _image_on(
        "drive one", "one.img")),
    "another image": (_image("two.img.xz", "drive one"), Computer(), _image_on(
        "drive one", "two.img", ".xz")),
    "another drive": (_image("one.img", "drive two"), Computer(), _image_on(
        "drive two", "one.img")),
    "image with all programs installed": (_image("one.img", "drive two"), ALL_PROGRAMS,
                                          _image_on("drive two", "one.img")),
}
if os.name == "nt":
    # The app fetches qFlipper on Windows alone, and asks what it fetched for its version.
    FETCHED = ("<qFlipper-cli.exe>",)
    INPUTS["CC_QFLIPPER_AUTOFETCH"] = (FLIPPER, _set("CC_QFLIPPER_AUTOFETCH", "1"), Handed((
        Start(FETCHED, ("--version",), "computer", {}),
        WITH_QFLIPPER.starts[0]._replace(program=FETCHED)), WITH_QFLIPPER.files, None))


@pytest.mark.parametrize("asked, computer, expected", INPUTS.values(), ids=INPUTS)
def test_each_input_reaches_the_old_path(asked: tuple[str, Request], computer: Computer,
                                         expected: Handed) -> None:
    """A file of the person's own stands in the place of a listing."""
    profile, request = asked
    case = rules.case_of(profile, "", Board("", None), request, computer)
    row = next(name for name, fields in INPUTS.items() if fields == (asked, computer, expected))
    try:
        handed = record.run(case, rules.STORED, rules.Listing("", ()))
        assert not record.differences(row, expected, handed)
    except record.NotProvidedFor as error:
        raise record.NotProvidedFor(f"{row}: {error}") from error


@pytest.mark.parametrize("port", ["LAB42", "LAB47"])
@pytest.mark.parametrize("asked, expected", [
    pytest.param(("catsniffer", Request(file="firmware.hex")), _writes(
        "cc2538-bsl", "-p", "PORTX", "-ewv", "<firmware>",
        files=(File("", "firmware", "firmware.hex", "", ""),)), id="tools/bsl/CatSniffer"),
    pytest.param(("mayhem", Request(file="raw.bin")), _writes(
        "hackrf_spiflash", "-R", "-w", "<file>", files=(File("", "file", "raw.bin", "", ""),)),
        id="tools/bsl/illegal-tx/PortaPack"),
    pytest.param(NORDIC, WITH_ADAFRUIT, id="tools/nordic/default"),
    pytest.param(("golden/flash/tools/nordic/preferred.json", Request(file="dfu-package.zip")),
                 WITH_NRFUTIL, id="tools/nordic/preferred"),
    pytest.param(("golden/flash/tools/dfu/usb-dfu.json", Request(file="firmware.dfu")),
                 _writes("dfu-util", "-a", "0", "-D", "<firmware>", "-R", files=(DFU,)),
                 id="tools/dfu/USB"),
    pytest.param(FLIPPER, WITH_QFLIPPER, id="tools/dfu/Flipper"),
    pytest.param(REALTEK, WITH_IMAGE_TOOL, id="Realtek"),
])
def test_the_selected_port_and_program_with_all_programs_installed(
        monkeypatch, port: str, asked: tuple[str, Request], expected: Handed) -> None:
    monkeypatch.setattr(record, "PORT", port)
    profile, request = asked
    release = record._release_of(profile, rules.Listing("", ()))
    with record._Bench(Board("", None), request, ALL_PROGRAMS, rules.STORED, release) as bench:
        handed = bench.what_was_handed(bench.ask(profile))
    write, = expected.starts
    args = tuple(port if word == "PORTX" else word for word in write.args)
    assert handed == expected._replace(starts=(write._replace(args=args),))
    assert bench.said[-1] == "Flash complete"


@pytest.mark.parametrize("asked", [
    Request(file="whole-image.bin", backup_first=True), Request(job="backup"),
    Request(job="restore", file="backup.bin"), Request(job="erase"),
    Request(job="file", file="whole-image.bin"),
], ids=lambda asked: asked.job)
@pytest.mark.parametrize("variant", rules.VARIANTS)
def test_esptool_keeps_the_selected_port_with_all_programs_installed(
        monkeypatch, asked: Request, variant: Variant) -> None:
    monkeypatch.setattr(record, "PORT", "LAB42")
    case = rules.case_of("custom", "", Board("esp32c3", 4), asked, ALL_PROGRAMS)
    handed = record.run(case, variant, rules.Listing("", ()))
    assert handed.refused is None
    assert handed.starts[-1].touches == ("board read" if asked.job == "backup" else "board write")
    for start in handed.starts:
        assert start.program == (rules.PACKAGED_ESPTOOL if variant.packaged else rules.ESPTOOL)
        assert start.args.count("--port") == 1
        assert start.args[start.args.index("--port") + 1] == "LAB42"


def test_a_nordic_zip_without_a_manifest_never_starts_a_write(monkeypatch) -> None:
    monkeypatch.setattr(record, "_dfu_package", lambda seed: record._zip({"notes.txt": seed}))
    profile, request = NORDIC
    case = rules.case_of(profile, "", Board("", None), request, ALL_PROGRAMS)
    assert record.run(case, rules.STORED, rules.Listing("", ())) == _refuses(
        'Nothing was written. nrfutil takes an nRF DFU package, and "dfu-package.zip" is an archive.')


def _realtek(profile: str, computer: Computer) -> Handed:
    return record.run(rules.case_of(profile, "", Board("", None), Request(), computer),
                      rules.STORED, rules.Listing("", ()))


def test_the_folders_of_the_realtek_tool_are_the_ones_the_app_looks_in(monkeypatch,
                                                                       tmp_path: Path) -> None:
    """And none of this computer, where a tool may lie in the app's own folder."""
    nothing = _unavailable("the Realtek AmebaD ImageTool")
    (tmp_path / IMAGE_TOOL).write_bytes(b"of this computer")
    monkeypatch.setattr(rtl8720_backend, "_bundled_tools_dirs", lambda: [str(tmp_path)])
    assert _realtek("rtl8720", _set("RTLTOOL_HOME", IMAGE_TOOL)) == nothing
    assert _realtek("rtl8720", Computer()) == nothing


def test_an_empty_file_is_not_handed_over_under_the_pin_of_another() -> None:
    with pytest.raises(record.NotProvidedFor, match="was handed over empty, with a pin"):
        _realtek("rtl8720", _found(IMAGE_TOOL)._replace(served="an empty file"))


def test_an_emptied_download_does_not_have_its_pin() -> None:
    handed = _realtek("rtl8720", _found(IMAGE_TOOL)._replace(served="the app emptied"))
    altered = _realtek("rtl8720", _found(IMAGE_TOOL)._replace(served="the app altered"))
    assert not handed.starts and handed.refused == altered.refused


def test_the_folder_of_one_flash_has_the_same_name_in_every_record(tmp_path: Path) -> None:
    short = json.loads(record.profile_file("rtl8720").read_text(encoding="utf-8"))
    files = short["resolver_params"]["assets"]
    files[:] = [file for file in files if file["name"] != "km0_km4_image2.bin"]
    made = tmp_path / "rtl8720.json"
    made.write_text(json.dumps(short), encoding="utf-8")
    assert _realtek(made.as_posix(), _found(IMAGE_TOOL)) == _refuses(
        "Nothing was written. AmebaD firmware bundle incomplete in <temp>/cc-flash-<any>: "
        "missing ['km0_km4_image2.bin']")


def test_a_dangerous_firmware_is_recorded_with_its_label() -> None:
    handed = _realtek("bluejammer_bw16", _found(IMAGE_TOOL))
    assert handed.label == "illegal-tx"
    assert record._read(record._written(handed)) == handed
    assert record.differences("one", handed, handed._replace(label="")) == [
        "one: label 'illegal-tx' is now ''"]
    assert _realtek("rtl8720", _found(IMAGE_TOOL)).label == ""


# The command.


def test_a_difference_is_a_path_and_both_values() -> None:
    case, listing = _a_case()
    was = record.run(case, rules.STORED, listing)
    args = list(was.starts[1].args)
    at = args.index("0x0")
    args[at] = "0x2000"
    now = was._replace(starts=(was.starts[0], was.starts[1]._replace(args=tuple(args))))
    assert record.differences("one", was, now) == [
        f"one: starts[1].args[{at}] '0x0' is now '0x2000'"]


@pytest.fixture
def small(tmp_path: Path) -> Path:
    """A folder with one listing of one build and no single case."""
    listing = {"tag": "v1", "repo": "someone/some-firmware",
               "files": [{"name": "esp32_marauder_v1_1_0_20261206_mini.bin"}]}
    (tmp_path / "cases.json").write_text(json.dumps(
        {"listings": {"v1": listing}, "profiles": {"marauder": "v1"}}), encoding="utf-8")
    return tmp_path


def test_a_folder_with_no_record_fails(small: Path) -> None:
    with pytest.raises(record.NoRecord, match="has cases and no record.json"):
        record.cases_of(small)


def test_counting_writes_nothing(small: Path, capsys) -> None:
    assert record.main(["--count", str(small)]) == 0
    assert [path.name for path in small.iterdir()] == ["cases.json"]
    said = capsys.readouterr().out
    assert "'esp32s3', no case" in said
    assert re.search(r"^\d+ cases in all$", said, re.MULTILINE)


def test_a_build_is_counted_against_its_own_listing(tmp_path: Path, capsys) -> None:
    one = {"tag": "v1.2.3", "repo": "meshtastic/firmware",
           "files": [{"name": "firmware-rp2040-1.2.3.zip"}]}
    other = {**one, "files": [{"name": "firmware-rp2350-1.2.3.zip"}]}
    cases = [{"profile": "meshtastic", "listing": name, "key": name,
              "request": {"build": "meshtastic-pico-1.2.3"}} for name in ("one", "other")]
    (tmp_path / "cases.json").write_text(json.dumps(
        {"listings": {"one": one, "other": other}, "cases": cases}), encoding="utf-8")
    assert record.main(["--count", str(tmp_path)]) == 0
    counts = capsys.readouterr().out
    for way in (rules.WHOLE_NAME, rules.NOT_IN_THE_RELEASE):
        assert f"  1  {way!r}" in counts


@pytest.mark.parametrize("served, copies", [(rules.MEMBER_TWICE, 2), (rules.MEMBER_MISSING, 0)])
def test_the_list_names_the_digest_of_the_archive_served(served: str, copies: int) -> None:
    listing = record.listing_of(ROOT / "inputs", "pico")
    release = record._release_of("meshtastic", listing, served, "meshtastic-pico-1.2.3")
    body = release.answers[listing.files[0]["browser_download_url"]]
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert archive.namelist().count("firmware-pico-1.2.3.uf2") == copies
    answer = json.loads(release.answers[release.cfg["resolver_params"]["api_url"]])
    assert answer["assets"][0]["digest"] == "sha256:" + hashlib.sha256(body).hexdigest()


def test_count_rejects_an_unknown_job(small: Path, capsys) -> None:
    (small / "cases.json").write_text(json.dumps(
        {"cases": [{"profile": "custom", "request": {"job": "eraze"}}]}), encoding="utf-8")
    assert record.main(["--count", str(small)]) == 1
    assert "job can not be 'eraze'" in capsys.readouterr().out


def test_one_case_twice_is_not_recorded(small: Path) -> None:
    (small / "cases.json").write_text(json.dumps(
        {"cases": [{"profile": "marauder", "request": {"job": "erase"}}] * 2}), encoding="utf-8")
    with pytest.raises(ValueError, match="more than one case is called marauder/chip not read/era"):
        record.main([str(small)])
    assert not (small / "record.json").exists()


@pytest.mark.parametrize("case, words", [
    ({"request": {"job": "erase"}}, "erase: The case serves no address of 127.0.0.1."),
    ({"computer": {"network": "slow"}}, "slow: ValueError(\"network can not be 'slow'\")"),
], ids=["a stray", "a value the app does not have"])
def test_a_case_that_came_to_a_fault_ends_the_command_with_1(small: Path, monkeypatch, capsys,
                                                             case: dict, words: str) -> None:
    (small / "cases.json").write_text(json.dumps(
        {"cases": [{"profile": "marauder", **case}]}), encoding="utf-8")
    _as_the_board_is_read(monkeypatch, lambda _on_line: socket.getaddrinfo("127.0.0.1", 9))
    assert record.main([str(small)]) == 1
    assert words in capsys.readouterr().out
    assert not (small / "record.json").exists()


def test_a_dimension_with_one_value_ends_the_command_with_1(small: Path, monkeypatch,
                                                            capsys) -> None:
    monkeypatch.setitem(rules.DIMENSIONS, "platform", ("Windows",))
    assert record.main([str(small)]) == 1
    assert "One value only is declared for platform" in capsys.readouterr().out
    assert not (small / "record.json").exists()
