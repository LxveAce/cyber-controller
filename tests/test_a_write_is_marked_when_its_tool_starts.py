"""test_every_tool_start_is_listed.py checks source order. A skipped mark or an ignored
refusal can still pass that check. At each fake tool start, verify the thread's reservation,
write mark, cancellation policy and actual target. TOLD covers tools that discover their own
board and UF2 copies to a detected drive.

Only calls from the listed function count. Other calls use the test bench's runner.
CALLED_FROM tracks direct callers and requires a test path through each. It cannot see
getattr calls. No tool runs and no port opens.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, NamedTuple

import pytest

from src.core import cyd_detect, flash_backends, flash_core, flash_engine, tool_process
from src.core.backends import rtl8720_backend, sd_backend
from src.core.flash_engine import EraseOutcome, FirmwareProfile, FlashEngine
from tests.test_an_image_written_to_a_drive_is_marked_as_writing import (
    Drive,
    a_card,
    write_an_image,
)
from tests.test_every_tool_start_is_listed import (
    RUNNERS,
    STARTS,
    WRITES,
    Reference,
    callers_wrong,
    named_as,
    reached_by_nothing,
    references,
    sources_under,
)
from tests.test_flash_app_alone import C5, DEFAULT_8MB, ESP32, V8_BYTES, Bench, build
from tests.test_flash_cancel import OTHERS, PORT, WORK, Esptool
from tests.test_flash_cancel import empty_stores as empty_stores
from tests.test_flash_tool_ended import (
    READ,
    backup_sha,
    file_sha,
    kept_backup,
    kept_file,
    whole_image,
)

ROOT = Path(__file__).resolve().parent.parent


class Seen(NamedTuple):
    """What the stand-in of a tool found as it was called."""

    held: bool
    writing: bool
    can_stop: bool
    #: What the work holds: the port, or the name a flash with no port is held under.
    reserved: str | None
    #: Target from the tool arguments, or None for automatic discovery.
    told: str | None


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


# Exercise page requests with their work ID too. Tools that find their own board reserve the
# tool name when there is no port.

def _reads_an_esp32(monkeypatch) -> FlashEngine:
    """An engine whose esptool reads the board as an ESP32 with 4 MB of flash."""
    return Esptool(monkeypatch, (READ, 0)).engine


def an_erase(work_id: str = ""):
    def way(monkeypatch, tmp_path):
        engine = _reads_an_esp32(monkeypatch)
        return engine, lambda: engine.erase_outcome(PORT, work_id=work_id)

    return way


def a_firmware_of_the_list(work_id: str = ""):
    def way(monkeypatch, tmp_path):
        bench = Bench(monkeypatch, tmp_path, ("esp32", 4),
                      {"old_hardware": build(ESP32, 0x1000)}, DEFAULT_8MB)
        profile = FirmwareProfile.from_file(ROOT / "src" / "config" / "profiles" / "marauder.json")
        profile.variant = "old_hardware"
        return bench.engine, lambda: bench.engine.flash_outcome(PORT, profile, work_id=work_id)

    return way


def the_app_alone_of_a_firmware_of_the_list(monkeypatch, tmp_path):
    """The app goes into the slot the board's own table gives for one."""
    bench = Bench(monkeypatch, tmp_path, ("esp32c5", 8), {"v8": build(C5, V8_BYTES)},
                  DEFAULT_8MB)
    return bench.engine, lambda: bench.flash(flash_mode="app", variant="v8")


def a_firmware_of_a_file_here(monkeypatch, tmp_path):
    """A firmware whose profile names a file of this computer, written as the 'custom' profile
    writes one."""
    path = tmp_path / "mine.bin"
    path.write_bytes(whole_image())
    engine = _reads_an_esp32(monkeypatch)
    profile = FirmwareProfile(backend="esptool", local_path=str(path))
    return engine, lambda: engine.flash_outcome(PORT, profile)


def a_whole_image_of_the_persons_own(monkeypatch, tmp_path):
    engine, name = _reads_an_esp32(monkeypatch), kept_file(whole_image())
    return engine, lambda: engine.flash_file_outcome(PORT, name, sha256=file_sha())


def a_tool_write(backend: str, port: str = PORT, **raw):
    def way(monkeypatch, tmp_path):
        name, make = OTHERS[backend]
        make(tmp_path / name)
        monkeypatch.setattr(flash_engine.shutil, "which",
                            lambda program: f"C:/tools/{program}.exe")
        monkeypatch.setattr(flash_engine.qflipper_tool, "find_qflipper", lambda: SimpleNamespace(
            cli="C:/tools/qFlipper-cli.exe", gui=None))
        engine = FlashEngine()
        profile = FirmwareProfile(backend=backend, local_path=str(tmp_path / name), raw=raw)
        return engine, lambda: engine.flash_outcome(port, profile)

    return way


def a_restore(work_id: str = ""):
    def way(monkeypatch, tmp_path):
        kept_backup()
        engine = _reads_an_esp32(monkeypatch)
        return engine, lambda: engine.restore_outcome(PORT, "kept.bin", work_id=work_id,
                                                      sha256=backup_sha())

    return way


def a_file_at_a_place(work_id: str = ""):
    def way(monkeypatch, tmp_path):
        engine, name = _reads_an_esp32(monkeypatch), kept_file(whole_image())
        return engine, lambda: engine.flash_file_outcome(PORT, name, place="0x0",
                                                         work_id=work_id, sha256=file_sha())

    return way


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


def a_copy_to_a_uf2_drive(port: str = PORT):
    def way(monkeypatch, tmp_path):
        name, make = OTHERS["uf2"]
        make(tmp_path / name)
        drive = tmp_path / UF2_DRIVE
        drive.mkdir()
        (drive / "INFO_UF2.TXT").write_text("Model: a board of the test\n", encoding="utf-8")
        engine = FlashEngine()
        profile = FirmwareProfile(backend="uf2", local_path=str(tmp_path / name),
                                  raw={"uf2_target": str(drive)})
        return engine, lambda: engine.flash_outcome(port, profile)

    return way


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
CORE = "src/core/flash_core.py"
CYD = "src/core/cyd_detect.py"
REALTEK = "src/core/backends/rtl8720_backend.py"
WITH_THE_WORK_ID = "with the page's work id"

#: The ways a page asks with no port, by their tool, and the name their work is held under.
NO_PORT = {f"{backend}, with no port as the page asks": backend
           for backend in ("dfu", "hackrf_spiflash", "uf2")}
HELD_AS = {way: flash_backends.held_as(backend) for way, backend in NO_PORT.items()}
#: The folder of the test's own a UF2 copy finds its drive in.
UF2_DRIVE = "a drive"
#: USB tools discover the board themselves, so their commands name no port. A UF2 copy targets a
#: drive while the reservation covers the port or tool name.
TOLD = {"dfu": None, "hackrf_spiflash": None, "qflipper": None, "a copy": UF2_DRIVE,
        **{way: UF2_DRIVE if backend == "uf2" else None for way, backend in NO_PORT.items()}}


def told_as(way: str, reserved: str, tmp_path: Path) -> str | None:
    """What the tool of *way* is to be told to write: the board its work holds, *reserved*,
    unless ``TOLD`` says otherwise."""
    if way not in TOLD:
        return reserved
    return None if TOLD[way] is None else str(tmp_path / TOLD[way])

#: Each write of kind WRITES in the list, by its file and place there.
ROWS = {
    (CORE, "erase"): Row(
        True, {"an erase": an_erase(), f"an erase {WITH_THE_WORK_ID}": an_erase(WORK)},
        ("Cancelled. Nothing was erased.", False, "cancelled")),
    (CORE, "FirmwareProfile.flash_assets"): Row(True, {
        "a firmware of the list": a_firmware_of_the_list(),
        f"a firmware of the list {WITH_THE_WORK_ID}": a_firmware_of_the_list(WORK),
        "the app alone of a firmware of the list": the_app_alone_of_a_firmware_of_the_list,
        "a firmware of a file of this computer": a_firmware_of_a_file_here,
        "a whole image of the person's own": a_whole_image_of_the_persons_own,
    }, NOTHING_WRITTEN),
    (ENGINE, "FlashEngine._tool_writes"): Row(
        True, {**{backend: a_tool_write(backend) for backend in sorted(set(OTHERS) - {"uf2"})},
               **{way: a_tool_write(backend, "") for way, backend in NO_PORT.items()
                  if backend != "uf2"},
               # The older nrfutil is told the port in a command of its own shape.
               "nrf_dfu, by the older nrfutil": a_tool_write("nrf_dfu", nrf_dfu_tool="nrfutil")},
        NOTHING_WRITTEN),
    (ENGINE, "FlashEngine._restore_from_the_store"): Row(
        True, {"a restore": a_restore(), f"a restore {WITH_THE_WORK_ID}": a_restore(WORK)},
        NOTHING_WRITTEN),
    (ENGINE, "FlashEngine._flash_a_file.as_it_is"): Row(True, {
        "a file of the person's own at a place": a_file_at_a_place(),
        f"a file of the person's own at a place {WITH_THE_WORK_ID}": a_file_at_a_place(WORK),
    }, NOTHING_WRITTEN),
    (CYD, "_flash_probe"): Row(
        True, {"the CYD probe": the_cyd_probe},
        ("Detection probe was cancelled before its write started.", None, "")),
    # Once marked, a cancel cannot cut it. Before its mark it is stopped as every write is.
    (REALTEK, "flash_ambd"): Row(
        False, {"the Realtek tool": the_realtek_tool}, NOTHING_WRITTEN),
}
#: UF2 copies start no tool but still need a mark. Like Realtek writes, they cannot stop once
#: marked.
COPIES = {(ENGINE, "FlashEngine._flash_uf2"): Row(
    False, {"a copy": a_copy_to_a_uf2_drive(),
            **{way: a_copy_to_a_uf2_drive("") for way, backend in NO_PORT.items()
               if backend == "uf2"}},
    NOTHING_WRITTEN)}
#: Drive images bypass the app's runners. The writer opens the device itself on Linux and macOS.
#: Cancellation is unsafe once marked.
SD_BACKEND = "src/core/backends/sd_backend.py"
COPIES[(SD_BACKEND, "write_image")] = Row(
    False, {f"an image on {system}": an_image_written_to_a_drive(system)
            for system in ("Linux", "Darwin")},
    ("Cancelled. Nothing was written.", False, ""))
#: What each write that starts no tool is done by.
DONE_BY = {(ENGINE, "FlashEngine._flash_uf2"): "shutil.copyfile",
           (SD_BACKEND, "write_image"): "sd_backend._write_posix"}

#: Count references by caller, including functions passed as values. Follow callers back to the
#: engine where work is reserved and marked. Method lookup uses the first match by name.
CALLED_FROM = {
    (CORE, "erase"): {(ENGINE, "FlashEngine._erase_the_board"): 1},
    (CORE, "FirmwareProfile.flash_assets"): {
        (CORE, "Esp32DivProfile.flash_assets"): 1,
        (CORE, "CustomLocalProfile.flash_local"): 1,
        (CORE, "UnleashedProfile.flash_assets"): 1,
        (CORE, "GenericProfile.flash_assets"): 1,
        (CORE, "flash"): 1,
        (ENGINE, "FlashEngine._flash_esptool"): 1,
        (ENGINE, "FlashEngine._flash_esptool.write"): 1,
    },
    (CORE, "CustomLocalProfile.flash_local"): {
        (CORE, "GenericProfile.flash_local"): 1,
        (ENGINE, "FlashEngine._flash_esptool"): 1,
        (ENGINE, "FlashEngine._flash_a_file.write"): 1,
    },
    (ENGINE, "FlashEngine._tool_writes"): {
        (ENGINE, f"FlashEngine._flash_{backend}"): 1
        for backend in ("cc2538_bsl", "dfu", "hackrf_spiflash", "nrf_dfu", "qflipper")},
    (ENGINE, "FlashEngine._restore_from_the_store"): {(ENGINE, "FlashEngine.restore_outcome"): 1},
    (ENGINE, "FlashEngine._flash_a_file.as_it_is"): {(ENGINE, "FlashEngine._flash_a_file"): 1},
    (CYD, "_flash_probe"): {(CYD, "detect_cyd"): 1},
    (CYD, "detect_cyd"): {(ENGINE, "FlashEngine.detect_cyd"): 1},
    (REALTEK, "flash_ambd"): {(ENGINE, "FlashEngine._flash_rtl8720"): 1},
    (ENGINE, "FlashEngine._flash_uf2"): {(ENGINE, "FlashEngine.__init__"): 1},
    (SD_BACKEND, "write_image"): {
        (SD_BACKEND, "flash_sd"): 1,
        ("src/core/os_catalog.py", "write_prepared_image"): 1,
        ("src/core/tails.py", "flash_local_image"): 1,
    },
    (SD_BACKEND, "flash_sd"): {(ENGINE, "FlashEngine.flash_sd_image"): 1},
}
#: Places that call a write and that nothing of the app reaches: their class or their function is
#: named nowhere else. The older profile classes stay as the oracle of the profiles' tests.
REACHED_BY_NOTHING = {(CORE, "Esp32DivProfile.flash_assets"),
                      (CORE, "UnleashedProfile.flash_assets"), (CORE, "flash")}
#: Places that write a drive held by something other than the engine, so no work of the engine is
#: there to be marked.
ANOTHER_HOLDER = {
    ("src/core/os_catalog.py", "write_prepared_image"): (
        "The OS workspace's own jobs, its Qt tab and its command line write a drive through it."),
    ("src/core/tails.py", "flash_local_image"): "The command line writes a Tails drive with it.",
}
#: A place that hands a write on as a value, and the place where that value is called: the
#: engine's table of backends is read where a flash is handed to its backend.
HANDED_ON = {(ENGINE, "FlashEngine.__init__"): (ENGINE, "FlashEngine._do_flash")}

#: Each runner a write is started by: the module it is in, its name there, and what it answers
#: for a tool that ran and ended with 0.
RUNNER_AT = {
    "flash_core._run_stream": (flash_core, "_run_stream", lambda argv, on_line, *, result=False: (
        flash_core.StreamResult(0, True) if result else 0)),
    "tool_process.run": (tool_process, "run", lambda argv, on_line, **how: 0),
    "rtl8720_backend._run_stream": (rtl8720_backend, "_run_stream", lambda argv, on_line, limit: (
        rtl8720_backend.RunResult(0, True, limit))),
    "shutil.copyfile": (shutil, "copyfile", lambda source, target: target),
    "sd_backend._write_posix": (sd_backend, "_write_posix",
                                lambda image, device, on_line, *how, **more: 0),
}


def port_named(argv) -> str | None:
    """The port a tool's command names: the word after ``--port`` or ``-p``, as esptool,
    cc2538-bsl and nrfutil take it. None for a command that names none."""
    words = [str(word) for word in argv]
    for option in ("--port", "-p"):
        if option in words:
            return words[words.index(option) + 1]
    return None


#: How the board a write goes to is read out of what each runner is started with. The AmebaD
#: ImageTool is handed its bundle and then the port (``rtl8720_backend.flash_ambd``), a copy
#: goes into the drive's folder, and the image writer is handed the device.
TOLD_BY = {
    "flash_core._run_stream": lambda argv, on_line, **how: port_named(argv),
    "tool_process.run": lambda argv, on_line, **how: port_named(argv),
    "rtl8720_backend._run_stream": lambda argv, on_line, limit: str(argv[2]),
    "shutil.copyfile": lambda source, target: str(Path(target).parent),
    "sd_backend._write_posix": lambda image, device, *how, **more: device,
}


def runner_of(file: str, place: str) -> str:
    if (file, place) in COPIES:
        return DONE_BY[(file, place)]
    (name,) = STARTS[file][place].calls
    return name if "." in name else f"{RUNNERS[file][0]}.{name}"


def place_of(code) -> str:
    """Attribute lambdas and generators to the enclosing function, as the source check
    does.
    """
    return ".".join(part for part in code.co_qualname.split(".")
                    if not part.startswith("<")) or "<module>"


def the_way_here(frame) -> list[tuple[str, str, int]]:
    """Each function of the app a call came through, from *frame* out: its file, its place,
    and the line it was at."""
    way = []
    while frame is not None:
        path = Path(frame.f_code.co_filename).resolve()
        if path.is_relative_to(ROOT / "src"):
            way.append((path.relative_to(ROOT).as_posix(), place_of(frame.f_code),
                        frame.f_lineno))
        frame = frame.f_back
    return way


def stand_in(monkeypatch, engine: FlashEngine, file: str,
             place: str) -> tuple[list[Seen], list[list]]:
    """Record calls and their stacks only at the listed write site. Delegate all other
    calls to the existing runner.
    """
    runner = runner_of(file, place)
    module, name, ended = RUNNER_AT[runner]
    before, seen, ways = getattr(module, name), [], []

    def tool(*args, **kwargs):
        caller = sys._getframe(1)
        if (Path(caller.f_code.co_filename).resolve() != ROOT / file
                or place_of(caller.f_code) != place):
            return before(*args, **kwargs)
        work = getattr(engine._here, "work", None)
        seen.append(Seen(held=work is not None and engine._busy_ports.get(work.port) is work,
                         writing=work is not None and work.writing,
                         can_stop=work is not None and work.can_stop,
                         reserved=None if work is None else work.port,
                         told=TOLD_BY[runner](*args, **kwargs)))
        ways.append(the_way_here(caller))
        return ended(*args, **kwargs)

    monkeypatch.setattr(module, name, tool)
    return seen, ways


EACH_WAY = [(file, place, way) for (file, place), row in {**ROWS, **COPIES}.items()
            for way in row.ways]


def leading_to(sources: dict[str, str], write: tuple[str, str]) -> list[tuple[str, str]]:
    """The functions of ``CALLED_FROM`` whose calls lead to *write*: it, and each that calls
    one of them from outside the engine."""
    pinned = {named_as(sources, *function): function for function in CALLED_FROM}
    found, todo = [], [write]
    while todo:
        function = todo.pop()
        if function in found:
            continue
        found.append(function)
        todo += [pinned[named_as(sources, *caller)] for caller in CALLED_FROM[function]
                 if caller[0] != ENGINE and caller not in REACHED_BY_NOTHING
                 and caller not in ANOTHER_HOLDER]
    return found


def off_the_ways(found: list[Reference], ways: list[list]) -> list[Reference]:
    """Find untested references by call line. For a function passed as a value, check
    its enclosing site or the caller in HANDED_ON.
    """
    went = {step for way in ways for step in way}
    through = {(file, place) for file, place, _line in went}
    return [ref for ref in found
            if ((ref.file, ref.place, ref.line) not in went if ref.called
                else HANDED_ON.get((ref.file, ref.place), (ref.file, ref.place)) not in through)]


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
    seen, _ways = stand_in(monkeypatch, engine, file, place)
    reserved = HELD_AS.get(way, PORT)

    start()

    assert seen == [Seen(held=True, writing=True, can_stop=row.can_stop, reserved=reserved,
                         told=told_as(way, reserved, tmp_path))]


@pytest.mark.parametrize("file, place, way", EACH_WAY, ids=[
    f"{place} by {way}" for _file, place, way in EACH_WAY])
def test_a_stop_asked_just_before_the_mark_starts_no_tool(monkeypatch, tmp_path, file, place,
                                                          way):
    """Cancellation just before the mark must prevent the tool from starting, even for
    writes that cannot stop once marked.
    """
    row = {**ROWS, **COPIES}[(file, place)]
    engine, start = row.ways[way](monkeypatch, tmp_path)
    seen, _ways = stand_in(monkeypatch, engine, file, place)
    mark, asked = engine._writing, []

    def asked_to_stop_first(stoppable=True):
        asked.append(engine.cancel(HELD_AS.get(way, PORT)))
        return mark(stoppable)

    monkeypatch.setattr(engine, "_writing", asked_to_stop_first)

    answer = start()

    assert asked == ["asked"]
    assert seen == [], "the tool was started"
    assert what_it_said(answer) == row.cancelled


def test_every_place_that_calls_a_write_is_pinned():
    assert callers_wrong(sources_under(ROOT), CALLED_FROM) == []


def test_a_place_outside_the_engine_that_calls_a_write_has_its_own_callers_pinned():
    sources = sources_under(ROOT)
    pinned = {named_as(sources, *function) for function in CALLED_FROM}

    assert set(ROWS) | set(COPIES) <= set(CALLED_FROM)
    assert [caller for callers in CALLED_FROM.values() for caller in callers
            if caller[0] != ENGINE and caller not in REACHED_BY_NOTHING
            and caller not in ANOTHER_HOLDER and named_as(sources, *caller) not in pinned] == []
    assert [place for place in REACHED_BY_NOTHING
            if not reached_by_nothing(sources, *place)] == []


@pytest.mark.parametrize("file, place", sorted({**ROWS, **COPIES}),
                         ids=[place for _file, place in sorted({**ROWS, **COPIES})])
def test_every_place_that_calls_a_write_is_gone_through_by_one_of_its_ways(tmp_path, file,
                                                                            place):
    row, ways = {**ROWS, **COPIES}[(file, place)], []
    for number, way in enumerate(row.ways):
        with pytest.MonkeyPatch.context() as monkeypatch:
            folder = tmp_path / str(number)
            folder.mkdir()
            engine, start = row.ways[way](monkeypatch, folder)
            _seen, went = stand_in(monkeypatch, engine, file, place)
            start()
            ways += went
    sources = sources_under(ROOT)
    found = [ref for function in leading_to(sources, (file, place))
             for ref in references(sources, *function)
             if (ref.file, ref.place) not in REACHED_BY_NOTHING
             and (ref.file, ref.place) not in ANOTHER_HOLDER]

    assert found
    assert off_the_ways(found, ways) == []


def test_a_second_caller_of_a_write_beside_the_first_fails_by_its_name():
    """An erase asked with a work id goes to esptool's erase a second time, the port held and
    the work not marked: the reading names the place."""
    sources = sources_under(ROOT)
    first = "            lambda: self._erase_the_board(port, progress_callback, chip),\n"
    assert sources[ENGINE].count(first) == 1
    sources[ENGINE] = sources[ENGINE].replace(first, (
        "            lambda: (work_id and flash_core.erase(port, chip, print))\n"
        "            or self._erase_the_board(port, progress_callback, chip),\n"))

    assert callers_wrong(sources, CALLED_FROM) == [
        "src/core/flash_engine.py, in FlashEngine.erase_outcome: 1 call(s) of erase of "
        "src/core/flash_core.py, where the list of its callers holds 0. A write reached by a way "
        "that no test runs is not seen to be marked: give the place a way that runs it, and pin "
        "it."]
