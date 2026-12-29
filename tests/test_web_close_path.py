"""Closing the app stops what can be stopped, waits for a flash, and never waits without limit.

Each test puts work in flight through its real route with an inert device, then closes the app
the way a shell does: through the real loopback server for the desktop window, through
``launch_web`` for browser mode.
"""

from __future__ import annotations

import inspect
import logging
import math
import subprocess
import sys
import threading
import time
import types

import psutil
import pytest
import werkzeug.serving

from src.core import crack_pipeline, flash_core, tool_bundle, tool_installer, tool_process
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from src.core.lifecycle import CallbackScope
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
from src.models.capture import CaptureRecord
from src.models.device import Device
from src.ui.web import app as webapp
from src.ui.web import server_lifecycle
from src.ui.web.server_lifecycle import DesktopCleanupError, WorkTracker

PORT = "COM_CLOSE_TEST"
# How long a close may take and still count as prompt. The waits these tests expect are far shorter.
PROMPT = 5.0


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch, data_root, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "close-test")
    monkeypatch.setenv("CC_WEB_PASS", "synthetic-test-credential")
    for name in ("CC_WEB_ALLOW_LAN", "CC_WEB_HOST_SHELL", "CC_WEB_CERT", "CC_WEB_KEY",
                 "CC_WEB_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(werkzeug.serving.WSGIRequestHandler, "log_request", lambda *a, **k: None)


class InertConnection:
    port = PORT
    is_connected = True

    def __init__(self):
        self.sent = []

    def on_line(self, callback):
        pass

    def remove_line_callback(self, callback):
        pass

    def disconnect(self):
        self.is_connected = False

    def write(self, command):
        self.sent.append(command)


@pytest.fixture
def desktop(monkeypatch):
    """Open the real desktop server with one inert device and an authenticated client."""
    servers = []

    def open_desktop(macro_recorder=None):
        dm, engine, bus, conn = DeviceManager(), FlashEngine(), EventBus(), InertConnection()
        dm.add_device(Device(port=conn.port, firmware="marauder"))
        dm._connections[conn.port] = conn
        monkeypatch.setattr(dm, "scan_ports", dm.list_devices)
        if macro_recorder is not None:
            create_app = webapp.create_app
            monkeypatch.setattr(webapp, "create_app", lambda *args, **kwargs: create_app(
                *args, macro_recorder=macro_recorder, **kwargs))
        server = webapp.create_desktop_server(dm, engine, bus, TargetPool(bus),
                                              desktop_token="synthetic-bootstrap")
        servers.append(server)
        server.start()
        assert server.wait_ready()
        app = server._server.app
        client = app.test_client()
        assert client.get("/desktop-auth?token=synthetic-bootstrap").status_code == 302
        with client.session_transaction() as session:
            csrf = session["csrf"]
        return types.SimpleNamespace(
            server=server, app=app, engine=engine, conn=conn,
            post=lambda path, body: client.post(path, json=body, headers={"X-CSRF-Token": csrf}))

    yield open_desktop
    for server in servers:
        server.close()


class Closing:
    """Run ``server.close()`` on its own thread: a close that hangs fails one test, not the run."""

    def __init__(self, server):
        self.error = None
        self._thread = threading.Thread(target=self._close, args=(server,), daemon=True)
        self._thread.start()

    def _close(self, server):
        try:
            server.close()
        except BaseException as error:  # noqa: BLE001 - the test inspects whatever close raised
            self.error = error

    def finished_within(self, seconds):
        self._thread.join(seconds)
        return not self._thread.is_alive()


def wait_until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the test did not reach its starting state"
        time.sleep(0.01)


def start_crack(live, tmp_path, engine, expect=202):
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("password1\n", encoding="utf-8")
    line = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"
    record = CaptureRecord(bssid="fc:69:0c:15:82:64", ssid="netbyte", hc22000_line=line)
    live.app.config["cc_hub"].captures.add(record)
    response = live.post("/api/crack/run", {"consent": True, "capture_key": record.key,
                                            "wordlist": str(wordlist), "engine": engine})
    if expect is not None:
        assert response.status_code == expect
    return response


def hold_native_crack(monkeypatch):
    """Replace the native engine with one that runs until its stop flag is set."""
    cracking, stopped, release = threading.Event(), threading.Event(), threading.Event()

    def run_native(_capture, _wordlist, _on_line, bssid="", should_stop=None):
        cracking.set()
        while not should_stop() and not release.is_set():
            time.sleep(0.01)
        if should_stop():
            stopped.set()
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "run_native", run_native)
    return cracking, stopped, release


class FakeToolProcess:
    def __init__(self):
        self.terminated = threading.Event()

    def terminate(self):
        self.terminated.set()


def start_flash(open_desktop, monkeypatch):
    """Start a flash through the real route. The fake engine holds it until ``release`` is set."""
    flashing, release, finished = threading.Event(), threading.Event(), threading.Event()

    def flash(*_args, **_kwargs):
        flashing.set()
        release.wait()
        finished.set()
        return FlashOutcome(True)

    # A file the firmware list reads: the flash route refuses a profile it cannot read.
    readable = webapp.flash_badges.PROFILES_DIR / "bruce.json"
    monkeypatch.setattr(webapp, "_load_profiles", lambda: {"synthetic": readable})
    live = open_desktop()
    monkeypatch.setattr(live.engine, "load_profile", lambda _path: types.SimpleNamespace())
    monkeypatch.setattr(live.engine, "flash_outcome", flash)
    assert live.post("/api/flash", {"port": PORT, "profile_id": "synthetic"}).status_code == 200
    assert flashing.wait(5)
    return live, release, finished


def test_close_stops_a_native_crack(desktop, monkeypatch, tmp_path):
    cracking, stopped, release = hold_native_crack(monkeypatch)
    live = desktop()
    start_crack(live, tmp_path, "native")
    assert cracking.wait(5)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close is still waiting for the crack"
        assert closing.error is None and stopped.is_set()
    finally:
        release.set()
        closing.finished_within(10)


def test_close_terminates_the_crack_tool_and_any_tool_started_after_the_stop(
        desktop, monkeypatch, tmp_path):
    first, cracker = FakeToolProcess(), FakeToolProcess()
    running, release = threading.Event(), threading.Event()

    def run_hashcat(_hash_file, _wordlist, _on_line, tools=None, on_proc=None):
        on_proc(first)
        running.set()
        while not first.terminated.is_set() and not release.is_set():
            time.sleep(0.01)
        # A pipeline starts its next tool after the first one exits, here after the stop.
        on_proc(cracker)
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: {})
    monkeypatch.setattr(crack_pipeline, "run_hashcat", run_hashcat)
    live = desktop()
    start_crack(live, tmp_path, "hashcat")
    assert running.wait(5)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close is still waiting for the crack"
        assert closing.error is None
        assert first.terminated.is_set()
        assert cracker.terminated.is_set(), "a tool started after the stop kept running"
    finally:
        release.set()
        closing.finished_within(10)


def test_close_terminates_a_real_tool_process(desktop, monkeypatch, tmp_path):
    spawned = []

    def run_hashcat(_hash_file, _wordlist, _on_line, tools=None, on_proc=None):
        tool = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        spawned.append(tool)
        on_proc(tool)
        tool.wait()
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: {})
    monkeypatch.setattr(crack_pipeline, "run_hashcat", run_hashcat)
    live = desktop()
    start_crack(live, tmp_path, "hashcat")
    wait_until(lambda: spawned)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close is still waiting for the crack"
        assert closing.error is None
        assert spawned[0].poll() is not None, "the tool process is still running"
    finally:
        for tool in spawned:
            tool.kill()
        closing.finished_within(10)


def test_close_gives_up_on_work_that_ignores_the_stop_and_names_it(desktop, monkeypatch, tmp_path):
    monkeypatch.setattr(server_lifecycle, "STOP_WAIT_SECONDS", 0.3)
    cracking, release = threading.Event(), threading.Event()

    def run_native(_capture, _wordlist, _on_line, bssid="", should_stop=None):
        cracking.set()
        release.wait()
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "run_native", run_native)
    live = desktop()
    start_crack(live, tmp_path, "native")
    assert cracking.wait(5)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close has no limit on work that ignores the stop"
        assert isinstance(closing.error, DesktopCleanupError)
        assert str(closing.error).endswith(": crack")
    finally:
        release.set()
        closing.finished_within(10)
        # The fixture closes the server again. Give the released worker a normal wait to let go.
        monkeypatch.setattr(server_lifecycle, "STOP_WAIT_SECONDS", 10.0)


def test_crack_stop_also_terminates_a_tool_started_after_it(desktop, monkeypatch, tmp_path):
    late_tool = FakeToolProcess()
    running, stop_sent, done = threading.Event(), threading.Event(), threading.Event()

    def run_hashcat(_hash_file, _wordlist, _on_line, tools=None, on_proc=None):
        running.set()
        stop_sent.wait(5)
        on_proc(late_tool)
        done.set()
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: {})
    monkeypatch.setattr(crack_pipeline, "run_hashcat", run_hashcat)
    live = desktop()
    start_crack(live, tmp_path, "hashcat")
    assert running.wait(5)
    assert live.post("/api/crack/stop", {}).get_json() == {"stopping": True}
    stop_sent.set()
    assert done.wait(5)
    assert late_tool.terminated.is_set()


def test_work_is_told_to_stop_as_soon_as_the_app_begins_closing(desktop, monkeypatch, tmp_path):
    cracking, stopped, release = hold_native_crack(monkeypatch)
    live = desktop()
    start_crack(live, tmp_path, "native")
    assert cracking.wait(5)
    try:
        live.app.extensions["cc_begin_close"]()
        assert stopped.wait(PROMPT), "the crack ran on after the app began closing"
    finally:
        release.set()


def test_a_request_already_in_progress_cannot_start_a_crack_once_close_has_begun(
        desktop, monkeypatch, tmp_path):
    cracking, _stopped, release = hold_native_crack(monkeypatch)
    in_route, proceed = threading.Event(), threading.Event()
    validate_wordlist = crack_pipeline.validate_wordlist

    def held_validate(path):
        in_route.set()
        proceed.wait(5)
        return validate_wordlist(path)

    monkeypatch.setattr(crack_pipeline, "validate_wordlist", held_validate)
    live = desktop()
    answers = []
    request = threading.Thread(
        target=lambda: answers.append(start_crack(live, tmp_path, "native", expect=None)),
        daemon=True)
    request.start()
    assert in_route.wait(5)
    closing = Closing(live.server)
    try:
        # Close has fenced new requests and sent its first stop. Only then does the request,
        # admitted earlier, reach the point where it would start the crack.
        wait_until(lambda: live.app.config["cc_hub"]._callbacks.closed)
        proceed.set()
        assert closing.finished_within(PROMPT), "close is still waiting"
        assert closing.error is None
        assert answers[0].status_code == 503 and not cracking.is_set()
    finally:
        proceed.set()
        release.set()
        request.join(5)
        closing.finished_within(10)


def test_browser_mode_stops_a_crack_when_serving_ends(monkeypatch, tmp_path):
    cracking, stopped, release = hold_native_crack(monkeypatch)

    class Listener:
        """Stands in for the bound listener. Its serving loop starts a crack and then ends, as
        the real loop does on Ctrl+C. The launch gives it the app before it serves."""

        server_port = 5000
        app = None

        def serve_forever(self):
            client = self.app.test_client()
            with client.session_transaction() as session:
                session.update(authenticated=True, csrf="token",
                               cred_gen=self.app.extensions["cc_web_credentials"].generation)
            live = types.SimpleNamespace(app=self.app, post=lambda path, body: client.post(
                path, json=body, headers={"X-CSRF-Token": "token"}))
            start_crack(live, tmp_path, "native")
            assert cracking.wait(5)

        def server_close(self):
            pass

    monkeypatch.setattr(werkzeug.serving, "make_server", lambda *args, **kwargs: Listener())
    dm, engine, bus, exit_codes = DeviceManager(), FlashEngine(), EventBus(), []
    launched = threading.Thread(daemon=True, target=lambda: exit_codes.append(
        webapp.launch_web(dm, engine, bus, TargetPool(bus))))
    launched.start()
    try:
        launched.join(PROMPT)
        assert not launched.is_alive(), "browser mode is still waiting for the crack"
        assert exit_codes == [0] and stopped.is_set()
    finally:
        release.set()
        launched.join(10)


def test_close_stops_macro_playback(desktop, monkeypatch, tmp_path):
    recorder = MacroRecorder(tmp_path / "macros")
    macro = Macro("slow", steps=[MacroStep("status"), MacroStep("status", delay_ms=600_000)])
    monkeypatch.setattr(recorder, "list_saved_macros", lambda: [{"name": "slow", "path": "inert"}])
    monkeypatch.setattr(recorder, "load_macro", lambda _path: macro)
    stop_playback, stops = recorder.stop_playback, []

    def counted_stop():
        stops.append(True)
        stop_playback()

    monkeypatch.setattr(recorder, "stop_playback", counted_stop)
    live = desktop(macro_recorder=recorder)
    assert live.post("/api/macros/run", {"name": "slow", "port": PORT}).status_code == 202
    wait_until(lambda: live.conn.sent == ["status"])
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close is still waiting for the macro"
        assert closing.error is None
        assert stops, "close did not call stop_playback"
        assert not recorder.is_playing
        assert live.conn.sent == ["status"], "the macro kept sending after close"
    finally:
        stop_playback()
        closing.finished_within(10)


def test_close_cancels_a_tool_install(desktop, monkeypatch, tmp_path):
    spec = tool_installer.ToolInstallSpec(
        tool="aircrack-ng", os_key="windows", version="1.7", url="http://tools.invalid/a.zip",
        archive="zip", member_prefix="pfx/", exe_name="aircrack-ng.exe", license="GPL",
        sha256="0" * 64)
    downloading, cancelled, release = threading.Event(), threading.Event(), threading.Event()

    def install_tool(_spec, should_cancel=None, **_kwargs):
        downloading.set()
        while not should_cancel() and not release.is_set():
            time.sleep(0.01)
        if should_cancel():
            cancelled.set()
        raise tool_bundle.ToolCancelled("cancelled before install completed")

    monkeypatch.setattr(tool_installer, "installable_tools", lambda: ["aircrack-ng"])
    monkeypatch.setattr(tool_installer, "spec_for", lambda _tool: spec)
    monkeypatch.setattr(tool_installer, "default_tools_dir", lambda: str(tmp_path / "tools"))
    monkeypatch.setattr(tool_installer, "install_tool", install_tool)
    live = desktop()
    assert live.post("/api/crack/install-tool/async", {"tool": "aircrack-ng"}).status_code == 202
    assert downloading.wait(5)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close is still waiting for the install"
        assert closing.error is None and cancelled.is_set()
    finally:
        release.set()
        closing.finished_within(10)


#: How long a step of these tests may take before it is taken to hang. A guard, not a measure.
HANG = 120


@pytest.fixture
def tools_that_hang(monkeypatch):
    """Every tool the engine starts is a plain Python that says it is connecting and then
    sleeps far longer than a test may take, run by the real runner. Gives the event that is
    set once a tool has said so. Each such tool is ended when the test is over, before the
    app is closed, so that a test that failed does not hold the close for the tool."""
    connecting, run, started = threading.Event(), flash_core._run_stream, []
    hangs = "import os, time; print('Connecting...', os.getpid(), flush=True); time.sleep(600)"

    def run_stream(argv, on_line, *, result=False):
        def heard(line):
            on_line(line)
            if line.startswith("Connecting... "):
                started.append(int(line.split()[-1]))
                connecting.set()

        return run([sys.executable, "-c", hangs], heard, result=result)

    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    yield connecting
    for pid in started:
        try:
            psutil.Process(pid).kill()
        except psutil.NoSuchProcess:
            pass


def noted(monkeypatch, engine, name):
    gave, real = [], getattr(engine, name)

    def call(*args, **kwargs):
        gave.append(real(*args, **kwargs))
        return gave[-1]

    monkeypatch.setattr(engine, name, call)
    return gave


def an_esp32_with_4_mb(monkeypatch):
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", 4))


def closing_the_server(monkeypatch, live):
    """Return after the server sends its first stop requests so the test can inspect what close
    is waiting for."""
    asked = noted(monkeypatch, live.engine, "cancel_all")
    runtime = live.app.config["cc_runtime_cleanup"]
    begun, begin = threading.Event(), runtime.begin_close

    def begin_close():
        try:
            begin()
        finally:
            begun.set()

    monkeypatch.setattr(runtime, "begin_close", begin_close)
    closing = Closing(live.server)
    begun.wait(HANG)
    return closing, bool(asked)


def test_close_ends_a_reading_of_a_board_instead_of_waiting_for_it(desktop, monkeypatch,
                                                                   tools_that_hang):
    """A stuck read mustn't hold the server open indefinitely."""
    live = desktop()
    answers = []
    request = threading.Thread(daemon=True, target=lambda: answers.append(
        live.post("/api/board", {"port": PORT})))
    request.start()
    assert tools_that_hang.wait(HANG)

    closing, asked = closing_the_server(monkeypatch, live)
    assert asked, "close did not ask the work on the boards to stop"

    request.join(HANG)
    assert closing.finished_within(HANG) and closing.error is None
    assert answers[0].get_json()["not_read"] == "cancelled"
    assert answers[0].get_json()["message"].startswith("Cancelled. The board was not read.")


def test_close_ends_a_backup_instead_of_waiting_for_it(desktop, monkeypatch, tools_that_hang):
    """A low-speed 16 MB backup can take over 20 minutes, longer than the close timeout."""
    an_esp32_with_4_mb(monkeypatch)
    live = desktop()
    gave = noted(monkeypatch, live.engine, "backup_outcome")
    assert live.post("/api/backup", {"port": PORT}).status_code == 200
    assert tools_that_hang.wait(HANG)

    closing, asked = closing_the_server(monkeypatch, live)
    assert asked, "close did not ask the work on the boards to stop"

    assert closing.finished_within(HANG) and closing.error is None
    assert (gave[0].stopped, gave[0].message) == ("cancelled", (
        "Cancelled. No backup was made. Press the board's reset button before you use it "
        "again."))


def test_close_ends_a_flash_whose_reading_has_not_ended(desktop, monkeypatch, tools_that_hang):
    # A file the firmware list reads: the flash route refuses a profile it cannot read.
    readable = webapp.flash_badges.PROFILES_DIR / "marauder.json"
    monkeypatch.setattr(webapp, "_load_profiles", lambda: {"marauder": readable})
    live = desktop()
    monkeypatch.setattr(live.engine, "load_profile", lambda _path: FirmwareProfile(
        core_id="marauder"))
    gave = noted(monkeypatch, live.engine, "flash_outcome")
    assert live.post("/api/flash", {"port": PORT, "profile_id": "marauder"}).status_code == 200
    assert tools_that_hang.wait(HANG)

    closing, asked = closing_the_server(monkeypatch, live)
    assert asked, "close did not ask the work on the boards to stop"

    assert closing.finished_within(HANG) and closing.error is None
    assert (gave[0].stopped, gave[0].wrote, gave[0].not_read) == ("cancelled", False, "cancelled")


def test_close_ends_a_flash_at_the_step_after_its_reading(desktop, monkeypatch):
    """Close can still interrupt the flash after identification, before the release
    download."""
    readable = webapp.flash_badges.PROFILES_DIR / "marauder.json"
    monkeypatch.setattr(webapp, "_load_profiles", lambda: {"marauder": readable})
    reading, go_on, fetched = threading.Event(), threading.Event(), []

    def read_board(port, on_line):
        reading.set()
        go_on.wait(HANG)
        return flash_core.Board("esp32", 4)

    def latest_release():
        fetched.append("the release")
        return "v1", []

    monkeypatch.setattr(flash_core, "read_board", read_board)
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: types.SimpleNamespace(
        image_model=flash_core.IMAGE_MULTI, has_boot_chain=lambda chip: True,
        latest_release=latest_release))
    live = desktop()
    monkeypatch.setattr(live.engine, "load_profile", lambda _path: FirmwareProfile(
        core_id="marauder"))
    gave = noted(monkeypatch, live.engine, "flash_outcome")
    assert live.post("/api/flash", {"port": PORT, "profile_id": "marauder"}).status_code == 200
    assert reading.wait(HANG)

    closing, asked = closing_the_server(monkeypatch, live)
    go_on.set()

    assert asked and closing.finished_within(HANG) and closing.error is None
    assert (gave[0].stopped, gave[0].wrote, gave[0].message, fetched) == (
        "cancelled", False, "Cancelled. Nothing was written.", [])


def test_a_reading_let_in_just_before_close_is_asked_to_stop_as_it_comes_in(
        desktop, monkeypatch, tools_that_hang):
    """A request admitted before shutdown may acquire the port after the first stop request."""
    live = desktop()
    reached, go_on = parked(monkeypatch, live.engine, "board")
    read, began, asked_to_stop = flash_core.read_board, threading.Event(), []

    def read_board(port, on_line):
        asked_to_stop.append(tool_process.stop_asked())
        began.set()
        return read(port, on_line)

    monkeypatch.setattr(flash_core, "read_board", read_board)
    answers = []
    request = threading.Thread(daemon=True, target=lambda: answers.append(
        live.post("/api/board", {"port": PORT})))
    request.start()
    assert reached.wait(HANG)

    closing, _asked = closing_the_server(monkeypatch, live)
    go_on.set()
    assert began.wait(HANG)

    try:
        assert asked_to_stop == [True], "the reading ran on while the app closed"
    finally:
        # A reading that ran on would hold the close for its tool: it is ended with the test.
        live.engine.cancel(PORT)
    request.join(HANG)
    assert closing.finished_within(HANG) and closing.error is None
    assert (answers[0].get_json()["not_read"], answers[0].get_json()["message"]) == (
        "cancelled", "Cancelled. The board was not read.")
    assert not tools_that_hang.is_set(), "a tool was started"


def test_close_waits_for_an_erase_that_has_begun(desktop, monkeypatch):
    """Ending a tool that writes or erases can leave a board that does not start. With its
    ceiling made short, close gives up on the erase it waited for and names it, and the same
    close completes once the erase has ended."""
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0.3)
    an_esp32_with_4_mb(monkeypatch)
    erasing, release, asked = threading.Event(), threading.Event(), []

    def erase(port, chip, on_line, mark):
        erasing.set()
        release.wait()
        asked.append(tool_process.stop_asked())
        return 0

    monkeypatch.setattr(flash_core, "erase", erase)
    live = desktop()
    gave = noted(monkeypatch, live.engine, "erase_outcome")
    assert live.post("/api/erase", {"port": PORT, "confirm": True}).status_code == 200
    assert erasing.wait(HANG)

    try:
        closing, sent = closing_the_server(monkeypatch, live)
        assert sent, "close did not ask the work on the boards to stop"
        assert closing.finished_within(HANG)
        assert isinstance(closing.error, DesktopCleanupError), "close did not wait for the erase"
        assert f"erase on {PORT}" in str(closing.error)
    finally:
        release.set()
        # The retry below must not race the erase it let go against the short ceiling.
        monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 10.0)

    live.server.close()
    assert asked == [False] and gave[0].ok and gave[0].stopped == ""


def test_close_waits_for_a_flash_and_logs_its_port_once(desktop, monkeypatch, caplog):
    # A flash is not held to the short wait that work which can be stopped gets.
    monkeypatch.setattr(server_lifecycle, "STOP_WAIT_SECONDS", 0.2)
    live, release, finished = start_flash(desktop, monkeypatch)
    with caplog.at_level(logging.INFO, logger="src.ui.web.server_lifecycle"):
        closing = Closing(live.server)
        try:
            assert not closing.finished_within(0.5), "close did not wait for the flash"
            assert not finished.is_set()
            release.set()
            assert closing.finished_within(PROMPT)
            assert closing.error is None and finished.is_set()
        finally:
            release.set()
            closing.finished_within(10)
    waiting = [record.getMessage() for record in caplog.records
               if f"flash on {PORT}" in record.getMessage()]
    assert len(waiting) == 1, caplog.text


def test_close_gives_up_on_a_flash_that_never_finishes_and_names_it(desktop, monkeypatch):
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0.3)
    live, release, finished = start_flash(desktop, monkeypatch)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close has no ceiling on the flash wait"
        assert isinstance(closing.error, DesktopCleanupError)
        assert f"flash on {PORT}" in str(closing.error)
        assert not finished.is_set(), "the flash was interrupted"
    finally:
        release.set()
        closing.finished_within(10)
        # The retry below must not race the released flash against the patched ceiling.
        monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 10.0)
    # The unfinished cleanup kept its owner. Once the flash ends, the same close completes.
    live.server.close()
    assert finished.is_set() and live.server._closed


def test_no_wait_in_the_close_path_is_unbounded(desktop, monkeypatch):
    waits = []

    def record_timeouts(owner):
        real = owner.close

        def close(self, *args, **kwargs):
            call = inspect.signature(real).bind(self, *args, **kwargs)
            call.apply_defaults()
            waits.extend((owner.__name__, name, value) for name, value in call.arguments.items()
                         if "timeout" in name)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(owner, "close", close)

    record_timeouts(CallbackScope)
    record_timeouts(WorkTracker)
    desktop().server.close()
    assert {owner for owner, _name, _value in waits} == {"CallbackScope", "WorkTracker"}
    unbounded = [wait for wait in waits
                 if not isinstance(wait[2], (int, float)) or not math.isfinite(wait[2])]
    assert not unbounded, unbounded


class Held:
    """Another request the close has to wait for: it was admitted before the close began."""

    def __init__(self, live):
        self._scope = live.app.config["cc_hub"]._callbacks
        self._in, self._out = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._hold, daemon=True)
        self._thread.start()
        assert self._in.wait(5)

    def _hold(self):
        with self._scope.activity():
            self._in.set()
            self._out.wait(30)

    def release(self):
        self._out.set()
        self._thread.join(5)


def parked(monkeypatch, owner, name):
    """Make *owner.name* wait inside a request until the test lets it go. Returns the event set
    when a request has reached it, and the event that lets it go on."""
    reached, go_on = threading.Event(), threading.Event()
    original = getattr(owner, name)

    def wait_here(*args, **kwargs):
        reached.set()
        go_on.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, wait_here)
    return reached, go_on


def close_begun(live):
    return live.app.config["cc_hub"]._callbacks.closed


def test_a_crack_admitted_before_close_does_not_run_while_close_waits_for_another_request(
        desktop, monkeypatch, tmp_path):
    cracking, stopped, release = hold_native_crack(monkeypatch)
    in_route, proceed = parked(monkeypatch, crack_pipeline, "validate_wordlist")
    live = desktop()
    other = Held(live)
    answers = []

    request = threading.Thread(
        target=lambda: answers.append(start_crack(live, tmp_path, "native", expect=None)),
        daemon=True)
    request.start()
    assert in_route.wait(5)
    closing = Closing(live.server)
    try:
        wait_until(lambda: close_begun(live))
        proceed.set()                      # the request goes on after the first stop was sent
        request.join(5)
        assert answers and answers[0].status_code == 503
        assert "closing" in answers[0].get_json()["error"]
        time.sleep(0.2)
        assert not cracking.is_set(), "a crack started after the app began closing"
        assert not closing.finished_within(0.2), "close must still wait for the other request"
    finally:
        proceed.set()
        release.set()
        other.release()
        request.join(5)
        assert closing.finished_within(10) and closing.error is None


def test_a_macro_admitted_before_close_sends_nothing_after_it(desktop, monkeypatch, tmp_path):
    recorder = MacroRecorder(tmp_path / "macros")
    macro = Macro("late", steps=[MacroStep("status"), MacroStep("status")])
    monkeypatch.setattr(recorder, "list_saved_macros", lambda: [{"name": "late", "path": "inert"}])
    monkeypatch.setattr(recorder, "load_macro", lambda _path: macro)
    in_route, proceed = parked(monkeypatch, recorder, "load_macro")
    live = desktop(macro_recorder=recorder)
    other = Held(live)
    answers = []
    request = threading.Thread(target=lambda: answers.append(
        live.post("/api/macros/run", {"name": "late", "port": PORT})), daemon=True)
    request.start()
    assert in_route.wait(5)
    closing = Closing(live.server)
    try:
        wait_until(lambda: close_begun(live))
        proceed.set()
        request.join(5)
        assert answers and answers[0].status_code == 503
        time.sleep(0.2)
        assert live.conn.sent == [] and not recorder.is_playing
    finally:
        proceed.set()
        recorder.stop_playback()
        other.release()
        request.join(5)
        assert closing.finished_within(10) and closing.error is None


def test_a_tool_install_admitted_before_close_is_not_started_after_it(
        desktop, monkeypatch, tmp_path):
    spec = tool_installer.ToolInstallSpec(
        tool="aircrack-ng", os_key="windows", version="1.7", url="http://tools.invalid/a.zip",
        archive="zip", member_prefix="pfx/", exe_name="aircrack-ng.exe", license="GPL",
        sha256="0" * 64)
    downloading, release = threading.Event(), threading.Event()

    def install_tool(_spec, should_cancel=None, **_kwargs):
        downloading.set()
        while not should_cancel() and not release.is_set():
            time.sleep(0.01)
        raise tool_bundle.ToolCancelled("cancelled before install completed")

    monkeypatch.setattr(tool_installer, "installable_tools", lambda: ["aircrack-ng"])
    monkeypatch.setattr(tool_installer, "spec_for", lambda _tool: spec)
    monkeypatch.setattr(tool_installer, "default_tools_dir", lambda: str(tmp_path / "tools"))
    monkeypatch.setattr(tool_installer, "install_tool", install_tool)
    in_route, proceed = parked(monkeypatch, tool_installer, "spec_for")
    live = desktop()
    other = Held(live)
    answers = []
    request = threading.Thread(target=lambda: answers.append(
        live.post("/api/crack/install-tool/async", {"tool": "aircrack-ng"})), daemon=True)
    request.start()
    assert in_route.wait(5)
    closing = Closing(live.server)
    try:
        wait_until(lambda: close_begun(live))
        proceed.set()
        request.join(5)
        assert answers and answers[0].status_code == 503
        time.sleep(0.2)
        assert not downloading.is_set(), "an install started after the app began closing"
    finally:
        proceed.set()
        release.set()
        other.release()
        request.join(5)
        assert closing.finished_within(10) and closing.error is None


def causes(error):
    """Every exception *error* was raised from or groups, itself included."""
    seen, queue = [], [error]
    while queue:
        current = queue.pop()
        if current is None or any(current is other for other in seen):
            continue
        seen.append(current)
        queue += [current.__cause__, current.__context__, *getattr(current, "exceptions", ())]
        queue += list(getattr(current, "secondary_errors", ()))
    return seen


class StuckToolProcess:
    def terminate(self):
        raise PermissionError("the tool could not be terminated")


def a_crack_that_cannot_be_stopped(monkeypatch):
    """A crack whose tool cannot be terminated, and that runs until the test lets it go, with no
    time of its own. Gives the event set once it runs, and the one that lets it go."""
    running, release = threading.Event(), threading.Event()

    def run_hashcat(_hash_file, _wordlist, _on_line, tools=None, on_proc=None):
        on_proc(StuckToolProcess())
        running.set()
        release.wait()
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: {})
    monkeypatch.setattr(crack_pipeline, "run_hashcat", run_hashcat)
    return running, release


def let_go_of(monkeypatch, label):
    """The event set once the app's tracker of running work has let go of the work *label*. It
    does so when the work's thread has run to its end, as the last step of the work's own end
    (``_end_crack``). A crack forgets its tool there, and a close before that would find the tool
    and fail on it."""
    gone, reserve = threading.Event(), WorkTracker.reserve

    def reserve_and_watch(tracker, name=server_lifecycle._UNNAMED_WORK, *, must_finish=False,
                          kind="work"):
        release = reserve(tracker, name, must_finish=must_finish, kind=kind)
        if name != label:
            return release

        def release_and_say():
            release()
            gone.set()

        return release_and_say

    monkeypatch.setattr(WorkTracker, "reserve", reserve_and_watch)
    return gone


def test_a_crack_tool_that_cannot_be_terminated_does_not_stop_the_other_stops(
        desktop, monkeypatch, tmp_path):
    from src.core import tool_jobs
    from src.core.recon.service import ReconService

    recorder = MacroRecorder(tmp_path / "macros")
    running, release = a_crack_that_cannot_be_stopped(monkeypatch)
    crack_gone = let_go_of(monkeypatch, "crack")
    live = desktop(macro_recorder=recorder)
    told = []
    monkeypatch.setattr(recorder, "stop_playback", lambda: told.append("macro"))
    for owner, name, said in ((tool_jobs.JobRegistry, "cancel_all", "installs"),
                              (ReconService, "cancel_all", "scans")):
        monkeypatch.setattr(owner, name, lambda self, real=getattr(owner, name), said=said: (
            told.append(said), real(self))[1])
    cancel_all = live.engine.cancel_all
    monkeypatch.setattr(live.engine, "cancel_all", lambda: (told.append("boards"), cancel_all()))
    start_crack(live, tmp_path, "hashcat")
    assert running.wait(HANG)
    try:
        with pytest.raises(ExceptionGroup) as failure:
            live.app.extensions["cc_begin_close"]()
        assert told == ["macro", "installs", "scans", "boards"], "a stop was not sent"
        assert [type(error) for error in failure.value.exceptions] == [PermissionError]
    finally:
        release.set()
    assert crack_gone.wait(HANG), "the crack was not let go"


class StoppedClock:
    """The time module as an app sees it that asks twice within one tick of the clock."""

    # From here a deadline less the time it was set at is more than the wait it was set for.
    NOW = 16117.425143971615

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return self.NOW


@pytest.mark.parametrize("one_tick", [False, True])
def test_the_bounded_wait_for_work_still_runs_when_a_stop_fails(
        desktop, monkeypatch, tmp_path, one_tick):
    running, release = a_crack_that_cannot_be_stopped(monkeypatch)
    crack_gone = let_go_of(monkeypatch, "crack")
    monkeypatch.setattr(server_lifecycle, "STOP_WAIT_SECONDS", 0.3)
    waits = []
    tracker_close = WorkTracker.close
    monkeypatch.setattr(WorkTracker, "close", lambda self, *args: (
        waits.append(args), tracker_close(self, *args))[1])
    live = desktop()
    start_crack(live, tmp_path, "hashcat")
    assert running.wait(HANG)
    if one_tick:
        limit = server_lifecycle.FLASH_WAIT_SECONDS
        assert StoppedClock.NOW + limit - StoppedClock.NOW > limit
        monkeypatch.setattr(webapp, "time", StoppedClock())
    closing = Closing(live.server)
    try:
        assert closing.finished_within(HANG), "the wait for running work has no limit"
    finally:
        release.set()
    assert crack_gone.wait(HANG), "the crack was not let go"
    (stop, finish), = waits
    limit = server_lifecycle.FLASH_WAIT_SECONDS
    assert stop == 0.3 and limit - HANG < finish <= limit, "the wait was skipped"
    assert closing.error is not None, "a stop that failed must be reported"
    assert "could be told to stop" in str(closing.error)
    assert any(isinstance(error, PermissionError) for error in causes(closing.error))
    assert [str(error) for error in causes(closing.error) if isinstance(error, TimeoutError)] == [
        "still running after the close wait: crack"]


def test_close_cancels_a_running_scan(desktop, monkeypatch, tmp_path):
    """A scan is stoppable work: closing tells it to stop, waits for it, and what it found
    before that is kept as a cancelled scan."""
    import json

    from src.core.recon.scan_store import ScanStore
    from src.core.recon.service import ReconService
    from tests.recon_fakes import Engine, host

    engine = Engine(hosts=[host("10.0.0.5", 22)])
    create_app = webapp.create_app
    monkeypatch.setattr(webapp, "create_app", lambda *args, **kwargs: create_app(
        *args, recon=lambda start_thread: ReconService(
            ScanStore(tmp_path / "scans"), run_builtin=engine.builtin,
            start_thread=start_thread), **kwargs))
    live = desktop()
    response = live.post("/api/recon/scans", {"engine": "builtin", "targets": "127.0.0.1"})
    assert response.status_code == 202, response.get_json()
    scan_id = response.get_json()["scan"]["id"]
    assert engine.entered.wait(5)

    closing = Closing(live.server)

    assert closing.finished_within(PROMPT), "close waited for a scan it should have cancelled"
    assert closing.error is None
    kept = tmp_path / "scans" / scan_id
    assert json.loads((kept / "scan.json").read_text("utf-8"))["state"] == "cancelled"
    assert len(json.loads((kept / "hosts.json").read_text("utf-8"))) == 1


_CLOSE_STEPS = (
    "os", "callbacks", "client", "other client", "clear", "shutdown", "stop", "work",
    "field", "scans", "shell", "other shell", "serial", "other serial", "gps", "other gps",
)


def record_close(app, socketio, monkeypatch, failures):
    calls = []

    def step(name):
        def call(*args, **kwargs):
            calls.append(name)
            if name in failures:
                raise failures.pop(name)
        return call

    finish = app.extensions["cc_finish_close"]
    owned = inspect.getclosurevars(finish).nonlocals
    monkeypatch.setattr(owned["os_work"], "wait_for_close", step("os"))
    monkeypatch.setattr(owned["callbacks"], "close", step("callbacks"))
    engine = socketio.server.eio

    class Clients(dict):
        def clear(self):
            step("clear")()
            super().clear()

    clients = Clients({key: types.SimpleNamespace(close=step(key))
                       for key in ("client", "other client")})
    monkeypatch.setattr(engine, "sockets", clients)
    monkeypatch.setattr(engine, "service_task_handle", object())
    monkeypatch.setattr(socketio.server, "shutdown", step("shutdown"))
    monkeypatch.setattr(owned["field_ctx"], "stop_all", step("stop"))
    monkeypatch.setattr(owned["work"], "close", step("work"))
    monkeypatch.setattr(owned["field_ctx"], "close_all", step("field"))
    monkeypatch.setattr(owned["recon_service"], "close", step("scans"))
    for prefix in ("", "other "):
        owned["_host_shells"][prefix] = types.SimpleNamespace(
            session=types.SimpleNamespace(kill=step(prefix + "shell")))
        serial = types.SimpleNamespace(remove_line_callback=step(prefix + "serial"))
        gps = types.SimpleNamespace(remove_line_callback=step(prefix + "gps"))
        owned["_serial_subs"][prefix] = (None, serial)
        owned["_gps_connections"][prefix] = (gps, None)
    return calls


@pytest.fixture
def close_app(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    return webapp.create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                             host_shell_loopback=True)


@pytest.mark.parametrize("os_took", [0, 899, 901])
def test_waiting_until_it_is_safe_gives_no_step_more_than_is_left(close_app, monkeypatch, os_took):
    app, _socketio = close_app
    clock, given, safe = StoppedClock(), {}, threading.Event()
    monkeypatch.setattr(webapp, "time", clock)

    def os_wait(limit):
        given["os"] = (limit,)
        clock.NOW += os_took

    monkeypatch.setattr(app.extensions["cc_os_work"], "wait_for_close", os_wait)
    monkeypatch.setattr(app.extensions["cc_runtime_work"], "close",
                        lambda *limits: given.update(work=limits))
    monkeypatch.setattr(FlashEngine, "wait_for_close",
                        lambda self, limit: given.update(boards=(limit,)))
    hold = app.extensions["cc_close_hold"]
    hold.on_safe(safe.set)
    hold.close_when_safe()
    assert safe.wait(HANG), hold.status().error

    whole = server_lifecycle.FLASH_WAIT_SECONDS
    over = max(0, whole - os_took)
    stop = min(server_lifecycle.STOP_WAIT_SECONDS, over)
    assert given == {"os": (whole,), "work": (pytest.approx(stop), pytest.approx(over)),
                     "boards": (pytest.approx(over),)}
    assert max(limit for limits in given.values() for limit in limits) <= whole


@pytest.mark.parametrize("name", _CLOSE_STEPS)
@pytest.mark.parametrize("kind", [OSError, RuntimeError])
def test_every_close_step_runs_after_an_error(close_app, monkeypatch, caplog, name, kind):
    app, socketio = close_app
    error = kind("could not finish " + name)
    calls = record_close(app, socketio, monkeypatch, {name: error})
    finish = app.extensions["cc_finish_close"]
    if name in {"os", "field", "scans"}:
        finish()
        assert any(row.exc_info and row.exc_info[1] is error for row in caplog.records)
    else:
        with pytest.raises(Exception) as caught:
            finish()
        assert error in causes(caught.value)
    assert calls == list(_CLOSE_STEPS)
    if name in {"serial", "other serial", "gps", "other gps", "shell", "other shell"}:
        calls.clear()
        finish()
        assert calls == ["os", "callbacks", "clear", "shutdown", "stop", "work", "field",
                         "scans", name]


def test_the_close_message_names_each_problem(close_app, monkeypatch):
    app, socketio = close_app
    record_close(app, socketio, monkeypatch, {"stop": OSError("stop failed"),
                                              "serial": RuntimeError("still subscribed")})
    with pytest.raises(ExceptionGroup) as caught:
        app.extensions["cc_finish_close"]()
    assert "stop failed" in str(caught.value)
    assert "still subscribed" in str(caught.value)


def test_close_after_a_request_timeout_drains_polling_and_can_be_retried(desktop, monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    live = desktop()
    app = live.app
    runtime = app.config["cc_runtime_cleanup"]
    assert app.test_client().get("/socket.io/?EIO=4&transport=polling").status_code == 200
    owned = inspect.getclosurevars(runtime.app_finish).nonlocals
    engine = owned["socketio"].server.eio
    assert engine.sockets and engine.service_task_handle is not None
    calls = []
    owned["_host_shells"]["page"] = types.SimpleNamespace(
        session=types.SimpleNamespace(kill=lambda: calls.append("shell")))
    conn = types.SimpleNamespace(remove_line_callback=calls.append)
    owned["_serial_subs"]["port"] = ("serial", conn)
    owned["_gps_connections"][0] = (conn, "gps")
    for owner, method in ((owned["field_ctx"], "stop_all"), (owned["work"], "close"),
                          (owned["field_ctx"], "close_all"), (owned["recon_service"], "close")):
        original = getattr(owner, method)

        def watched(*args, run=original, **kwargs):
            calls.append(run.__name__)
            return run(*args, **kwargs)

        monkeypatch.setattr(owner, method, watched)

    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0.1)
    with runtime.callbacks.activity():
        closing = Closing(live.server)
        assert closing.finished_within(5)
        assert any(isinstance(e, TimeoutError) for e in causes(closing.error))
        assert not runtime.closed and live.conn.is_connected
        assert not engine.sockets and engine.service_task_handle is None
        assert calls == ["stop_all", "stop_all", "close", "close_all", "close",
                         "shell", "serial", "gps"]
    live.server.close()
    assert runtime.closed
