"""Work on a board that a person asks to stop.

The engine holds the work on each port with what a cancel needs of it: its kind, the id its
route gave it, when it began, whether a tool has the board to write, and whether it was asked
to stop. The runner of the work's tools finds that on its own thread.

esptool is stood in for, and with it the board, as in ``tests/test_flash_tool_ended.py``. No
esptool is started and no port is opened, and the stores are those of the suite's throwaway
home.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import conftest
import psutil
import pytest

from src.core import (
    backup,
    downloads,
    firmware_files,
    flash_backends,
    flash_core,
    flash_engine,
    tool_process,
)
from src.core.flash_engine import (
    BackupOutcome,
    EraseOutcome,
    FirmwareProfile,
    FlashEngine,
    FlashOutcome,
    FlashStatus,
    RestoreOutcome,
)
from tests.esp_image_vectors import esp_image_bytes
from tests.github_stand_in import serve
from tests.test_flash_app_alone import ESP32, MIN_SPIFFS, Bench, build
from tests.test_flash_tool_ended import (
    BEFORE_THE_WRITE,
    CHIP,
    CUT,
    ERASE_BEGUN,
    ERASING_4,
    ERASING_5,
    READ,
    RECORDS,
    RESET,
    ROM_ERASES,
    SILENT,
    WORKS,
    WRITING_4,
    WRITING_5,
    kept_backup,
    kept_file,
    whole_image,
)
from tests.test_flash_tool_ended import Esptool as SilentEsptool
from tests.tool_file_vectors import (
    INTEL_HEX,
    dfuse_file,
    flipper_package,
    nrf_package,
    uf2_file,
)

PORT = "PORT-OF-A-TEST"
#: The id a route gave the work.
WORK = "0a1b2c3d"


@pytest.fixture(autouse=True)
def empty_stores():
    for folder in (backup.folder(), firmware_files.folder()):
        assert Path(conftest.TEST_HOME).resolve() in Path(folder).resolve().parents, folder
        shutil.rmtree(folder)


#: Each piece of work on a board, started with the id its route gave it, by its kind.
STARTS = {
    "flash": lambda engine: engine.flash_outcome(
        PORT, FirmwareProfile(local_path=firmware_files.path_of(kept_file(whole_image()))),
        work_id=WORK),
    "board": lambda engine: engine.board(PORT, work_id=WORK),
    "backup": lambda engine: engine.backup_outcome(PORT, work_id=WORK),
    "restore": lambda engine: engine.restore_outcome(PORT, "kept.bin", work_id=WORK),
    "erase": lambda engine: engine.erase_outcome(PORT, work_id=WORK),
    "flash-file": lambda engine: engine.flash_file_outcome(PORT, kept_file(whole_image()),
                                                           work_id=WORK),
}


# -- the work on a port -------------------------------------------------------------------------

@pytest.mark.parametrize("kind", sorted(STARTS))
def test_the_work_on_a_port_is_held_with_its_kind_its_id_and_when_it_began(monkeypatch, kind):
    """The engine knew that a port was busy and nothing more, and no id reached it."""
    kept_backup()
    engine = FlashEngine()
    seen = []

    def read_board(port, on_line):
        work = engine._busy_ports[port]
        seen.append((work.kind, work.id, work.since, work.writing, work.stop.is_set()))
        return flash_core.Board(None, None, flash_core.NO_ANSWER)

    monkeypatch.setattr(flash_core, "read_board", read_board)
    before = time.time()

    STARTS[kind](engine)

    [(held_as, its_id, since, writing, asked)] = seen
    assert (held_as, its_id, writing, asked) == (kind, WORK, False, False)
    assert before <= since <= time.time()
    assert engine.active_ports() == [] and not engine.is_port_busy(PORT)


def test_the_runner_finds_the_work_of_its_own_thread(monkeypatch):
    """The runner learns that the work it runs a tool for was asked to stop with no argument
    of its own: every stand-in of the runner takes two."""
    engine = FlashEngine()
    seen = []

    def read_board(port, on_line):
        seen.append(tool_process.stop_asked())
        engine._busy_ports[port].stop.set()
        seen.append(tool_process.stop_asked())
        return flash_core.Board(None, None, flash_core.NO_ANSWER)

    monkeypatch.setattr(flash_core, "read_board", read_board)

    engine.board(PORT, work_id=WORK)

    assert seen == [False, True]
    assert tool_process.stop_asked() is False, "work that is over is no work of the thread"


def test_work_inside_other_work_on_the_thread_leaves_the_other_to_it():
    engine = FlashEngine()

    with engine._port_guard("COM9", "backup", WORK):
        engine._busy_ports["COM9"].stop.set()
        with engine._port_guard("COM3", "board"):
            assert tool_process.stop_asked() is False
        assert tool_process.stop_asked() is True
    assert tool_process.stop_asked() is False


# -- a cancel -------------------------------------------------------------------------------------

def test_a_port_with_no_work_has_nothing_to_cancel():
    engine = FlashEngine()

    assert engine.cancel(PORT) == "not running" and engine.cancel(PORT, WORK) == "not running"


def test_work_is_asked_to_stop_by_its_port_or_by_its_id_and_by_no_other_id():
    engine = FlashEngine()

    with engine._port_guard(PORT, "backup", WORK):
        assert engine.cancel(PORT, "ffffffff") == "not running"
        assert tool_process.stop_asked() is False
        assert engine.cancel(PORT, WORK) == "asked"
        assert tool_process.stop_asked() is True
    with engine._port_guard(PORT, "backup", WORK):
        assert engine.cancel(PORT) == "asked"
        assert tool_process.stop_asked() is True
    with engine._port_guard(PORT, "board"):
        assert engine.cancel(PORT, WORK) == "not running", "work with no id is not that work"
        assert tool_process.stop_asked() is False


def test_a_write_is_stopped_in_its_middle_only_when_the_cancel_says_it_is_meant():
    engine = FlashEngine()

    with engine._port_guard(PORT, "restore", WORK):
        assert engine._writing() is True
        assert engine.cancel(PORT, WORK) == "confirm"
        assert tool_process.stop_asked() is False, "without the word the write goes on"
        assert engine.cancel(PORT, WORK, meant=True) == "asked"
        assert tool_process.stop_asked() is True


def test_work_asked_to_stop_before_its_write_is_not_marked_as_writing():
    engine = FlashEngine()

    with engine._port_guard(PORT, "erase", WORK):
        assert engine.cancel(PORT) == "asked"
        assert engine._writing() is False
        assert engine._busy_ports[PORT].writing is False


def test_work_that_holds_no_port_is_never_asked_to_stop():
    assert FlashEngine()._writing() is True


def test_closing_asks_all_work_to_stop_but_a_write():
    engine = FlashEngine()

    with engine._port_guard("COM1", "backup"), engine._port_guard("COM2", "board"):
        with engine._port_guard("COM3", "flash"):
            assert engine._writing() is True
            engine.cancel_all()
            assert [engine._busy_ports[port].stop.is_set()
                    for port in ("COM1", "COM2", "COM3")] == [True, True, False]


def test_work_that_comes_in_while_the_app_closes_is_asked_to_stop_as_it_comes_in():
    """Closing asked the work that held a port as it began. Work let in a moment later, by a
    request that was admitted before, ran on, and closing waited up to 15 minutes for it."""
    engine = FlashEngine()

    engine.cancel_all()
    with engine._port_guard(PORT, "board", WORK):
        assert (tool_process.stop_asked(), engine._writing()) == (True, False)

    engine.let_work_in()
    with engine._port_guard(PORT, "board", WORK):
        assert tool_process.stop_asked() is False, "the next window's work is let in"


class Meanwhile:
    """The engine's lock, with a cancel sent from another thread the next time this thread
    takes the lock (*at* "take"), or the next time it lets it go (*at* "let go")."""

    def __init__(self, engine, at: str):
        self.engine, self.lock, self.at, self.answers = engine, engine._lock, at, []
        self.owner = threading.current_thread()

    def _cancel(self):
        self.at = ""
        cancelling = threading.Thread(target=lambda: self.answers.append(self.engine.cancel(PORT)))
        cancelling.start()
        cancelling.join()

    def __enter__(self):
        if self.at == "take" and threading.current_thread() is self.owner:
            self._cancel()
        self.lock.acquire()

    def __exit__(self, *exc):
        self.lock.release()
        if self.at == "let go" and threading.current_thread() is self.owner:
            self._cancel()


def test_a_cancel_just_before_the_mark_stops_the_work_before_its_tool_gets_the_board():
    """The look and the mark are one step under the engine's lock. Were they two, a cancel
    between them would be told that the work was asked to stop, and the write would begin."""
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        engine._lock = meanwhile = Meanwhile(engine, "take")
        assert engine._writing() is False
        engine._lock = meanwhile.lock
    assert meanwhile.answers == ["asked"]


def test_a_cancel_just_after_the_mark_finds_the_work_writing():
    engine = FlashEngine()

    with engine._port_guard(PORT, "flash", WORK):
        engine._lock = meanwhile = Meanwhile(engine, "let go")
        assert engine._writing() is True
        engine._lock = meanwhile.lock
        assert tool_process.stop_asked() is False
    assert meanwhile.answers == ["confirm"]


#: How long a thread of these tests may wait for another before it is taken to hang. A guard,
#: not a measure: no assertion reads whether it passed.
HANG = 120


class Watched:
    """The engine's lock, which says when a thread has to wait to take it."""

    def __init__(self, lock, told: threading.Event):
        self.lock, self.told = lock, told

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.told.set()
            self.lock.acquire()

    def __exit__(self, *exc):
        self.lock.release()


class HandedOver(threading.Event):
    """The stop of a work. Its setting first hands over to the work's own thread, which marks
    its write then, and goes on once that thread has marked it or has to wait for the engine's
    lock to do so."""

    def __init__(self, go: threading.Event, turn: threading.Event):
        super().__init__()
        self.go, self.turn = go, turn

    def set(self):
        self.go.set()
        self.turn.wait(HANG)
        super().set()


@pytest.mark.parametrize("how", ["cancel", "cancel_all"])
def test_a_stop_is_set_in_one_step_with_the_look_at_the_mark(how):
    """A cancel looks whether the work writes and sets its stop. Were the two not one step
    under the engine's lock, the work could be marked in between and its tool given the board,
    and the stop would then cut a write that nobody said was meant."""
    engine = FlashEngine()
    entered, go, turn, cancelled = (threading.Event() for _ in range(4))
    marked, state = [], []

    def work():
        with engine._port_guard(PORT, "flash", WORK):
            held = engine._busy_ports[PORT]
            held.stop = HandedOver(go, turn)
            entered.set()
            go.wait(HANG)
            marked.append(engine._writing())
            turn.set()
            cancelled.wait(HANG)
            state.append((held.writing, held.stop.is_set()))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert entered.wait(HANG)
    engine._lock = Watched(engine._lock, turn)

    answer = engine.cancel(PORT) if how == "cancel" else engine.cancel_all()
    cancelled.set()
    thread.join(HANG)

    asked = "asked" if how == "cancel" else None
    held_off = "confirm" if how == "cancel" else None
    assert (answer, marked, state) in [(asked, [False], [(False, True)]),
                                       (held_off, [True], [(True, False)])]


def test_the_work_noted_for_a_thread_is_that_threads_alone():
    """The runner finds its work, and the engine the work to mark, on the thread that does the
    work. Were either shared by the threads, a stop of the work on one port would end the tool
    on another, or a write would be marked on another port's work, where a cancel without the
    word would then cut it."""
    engine = FlashEngine()
    step = {name: threading.Event() for name in (
        "in 1", "in 2", "marked", "cancelled", "seen 1", "seen 2", "seen", "out")}
    seen = {}

    def first():
        with engine._port_guard("COM1", "flash", "11111111"):
            step["in 1"].set()
            step["in 2"].wait(HANG)
            engine._writing()
            step["marked"].set()
            step["cancelled"].wait(HANG)
            seen["COM1"] = tool_process.stop_asked()
            step["seen 1"].set()
            step["out"].wait(HANG)

    def second():
        step["in 1"].wait(HANG)
        with engine._port_guard("COM2", "backup", "22222222"):
            step["in 2"].set()
            step["cancelled"].wait(HANG)
            seen["COM2"] = tool_process.stop_asked()
            step["seen 2"].set()
            step["out"].wait(HANG)

    def with_no_work():
        step["cancelled"].wait(HANG)
        seen["no work"] = (tool_process.stop_asked(), engine._writing())
        step["seen"].set()

    threads = [threading.Thread(target=run, daemon=True) for run in (first, second, with_no_work)]
    for thread in threads:
        thread.start()
    assert step["marked"].wait(HANG)

    answers = [engine.cancel("COM2")]
    step["cancelled"].set()
    for name in ("seen 1", "seen 2", "seen"):
        assert step[name].wait(HANG)
    answers.append(engine.cancel("COM1"))
    writing = {port: engine._busy_ports[port].writing for port in ("COM1", "COM2")}
    step["out"].set()
    for thread in threads:
        thread.join(HANG)

    assert answers == ["asked", "confirm"]
    assert seen == {"COM1": False, "COM2": True, "no work": (False, True)}
    assert writing == {"COM1": True, "COM2": False}


# -- each step of a flash looks before it begins -------------------------------------------------

CANCELLED = "Cancelled. Nothing was written."
#: How a run of ``Esptool`` ends besides with a code of its own: the work is cancelled while
#: the tool runs, or just as the tool has ended by itself.
WHILE_IT_RUNS, AS_IT_ENDS = "while it runs", "as it ends"


class Esptool:
    """Stands in for esptool and the board, one run after the other, and for the runner: a run
    for work that was asked to stop starts nothing, and the tool of work that is cancelled
    while it runs is ended, each as the runner says it. Each run is (lines, end): the lines are
    printed, and then the run ends with *end* as its code, or the work is cancelled while the
    tool runs or as it ends. The cancel says that a stop in a write is *meant*. A run whose
    write goes on, as it was not meant, ends with 0."""

    def __init__(self, monkeypatch, *runs, meant=True, gone=True):
        self.runs, self.ran, self.said, self.answers = list(runs), [], [], []
        self.engine = FlashEngine()

        def run_stream(argv, on_line, **_kwargs):
            if tool_process.stop_asked():
                return tool_process.not_started_cancelled(on_line, "esptool")
            self.ran.append(list(argv))
            lines, end = self.runs.pop(0)
            for line in lines:
                on_line(line)
            if end in (WHILE_IT_RUNS, AS_IT_ENDS):
                self.answers.append(self.engine.cancel(PORT, meant=meant))
                if end == WHILE_IT_RUNS and tool_process.stop_asked():
                    return tool_process.ended_cancelled(on_line, "esptool", gone=gone)
                return 0
            return end

        monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    def progress(self, percent, message):
        self.said.append((percent, message))


#: Each piece of work that writes to a board or erases it, started, and the record of a cancel
#: that came before it did.
WRITES = {
    "flash": (STARTS["flash"], FlashOutcome(False, message=CANCELLED, wrote=False, chip="esp32",
                                            stopped="cancelled")),
    "flash-file": (STARTS["flash-file"], FlashOutcome(
        False, message=CANCELLED, wrote=False, chip="esp32", stopped="cancelled")),
    "restore": (STARTS["restore"], RestoreOutcome(False, message=CANCELLED, wrote=False,
                                                  chip="esp32", stopped="cancelled")),
    "erase": (STARTS["erase"], EraseOutcome(False, message="Cancelled. Nothing was erased.",
                                            started=False, chip="esp32", stopped="cancelled")),
}


@pytest.mark.parametrize("work", sorted(WRITES))
def test_a_write_that_was_cancelled_just_as_the_board_was_read_is_not_started(monkeypatch,
                                                                              work):
    """The reading ended by itself, and the cancel came before the write was started."""
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, AS_IT_ENDS))
    start, record = WRITES[work]

    outcome = start(esptool.engine)

    assert outcome == record
    assert len(esptool.ran) == 1 and esptool.answers == ["asked"]


@pytest.mark.parametrize("work", sorted(WRITES))
def test_a_write_goes_on_when_its_cancel_does_not_say_it_is_meant(monkeypatch, work):
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), ([WRITING_5], WHILE_IT_RUNS), meant=False)

    outcome = WRITES[work][0](esptool.engine)

    assert esptool.answers == ["confirm"]
    assert outcome.ok and outcome.stopped == ""


def test_an_erase_cancelled_before_it_began_says_so_as_it_ends(monkeypatch):
    esptool = Esptool(monkeypatch, (READ, AS_IT_ENDS))

    esptool.engine.erase_outcome(PORT, esptool.progress)

    assert esptool.said[-1] == (0, "Cancelled. Nothing was erased.")


def test_a_backup_cancelled_as_its_board_was_read_starts_no_read(monkeypatch):
    """A read is no write, so nothing is marked before it: the runner starts no tool for work
    that was asked to stop, and says so. esptool was not ended, so no reset is asked for."""
    esptool = Esptool(monkeypatch, (READ, AS_IT_ENDS))

    outcome = esptool.engine.backup_outcome(PORT, esptool.progress)

    assert outcome == BackupOutcome(False, message="Cancelled. No backup was made.",
                                    chip="esp32", stopped="cancelled")
    assert len(esptool.ran) == 1 and esptool.said[-1] == (0, outcome.message)


def test_work_inside_other_work_leaves_the_engine_the_other_work_after_it():
    engine = FlashEngine()

    with engine._port_guard("COM9", "restore", WORK):
        with engine._port_guard("COM3", "board"):
            pass
        assert engine._writing() is True
        assert engine._busy_ports["COM9"].writing is True


def test_the_qt_tabs_own_work_holds_its_port_with_its_kind(monkeypatch, tmp_path):
    from src.core.backends import sd_backend

    engine, kinds = FlashEngine(), []

    def kind_of(port):
        kinds.append(engine._busy_ports[port].kind)

    def read_board(port, on_line):
        kind_of(port)
        return flash_core.Board(None, None, flash_core.NO_ANSWER)

    monkeypatch.setattr(flash_core, "read_board", read_board)
    monkeypatch.setattr("src.core.cyd_detect.detect_cyd", lambda port, **how: kind_of(port))
    monkeypatch.setattr(sd_backend, "flash_sd", lambda profile_id, asset, device, *rest, **how: (
        kind_of(device), 0)[1])

    engine.backup(PORT, tmp_path / "the backup.bin")
    engine.detect_cyd(PORT)
    engine.flash_sd_image("pwnagotchi", {}, "E:", confirmed=True)

    assert kinds == ["backup", "detect", "sd-image"]


def test_a_package_that_a_cancel_kept_from_being_made_is_said_cancelled(monkeypatch, tmp_path):
    """nrfutil makes a package of an Intel HEX file before it writes. A cancel that cut that
    step was said to be a package nrfutil could not make."""
    engine = FlashEngine()
    (tmp_path / "fw.hex").write_bytes(INTEL_HEX)

    def run_stream(argv, on_line, **_kwargs):
        assert "generate" in argv or "genpkg" in argv, "nrfutil was handed the board"
        assert engine.cancel(PORT, WORK) == "asked"
        return tool_process.ended_cancelled(on_line, "nrfutil")

    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: f"C:/tools/{program}.exe")
    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    profile = FirmwareProfile(backend="nrf_dfu", local_path=str(tmp_path / "fw.hex"),
                              raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})

    outcome = engine.flash_outcome(PORT, profile, work_id=WORK)

    assert (outcome.message, outcome.wrote, outcome.stopped) == (CANCELLED, False, "cancelled")


class Core:
    """A firmware of the list, made of parts, whose steps are noted as they are made. The work
    is cancelled in the step *at*, which then goes on to its end."""

    image_model = flash_core.IMAGE_MULTI

    def __init__(self, engine, folder: Path, at: str):
        self.engine, self.folder, self.at, self.done = engine, folder, at, []

    def step(self, name: str) -> None:
        self.done.append(name)
        if name == self.at:
            assert self.engine.cancel(PORT, WORK) == "asked"

    def latest_release(self):
        self.step("release")
        return "v1", [{"name": "fw.bin", "url": "https://example.invalid/fw.bin", "chip": "esp32"}]

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def has_boot_chain(self, chip):
        return True

    def download(self, build, cache, on_line):
        self.step("download")
        app = self.folder / "fw.bin"
        app.write_bytes(esp_image_bytes(kind="app", chip_id=0, flash_size_code=2))
        return str(app)

    def support_files(self, chip, cache, on_line):
        self.step("boot files")
        files = {}
        for offset in ("0x1000", "0x8000", "0xe000"):
            files[offset] = str(self.folder / f"part-{offset}.bin")
            Path(files[offset]).write_bytes(b"\x5a" * 64)
        return files

    def app_offset(self, chip):
        return "0x10000"

    def flash_assets(self, port, chip, app_path, on_line, **options):
        self.step("write")
        return 0


@pytest.mark.parametrize("at, done", [
    ("board", []), ("release", ["release"]), ("download", ["release", "download"]),
    ("boot files", ["release", "download", "boot files"])],
    ids=["before the release", "before the download", "before the boot files",
         "before the write"])
def test_a_flash_from_the_list_ends_at_the_next_step_once_it_is_cancelled(monkeypatch, tmp_path,
                                                                          at, done):
    """A step with no tool of its own looks before it begins, and the write looks as it is
    marked. Nothing is fetched or written once the work was asked to stop."""
    engine = FlashEngine()
    core = Core(engine, tmp_path, at)

    def read_board(port, on_line):
        core.step("board")
        return flash_core.Board("esp32", 4)

    monkeypatch.setattr(flash_core, "read_board", read_board)
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: core)
    monkeypatch.setattr(flash_core, "download_variant_image", core.download)
    said = []

    outcome = engine.flash_outcome(PORT, FirmwareProfile(chip="auto", core_id="marauder"),
                                   lambda percent, message: said.append(message), work_id=WORK)

    assert core.done == ["board", *done]
    assert (outcome.ok, outcome.message, outcome.wrote, outcome.chip, outcome.stopped) == (
        False, CANCELLED, False, "esp32", "cancelled")
    assert said[-1] == CANCELLED


#: Each tool that is not esptool, by its backend: what to make of the profile's file, and where
#: the test hears that the tool would have been handed the board.
OTHERS = {
    "dfu": ("fw.dfu", lambda path: path.write_bytes(dfuse_file())),
    "cc2538_bsl": ("fw.hex", lambda path: path.write_bytes(INTEL_HEX)),
    "hackrf_spiflash": ("fw.bin", lambda path: path.write_bytes(b"\x5a" * 64)),
    "nrf_dfu": ("fw.zip", nrf_package),
    "qflipper": ("fw.tgz", flipper_package),
    "uf2": ("fw.uf2", lambda path: path.write_bytes(uf2_file())),
}


@pytest.mark.parametrize("backend", sorted(OTHERS))
def test_a_tool_that_is_not_esptool_is_not_started_once_its_flash_is_cancelled(
        monkeypatch, tmp_path, backend):
    """Each handler marks its work as writing just before its tool gets the board. A cancel
    that came before is seen there, and no tool is handed the board."""
    engine = FlashEngine()
    name, make = OTHERS[backend]
    make(tmp_path / name)
    drive = tmp_path / "a drive"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("Model: a board of the test\n", encoding="utf-8")
    handed = []
    read_path = flash_engine.firmware_file.read_path

    def cancelled_as_it_is_read(path):
        assert engine.cancel(PORT, WORK) == "asked"
        return read_path(path)

    monkeypatch.setattr(flash_engine.firmware_file, "read_path", cancelled_as_it_is_read)
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: f"C:/tools/{program}.exe")
    monkeypatch.setattr(flash_engine.qflipper_tool, "find_qflipper", lambda: SimpleNamespace(
        cli="C:/tools/qFlipper-cli.exe", gui=None))
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: handed.append(argv))
    monkeypatch.setattr(flash_engine.shutil, "copyfile", lambda *paths: handed.append(paths))
    profile = FirmwareProfile(backend=backend, local_path=str(tmp_path / name),
                              raw={"uf2_target": str(drive)})

    outcome = engine.flash_outcome(PORT, profile, work_id=WORK)

    assert (outcome.ok, outcome.message, outcome.wrote, outcome.stopped) == (
        False, CANCELLED, False, "cancelled")
    assert handed == []


@pytest.mark.parametrize("backend", sorted(set(OTHERS) - {"uf2"}))
def test_a_tool_that_a_cancel_kept_from_starting_wrote_nothing(monkeypatch, tmp_path, backend):
    """A cancel meant for a write that came just after the work was marked as writing kept
    the runner from starting the tool. The flash was said to have been cancelled while the
    tool was writing, and what the tool wrote not to be known."""
    engine = FlashEngine()
    name, make = OTHERS[backend]
    make(tmp_path / name)
    mark, started = engine._writing, []

    def marked_then_cancelled(stoppable=True):
        marked = mark(stoppable)
        assert engine.cancel(PORT, WORK, meant=True) == "asked"
        return marked

    def popen(*args, **options):
        started.append(args)
        raise OSError("no tool is started here")

    monkeypatch.setattr(engine, "_writing", marked_then_cancelled)
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: f"C:/tools/{program}.exe")
    monkeypatch.setattr(flash_engine.qflipper_tool, "find_qflipper", lambda: SimpleNamespace(
        cli="C:/tools/qFlipper-cli.exe", gui=None))
    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)
    said = []

    outcome = engine.flash_outcome(
        PORT, FirmwareProfile(backend=backend, local_path=str(tmp_path / name)),
        lambda percent, message: said.append(message), work_id=WORK)

    assert outcome == FlashOutcome(False, message=CANCELLED, wrote=False, stopped="cancelled")
    assert said[-1] == CANCELLED and started == []


def test_a_realtek_flash_is_not_started_once_it_is_cancelled(monkeypatch, tmp_path):
    from src.core.backends import rtl8720_backend

    engine = FlashEngine()
    handed = []

    def found():
        assert engine.cancel(PORT, WORK) == "asked"
        return "C:/tools/amebad_image_tool.exe"

    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool", found)
    monkeypatch.setattr(rtl8720_backend, "flash_ambd", lambda *a, **k: handed.append(a))
    profile = FirmwareProfile(backend="rtl8720", local_path=str(tmp_path))

    outcome = engine.flash_outcome(PORT, profile, work_id=WORK)

    assert (outcome.message, outcome.wrote, outcome.stopped) == (CANCELLED, False, "cancelled")
    assert handed == []


class Release:
    """The release of a firmware for a tool that is not esptool, with the files *names*, whose
    steps are noted as they are made. The work is cancelled in the step *at*."""

    def __init__(self, engine, folder: Path, at: str, *names: str):
        self.engine, self.folder, self.at, self.names, self.done = engine, folder, at, names, []

    def step(self, name: str) -> None:
        self.done.append(name)
        if name == self.at:
            assert self.engine.cancel(PORT, WORK) == "asked"

    def latest_release(self):
        self.step("release")
        return "v1", [{"name": name, "url": f"https://example.invalid/{name}", "chip": "esp32"}
                      for name in self.names]

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def download(self, address, folder, name, on_line, *more):
        self.step(f"download {name}")
        path = self.folder / name
        path.write_bytes(dfuse_file())
        return str(path)


@pytest.mark.parametrize("at, done", [
    ("which", []), ("release", ["release"])], ids=["before the release", "before the download"])
def test_a_flash_with_another_tool_fetches_nothing_once_it_is_cancelled(monkeypatch, tmp_path,
                                                                        at, done):
    engine = FlashEngine()
    release = Release(engine, tmp_path, at, "fw.dfu")

    def which(program):
        release.step("which")
        return "C:/tools/dfu-util.exe"

    monkeypatch.setattr(flash_engine.shutil, "which", which)
    monkeypatch.setattr(flash_core, "PROFILES", {"pico": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: release)
    monkeypatch.setattr(flash_core, "download_variant_image",
                        lambda build, cache, on_line: release.download(
                            build["url"], cache, build["name"], on_line))
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: pytest.fail("ran"))

    outcome = engine.flash_outcome(PORT, FirmwareProfile(backend="dfu", core_id="pico"),
                                   work_id=WORK)

    assert release.done == ["which", *done]
    assert (outcome.message, outcome.wrote, outcome.stopped) == (CANCELLED, False, "cancelled")


@pytest.mark.parametrize("at, done", [
    ("tool", []), ("release", ["release"]),
    ("download km0_boot_all.bin", ["release", "download km0_boot_all.bin"])],
    ids=["before the release", "before the first download", "before the second download"])
def test_a_realtek_flash_fetches_nothing_more_once_it_is_cancelled(monkeypatch, tmp_path, at,
                                                                   done):
    from src.core.backends import rtl8720_backend

    engine = FlashEngine()
    release = Release(engine, tmp_path, at, "km0_boot_all.bin", "km4_boot_all.bin")

    def found():
        release.step("tool")
        return "C:/tools/amebad_image_tool.exe"

    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool", found)
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: release)
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(flash_core, "download_to", release.download)
    monkeypatch.setattr(rtl8720_backend, "flash_ambd", lambda *a, **k: pytest.fail("flashed"))

    outcome = engine.flash_outcome(PORT, FirmwareProfile(backend="rtl8720", core_id="rtl8720"),
                                   work_id=WORK)

    assert release.done == ["tool", *done]
    assert (outcome.message, outcome.wrote, outcome.stopped) == (CANCELLED, False, "cancelled")


# -- what the records say of a run that was cancelled ---------------------------------------------

WRITE_CANCELLED = ("Cancelled while it was writing. The board may not start until it is flashed "
                   "again, and it can be flashed again.")


@pytest.mark.parametrize("before", [[], CHIP], ids=["before anything", "after the chip"])
@pytest.mark.parametrize("work", sorted(WORKS))
def test_work_whose_reading_was_cancelled_says_so_and_to_press_reset(monkeypatch, work, before):
    """A reading the app ended for a cancel was taken for one esptool could not do, in the
    words of its last line, or for a board with no size once the chip was named."""
    kept_backup()
    esptool = Esptool(monkeypatch, (before, WHILE_IT_RUNS))
    start, not_done = WORKS[work]

    outcome = start(esptool)

    message = f"Cancelled. {not_done} {RESET}"
    wrote = {"wrote": False} if RECORDS[work] in (FlashOutcome, RestoreOutcome) else {}
    assert outcome == RECORDS[work](False, message=message, not_read="cancelled",
                                    stopped="cancelled", **wrote)
    assert esptool.said[-1] == (0, message)
    assert len(esptool.ran) == 1, "nothing is started after the reading"


def test_a_board_whose_reading_was_cancelled_was_not_read(monkeypatch):
    esptool = Esptool(monkeypatch, (CHIP, WHILE_IT_RUNS))

    board = esptool.engine.board(PORT)

    ended = "The work was cancelled, so the app ended esptool."
    assert board == flash_core.Board(None, None, flash_core.CANCELLED, ended)
    assert flash_engine.board_not_read(PORT, board) == f"Cancelled. The board was not read. {RESET}"


def test_a_board_whose_reading_was_cancelled_before_esptool_started_needs_no_reset(monkeypatch):
    Esptool(monkeypatch)
    engine, lines = FlashEngine(), []

    with engine._port_guard(PORT, "board"):
        assert engine.cancel(PORT) == "asked"
        board = flash_core.read_board(PORT, lines.append)

    assert board == flash_core.Board(None, None, flash_core.CANCELLED, "")
    assert flash_engine.board_not_read(PORT, board) == "Cancelled. The board was not read."
    assert lines == ["[cancelled] The work was cancelled, so the app did not start esptool."]


def test_a_backup_that_was_cancelled_leaves_nothing_in_the_store(monkeypatch):
    """esptool cut while it writes its file leaves a part of one, and a record can be beside it.
    The stand-in leaves both where the backup was to be."""
    esptool = Esptool(monkeypatch, (READ, 0), (["Reading at 0x00010000... (25 %)"], WHILE_IT_RUNS))
    run = flash_core._run_stream

    def leaves_a_part(argv, on_line, **_kwargs):
        if "read_flash" in argv:
            Path(argv[-1]).write_bytes(b"\x5a" * 100)
            Path(argv[-1] + ".meta").write_text("chip=esp32\n", encoding="utf-8")
        return run(argv, on_line)

    monkeypatch.setattr(flash_core, "_run_stream", leaves_a_part)

    outcome = esptool.engine.backup_outcome(PORT, esptool.progress)

    message = f"Cancelled. No backup was made. {RESET}"
    assert outcome == BackupOutcome(False, message=message, chip="esp32", stopped="cancelled")
    assert esptool.said[-1] == (0, message)
    assert os.listdir(backup.folder()) == [] and backup.known() == []


@pytest.mark.parametrize("lines, wrote", [
    ([], False), (BEFORE_THE_WRITE, False), (BEFORE_THE_WRITE + [WRITING_5], True),
    (BEFORE_THE_WRITE + [WRITING_4], True), ([ROM_ERASES], True)],
    ids=["before anything", "before the first block", "at the first block, 5.3.0",
         "at the first block, 4.7.0", "a loader in ROM erasing"])
def test_a_restore_that_was_cancelled_has_written_once_esptool_said_it_began(monkeypatch, lines,
                                                                             wrote):
    kept_backup()
    esptool = Esptool(monkeypatch, (READ, 0), (lines, WHILE_IT_RUNS))

    outcome = esptool.engine.restore_outcome(PORT, "kept.bin", esptool.progress)

    message = f"{WRITE_CANCELLED if wrote else CANCELLED} {RESET}"
    assert outcome == RestoreOutcome(False, message=message, wrote=wrote, chip="esp32",
                                     stopped="cancelled")
    assert esptool.said[-1] == (0, message) and esptool.answers == ["asked"]


@pytest.mark.parametrize("lines, wrote", [
    (BEFORE_THE_WRITE, False), (BEFORE_THE_WRITE + [WRITING_5], True),
    ([ERASING_5, "Flash memory erased successfully in 7.2 seconds."], True)],
    ids=["before the first block", "at the first block", "after the erase of the whole flash"])
def test_a_flash_that_was_cancelled_has_written_once_esptool_said_it_began(monkeypatch, lines,
                                                                           wrote):
    esptool = Esptool(monkeypatch, (READ, 0), (lines, WHILE_IT_RUNS))

    outcome = esptool.engine.flash_file_outcome(PORT, kept_file(whole_image()), esptool.progress)

    message = f"{WRITE_CANCELLED if wrote else CANCELLED} {RESET}"
    assert outcome == FlashOutcome(False, message=message, wrote=wrote, chip="esp32",
                                   stopped="cancelled")
    assert esptool.said[-1] == (0, message) and not outcome.verified


@pytest.mark.parametrize("lines, started", [([], False), ([ERASING_5], True), ([ERASING_4], True)],
                         ids=["before its line", "after its line, 5.3.0", "after its line, 4.7.0"])
def test_an_erase_that_was_cancelled_after_its_line_is_not_called_cancelled(monkeypatch, lines,
                                                                            started):
    """The chip erases as one call and answers when it is done, whatever becomes of esptool."""
    esptool = Esptool(monkeypatch, (READ, 0), (lines, WHILE_IT_RUNS))

    outcome = esptool.engine.erase_outcome(PORT, esptool.progress)

    message = f"{ERASE_BEGUN if started else 'Cancelled. Nothing was erased.'} {RESET}"
    assert outcome == EraseOutcome(False, message=message, started=started, chip="esp32",
                                   stopped="cancelled")
    assert esptool.said[-1] == (0, message)


@pytest.mark.parametrize("gone", [True, False], ids=["seen gone", "not seen gone"])
def test_an_app_whose_table_read_was_cancelled_was_not_written(monkeypatch, gone):
    """A read of the board's table writes nothing, also where the app did not see it end."""
    app = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)
    esptool = Esptool(monkeypatch, (READ, 0), ([], WHILE_IT_RUNS), gone=gone)

    outcome = esptool.engine.flash_file_outcome(PORT, kept_file(app), esptool.progress)

    message = f"{CANCELLED}{'' if gone else ' ' + tool_process.NOT_SEEN_GONE} {RESET}"
    assert outcome == FlashOutcome(False, message=message, wrote=False, chip="esp32",
                                   stopped="cancelled")
    assert len(esptool.ran) == 2, "nothing is written after the table"


def test_a_cancelled_tool_that_was_not_seen_to_end_is_said_to_hold_the_port_maybe(monkeypatch):
    esptool = Esptool(monkeypatch, (READ, 0), ([], WHILE_IT_RUNS), gone=False)

    outcome = esptool.engine.backup_outcome(PORT, esptool.progress)

    assert outcome.message == (f"Cancelled. No backup was made. {tool_process.NOT_SEEN_GONE} "
                               f"{RESET}")


def test_a_plain_backup_to_a_file_that_was_cancelled_says_so(monkeypatch, tmp_path):
    esptool = Esptool(monkeypatch, (READ, 0), (["Reading at 0x00010000... (25 %)"], WHILE_IT_RUNS))

    assert esptool.engine.backup(PORT, tmp_path / "the backup.bin", esptool.progress) is False
    assert esptool.said[-1] == (0, f"Cancelled. No backup was made. {RESET}")


def test_a_cancelled_plain_read_leaves_no_partial_file(monkeypatch, tmp_path):
    out = tmp_path / "the backup.bin"

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"part of a backup")
        return tool_process.ended_cancelled(on_line, "esptool")

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    said = []

    assert FlashEngine().backup(PORT, out, lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is False
    assert said[-1] == f"Cancelled. No backup was made. {RESET}"
    assert sorted(tmp_path.iterdir()) == []


@pytest.mark.parametrize("cut, said", [
    ("cancel", f"Cancelled. No backup was made. {RESET}"),
    ("silence", f"{SILENT} No backup was made. {RESET}")],
    ids=["cancelled", "silent"])
def test_a_plain_backup_told_its_chip_reads_nothing_once_its_size_was_cut(monkeypatch, tmp_path,
                                                                          cut, said):
    """Told a chip, a backup reads the size of the flash with a flash_id of its own. A run of
    it that the app cut has no size line, so 4 MB were taken, and the read began on a chip
    left in esptool's loader."""
    if cut == "cancel":
        esptool = Esptool(monkeypatch, (CHIP, WHILE_IT_RUNS), ([], 0))
    else:
        esptool = SilentEsptool(monkeypatch, (CHIP, CUT), ([], 0))

    made = esptool.engine.backup(PORT, tmp_path / "the backup.bin", esptool.progress,
                                 chip="esp32")

    assert made is False and esptool.said[-1] == (0, said)
    assert esptool.engine.status == FlashStatus.ERROR
    assert len(esptool.ran) == 1, "the flash was read"
    assert not [message for _percent, message in esptool.said if "4 MB" in message]


def test_only_the_last_line_of_a_run_says_that_its_work_was_cancelled():
    ended = "[ended] The work was cancelled, so the app ended esptool."
    not_started = "[cancelled] The work was cancelled, so the app did not start esptool."
    silent = "[ended] esptool printed nothing for 5 minutes, so the app ended it."

    assert flash_core.cancelled(["Connecting....", ended])
    assert flash_core.cancelled([not_started])
    assert not flash_core.cancelled([ended, "[exit 0]"])
    assert not flash_core.cancelled([silent]) and not flash_core.cancelled([])


# -- what a tool printed before the app ended it ---------------------------------------------------

#: Each piece of work that writes to a board or erases it: its start, the field of its record
#: that says whether it began, what is said when it did not, and when that is not known.
NOT_KNOWN = {
    "flash": (lambda esptool: esptool.engine.flash_file_outcome(
        PORT, kept_file(whole_image()), esptool.progress),
        "wrote", "Nothing was written.", "Whether anything was written is not known."),
    "restore": (lambda esptool: esptool.engine.restore_outcome(PORT, "kept.bin", esptool.progress),
                "wrote", "Nothing was written.", "Whether anything was written is not known."),
    "erase": (lambda esptool: esptool.engine.erase_outcome(PORT, esptool.progress),
              "started", "Nothing was erased.", "Whether the erase began is not known."),
}


@pytest.mark.parametrize("gone", [True, False], ids=["seen gone", "not seen gone"])
@pytest.mark.parametrize("cut", ["cancelled", "silent"])
@pytest.mark.parametrize("work", sorted(NOT_KNOWN))
def test_nothing_is_said_to_be_written_unless_the_app_read_all_the_tool_printed(monkeypatch,
                                                                                work, cut, gone):
    """A tool the app ended and did not see gone may have printed more than the app read, for
    a cancel and for silence alike. It was said to have written nothing."""
    kept_backup()
    runs = ((READ, 0), ([], WHILE_IT_RUNS if cut == "cancelled" else CUT))
    esptool = (Esptool if cut == "cancelled" else SilentEsptool)(monkeypatch, *runs, gone=gone)
    start, field, not_done, not_known = NOT_KNOWN[work]

    outcome = start(esptool)

    held = "" if gone else f" {tool_process.NOT_SEEN_GONE}"
    message = {"cancelled": f"Cancelled. {not_known if held else not_done}{held} {RESET}",
               "silent": f"{SILENT}{held} {not_known if held else not_done} {RESET}"}[cut]
    assert (outcome.message, getattr(outcome, field)) == (message, False if gone else None)
    assert esptool.said[-1] == (0, message)


#: The mark in the script of each tool these tests start, by which one left running is found.
A_TOOL_OF_THESE_TESTS = "# a tool that writes, started by the tests of a cancel"


@pytest.fixture
def writing_tool(monkeypatch):
    """``writing_tool(*lines)``: every esptool the engine starts is a plain Python that prints
    *lines* and then waits far longer than a test may take, and the real runner runs it. A
    tool that is still running when the test is over is ended."""
    def make(*lines):
        script = "\n".join([A_TOOL_OF_THESE_TESTS, "import time",
                            *(f"print({line!r}, flush=True)" for line in lines),
                            "time.sleep(600)"])
        monkeypatch.setattr(flash_core, "esptool_argv",
                            lambda *words: [sys.executable, "-c", script])

    yield make
    for process in tools_of_these_tests():
        process.kill()


def tools_of_these_tests() -> list:
    """The tools ``writing_tool`` made that are still there."""
    found = []
    for process in psutil.Process().children(recursive=True):
        try:
            if A_TOOL_OF_THESE_TESTS in " ".join(process.cmdline()):
                found.append(process)
        except psutil.Error:
            pass
    return found


def within(call, seconds: float = 120.0):
    """What *call* gives, made on a thread of its own. A call that is not over after *seconds*
    has hung, and fails the test: a guard, not a measure."""
    result: dict = {}

    def made():
        try:
            result["gave"] = call()
        except BaseException as exc:  # noqa: BLE001 - handed back to the test
            result["raised"] = exc

    thread = threading.Thread(target=made, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"the work was not over after {seconds} seconds"
    if "raised" in result:
        raise result["raised"]
    return result["gave"]


def cancelled_before_the_app_read(monkeypatch, engine, words: str) -> list:
    """The work on the port is cancelled, as meant, just after the tool printed a line with
    *words* and before the app read it: the bytes that carry the line are held back from the
    runner's look. Gives what the cancel answered."""
    read, held, answered = tool_process._bytes_from, [], []

    def bytes_from(output):
        if held:
            return held.pop()
        chunk = read(output)
        if chunk and words.encode() in chunk and not answered:
            answered.append(engine.cancel(PORT, meant=True))
            held.append(chunk)
            return None
        return chunk

    monkeypatch.setattr(tool_process, "_bytes_from", bytes_from)
    return answered


def an_esp32(monkeypatch):
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", 4))


def test_a_write_cancelled_as_its_first_block_was_sent_is_said_to_have_begun(monkeypatch,
                                                                            writing_tool):
    """esptool says "Writing at" just before it sends the first block. A cancel that came after
    the line and before the app read it threw the line away, and the restore was said to have
    written nothing."""
    kept_backup()
    engine = FlashEngine()
    an_esp32(monkeypatch)
    writing_tool(*BEFORE_THE_WRITE, WRITING_5)
    answered = cancelled_before_the_app_read(monkeypatch, engine, "Writing at")

    outcome = within(lambda: engine.restore_outcome(PORT, "kept.bin"))

    assert answered == ["asked"]
    assert outcome == RestoreOutcome(False, message=f"{WRITE_CANCELLED} {RESET}", wrote=True,
                                     chip="esp32", stopped="cancelled")


def test_a_write_whose_tool_was_not_seen_to_end_is_not_said_to_have_written_nothing(
        monkeypatch, writing_tool):
    kept_backup()
    engine = FlashEngine()
    an_esp32(monkeypatch)
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    writing_tool(*BEFORE_THE_WRITE)

    def progress(percent, message):
        if message == BEFORE_THE_WRITE[-1]:
            assert engine.cancel(PORT, meant=True) == "asked"

    outcome = within(lambda: engine.restore_outcome(PORT, "kept.bin", progress))

    assert outcome == RestoreOutcome(
        False, message=(f"Cancelled. Whether anything was written is not known. "
                        f"{tool_process.NOT_SEEN_GONE} {RESET}"),
        wrote=None, chip="esp32", stopped="cancelled")


# -- a port whose tool the app ended ---------------------------------------------------------------

NOT_GONE = (f"A tool the app ended on {PORT} has not gone yet and may still hold the port. "
            "Unplug the board, or close the app and open it again.")


def a_reading_the_app_ends(monkeypatch, engine, cut: str):
    """Read the board on the port with a tool that waits, and have the app end it: the work is
    cancelled once the tool has printed, the limit on silence is none at all, or what reads
    the tool's lines fails on one."""
    if cut == "silent":
        monkeypatch.setattr(tool_process, "TOOL_SILENCE", 0)

    def progress(percent, message):
        if message == "Connecting..." and cut == "cancelled":
            engine.cancel(PORT)
        if message == "Connecting..." and cut == "what read it failed":
            raise RuntimeError("the page went away")

    return within(lambda: engine.board(PORT, progress))


@pytest.mark.parametrize("cut", ["cancelled", "silent", "what read it failed"])
def test_a_port_whose_tool_was_not_seen_to_end_stays_busy_until_it_is(monkeypatch,
                                                                     writing_tool, cut):
    """The port was let go of as the work ended, while the tool the app ended and could not see
    gone might still hold it. A second esptool could be started on it, and STOP ALL and the
    intents sent to it."""
    engine = FlashEngine()
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    seen_gone = tool_process._Tree.gone
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    writing_tool("Connecting...")

    board = a_reading_the_app_ends(monkeypatch, engine, cut)

    assert board.chip is None
    assert engine.is_port_busy(PORT) and engine.held_ports() == [PORT]
    assert engine.active_ports() == []
    refused, said = engine.backup_outcome(PORT), []
    assert (refused.ok, refused.busy, refused.message) == (False, True, NOT_GONE)
    assert engine.board(PORT, lambda percent, message: said.append(message)) is None
    assert engine.flash_outcome(PORT, FirmwareProfile(chip="esp32"),
                                lambda percent, message: said.append(message)).busy
    assert said == [NOT_GONE, NOT_GONE]
    assert engine.busy_words(PORT, "running") == NOT_GONE
    assert engine.cancel(PORT) == "not running", "no work runs on the port"

    monkeypatch.setattr(tool_process._Tree, "gone", seen_gone)
    for tool in tools_of_these_tests():
        tool.wait(HANG)
    assert not engine.is_port_busy(PORT) and engine.held_ports() == []


class Tree:
    """What the runner leaves of a tool the app ended and did not see gone."""

    def __init__(self, gone: bool):
        self.is_gone, self.closed = gone, False

    def gone(self) -> bool:
        return self.is_gone

    def close(self) -> None:
        self.closed = True


def test_a_port_is_let_go_of_once_every_tool_left_on_it_is_seen_gone():
    engine = FlashEngine()
    first, second = Tree(gone=True), Tree(gone=False)
    with engine._port_guard(PORT, "backup", WORK):
        engine._busy_ports[PORT].held.extend([first, second])

    assert engine.held_ports() == [PORT] and engine.is_port_busy(PORT) and not first.closed
    second.is_gone = True
    assert engine.held_ports() == [] and (first.closed, second.closed) == (True, True)
    assert not engine.is_port_busy(PORT)


def test_new_work_on_a_port_that_work_holds_is_refused_as_busy():
    engine = FlashEngine()

    with engine._port_guard(PORT, "backup", WORK):
        refused = engine.backup_outcome(PORT)
        said = engine.busy_words(PORT, "running")

    assert (refused.busy, refused.message, said) == (
        True, f"Port {PORT} is busy with another flash/backup/erase. No backup was made.",
        "running")


#: Each piece of work that starts a tool on the board after its reading, and what it comes to
#: when the reading left a tool that may still hold the port.
NEXT_TOOLS = {
    "flash": (
        lambda engine, said: engine.flash_outcome(
            PORT, FirmwareProfile(local_path=firmware_files.path_of(kept_file(whole_image()))),
            said),
        FlashOutcome(False, message=NOT_GONE, wrote=False, chip="esp32")),
    "flash-file": (
        lambda engine, said: engine.flash_file_outcome(PORT, kept_file(whole_image()), said),
        FlashOutcome(False, message=NOT_GONE, wrote=False, chip="esp32")),
    "an app of your own, whose place is read first": (
        lambda engine, said: engine.flash_file_outcome(
            PORT, kept_file(esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)), said),
        FlashOutcome(False, message=NOT_GONE, wrote=False, chip="esp32")),
    "restore": (lambda engine, said: engine.restore_outcome(PORT, "kept.bin", said),
                RestoreOutcome(False, message=NOT_GONE, wrote=False, chip="esp32")),
    "erase": (lambda engine, said: engine.erase_outcome(PORT, said),
              EraseOutcome(False, message=NOT_GONE, started=False, chip="esp32")),
    "backup": (lambda engine, said: engine.backup_outcome(PORT, said),
               BackupOutcome(False, message=NOT_GONE, chip="esp32")),
}


@pytest.mark.parametrize("work", sorted(NEXT_TOOLS))
def test_no_next_tool_starts_while_the_reading_may_still_hold_the_port(monkeypatch, work):
    """The reading ended by itself and what it left was not seen gone. The work went on and
    started its next esptool on the same port."""
    kept_backup()
    engine = FlashEngine()
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    script = "\n".join([A_TOOL_OF_THESE_TESTS, *(f"print({line!r})" for line in READ)])
    monkeypatch.setattr(flash_core, "esptool_argv",
                        lambda *words: [sys.executable, "-c", script, *words])
    started, run = [], tool_process.run

    def recorded(argv, on_line, **how):
        started.append([word for word in argv[3:] if word.endswith("flash") or word == "flash_id"])
        return run(argv, on_line, **how)

    monkeypatch.setattr(tool_process, "run", recorded)

    start, record = NEXT_TOOLS[work]
    said = []

    outcome = within(lambda: start(engine, lambda percent, message: said.append(message)))

    assert started == [["flash_id"]], "the reading alone was started"
    assert outcome == record
    assert said[-1] == NOT_GONE, "the work ends with the words"
    assert engine.held_ports() == [PORT]


def test_work_goes_on_to_its_next_tool_once_each_tool_it_left_is_gone():
    engine = FlashEngine()
    first, second = Tree(gone=True), Tree(gone=False)

    with engine._port_guard(PORT, "erase", WORK):
        engine._busy_ports[PORT].held.extend([first, second])
        while_one_is_there = engine._left_on_the_port()
        second.is_gone = True
        once_both_are_gone = engine._left_on_the_port()

    assert (while_one_is_there, once_both_are_gone) == (NOT_GONE, "")
    assert FlashEngine()._left_on_the_port() == "", "work that holds no port left nothing on one"
    assert not engine.is_port_busy(PORT)


#: Each place a flash of a firmware from the list looks at what its tools left on the port: the
#: mode it is asked for, and the step whose tool leaves something there.
LOOKS_OF_A_FLASH = {
    "an app, at the read of its table": ("app", "read_board"),
    "an app, at its write": ("app", "read_partition_table"),
    "a full flash, at its write": ("full", "read_board"),
}


@pytest.mark.parametrize("where", sorted(LOOKS_OF_A_FLASH))
def test_a_flash_held_by_a_tool_left_on_the_port_offers_no_other_mode(monkeypatch, tmp_path,
                                                                      where):
    """An app held at the read of its table offered a full flash, which a held port refuses
    all the same, and which writes the boot chain too."""
    mode, step = LOOKS_OF_A_FLASH[where]
    bench = Bench(monkeypatch, tmp_path, ("esp32", 4), {"old_hardware": build(ESP32)}, MIN_SPIFFS)
    stand_in = getattr(flash_core, step)

    def leaves_a_tool(*args):
        bench.engine._here.work.held.append(Tree(gone=False))
        return stand_in(*args)

    monkeypatch.setattr(flash_core, step, leaves_a_tool)

    outcome = bench.flash(flash_mode=mode, variant="old_hardware")

    assert outcome == FlashOutcome(False, message=NOT_GONE, wrote=False, chip="esp32", mode=mode)
    assert outcome.try_mode == ""
    assert bench.writes == [] and bench.said[-1] == (0, NOT_GONE)


@pytest.mark.parametrize("left_by", ["the package", "the write"])
def test_only_a_tool_run_on_the_port_leaves_something_on_it(monkeypatch, tmp_path, left_by):
    """nrfutil makes a package of an Intel HEX file on this computer and never opens the port.
    What that step left that the app could not see gone ended the flash, told the person to
    unplug the board, and held the port. What the write left, on the port, holds it on."""
    engine = FlashEngine()
    (tmp_path / "fw.hex").write_bytes(INTEL_HEX)
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: f"C:/tools/{program}.exe")
    leaves = {"the package": "genpkg", "the write": "serial"}[left_by]
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process._Tree, "gone",
                        lambda tree: leaves not in tree.process.args[-1])
    started, ended, run, end = [], [], tool_process.run, tool_process._Tree.end

    def recorded(argv, on_line, **how):
        started.append(argv[1:3])
        return run([sys.executable, "-c", f"# {argv[2]}\nprint('done')"], on_line, **how)

    def ending(tree):
        ended.append(tree.process.args[-1].split("\n")[0])
        return end(tree)

    monkeypatch.setattr(tool_process, "run", recorded)
    monkeypatch.setattr(tool_process._Tree, "end", ending)
    profile = FirmwareProfile(backend="nrf_dfu", local_path=str(tmp_path / "fw.hex"),
                              raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})
    said = []

    outcome = within(lambda: engine.flash_outcome(
        PORT, profile, lambda percent, message: said.append(message), work_id=WORK))

    if left_by == "the package":
        assert started == [["dfu", "genpkg"]]
        assert outcome == FlashOutcome(
            False, message="Nothing was written. nrfutil could not make a package of fw.hex.",
            wrote=False)
    else:
        assert started == [["dfu", "genpkg"], ["dfu", "serial"]]
        assert not outcome.ok and outcome.wrote is None and outcome.stopped == "not gone"
        assert "tool finished" in outcome.message
        assert tool_process.NOT_SEEN_GONE in outcome.message
    assert ended == [f"# {leaves}"], "what was not seen gone was ended"
    if left_by == "the package":
        assert f"[note] {tool_process.NOT_SEEN_END}" in said
        assert not any(tool_process.NOT_SEEN_GONE in line or NOT_GONE in line for line in said)
        assert not engine.is_port_busy(PORT) and engine.held_ports() == []
    else:
        assert f"[note] {tool_process.NOT_SEEN_GONE}" in said
        assert engine.held_ports() == [PORT]
        assert engine.busy_words(PORT, "running") == NOT_GONE


def test_a_port_whose_tool_was_seen_to_end_is_free_when_its_work_is(monkeypatch, writing_tool):
    engine = FlashEngine()
    writing_tool("Connecting...")

    board = a_reading_the_app_ends(monkeypatch, engine, "cancelled")

    assert board.why == "cancelled" and not engine.is_port_busy(PORT)


# -- a tool that is not esptool -------------------------------------------------------------------

@pytest.mark.parametrize("code, record", [
    (tool_process.CANCELLED, FlashOutcome(
        False, message="Cancelled while dfu-util.exe was writing. What it had written to the "
                       "board is not known.", wrote=None, stopped="cancelled")),
    (-2, FlashOutcome(
        False, message="The dfu-util.exe tool ended with an error. What is on the board now "
                       "is not known.", wrote=True))],
    ids=["the app ended it", "it ended with -2 by itself"])
def test_another_tool_that_was_cancelled_wrote_what_nobody_knows(monkeypatch, tmp_path, code,
                                                                 record):
    """Only the runner's own answer is a cancel: on Linux and macOS an interrupt ends a tool
    with the same number. The runner says that it ended the tool, as it does."""
    (tmp_path / "fw.dfu").write_bytes(dfuse_file())

    def run_stream(argv, on_line, **_kwargs):
        if code is tool_process.CANCELLED:
            return tool_process.ended_cancelled(on_line, "dfu-util.exe")
        return code

    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "C:/tools/dfu-util.exe")
    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    said = []

    outcome = FlashEngine().flash_outcome(
        PORT, FirmwareProfile(backend="dfu", local_path=str(tmp_path / "fw.dfu")),
        lambda percent, message: said.append(message))

    assert outcome == record
    assert said[-1] == record.message


def a_uf2_drive(monkeypatch, tmp_path, during):
    """A UF2 flash to a drive of the test, whose copy calls *during* first."""
    (tmp_path / "fw.uf2").write_bytes(uf2_file())
    drive = tmp_path / "a drive"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("Model: a board of the test\n", encoding="utf-8")
    copy = shutil.copyfile

    def copied(source, target):
        during()
        return copy(source, target)

    monkeypatch.setattr(flash_engine.shutil, "copyfile", copied)
    return FirmwareProfile(backend="uf2", local_path=str(tmp_path / "fw.uf2"),
                           raw={"uf2_target": str(drive)})


def a_realtek_flash(monkeypatch, tmp_path, during):
    from src.core.backends import rtl8720_backend

    def flashed(*_args, **_how):
        during()
        return rtl8720_backend.RunResult(0, True, 300)

    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool", lambda: "C:/tools/amebad_image_tool.exe")
    monkeypatch.setattr(rtl8720_backend, "flash_ambd", flashed)
    return FirmwareProfile(backend="rtl8720", local_path=str(tmp_path))


#: The work that is not on the runner, and that nothing the app has can stop, by what it is.
CANNOT_BE_STOPPED = {"a copy to a UF2 drive": a_uf2_drive, "the Realtek tool": a_realtek_flash}


@pytest.mark.parametrize("work", sorted(CANNOT_BE_STOPPED))
def test_work_that_cannot_be_stopped_says_so_and_goes_on_to_its_end(monkeypatch, tmp_path, work):
    """A cancel of such work answered that a stop was asked, or with the word that it stops a
    write in its middle, and nothing stopped it."""
    engine = FlashEngine()
    seen = []

    def during():
        seen.extend([engine.cancel(PORT), engine.cancel(PORT, meant=True)])
        engine.cancel_all()
        seen.append(tool_process.stop_asked() or engine._busy_ports[PORT].stop.is_set())

    profile = CANNOT_BE_STOPPED[work](monkeypatch, tmp_path, during)

    outcome = engine.flash_outcome(PORT, profile, work_id=WORK)

    assert seen == ["cannot stop", "cannot stop", False]
    assert outcome.ok and outcome.stopped == ""


# -- a flash with no port -------------------------------------------------------------------------

def test_a_flash_with_no_port_that_was_cancelled_leaves_nothing_held(monkeypatch, tmp_path):
    """A flash with no port is held under the name of its tool while it runs, and the tool is
    handed no port. What the app ended of that tool and did not see gone held the name on, so
    the next flash through the tool was refused as if one still ran, and a port was said to be
    held that no flash had."""
    engine = FlashEngine()
    (tmp_path / "fw.dfu").write_bytes(dfuse_file())
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: f"C:/tools/{program}.exe")
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0)
    monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    script = "\n".join([A_TOOL_OF_THESE_TESTS, "import time", "print('Download', flush=True)",
                        "time.sleep(600)"])
    run = tool_process.run
    monkeypatch.setattr(tool_process, "run", lambda argv, on_line, **how: run(
        [sys.executable, "-c", script], on_line, **how))
    held = flash_backends.held_as("dfu")
    answered, said = [], []

    def progress(percent, message):
        said.append(message)
        if message == "Download" and not answered:
            answered.append(engine.cancel(held, WORK, meant=True))

    profile = FirmwareProfile(backend="dfu", local_path=str(tmp_path / "fw.dfu"))
    try:
        outcome = within(lambda: engine.flash_outcome("", profile, progress, work_id=WORK))
    finally:
        for process in tools_of_these_tests():
            process.kill()

    assert answered == ["asked"]
    assert (outcome.stopped, outcome.wrote) == ("cancelled", None)
    assert any(line.endswith(tool_process.NOT_SEEN_END) for line in said)
    assert not any(tool_process.NOT_SEEN_GONE in line for line in said)
    assert not engine.is_port_busy(held)
    assert (engine.active_ports(), engine.held_ports()) == ([], [])


# -- a download a cancelled flash used ------------------------------------------------------------

#: A raw binary that hackrf_spiflash takes, kept under a name of its own in the suite's store.
RAW, RAW_NAME = b"\x5a" * 64 + b"a build of a cancelled flash", "fw-of-a-cancelled-flash.bin"


class _ARelease:
    """The release of a firmware that hackrf_spiflash writes, with one build."""

    def __init__(self):
        url = f"https://github.com/someone/firmware/releases/download/v1/{RAW_NAME}"
        self.build = {"name": RAW_NAME, "url": url, "chip": "", "label": "the one build",
                      "size": len(RAW), "digest": "sha256:" + hashlib.sha256(RAW).hexdigest()}

    def latest_release(self):
        return ("v1", [self.build])

    def variants_for_chip(self, assets, chip):
        return list(assets)


@pytest.mark.parametrize("seen_gone", [True, False], ids=["seen gone", "not seen gone"])
def test_a_download_a_cancelled_flash_used_can_be_deleted_however_its_tool_ended(
        monkeypatch, seen_gone):
    """A flash holds the file it downloads by its name while it fetches, checks and copies it,
    and a delete of the file waits for nobody: it is refused while the hold is had. The tool
    writes the flash's own copy, so the hold is let go of before the tool starts. A cancel that
    ends the tool, and a tool that the app did not see gone, leave the kept file free."""
    release = _ARelease()
    serve(monkeypatch, {release.build["url"]: RAW})
    monkeypatch.setattr(flash_core, "PROFILES", {"a-firmware": release})
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: release)
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: f"C:/tools/{program}.exe")
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0 if not seen_gone else tool_process.GONE_WAIT)
    if not seen_gone:
        monkeypatch.setattr(tool_process._Tree, "gone", lambda tree: False)
    script = "\n".join([A_TOOL_OF_THESE_TESTS, "import time", "print('Writing', flush=True)",
                        "time.sleep(600)"])
    run = tool_process.run
    monkeypatch.setattr(tool_process, "run", lambda argv, on_line, **how: run(
        [sys.executable, "-c", script], on_line, **how))
    hold = flash_core._path_lock(os.path.join(flash_core.cache_dir(), RAW_NAME))
    engine = FlashEngine()
    free_while_it_ran = []

    def progress(percent, message):
        if message == "Writing" and not free_while_it_ran:
            free_while_it_ran.append(hold.acquire(blocking=False))
            if free_while_it_ran[0]:
                hold.release()
            assert engine.cancel(PORT, WORK, meant=True) == "asked"

    profile = FirmwareProfile(backend="hackrf_spiflash", core_id="a-firmware")
    try:
        outcome = within(lambda: engine.flash_outcome(PORT, profile, progress, work_id=WORK))
    finally:
        for process in tools_of_these_tests():
            process.kill()

    assert outcome.stopped == ("cancelled" if seen_gone else "not gone")
    assert free_while_it_ran == [True]
    assert flash_core.delete_download(RAW_NAME) is True
    assert not Path(downloads.folder(), RAW_NAME).exists()
