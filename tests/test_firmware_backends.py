"""Each way to flash has one record, and the records say what the app says today. The lookups of a
program are stood in for, and no tool is started.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import re
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import get_args

import pytest

from src.core import flash_backends, flash_inventory, tool_process
from src.core.firmware import backend
from src.core.firmware import backends as package
from src.core.firmware.backend import (
    Backend,
    Commit,
    FromPackage,
    FromTool,
    NoOptions,
    Planned,
    Program,
    Stages,
    Verdict,
)
from src.core.firmware.backends import cc2538, dfu, esptool, nrfutil
from src.core.firmware.schema import FlashFreq, NotAProfile, read_record

RECORDS = backend.backends()
#: Today's second name for the drive image. No profile holds it.
SECOND_NAME = {"sd-image"}


def backends_read_again() -> Mapping[str, Backend]:
    return backend.backends.__wrapped__()


def test_the_backends_are_todays():
    assert set(RECORDS) == set(flash_backends.BACKENDS) - SECOND_NAME
    assert flash_backends.BACKENDS["sd-image"] is flash_backends.BACKENDS["sd"]


@pytest.mark.parametrize("name", RECORDS)
def test_a_record_says_what_todays_says(name):
    both = ("label", "tool", "takes", "offered", "port", "finds_board", "one_flash")
    today = flash_backends.BACKENDS[name]

    assert {field: getattr(RECORDS[name], field) for field in both} == {
        field: getattr(today, field) for field in both}


def test_a_record_holds_every_field_of_todays_but_the_programs_it_is_looked_up_by():
    today = {field.name for field in dataclasses.fields(flash_backends.Backend)}

    assert today - {field.name for field in dataclasses.fields(Backend)} == {"programs"}


def test_the_records_whose_program_nothing_finds_yet_are_known():
    assert {name for name, record in RECORDS.items() if record.find is None} == {
        "adb", "rtl8720"}


def test_a_backend_that_brings_all_it_needs_says_so():
    brought = {name for name, record in RECORDS.items() if record.find is backend.bundled}

    assert brought == {"esptool", "sd", "uf2"}
    assert {RECORDS[name].find(RECORDS[name].options()) for name in brought} == {
        Program(source="bundled")}


BY_PATH = sorted(name for name, record in flash_backends.BACKENDS.items() if record.programs)


@pytest.fixture
def on_the_path(monkeypatch):
    """Lets the PATH hold the programs of a set, and no other."""
    def hold(*there: str) -> None:
        monkeypatch.setattr(
            shutil, "which", lambda name, *_, **__: f"/tools/{name}" if name in there else None)
    return hold


def agrees(name: str, found: Program, first: str = "") -> None:
    path, source, _, missing = flash_inventory._selected(name, {"nrf_dfu_tool": first})

    assert found == Program((path,) if path else (), source, missing=missing)
    assert found.start == tuple(filter(None, [flash_backends.program_choice(name, first)[0]]))


@pytest.mark.parametrize("name", BY_PATH)
def test_a_program_is_found_as_today(name, on_the_path):
    find, options = RECORDS[name].find, RECORDS[name].options()
    programs = flash_backends.BACKENDS[name].programs

    for program in programs:
        on_the_path(program)
        assert find(options) == Program((f"/tools/{program}",), "PATH")
        agrees(name, find(options))
    on_the_path(*programs)
    assert find(options) == Program((f"/tools/{programs[0]}",), "PATH")
    agrees(name, find(options))
    on_the_path()
    assert find(options) == Program()
    agrees(name, find(options))


@pytest.mark.parametrize("there, start, source, missing", [
    (("adafruit-nrfutil", "nrfutil"), ("/tools/nrfutil",), "profile", ""),
    (("nrfutil",), ("/tools/nrfutil",), "profile", ""),
    (("adafruit-nrfutil",), ("/tools/adafruit-nrfutil",), "PATH", "nrfutil"),
    ((), (), "", "nrfutil"),
])
def test_the_tool_a_profile_names_is_looked_for_first(
        there, start, source, missing, on_the_path):
    on_the_path(*there)
    found = RECORDS["nrf_dfu"].find(nrfutil.Options(tool="nrfutil"))

    assert found == Program(start, source, missing=missing)
    agrees("nrf_dfu", found, "nrfutil")


def test_a_version_is_read_from_the_package_or_from_the_tool():
    from_tool = {name: record.version for name, record in RECORDS.items()
                 if isinstance(record.version, FromTool)}

    assert RECORDS["esptool"].version == FromPackage("esptool")
    assert set(from_tool) == {"qflipper", "nrf_dfu"}
    assert from_tool["qflipper"].forms == {"qflipper-cli": (("--version",),)}
    assert from_tool["nrf_dfu"].forms == {
        "adafruit-nrfutil": (("version",),),
        "nrfutil": (("--version",), ("version",)),
    }
    for version in from_tool.values():
        assert type(version) is FromTool
        with pytest.raises(TypeError):
            version.forms["other"] = (("--version",),)
    assert {name for name, record in RECORDS.items() if record.version is None} == (
        set(RECORDS) - {"esptool", "qflipper", "nrf_dfu"})


@pytest.mark.parametrize("line, expected", [
    ("qFlipper-cli 1.3.3", "1.3.3"), ("qFlipper version 1.3.3", "1.3.3"),
    ("qFlipper-cli 1.3.3-rc1", "unknown"), ("qFlipper-cli unknown", "unknown"),
    ("adafruit-nrfutil version 0.5.3.post16", "0.5.3.post16"),
    ("adafruit-nrfutil version 0.5.3.post", "unknown"),
    ("adafruit-nrfutil version 0.5.3.post16.dev1", "unknown"),
    ("adafruit-nrfutil version 0.5.3.post16+local", "unknown"),
    ("NRFUTIL v6.1.7", "6.1.7"), ("nrfutil 7.11.1 (abc 2024)", "7.11.1"),
    ("nrfutil 6.1", "6.1"), ("nrfutil 6.\u0661.7", "unknown"),
    ("nrfutil 7", "unknown"), ("nrfutil", "unknown"), ("python 3.12.4", "unknown"),
    ("nrfutil 6.1.7.2", "6.1.7.2"), ("nrfutil 6.1.7.2.1", "unknown"),
    ("mynrfutil 6.1.7", "unknown"), ("starting\nnrfutil version 6.1.7\ndone", "6.1.7"),
    ("", "unknown"),
])
def test_printed_version_must_be_complete(line, expected, monkeypatch):
    def run(command, heard, **_):
        for each in line.splitlines():
            heard(each)
        return 0
    monkeypatch.setattr(tool_process, "run", run)
    today = {"qflipper": flash_inventory._version("/tools/qflipper-cli", "qflipper")[0],
             "nrf_dfu": flash_inventory._version("/tools/nrfutil", "nrf_dfu")[0]}

    for name, version in today.items():
        match = re.search(RECORDS[name].version.pattern, line)
        assert (match.group(1) if match else "unknown") == version == expected


def test_nothing_that_a_later_step_fills_is_filled():
    fresh = Backend("x", "X")
    later = ("reads_board", "plan_flash", "plan_backup", "plan_restore", "plan_erase", "stages",
             "ended", "perform")

    for name, record in RECORDS.items():
        assert {field: getattr(record, field) for field in later} == {
            field: backend.by_exit_code if field == "ended" and name in {"qflipper", "dfu"}
            else getattr(fresh, field) for field in later}, name
    assert [getattr(fresh, field) for field in later] == [
        frozenset(), None, None, None, None, {}, None, None]


def test_a_backend_that_starts_a_tool_says_how_its_end_is_judged():
    """A default would tell a person of a write that nothing shows."""
    def plans(asked):
        raise AssertionError("nothing is planned here")

    for job in ("plan_flash", "plan_backup", "plan_restore", "plan_erase"):
        with pytest.raises(ValueError, match="x starts a tool"):
            Backend("x", "X", **{job: plans})
        assert Backend("x", "X", ended=backend.by_exit_code, **{job: plans}).ended
        assert Backend("x", "X", perform=plans, **{job: plans}).ended is None


def test_a_commit_is_never_taken_for_true_or_false():
    for commit in Commit:
        with pytest.raises(TypeError):
            if commit:
                pass
        with pytest.raises(TypeError):
            not commit
    assert [commit.value for commit in Commit] == ["not begun", "begun", "not told"]


@pytest.mark.parametrize("code, good", [(0, True), (1, False), (2, False), (-9, False)])
def test_a_code_is_all_that_an_ending_is_judged_by(code, good):
    assert backend.by_exit_code(SimpleNamespace(code=code, said=("done",))) == Verdict(ok=good)


def test_a_frequency_by_chip_is_one_that_esptool_takes():
    every = {f"chip{at}": freq for at, freq in enumerate(get_args(FlashFreq))}
    options = read_record(esptool.Options, {"freq_by_chip": every},
                          file=Path("x.json"), key="flash")
    assert options.freq_by_chip == every
    with pytest.raises(NotAProfile) as caught:
        read_record(esptool.Options, {"freq_by_chip": {"esp32": "fast"}},
                    file=Path("x.json"), key="flash")
    assert caught.value.key == "flash.freq_by_chip.esp32"


def test_a_transport_is_one_that_the_nordic_tool_takes():
    with pytest.raises(NotAProfile) as caught:
        read_record(nrfutil.Options, {"transport": "usb"}, file=Path("x.json"), key="flash")
    assert (caught.value.key, caught.value.problem) == (
        "flash.transport", 'has to be one of: "serial", "ble"')


def test_what_a_backend_answers_with_cannot_be_changed():
    for made in (Stages(), NoOptions(), Program(), FromPackage("x"), FromTool({}, "x"),
                 Planned((), None), Verdict(True), Backend("x", "X"),
                 *(record.options() for record in RECORDS.values())):
        assert type(made).__dataclass_params__.frozen, made
        assert not hasattr(made, "__dict__"), made
    with pytest.raises(TypeError):
        RECORDS["x"] = Backend("x", "X")
    with pytest.raises(TypeError):
        backend.options_of()["x"] = NoOptions
    with pytest.raises(TypeError):
        Backend("x", "X").stages["1.0"] = Stages()


def test_the_options_of_every_backend_are_given_by_its_name():
    options_of = backend.options_of()

    assert dict(options_of) == {name: record.options for name, record in RECORDS.items()}
    assert {name for name, shape in options_of.items() if shape is NoOptions} == {
        "qflipper", "adb", "sd", "rtl8720", "hackrf_spiflash", "uf2"}


@pytest.mark.parametrize("name, options", [
    ("esptool", {"mode": "app", "freq_by_chip": {"esp32": "40m"}}),
    ("cc2538_bsl", {"bsl_trigger": "catnip_rp2040_bridge"}),
    ("dfu", {"alt": 1, "device": "0483:df11"}),
    ("nrf_dfu", {"tool": "nrfutil", "transport": "ble", "baud": 1000000, "flow_control": 0,
                 "package": {"hw_version": 51, "sd_req": "0xB6"}}),
])
def test_the_options_of_a_backend_are_read_as_any_record(name, options):
    shape = backend.options_of()[name]
    read = read_record(shape, options, file=Path("x.json"), key="flash")

    assert set(options) == {field.name for field in dataclasses.fields(shape)}
    for field in dataclasses.fields(shape):
        assert getattr(read, field.name) != getattr(shape(), field.name), field.name
    with pytest.raises(NotAProfile) as caught:
        read_record(shape, {**options, "speed": 1}, file=Path("x.json"), key="flash")
    assert caught.value.key == "flash.speed"


@pytest.mark.parametrize("shape, today", [
    (esptool.Options, {"mode": "full", "freq_by_chip": {}}),
    (cc2538.Options, {"bsl_trigger": "sonoff-usb"}),
    (dfu.Options, {"alt": 0, "device": ""}),
    (nrfutil.Options, {"tool": "", "transport": "serial", "baud": 115200, "flow_control": None,
                       "package": None}),
    (nrfutil.Package, {"hw_version": 52, "sd_req": "0x00"}),
])
def test_an_option_that_is_left_out_is_what_a_flash_takes_without_it_today(shape, today):
    assert {field.name: getattr(shape(), field.name)
            for field in dataclasses.fields(shape)} == today
    assert read_record(shape, today, file=Path("x.json"), key="flash") == shape()


def test_a_profile_can_name_each_program_that_is_looked_for():
    for tool in flash_backends.BACKENDS["nrf_dfu"].programs:
        read = read_record(nrfutil.Options, {"tool": tool}, file=Path("x.json"), key="flash")
        assert read == nrfutil.Options(tool=tool)


def test_no_flow_control_is_not_the_same_as_none_said():
    said = read_record(nrfutil.Options, {"flow_control": 0}, file=Path("x.json"), key="flash")

    assert nrfutil.Options().flow_control is None
    assert (said.flow_control, type(said.flow_control)) == (0, int)


A_RECORD = "from src.core.firmware.backend import Backend\nBACKEND = Backend('{}', 'Made up')\n"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A copy of the folder of the backends, which the package then looks in."""
    copied = tmp_path / "backends"
    shutil.copytree(Path(inspect.getfile(package)).parent, copied,
                    ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(package, "__path__", [str(copied)])
    return copied


def module_of(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"made_up.{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_folder_as_it_is_holds_the_listed_modules(folder):
    assert backends_read_again() == RECORDS
    assert len(package.BACKENDS) == 10


def test_a_module_that_is_not_listed_is_named(folder):
    (folder / "smoke_signal.py").write_text(A_RECORD.format("smoke"), encoding="utf-8")

    with pytest.raises(RuntimeError, match="smoke_signal"):
        backends_read_again()


def test_the_packaged_app_does_not_look_in_the_folder(folder, monkeypatch):
    (folder / "smoke_signal.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert backends_read_again() == RECORDS


@pytest.mark.parametrize("text", ["", "BACKEND = None\n", "BACKEND = 'smoke'\n"])
def test_a_module_with_no_record_is_named(folder, monkeypatch, text):
    path = folder / "smoke_signal.py"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(package, "BACKENDS", (*package.BACKENDS, module_of(path)))

    with pytest.raises(RuntimeError, match="smoke_signal has no BACKEND"):
        backends_read_again()


def test_two_backends_of_one_name_are_an_error(folder, monkeypatch):
    path = folder / "second_dfu.py"
    path.write_text(A_RECORD.format("dfu"), encoding="utf-8")
    monkeypatch.setattr(package, "BACKENDS", (*package.BACKENDS, module_of(path)))

    with pytest.raises(RuntimeError, match="second_dfu.*name dfu"):
        backends_read_again()


def test_the_backends_are_read_once():
    assert backend.backends() is RECORDS
