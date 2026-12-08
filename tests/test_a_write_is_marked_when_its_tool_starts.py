"""Each write is marked at the moment its tool is started.

``tests/test_every_tool_start_is_listed.py`` reads the source: it finds every start of a tool
and holds that the function named for a write calls the mark before the start, in the text.
These tests run each write. For each write the list names, the engine's own entry for it is
driven with the start of its tool stood in for, and the stand-in notes, as it is called, what
the work of its thread is: held on its port, marked as writing, and whether a cancel can stop
it. So a mark that is skipped, or whose refusal is not heard, fails here where the reading of
the text passes.

The stand-in is called in the place of the runner the list names for the write, and it notes
only a call made from the function the list names: the same runner answers the rest of the
work (a reading of the board, a copy into the work's folder) as the bench of each write has it.

No tool is started and no port is opened. The benches are those of the tests of a cancel, and
for a firmware of the list that of the flash of an app alone.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, NamedTuple

import pytest

from src.core import cyd_detect, flash_core, flash_engine, tool_process
from src.core.backends import rtl8720_backend, sd_backend
from src.core.flash_engine import EraseOutcome, FirmwareProfile, FlashEngine
from tests.test_an_image_written_to_a_drive_is_marked_as_writing import (
    Drive,
    a_card,
    write_an_image,
)
from tests.test_every_tool_start_is_listed import RUNNERS, STARTS, WRITES
from tests.test_flash_app_alone import DEFAULT_8MB, ESP32, Bench, build
from tests.test_flash_cancel import OTHERS, PORT, Esptool, empty_stores  # noqa: F401
from tests.test_flash_tool_ended import READ, kept_backup, kept_file, whole_image

ROOT = Path(__file__).resolve().parent.parent


class Seen(NamedTuple):
    """What the stand-in of a tool found as it was called."""

    held: bool
    writing: bool
    can_stop: bool


class Row(NamedTuple):
    """Each way builds an engine and a call to its entry point. cancelled holds the
    expected result if cancellation wins the race with the write mark.
    """

    can_stop: bool
    ways: dict[str, Callable]
    cancelled: tuple


#: What a flash, and a restore, answer when they were asked to stop before they wrote.
NOTHING_WRITTEN = ("Cancelled. Nothing was written.", False, "cancelled")


def what_it_said(answer) -> tuple:
    """The words of the engine's answer, whether it says the write began, and why the work
    stopped. An error the engine raised says only its words."""
    if isinstance(answer, Exception):
        return str(answer), None, ""
    began = answer.started if isinstance(answer, EraseOutcome) else answer.wrote
    return answer.message, began, answer.stopped


# -- the ways to each write -----------------------------------------------------------------------

def _reads_an_esp32(monkeypatch) -> FlashEngine:
    """An engine whose esptool reads the board as an ESP32 with 4 MB of flash."""
    return Esptool(monkeypatch, (READ, 0)).engine


def an_erase(monkeypatch, tmp_path):
    engine = _reads_an_esp32(monkeypatch)
    return engine, lambda: engine.erase_outcome(PORT)


def a_firmware_of_the_list(monkeypatch, tmp_path):
    bench = Bench(monkeypatch, tmp_path, ("esp32", 4), {"old_hardware": build(ESP32, 0x1000)},
                  DEFAULT_8MB)
    return bench.engine, lambda: bench.flash(variant="old_hardware")


def a_tool_write(backend: str):
    def way(monkeypatch, tmp_path):
        name, make = OTHERS[backend]
        make(tmp_path / name)
        monkeypatch.setattr(flash_engine.shutil, "which",
                            lambda program: f"C:/tools/{program}.exe")
        monkeypatch.setattr(flash_engine.qflipper_tool, "find_qflipper", lambda: SimpleNamespace(
            cli="C:/tools/qFlipper-cli.exe", gui=None))
        engine = FlashEngine()
        profile = FirmwareProfile(backend=backend, local_path=str(tmp_path / name))
        return engine, lambda: engine.flash_outcome(PORT, profile)

    return way


def a_restore(monkeypatch, tmp_path):
    kept_backup()
    engine = _reads_an_esp32(monkeypatch)
    return engine, lambda: engine.restore_outcome(PORT, "kept.bin")


def a_file_at_a_place(monkeypatch, tmp_path):
    engine, name = _reads_an_esp32(monkeypatch), kept_file(whole_image())
    return engine, lambda: engine.flash_file_outcome(PORT, name, place="0x0")


def the_cyd_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(cyd_detect, "_read_report", lambda port, secs: "")
    engine = FlashEngine()

    def detect():
        try:
            return engine.detect_cyd(PORT, read_secs=0)
        except RuntimeError as refused:
            return refused

    return engine, detect


def the_realtek_tool(monkeypatch, tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    for name in (*rtl8720_backend.AMBD_BUNDLE_FILES, rtl8720_backend.FLASH_LOADER_NAME):
        (bundle / name).write_bytes(b"\x5a" * 64)
    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool",
                        lambda tool=None: "C:/tools/amebad_image_tool.exe")
    engine = FlashEngine()
    profile = FirmwareProfile(backend="rtl8720", local_path=str(bundle))
    return engine, lambda: engine.flash_outcome(PORT, profile)


def a_copy_to_a_uf2_drive(monkeypatch, tmp_path):
    name, make = OTHERS["uf2"]
    make(tmp_path / name)
    drive = tmp_path / "a drive"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("Model: a board of the test\n", encoding="utf-8")
    engine = FlashEngine()
    profile = FirmwareProfile(backend="uf2", local_path=str(tmp_path / name),
                              raw={"uf2_target": str(drive)})
    return engine, lambda: engine.flash_outcome(PORT, profile)


def an_image_written_to_a_drive(system: str):
    def way(monkeypatch, tmp_path):
        Drive(monkeypatch, tmp_path, system, cards=[a_card(device=PORT)])
        engine, said = FlashEngine(), []

        def write():
            ok = write_an_image(engine, said, PORT)
            # The image writer reports success as a boolean and details as output lines.
            return SimpleNamespace(message=said[-1], wrote=ok, stopped="")

        return engine, write

    return way


ENGINE = "src/core/flash_engine.py"

#: Each write of kind WRITES in the list, by its file and place there.
ROWS = {
    ("src/core/flash_core.py", "erase"): Row(
        True, {"an erase": an_erase}, ("Cancelled. Nothing was erased.", False, "cancelled")),
    ("src/core/flash_core.py", "FirmwareProfile.flash_assets"): Row(
        True, {"a firmware of the list": a_firmware_of_the_list}, NOTHING_WRITTEN),
    (ENGINE, "FlashEngine._tool_writes"): Row(
        True, {backend: a_tool_write(backend) for backend in sorted(set(OTHERS) - {"uf2"})},
        NOTHING_WRITTEN),
    (ENGINE, "FlashEngine._restore_from_the_store"): Row(
        True, {"a restore": a_restore}, NOTHING_WRITTEN),
    (ENGINE, "FlashEngine._flash_a_file.as_it_is"): Row(
        True, {"a file of the person's own at a place": a_file_at_a_place}, NOTHING_WRITTEN),
    ("src/core/cyd_detect.py", "_flash_probe"): Row(
        True, {"the CYD probe": the_cyd_probe},
        ("Detection probe was cancelled before its write started.", None, "")),
    # Once marked, a cancel cannot cut it. Before its mark it is stopped as every write is.
    ("src/core/backends/rtl8720_backend.py", "flash_ambd"): Row(
        False, {"the Realtek tool": the_realtek_tool}, NOTHING_WRITTEN),
}
#: UF2 copies start no tool but still need a mark. Like Realtek writes, they cannot stop once
#: marked.
COPIES = {(ENGINE, "FlashEngine._flash_uf2"): Row(
    False, {"a copy": a_copy_to_a_uf2_drive}, NOTHING_WRITTEN)}
#: Drive images bypass the app's runners. The writer starts dd itself on Linux and macOS.
#: Cancellation is unsafe once marked.
SD_BACKEND = "src/core/backends/sd_backend.py"
COPIES[(SD_BACKEND, "write_image")] = Row(
    False, {f"an image on {system}": an_image_written_to_a_drive(system)
            for system in ("Linux", "Darwin")},
    ("Cancelled. Nothing was written.", False, ""))
#: What each write that starts no tool is done by.
DONE_BY = {(ENGINE, "FlashEngine._flash_uf2"): "shutil.copyfile",
           (SD_BACKEND, "write_image"): "sd_backend._write_dd"}

#: Each runner a write is started by: the module it is in, its name there, and what it answers
#: for a tool that ran and ended with 0.
RUNNER_AT = {
    "flash_core._run_stream": (flash_core, "_run_stream", lambda argv, on_line, *, result=False: (
        flash_core.StreamResult(0, True) if result else 0)),
    "tool_process.run": (tool_process, "run", lambda argv, on_line, **how: 0),
    "rtl8720_backend._run_stream": (rtl8720_backend, "_run_stream", lambda argv, on_line, limit: (
        rtl8720_backend.RunResult(0, True, limit))),
    "shutil.copyfile": (shutil, "copyfile", lambda source, target: target),
    "sd_backend._write_dd": (sd_backend, "_write_dd", lambda image, device, on_line, *how: 0),
}


def runner_of(file: str, place: str) -> str:
    if (file, place) in COPIES:
        return DONE_BY[(file, place)]
    (name,) = STARTS[file][place].calls
    return name if "." in name else f"{RUNNERS[file][0]}.{name}"


def stand_in(monkeypatch, engine: FlashEngine, file: str, place: str) -> list[Seen]:
    """Stand in for the tool of the write at *place* of *file*, and give what the stand-in
    sees each time it is called from there. A call from anywhere else goes to the runner that
    was there before."""
    module, name, ended = RUNNER_AT[runner_of(file, place)]
    before, seen = getattr(module, name), []

    def tool(*args, **kwargs):
        caller = sys._getframe(1).f_code
        if (Path(caller.co_filename).resolve() != ROOT / file
                or caller.co_qualname.replace(".<locals>", "") != place):
            return before(*args, **kwargs)
        work = getattr(engine._here, "work", None)
        seen.append(Seen(held=work is not None and engine._busy_ports.get(work.port) is work,
                         writing=work is not None and work.writing,
                         can_stop=work is not None and work.can_stop))
        return ended(*args, **kwargs)

    monkeypatch.setattr(module, name, tool)
    return seen


EACH_WAY = [(file, place, way) for (file, place), row in {**ROWS, **COPIES}.items()
            for way in row.ways]


def test_the_rows_are_the_writes_of_the_list():
    assert set(ROWS) == {(file, place) for file, places in STARTS.items()
                         for place, entry in places.items() if entry.kind == WRITES}
    assert not set(COPIES) & {(file, place) for file, places in STARTS.items()
                              for place in places}


@pytest.mark.parametrize("file, place, way", EACH_WAY, ids=[
    f"{place} by {way}" for _file, place, way in EACH_WAY])
def test_a_write_is_marked_when_its_tool_is_started(monkeypatch, tmp_path, file, place, way):
    row = {**ROWS, **COPIES}[(file, place)]
    engine, start = row.ways[way](monkeypatch, tmp_path)
    seen = stand_in(monkeypatch, engine, file, place)

    start()

    assert seen == [Seen(held=True, writing=True, can_stop=row.can_stop)]


@pytest.mark.parametrize("file, place, way", EACH_WAY, ids=[
    f"{place} by {way}" for _file, place, way in EACH_WAY])
def test_a_stop_asked_just_before_the_mark_starts_no_tool(monkeypatch, tmp_path, file, place,
                                                          way):
    """Cancellation just before the mark must prevent the tool from starting, even for
    writes that cannot stop once marked.
    """
    row = {**ROWS, **COPIES}[(file, place)]
    engine, start = row.ways[way](monkeypatch, tmp_path)
    seen = stand_in(monkeypatch, engine, file, place)
    mark, asked = engine._writing, []

    def asked_to_stop_first(stoppable=True):
        asked.append(engine.cancel(PORT))
        return mark(stoppable)

    monkeypatch.setattr(engine, "_writing", asked_to_stop_first)

    answer = start()

    assert asked == ["asked"]
    assert seen == [], "the tool was started"
    assert what_it_said(answer) == row.cancelled
