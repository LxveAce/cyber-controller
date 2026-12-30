"""Firmware previews against the USB DFU, Flipper and Android flash records."""
from __future__ import annotations

import builtins
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.request
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
import serial

from src.core import firmware_file, flash_badges, flash_inventory, qflipper_tool
from src.core.firmware.backend import Asked, NoOptions, Planned, Program, Verdict, by_exit_code
from src.core.firmware.backends import adb, dfu, qflipper
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import (
    Build,
    Expect,
    File,
    FileRef,
    Known,
    Plan,
    Release,
    RunTool,
    dry_run,
    resolve,
)
from src.core.firmware.registry import Registry
from src.core.firmware.request import Confirm, Firmware, OnPort, ask
from src.core.firmware.schema import How, NotAProfile, PinnedRelease
from src.core.firmware.toolrun import Ended
from tests.golden.flash import cases as rules
from tests.golden.flash import record
from tests.test_firmware_conclude import loaded_by
from tests.test_plan_equals_record import FLASH, _recorded, _starts, _unlike
from tests.test_unnamedboard import _profile

DFU = FLASH / "tools" / "dfu"
PINNED = "golden/flash/tools/dfu/pinned-dfu.json"
FLIPPER = "flipper_momentum"
FETCH = "CC_QFLIPPER_AUTOFETCH"
PENDING = "A flash fetches it first, as CC_QFLIPPER_AUTOFETCH asks. A preview fetches nothing."
GET = "Get qFlipper, on the Flipper Zero card of the Dashboard, fetches it."
YES = frozenset({Confirm.UNPROVEN_TOOL})


def _unexpected(*args, **kwargs):
    raise AssertionError("The preview tried to open something or start a program.")


@pytest.fixture(autouse=True)
def no_fetch_or_start(monkeypatch):
    monkeypatch.setattr(qflipper_tool, "provision_qflipper", _unexpected)
    monkeypatch.setattr(subprocess, "run", _unexpected)
    monkeypatch.setattr(subprocess, "Popen", _unexpected)
    monkeypatch.setattr(urllib.request, "urlopen", _unexpected)
    monkeypatch.setattr(urllib.request, "urlretrieve", _unexpected)


def _request(profile, build="", *, consent=frozenset(), **options):
    return ask(Firmware(profile.id, build, **options), OnPort(record.PORT),
               work_id="w1", consent=consent)


def _known(profile, program, release=None):
    return Known(Registry({profile.id: profile}, ()), release=release,
                 programs={profile.flash.with_: program})


def _preview(request, known):
    return dry_run(request, known.registry, release=known.release, programs=known.programs)


def test_flipper_member():
    profile = _profile(FLIPPER)
    program = Program(("x",), "PATH")
    build = Build("package.tgz", "stm32wb55", url="release/package.tgz", size=123, digest="d")
    known = _known(profile, program, Release((build,)))
    request = _request(profile)
    answer = resolve(request, known)
    assert isinstance(answer, Plan), answer
    assert answer.files == (FileRef(
        "firmware", Expect(firmware_file.DFUSE, build.chip), "firmware.dfu", build.url,
        member="firmware.dfu", size=123, digest="d"),)
    assert answer.write == RunTool(program, ("-d", "1", "firmware", File("firmware")),
                                   "writes board")
    assert [*answer.write.argv[:-1], "y"] == qflipper_tool.build_firmware_argv("x", "y")[1:]
    digest = _preview(request, known)["digest"]
    assert digest == _preview(request, known)["digest"] == answer.digest()


def test_dfu_options():
    profile = _profile(PINNED)
    program = Program(("dfu-util",), "PATH")
    release = Release((Build("sample.dfu", "usb"),))
    known = _known(profile, program, release)
    question = resolve(_request(profile), known)
    assert question.ask is Confirm.UNPROVEN_TOOL, question
    request = _request(profile, consent=YES)
    digests = set()
    for options, words in (
            (dfu.Options(), ("-a", "0")),
            (dfu.Options(2), ("-a", "2")),
            (dfu.Options(2, "1234:5678"), ("-a", "2", "-d", "1234:5678"))):
        changed = replace(profile, flash=How("dfu", options))
        facts = _known(changed, program, release)
        plan = resolve(request, facts)
        assert isinstance(plan, Plan), plan
        assert plan.write == RunTool(program, (*words, "-D", File("firmware"), "-R"),
                                     "writes board")
        digest = _preview(request, facts)["digest"]
        assert digest == _preview(request, facts)["digest"] == plan.digest()
        digests.add(digest)
    assert len(digests) == 3


def test_rayhunter_names_the_card_before_any_question():
    profile = _profile("rayhunter")
    answer = resolve(_request(profile), Known(Registry({profile.id: profile}, ())))
    assert isinstance(answer, Refused) and answer.why == "own flow", answer
    assert answer.ask is None and "Orbic card" in answer.reason


@pytest.mark.parametrize("name", [PINNED, FLIPPER])
def test_no_tool_before_any_question(name):
    profile = _profile(name)
    answer = resolve(_request(profile), _known(profile, Program()))
    assert isinstance(answer, Refused) and answer.why == "no tool", answer
    assert answer.ask is None
    if name == FLIPPER:
        assert answer.reason.endswith(GET)


@pytest.mark.parametrize("module,name", [(qflipper, FLIPPER), (dfu, PINNED)])
def test_erase(module, name):
    profile = _profile(name)
    asked = Asked(Firmware(profile.id, erase_first=True), profile.flash.options, Program(),
                  "chip", None, None, "", True, None, None)
    for program in (Program(), Program(("cli",))):
        assert module.plan_flash(replace(asked, program=program)) == Refused(
            f"Nothing was written. {module.BACKEND.label} erases nothing first. "
            "Leave the erase out.",
            "mode", chip="chip")


@pytest.mark.parametrize("module,name", [(qflipper, FLIPPER), (dfu, PINNED)])
def test_without_a_release_address(module, name):
    profile = _profile(name)
    asked = Asked(Firmware(profile.id), profile.flash.options, Program(("cli",)),
                  "chip", None, None, "", False, None, None)
    assert module.plan_flash(asked) == Planned((), None)
    pin = "a" * 64
    plan = module.plan_flash(replace(asked, build=Build("firmware.dfu", pin=pin)))
    member = "firmware.dfu" if name == FLIPPER else ""
    assert plan.files == (FileRef("firmware", Expect(firmware_file.DFUSE, "chip", pin),
                                  "firmware.dfu", member=member),)


def test_own_flow():
    assert flash_badges.OWN_FLOW is adb.OWN_FLOW


@pytest.mark.parametrize("backend", [qflipper.BACKEND, dfu.BACKEND], ids=lambda b: b.name)
def test_only_the_exit_code_counts(backend):
    assert backend.ended is by_exit_code
    for code in (0, 1):
        for lines in ((), ("Failed",), ("Written and verified",)):
            assert backend.ended(Ended(code, lines)) == Verdict(ok=code == 0)


def _computer(patch, root, computer):
    for key in ("CC_QFLIPPER", FETCH):
        patch.delenv(key, raising=False)
    patch.setenv("CC_QFLIPPER_DIR", str(root / "CC_QFLIPPER_DIR"))
    for key, value in computer.switches:
        if key == FETCH:
            patch.setenv(key, value)
        else:
            path = root / key / value
            path.parent.mkdir(parents=True)
            path.touch()
            if key == "CC_QFLIPPER":
                patch.setenv(key, str(path))
    paths = {name: str(root / "path" / name) for name in computer.programs}
    patch.setattr(shutil, "which", paths.get)
    patch.setattr(qflipper_tool, "_STD_INSTALL_DIRS", ())


@pytest.mark.parametrize("switch", [None, "0", "1", "YES", "True"])
@pytest.mark.parametrize("gui", [False, True])
@pytest.mark.parametrize("cli", [False, True])
def test_find(monkeypatch, tmp_path, switch, gui, cli):
    switches = ((FETCH, switch),) if switch else ()
    if gui:
        switches += (("CC_QFLIPPER", "qFlipper.exe"),)
    programs = ("qFlipper-cli",) if cli else ()
    _computer(monkeypatch, tmp_path, rules.Computer(programs, switches))
    found = qflipper.BACKEND.find(NoOptions())
    if cli:
        path, source, _, _ = flash_inventory._selected("qflipper", {})
        assert found == Program((path,), source) == Program(
            (str(tmp_path / "path" / "qFlipper-cli"),), "PATH")
    elif switch in ("1", "YES", "True"):
        assert found == Program(next_step=PENDING)
    elif gui:
        path = tmp_path / "CC_QFLIPPER" / "qFlipper.exe"
        assert found == Program(next_step=(
            f"The qFlipper app is at {path}: open it and use Install from file on the package, "
            "for a full install with its resources."))
    else:
        assert found == Program(next_step=GET)


def _release(case, profile):
    if case.request.file or not (case.listing or isinstance(profile.source, PinnedRelease)):
        return None
    pins = ({asset.name: asset.sha256 for asset in profile.source.assets}
            if isinstance(profile.source, PinnedRelease) else {})
    listing = record.listing_of(DFU, case.listing)
    return Release(tuple(
        Build(row["name"], row["chip"], label=row.get("label", ""), url=row["url"],
              release=listing.tag, member=row.get("zip_member", ""), pin=pins.get(row["name"]),
              size=row.get("size"), digest=row.get("digest", ""))
        for row in record._release_of(case.profile, listing)._resolved()))


def _handed(answer, root):
    if isinstance(answer, Refused):
        message = answer.reason.replace(str(root), "<computer>/programs").replace("\\", "/")
        return {"starts": [], "files": [], "refused": {
            "message": message, "choose_from": [b.name for b in answer.choose_from],
            "try_mode": answer.try_mode}}
    told = answer.describe()
    starts = _starts(told)
    for start in starts:
        start["program"] = [f"<{word}>" for word in start["program"]]
    return {"starts": starts, "files": [
        {"place": "", "role": file["role"], "name": file["name"], "source": file["url"],
         "pin": file["expect"]["sha256"] or ""} for file in told["files"]], "refused": None}


def _later(case):
    computer = case.computer
    if computer.network != "asked":
        if case.profile == FLIPPER:
            return "GitHub could not be reached"
        if computer.network == "nothing kept" or computer.served == rules.KEPT_ALTERED:
            return "sample[.]dfu could not be downloaded"
    if computer.served == "the app altered":
        return "Its SHA-256 differs"
    if computer.served == "an empty file":
        return "is empty or cannot be read"
    return ""


def _compare(case, old, root, monkeypatch, differences):
    if record._profile(case.profile)["backend"] in {"sd", "sd-image"}:
        return "SD"
    if case.profile.endswith("/unresolved-dfu.json"):
        assert case.request.file
        with pytest.raises(NotAProfile, match="sha256: is missing"):
            _profile(case.profile)
        return "own file"

    profile = _profile(case.profile)
    name = profile.flash.with_
    request = _request(profile, case.request.build.strip(), erase_first=case.request.erase_first,
                       pre_backup=case.request.backup_first, consent=YES if name == "dfu" else ())
    backend = {"dfu": dfu, "qflipper": qflipper, "adb": adb}[name].BACKEND
    with monkeypatch.context() as patch:
        _computer(patch, root, case.computer)
        program = backend.find(profile.flash.options) if backend.find else Program()
        if name == "qflipper":
            cli, source, _, _ = flash_inventory._selected(name, {})
            if cli:
                assert program == Program((cli,), source)
            else:
                assert not program.start
    known = _known(profile, program, _release(case, profile))
    answer = resolve(request, known)
    switch = dict(case.computer.switches).get(FETCH, "").lower()
    fetching = switch in ("1", "true", "yes") and not program.start
    if fetching:
        assert program == Program(next_step=PENDING)
        assert answer.why == "no tool" and answer.reason.endswith(PENDING)
        # The version check belongs to the download, before the tool is available to a plan.
        if case.computer.network == "asked":
            assert old["starts"].pop(0) == {
                "program": ["<qFlipper-cli.exe>"], "args": ["--version"], "touches": "computer"}
        installed = Program(("qFlipper-cli.exe",), "provisioned")
        answer = resolve(request, replace(known, programs={name: installed}))

    if case.request.file:
        assert isinstance(answer, Refused), case.key
        if answer.why in {"no file", "no release"}:
            # Firmware has no field for the file supplied to the old path.
            return ("fetched" if fetching and case.request.file == "flipper-package.tgz"
                    else "own file")
        assert answer.why in {"no tool", "no backup", "mode"}, case.key

    if pattern := _later(case):
        assert old["refused"] and re.search(pattern, old["refused"]["message"]), case.key
        assert isinstance(answer, Plan), (case.key, answer)
        build, = (b for b in known.release.builds
                  if not request.job.build or b.name == request.job.build)
        member = "firmware.dfu" if name == "qflipper" else build.member
        filename = {"second.zip": "second_second.dfu", "momentum-update.tgz": "firmware.dfu"}
        assert answer.files == (FileRef(
            "firmware", Expect(firmware_file.DFUSE, build.chip, build.pin),
            filename.get(build.name, build.name), build.url, member=member,
            size=build.size, digest=build.digest),), case.key
        return "later"

    changes = list(_unlike(old, _handed(answer, root)))
    if changes:
        differences.extend((case.key, *change) for change in changes)
        return "intended"
    return "fetched" if fetching else "equal"


def test_all_recorded_cases(tmp_path, monkeypatch):
    cases = record.cases_of(DFU)
    stored = record.read(DFU)[1]
    assert len(cases) == len(stored) == 80
    assert {case.key for case in cases} == stored.keys()
    assert Counter(record._profile(c.profile)["backend"] for c in cases) == {
        "qflipper": 47, "dfu": 25, "adb": 3, "sd": 4, "sd-image": 1}
    assert Counter(bool(row.refused) for row in stored.values()) == {False: 27, True: 53}
    assert Counter(record._profile(c.profile)["backend"] for c in cases if c.request.file) == {
        "qflipper": 25, "dfu": 7}
    assert sum(start.args == ("--version",) for row in stored.values()
               for start in row.starts) == 5
    differences = []
    counts = Counter(_compare(case, _recorded(stored[case.key]), tmp_path / str(i),
                              monkeypatch, differences) for i, case in enumerate(cases))
    intended = json.loads((FLASH / "intended" / "dfuplans.json").read_text(encoding="utf-8"))
    for row in intended:
        assert set(row) == {"case", "field", "old", "new", "reason"}
        assert row["reason"].strip() and row["old"] != row["new"]
    assert differences == [(d["case"], d["field"], d["old"], d["new"]) for d in intended]
    assert counts == {"equal": 35, "later": 14, "fetched": 4, "intended": 5,
                      "SD": 5, "own file": 17}


@pytest.mark.parametrize("name", [PINNED, FLIPPER, "rayhunter"])
def test_dry_run_opens_nothing(monkeypatch, name):
    profile = _profile(name)
    request = _request(profile, consent=YES if name == PINNED else ())
    known = _known(profile, Program(("cli",)), Release((Build("one", "usb"),)))
    with monkeypatch.context() as patch:
        for owner, names in {
                builtins: ("open",), io: ("open", "open_code"),
                os: ("open", "stat", "listdir", "scandir", "system", "startfile", "popen"),
                socket: ("socket", "create_connection", "getaddrinfo"),
                serial: ("Serial",), qflipper_tool: ("find_qflipper",)}.items():
            for attr in names:
                patch.setattr(owner, attr, _unexpected, raising=False)
        result = _preview(request, known)
    if name == "rayhunter":
        assert result["refused"] and result["why"] == "own flow"
    else:
        assert result["write"]["touches"] == "writes board"


FIRST_PLAN = """
import json, subprocess, sys, urllib.request
from pathlib import Path
from src.core import qflipper_tool
from src.core.firmware import backend, plan, registry
from src.core.firmware.request import Confirm, Firmware, OnPort, ask

def unexpected(*args, **kwargs):
    raise AssertionError("The preview tried to fetch or start a program.")

qflipper_tool.provision_qflipper = subprocess.run = subprocess.Popen = unexpected
urllib.request.urlopen = urllib.request.urlretrieve = unexpected
name = sys.argv[1]
folder = "tests/golden/flash/tools/dfu" if name == "pinned_dfu" else "src/config/profiles"
firmwares = registry.load(Path(folder))
programs = {name: backend.Program(("cli",)) for name in ("qflipper", "dfu")}
release = plan.Release((plan.Build("one", "usb"),))
seen = []
watch = True
backend.backends.cache_clear()
sys.addaudithook(lambda event, args: watch and seen.append(event))
request = ask(Firmware(name), OnPort("PORTX"), work_id="w1",
              consent=(Confirm.UNPROVEN_TOOL,) if name == "pinned_dfu" else ())
told = plan.dry_run(request, firmwares, programs=programs, release=release)
watch = False
if name == "rayhunter":
    assert told["why"] == "own flow", told
else:
    assert not told["refused"], told
looked = ("open", "import", "os.", "socket.", "subprocess.", "winreg.", "ctypes.", "glob.")
print(json.dumps([event for event in seen if event.startswith(looked)]))
"""


@pytest.fixture(scope="module", params=["pinned_dfu", FLIPPER, "rayhunter"])
def first_plan(request):
    return subprocess.run([sys.executable, "-c", FIRST_PLAN, request.param],
                          cwd=Path(__file__).parents[1], capture_output=True,
                          text=True, timeout=120)


def test_first_plan_opens_nothing(first_plan):
    assert first_plan.returncode == 0, first_plan.stderr
    assert json.loads(first_plan.stdout) == []


@pytest.fixture(scope="module", params=[adb, dfu, qflipper])
def imported(request):
    return loaded_by(request.param.__name__)


def test_imports_no_engine(imported):
    assert "src.core.flash_engine" not in imported
