"""On every route that writes a Flipper's firmware, qFlipper-cli is found or fetched and the
firmware is taken out of its package first, then the Flipper is held, then the write is
marked, then qFlipper-cli is started. A stop is heard while qFlipper is fetched. No tool runs,
no port opens and nothing is downloaded: the board, the release, the download, the answers of
the update server and qFlipper-cli are stood in for.
"""
from __future__ import annotations

import hashlib
import http.client
import io
import os
import tarfile
import threading
import time
import zipfile

import pytest

from src.core import downloads, flash_badges, flash_core, qflipper_tool, tool_process
from src.core.flash_engine import STOPPED_CANCELLED, FirmwareProfile, FlashEngine
from tests.test_tool_start_states_what_it_touches import FLIPPER_ROUTES, PORT, a_flipper_flash

REAL_PROVISION = qflipper_tool.provision_qflipper


def a_flipper_profile_written_for_esptool(monkeypatch, tmp_path):
    """A Flipper firmware flashed the esptool way, with qFlipper-cli on the computer at the
    first look and gone at every look after it. Returns the engine, the profile, the CLI and
    the record of what happened, in order."""
    happened = []
    engine, profile, cli = a_flipper_flash(monkeypatch, tmp_path, "esptool",
                                           lambda: pytest.fail("qFlipper-cli was fetched"))
    looks = []

    def find(*_a, **_k):
        looks.append(cli)
        happened.append("looked")
        return qflipper_tool.QFlipperTools(cli=cli if len(looks) == 1 else None, gui=None,
                                           source="provisioned")

    make = tool_process._write_mark

    def marked(label, live):
        happened.append("marked")
        return make(label, live)

    def popen(argv, *args, **kwargs):
        if argv[0] != cli:
            raise OSError("no process is created in this test")
        held = True
        try:
            with qflipper_tool.the_flipper("a second run"):
                held = False
        except qflipper_tool.FlipperBusy:
            pass
        happened.append(("started", argv[0], argv[-1].endswith(".dfu"), held))
        raise OSError("no process is created in this test")

    monkeypatch.setattr(qflipper_tool, "find_qflipper", find)
    monkeypatch.setattr(tool_process, "_write_mark", marked)
    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)
    monkeypatch.setattr(flash_core, "_qflipper_install",
                        lambda *a, **k: pytest.fail("the profile door was called"))
    return engine, profile, cli, happened


def test_the_esptool_route_holds_the_flipper_marks_after_its_one_look_and_starts_the_cli(
        monkeypatch, tmp_path):
    engine, profile, cli, happened = a_flipper_profile_written_for_esptool(monkeypatch, tmp_path)
    said = []

    outcome = engine.flash_outcome(PORT, profile, lambda pct, line: said.append(str(line)))

    assert happened == ["looked", "marked", ("started", cli, True, True)]
    assert outcome.ok is False and outcome.wrote is False and outcome.chip == "esp32"
    assert outcome.message == flash_core.tool_not_started(cli)
    assert flash_core.tool_not_started("esptool") not in said


def test_the_esptool_route_refuses_a_busy_flipper_with_nothing_marked_or_started(
        monkeypatch, tmp_path):
    engine, profile, cli, happened = a_flipper_profile_written_for_esptool(monkeypatch, tmp_path)

    with qflipper_tool.the_flipper("backup"):
        outcome = engine.flash_outcome(PORT, profile)

    assert happened == ["looked"]
    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message == ("Nothing was written. A backup is running on the Flipper. Wait "
                               "for it to end, then try again.")
    with qflipper_tool.the_flipper("firmware flash"):
        pass


def a_portable_zip() -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zf:
        zf.writestr("qFlipper/qFlipper-cli.exe", b"CLI OF A TEST")
        zf.writestr("qFlipper/readme.txt", os.urandom(4096))
    return data.getvalue()


class AnAnswer:
    """The update server's answer to the download, read a piece at a time. *heard* is told of
    each piece as it is read."""

    def __init__(self, body: bytes, heard):
        self.pieces = [body[i:i + 1024] for i in range(0, len(body), 1024)]
        self.read_pieces = 0
        self.heard = heard
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, _size=-1):
        if self.read_pieces == len(self.pieces):
            return b""
        piece = self.pieces[self.read_pieces]
        self.read_pieces += 1
        self.heard(self.read_pieces)
        return piece


def a_fetch_stood_in_for(monkeypatch, tmp_path, heard):
    """The real fetch of qFlipper into *tmp_path*, which can fetch on any system and whose CLI
    launches, with the download answered by an ``AnAnswer``."""
    body = a_portable_zip()
    answer = AnAnswer(body, heard)
    monkeypatch.setattr(qflipper_tool, "provision_qflipper", REAL_PROVISION)
    monkeypatch.setattr(qflipper_tool, "can_provision", lambda: True)
    monkeypatch.setattr(qflipper_tool, "_launches", lambda cli: True)
    monkeypatch.setattr(qflipper_tool, "_resolve_portable", lambda log, timeout: (
        "https://example.invalid/q.zip", hashlib.sha256(body).hexdigest(), "9.9.9"))
    monkeypatch.setattr(qflipper_tool.urllib.request, "urlopen",
                        lambda request, timeout=None: answer)
    folder = tmp_path / "qflipper-home"
    monkeypatch.setenv("CC_QFLIPPER_DIR", str(folder))
    return answer, folder


@pytest.mark.parametrize("backend", FLIPPER_ROUTES)
def test_a_cancel_during_the_download_is_heard_at_the_next_piece(
        monkeypatch, tmp_path, backend):
    engine, profile, cli = a_flipper_flash(monkeypatch, tmp_path, backend, lambda: None)
    answers = []

    def heard(pieces):
        if pieces == 1:
            answers.append(engine.cancel(PORT))

    answer, folder = a_fetch_stood_in_for(monkeypatch, tmp_path, heard)
    started = []

    def popen(argv, *args, **kwargs):
        started.append(list(argv))
        raise OSError("no process is created in this test")

    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)

    outcome = engine.flash_outcome(PORT, profile)

    assert len(answers) == 1 and answer.read_pieces == 1
    assert (outcome.ok, outcome.wrote, outcome.stopped) == (False, False, STOPPED_CANCELLED)
    assert [argv for argv in started if argv[0].endswith("qFlipper-cli.exe")] == []
    assert sorted(os.listdir(folder)) == []


@pytest.mark.parametrize("backend", FLIPPER_ROUTES)
def test_a_fetch_that_fails_after_a_cancel_ends_the_flash_cancelled_and_says_why(
        monkeypatch, tmp_path, backend):
    def fails():
        engine.cancel(PORT)
        raise RuntimeError("the line to the update server dropped")

    engine, profile, cli = a_flipper_flash(monkeypatch, tmp_path, backend, fails)
    said = []

    outcome = engine.flash_outcome(PORT, profile, lambda pct, line: said.append(str(line)))

    assert (outcome.ok, outcome.wrote, outcome.stopped) == (False, False, STOPPED_CANCELLED)
    assert any("the line to the update server dropped" in line for line in said)


def test_a_fetch_with_no_work_on_the_thread_reads_every_piece(monkeypatch, tmp_path):
    answer, folder = a_fetch_stood_in_for(monkeypatch, tmp_path, lambda pieces: None)
    monkeypatch.setattr(downloads, "_SAY_EVERY_SECONDS", 0)
    said = []

    cli = qflipper_tool.provision_qflipper(said.append)

    assert answer.read_pieces == len(answer.pieces) > 1
    assert any(line.startswith("[arriving] qFlipper 9.9.9 portable: ") for line in said)
    assert cli == os.path.join(str(folder), "9.9.9", "qFlipper", "qFlipper-cli.exe")
    assert sorted(os.listdir(folder)) == ["9.9.9"]


def a_dfu(tmp_path) -> str:
    dfu = tmp_path / "firmware.dfu"
    dfu.write_bytes(b"DfuSe" + bytes(64))
    return str(dfu)


def test_a_write_without_a_mark_is_refused(tmp_path):
    with pytest.raises(TypeError):
        qflipper_tool.write_firmware("qFlipper-cli", a_dfu(tmp_path), print)


def test_a_write_with_the_mark_of_ended_work_starts_no_process(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(tool_process.subprocess, "Popen",
                        lambda argv, *a, **k: started.append(argv) or pytest.fail("started"))
    mark = tool_process._write_mark("a write of the test", lambda: False)

    with pytest.raises(tool_process.StaleMark):
        qflipper_tool.write_firmware("qFlipper-cli", a_dfu(tmp_path), print, mark)

    assert started == []


def test_a_write_with_no_cli_says_so_and_starts_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(tool_process, "run", lambda *a, **k: pytest.fail("started"))
    said = []

    code = qflipper_tool.write_firmware(
        "", a_dfu(tmp_path), said.append,
        tool_process._write_mark("a write of the test", lambda: True))

    assert code == 1
    assert said == ["[error] qFlipper-cli not found. CC can install it for you (Flipper tab → "
                    "Get qFlipper), or install qFlipper from https://flipperzero.one/update."]


def test_a_write_of_a_package_names_where_its_firmware_is_taken_out(monkeypatch, tmp_path):
    monkeypatch.setattr(tool_process, "run", lambda *a, **k: pytest.fail("started"))
    said = []

    code = qflipper_tool.write_firmware(
        "qFlipper-cli", str(tmp_path / "f7-update.tgz"), said.append,
        tool_process._write_mark("a write of the test", lambda: True))

    assert code == 1
    assert len(said) == 1 and "extract_firmware_dfu" in said[0]


def test_the_default_runner_is_handed_a_command_that_carries_the_mark(monkeypatch, tmp_path):
    handed = []

    def run(command, on_line, **how):
        handed.append(command)
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    mark = tool_process._write_mark("a write of the test", lambda: True)
    dfu = a_dfu(tmp_path)

    assert qflipper_tool.write_firmware("qFlipper-cli", dfu, print, mark) == 0

    [command] = handed
    assert isinstance(command, tool_process.Command)
    assert command.touches is mark
    assert command == ["qFlipper-cli", "-d", "1", "firmware", dfu]


def test_the_version_of_qflipper_is_asked_as_a_start_that_touches_this_computer(monkeypatch):
    handed = []

    def run(command, on_line, **how):
        handed.append(command)
        return 0

    monkeypatch.setattr(tool_process, "run", run)

    assert qflipper_tool._launches("qFlipper-cli") is True

    [command] = handed
    assert isinstance(command, tool_process.Command)
    assert command.touches is tool_process.Touch.COMPUTER


class ATrickle(io.RawIOBase):
    """A server's answer, of no stated length, whose body comes a byte a millisecond and never
    ends. A read that waits for more than has come waits here, as one on a socket would."""

    def __init__(self):
        self.head = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream"
                               b"\r\n\r\n")
        self.began = time.monotonic()

    def readable(self):
        return True

    def readinto(self, buffer):
        piece = self.head.read(1)
        if not piece:
            if time.monotonic() - self.began > 20:
                raise AssertionError("the answer was still read 20 seconds after it began")
            time.sleep(0.001)
            piece = b"x"
        buffer[0:1] = piece
        return 1


class ATrickleSocket:
    def makefile(self, mode):
        return io.BufferedReader(ATrickle(), 1)


def a_trickle(request, timeout=None) -> http.client.HTTPResponse:
    answer = http.client.HTTPResponse(ATrickleSocket())
    answer.begin()
    return answer


def ended_by_the_stop(monkeypatch, tmp_path, answers) -> float:
    """Run the real fetch of qFlipper for work whose stop is asked 0.3 seconds after it
    begins, with every request answered by *answers*, and give how long after the stop it
    ended. Nothing is left in the folder of the fetch."""
    monkeypatch.setattr(qflipper_tool, "can_provision", lambda: True)
    monkeypatch.setattr(qflipper_tool, "_launches", lambda cli: pytest.fail("launched"))
    monkeypatch.setattr(qflipper_tool.urllib.request, "urlopen", answers)
    folder = tmp_path / "qflipper-home"
    stop, asked = threading.Event(), []

    def ask():
        asked.append(time.monotonic())
        stop.set()

    timer = threading.Timer(0.3, ask)
    timer.start()
    try:
        with downloads.for_work(stop), tool_process.for_work(stop):
            with pytest.raises(downloads.Cancelled):
                qflipper_tool.provision_qflipper(directory=str(folder))
        ended = time.monotonic()
    finally:
        timer.cancel()
    assert asked and sorted(os.listdir(folder)) == []
    return ended - asked[0]


def test_a_download_that_sends_a_little_for_ever_ends_by_the_stop(monkeypatch, tmp_path):
    monkeypatch.setattr(qflipper_tool, "_resolve_portable", lambda log, timeout: (
        "https://example.invalid/q.zip", "00" * 32, "9.9.9"))

    assert ended_by_the_stop(monkeypatch, tmp_path, a_trickle) < 2


def test_an_index_that_sends_a_little_for_ever_ends_by_the_stop(monkeypatch, tmp_path):
    def answers(request, timeout=None):
        if request.full_url != qflipper_tool._DIRECTORY_URL:
            pytest.fail("the download was asked for after a stop")
        return a_trickle(request)

    assert ended_by_the_stop(monkeypatch, tmp_path, answers) < 2


@pytest.mark.parametrize("backend", FLIPPER_ROUTES)
def test_an_empty_firmware_in_its_package_is_refused_before_the_flipper_is_held(
        monkeypatch, tmp_path, backend):
    cli = str(tmp_path / "qFlipper-cli.exe")
    engine, profile, _cli = a_flipper_flash(monkeypatch, tmp_path, backend, lambda: cli)
    package = tmp_path / "flipper-z-f7-update.tgz"
    with tarfile.open(package, "w:gz") as tar:
        tar.addfile(tarfile.TarInfo("f7-update/firmware.dfu"), io.BytesIO(b""))
    happened = []

    def held(run):
        happened.append("held")
        raise AssertionError("the Flipper was held")

    def marked(label, live):
        happened.append("marked")
        raise AssertionError("the write was marked")

    def popen(argv, *args, **kwargs):
        if argv[0] == cli:
            happened.append("started")
        raise OSError("no process is created in this test")

    monkeypatch.setattr(qflipper_tool, "the_flipper", held)
    monkeypatch.setattr(tool_process, "_write_mark", marked)
    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)

    outcome = engine.flash_outcome(PORT, profile)

    assert happened == []
    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message == (f"Nothing was written. The firmware.dfu in {package.name} is "
                               "empty or cannot be read, so there is nothing in it to write.")


def test_no_shipped_profile_sends_a_flipper_core_down_the_esptool_route():
    """Every shipped profile whose core writes with qFlipper-cli is flashed by the qFlipper
    backend. The esptool way to such a core is open only to a profile a person writes."""
    engine, flippers = FlashEngine(), {}
    for path in flash_badges.profiles().values():
        profile = FirmwareProfile.from_file(path)
        core = flash_core.PROFILES.get(profile.core_id)
        if getattr(core, "backend", "") == "qflipper":
            flippers[path.name] = engine._backend_for(profile)

    assert flippers == {"flipper_momentum.json": "qflipper",
                        "flipper_roguemaster.json": "qflipper",
                        "flipper_unleashed.json": "qflipper"}
