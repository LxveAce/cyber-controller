"""qFlipper-cli discovers the device itself. Even requests for different ports can reach the same
Flipper, so the engine and workspace share one reservation.

Two threads overlap inside a fake CLI. No process starts, no port opens and nothing is fetched.
"""
from __future__ import annotations

import tempfile
import threading
from pathlib import Path

import pytest

from src.core import flash_core, flash_engine, qflipper_tool, tool_process
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from src.ui.web import server_lifecycle
from tests.test_web_send_gate import HDR, _creds, rig, settings  # noqa: F401
from tests.tool_file_vectors import flipper_package

CLI = "C:/tools/qFlipper-cli.exe"
PORT = "PORT-OF-A-TEST"
#: The port of a second flash: two Flippers on two ports are still one hold.
SECOND_PORT = "COM3"
#: The engine's flash of a Flipper firmware, beside the workspace's five operations.
FLASH = "flash"
OPS = ("update", "restore", "erase", "wipe", "backup")
RUNS = (FLASH, *OPS)
#: How each run is named to a run that is refused while it holds the Flipper.
NAMED = {FLASH: "firmware flash", **{op: f"qFlipper {op}" for op in OPS}}
#: The first word of each run's command after the options, by which the stand-in knows it.
COMMAND = {FLASH: "firmware", "update": "--update-channel", "restore": "restore",
           "erase": "erase", "wipe": "wipe", "backup": "backup"}


def busy(first: str) -> str:
    return (f"A {NAMED[first]} is running on the Flipper. Wait for it to end, then try "
            "again.")


@pytest.fixture(autouse=True)
def _nothing_waits_for_long(monkeypatch):
    """Fail on a leaked reservation and free it before the next test."""
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0)
    yield
    left = qflipper_tool._RUNNING
    qflipper_tool._RUNNING = ""
    assert left == "", f"the Flipper is still held for {left}"


class Tool:
    """Only the first matching call blocks. Wait for entered before racing it and set finish to
    release it.
    """

    def __init__(self, monkeypatch, held: str = ""):
        self.held, self.started = held, []
        self.entered, self.finish = threading.Event(), threading.Event()
        monkeypatch.setattr(flash_core, "_run_stream", self.run)

    def run(self, argv, on_line, *, result=False):
        run = next(name for name, word in COMMAND.items() if word in argv)
        self.started.append(run)
        if run == self.held and self.started.count(run) == 1:
            self.entered.set()
            assert self.finish.wait(timeout=60), "the test never let the tool end"
        return flash_core.StreamResult(0, True)


class Flipper:
    """Keep flash staging folders under temp."""

    def __init__(self, web, monkeypatch, tmp_path):
        monkeypatch.setattr(qflipper_tool, "find_qflipper",
                            lambda: qflipper_tool.QFlipperTools(CLI, None, "PATH"))
        self.temp = tmp_path / "temp"
        self.temp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(self.temp))
        self.package = flipper_package(tmp_path / "fw.tgz")
        self.folder = tmp_path / "backup"
        self.folder.mkdir()
        self.engine = FlashEngine()
        self.marked = []
        mark = self.engine._writing

        def marking(stoppable=True):
            self.marked.append(threading.current_thread().name)
            return mark(stoppable)

        monkeypatch.setattr(self.engine, "_writing", marking)
        web.start()
        self.web = web

    def ask(self, run: str, port: str = PORT):
        """Each workspace request gets its own client so two requests can overlap."""
        if run == FLASH:
            return self.engine.flash_outcome(
                port, FirmwareProfile(backend="qflipper", local_path=str(self.package)))
        client = self.web.app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = self.web.app.extensions["cc_web_credentials"].generation
            session["csrf"] = "tok"
        body = {"op": run, "confirm": True}
        if run in ("backup", "restore"):
            body["path"] = str(self.folder)
        answer = client.post("/api/qflipper/control", json=body, headers=HDR)
        return answer.status_code, answer.get_json()

    def packages_made(self) -> list[str]:
        return sorted(path.name for path in self.temp.iterdir()
                      if path.name.startswith(qflipper_tool.PACKAGE_FOLDER))


def went(run: str, answer) -> bool:
    if run == FLASH:
        return answer == FlashOutcome(True, wrote=True)
    return answer[0] == 200 and answer[1]["ok"] is True


def refused(run: str, answer, first: str) -> bool:
    if run == FLASH:
        return answer == FlashOutcome(False, message="Nothing was written. " + busy(first),
                                      wrote=False)
    return answer == (409, {"error": busy(first)})


@pytest.fixture
def flipper(rig, monkeypatch, tmp_path):  # noqa: F811
    return Flipper(rig, monkeypatch, tmp_path)


@pytest.mark.parametrize("first, second", [(first, second) for first in RUNS for second in RUNS],
                         ids=[f"{second} while {first} runs" for first in RUNS
                              for second in RUNS])
def test_a_second_run_of_qflipper_is_refused_while_one_runs_and_goes_after(
        flipper, monkeypatch, first, second):
    tool = Tool(monkeypatch, held=first)
    answers = []
    running = threading.Thread(target=lambda: answers.append(flipper.ask(first)),
                               name="the first run", daemon=True)
    running.start()
    try:
        assert tool.entered.wait(timeout=60), "the first run never started its tool"
        answer = flipper.ask(second, SECOND_PORT)

        assert refused(second, answer, first), answer
        assert tool.started == [first]
        assert len(flipper.packages_made()) == (first == FLASH)
        assert threading.current_thread().name not in flipper.marked
    finally:
        tool.finish.set()
        running.join(timeout=60)
    assert not running.is_alive()
    (answer,) = answers
    assert went(first, answer), answer

    after = flipper.ask(second, SECOND_PORT)

    assert went(second, after), after
    assert tool.started == [first, second]
    assert flipper.packages_made() == []


@pytest.mark.parametrize("run", RUNS)
def test_one_run_of_qflipper_alone_goes_as_before(flipper, monkeypatch, run):
    tool = Tool(monkeypatch)

    answer = flipper.ask(run)

    if run == FLASH:
        assert answer == FlashOutcome(True, wrote=True)
    else:
        assert answer == (200, {"ok": True, "op": run, "rc": 0, "wrote": run != "backup",
                                "log": []})
    assert tool.started == [run]


def cannot_be_started(argv, on_line, *, result=False):
    return flash_core.StreamResult(tool_process.NOT_STARTED, True)


def raises(argv, on_line, *, result=False):
    raise RuntimeError("the stand-in of qFlipper-cli broke")


def cancelled(argv, on_line, *, result=False):
    return flash_core.StreamResult(tool_process.CANCELLED, True)


def cut_by_time(argv, on_line, *, result=False):
    return flash_core.StreamResult(tool_process.TIMED_OUT, True)


def interrupted(argv, on_line, *, result=False):
    raise KeyboardInterrupt


ENDINGS = {"the tool cannot be started": cannot_be_started, "the tool raises": raises,
           "the run is cancelled": cancelled, "the run is cut by time": cut_by_time,
           "the thread is interrupted": interrupted}


@pytest.mark.parametrize("run", (FLASH, "wipe", "backup"))
@pytest.mark.parametrize("ending", ENDINGS)
def test_the_flipper_is_let_go_however_a_run_ends(flipper, monkeypatch, run, ending):
    monkeypatch.setattr(flash_core, "_run_stream", ENDINGS[ending])
    flipper.web.app.testing = False
    try:
        flipper.ask(run)
    except KeyboardInterrupt:
        assert ending == "the thread is interrupted"
    tool = Tool(monkeypatch)

    for each in RUNS:
        assert went(each, flipper.ask(each)), each
    assert tool.started == list(RUNS)
    assert flipper.packages_made() == []


def test_a_flash_refused_for_a_run_on_the_flipper_leaves_no_folder_of_its_own(
        flipper, monkeypatch):
    """A refused flash still has to clean up the package it unpacked before asking for the Flipper.
    """
    tool = Tool(monkeypatch, held="wipe")
    made = []
    extract = flash_engine.qflipper_tool.extract_firmware_dfu

    def noted(path, folder):
        made.append(Path(folder))
        return extract(path, folder)

    monkeypatch.setattr(flash_engine.qflipper_tool, "extract_firmware_dfu", noted)
    answers = []
    running = threading.Thread(target=lambda: answers.append(flipper.ask("wipe")), daemon=True)
    running.start()
    try:
        assert tool.entered.wait(timeout=60)
        answer = flipper.ask(FLASH)
    finally:
        tool.finish.set()
        running.join(timeout=60)

    assert refused(FLASH, answer, "wipe")
    (folder,) = made
    assert folder.parent == flipper.temp and not folder.exists()


class TakenAtTheLock:
    """Another run takes the Flipper just before this one acquires the lock."""

    def __init__(self):
        self.lock, self.entered = threading.Lock(), 0

    def __enter__(self):
        self.lock.acquire()
        self.entered += 1
        if self.entered == 1:
            qflipper_tool._RUNNING = "qFlipper wipe"

    def __exit__(self, *exc):
        self.lock.release()


def test_the_hold_is_looked_at_and_taken_under_its_lock(monkeypatch):
    """Checking and claiming the Flipper must happen under the same lock."""
    at_the_lock = TakenAtTheLock()
    monkeypatch.setattr(qflipper_tool, "_RUNNING_LOCK", at_the_lock)
    try:
        with pytest.raises(qflipper_tool.FlipperBusy) as refused:
            with qflipper_tool.the_flipper("firmware flash"):
                pytest.fail("the second run was let through the hold")
        assert str(refused.value) == busy("wipe")
        assert at_the_lock.entered == 1
    finally:
        qflipper_tool._RUNNING = ""
