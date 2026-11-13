"""Shared pytest configuration for the cyber-controller test suite.

Puts the repo root on ``sys.path`` so ``import src.*`` works no matter where
pytest is invoked from, and exposes a couple of small path helpers the focused
test modules reuse (the shipped firmware-profile JSON directory).

These tests are designed to run WITHOUT the heavy optional dependencies
(esptool / pyserial / PyQt5 / flask / textual). The modules under test that need
those deps are imported behind ``pytest.importorskip`` in their own test files,
so a missing dep SKIPS rather than errors. ``cryptography`` / ``requests`` /
``psutil`` are assumed present (they are hard runtime deps of the package).
"""

from __future__ import annotations

import contextlib
import gc
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

#: ``CC_LIVE_PORT`` is how a developer opts in to the tests that talk to a real board.
_KEPT_ENVIRONMENT = ("CC_TEST_HOME", "CC_LIVE_PORT")


def _isolate_home() -> Path:
    """Give the whole session a throwaway home directory, before any ``src`` module is imported.

    Many modules compute their data paths from ``Path.home()`` at import time
    (``~/.cyber-controller`` for the access gate, vault, secure container, web credentials,
    settings and macros). Run against the real home, the suite writes failed-login counters into
    the developer's own access gate, creates vault files there, and the duress-wipe tests delete
    the real ``~/.cyber-controller/secure``. Redirecting the home here, at conftest import, is the
    one place early enough to cover every one of those module constants.

    Several data folders can also be moved with a ``CC_`` environment variable (the vault, the
    gate configuration, tools, wordlists, map tiles). One left set in the shell that started the
    run would send the suite straight back to a real folder, so every ``CC_`` variable is dropped
    here except the ones in ``_KEPT_ENVIRONMENT``. A test that needs one sets it itself.

    This file is imported twice in one run, once by pytest and once by test modules that say
    ``from conftest import ...``. The second import must reuse the first home, so the choice is
    recorded in ``CC_TEST_HOME`` together with the process id. A different process (an xdist
    worker, a child interpreter) gets a home of its own.
    """
    owner, _, recorded = os.environ.get("CC_TEST_HOME", "").partition("|")
    if owner == str(os.getpid()) and recorded and Path.home().resolve() == Path(recorded):
        return Path(recorded)
    for name in [name for name in os.environ
                 if name.startswith("CC_") and name not in _KEPT_ENVIRONMENT]:
        del os.environ[name]
    home = Path(tempfile.mkdtemp(prefix="cc-test-home-")).resolve()
    for name, sub in (("USERPROFILE", ""), ("HOME", ""),
                      ("APPDATA", "AppData/Roaming"), ("LOCALAPPDATA", "AppData/Local")):
        target = home / sub
        target.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(target)
    if Path.home().resolve() != home:
        raise RuntimeError(
            f"test home isolation failed: Path.home() is {Path.home()}, expected {home}")
    os.environ["CC_TEST_HOME"] = f"{os.getpid()}|{home}"
    return home


TEST_HOME = _isolate_home()


# Repo root = the directory that CONTAINS the ``src`` package (one level up from tests/).
_REPO_ROOT = Path(__file__).resolve().parent.parent

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Directory holding the shipped rich firmware-profile JSON files.
PROFILES_DIR = _REPO_ROOT / "src" / "config" / "profiles"


@pytest.fixture(autouse=True)
def _isolate_captures_dir(tmp_path, monkeypatch):
    """Keep EVERY test off the real ``~/.cyber-controller/captures``.

    Window/hub-based tests build the hub with ``captures_persist_path = captures_dir()/captures.json``
    (``main_window.py``), so without this they write placeholder captures into the user's ACTUAL data
    dir — which pollutes app data and flaked ``test_home_summary`` (it reads that same real file). This
    points ``CC_CAPTURES_DIR`` at a fresh per-test tmp dir through ``captures_dir``'s own env-override
    path, so no test touches app data and each test starts with an empty capture store. Tests that
    specifically exercise ``captures_dir`` itself (``test_install``) re-set or clear the env in their own
    body, so this fixture is transparent to them.
    """
    monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path / "captures"))


@pytest.fixture(autouse=True)
def _no_live_release_fetch(monkeypatch):
    """Keep every test off the real GitHub API.

    A web runtime built with default settings starts an enabled update checker, and its scheduler
    asks GitHub for the release list at once. Every test that builds a real runtime would send that
    request. All release fetches go through one shared opener, so refusing there covers them. A
    test that exercises a fetch installs its own opener over this one.
    """
    import urllib.error

    from src.core import flash_core

    class _Refuse:
        def open(self, request, timeout=None):
            raise urllib.error.URLError("the test suite does not use the network")

    monkeypatch.setattr(flash_core, "_OPENER", _Refuse())


@pytest.fixture(autouse=True)
def _no_native_message_boxes(monkeypatch):
    """Keep EVERY test away from the real start-up message box.

    A launch that is refused shows a message box and waits for a click. In a test run nobody is
    there to click, so one test reaching the real box would hang the whole run with a window
    open. Tests that care what was shown replace ``_message_box`` with their own recorder.
    """
    from src import app

    monkeypatch.setattr(app, "_message_box", lambda text: None)
    # The box that asks whether a wiped copy is to be started fresh. Nobody answers: no.
    monkeypatch.setattr(app, "_ask_box", lambda text: False)


# -- no test near a device ------------------------------------------------------------------------
#
# The machine the tests run on can have boards plugged in. Two things reach a board: opening its
# serial port, and starting a tool that does. Opening a port is not harmless. It moves the lines
# that reset a board, and the firmware on the other end takes whatever is written for input. What
# keeps a test away from both is a stand-in, and a stand-in stops standing in the day the code
# calls something else. So both are refused here, for every test.
#
# They are refused for the whole run and not for one test at a time, because a thread that a test
# left behind runs on after the test has ended, and what it opens or starts then is as real.

#: What esptool can be asked that opens no port.
_OPENS_NOTHING = ("version", "--help", "-h")


def esptool_on_a_port(args) -> bool:
    """True for a command that starts esptool in a way that can open a serial port.

    That is every command but its version and its help. One that names no port is among them:
    esptool then tries every serial port of the machine, one after the other.
    """
    words = args.split() if isinstance(args, str) else [str(word) for word in args]
    if not words:
        return False
    if "--_run-esptool" in words:
        asked = words[words.index("--_run-esptool") + 1:]
    elif ("-m", "esptool") in zip(words, words[1:]):
        asked = words[list(zip(words, words[1:])).index(("-m", "esptool")) + 2:]
    elif Path(words[0]).stem.lower() == "esptool":
        asked = words[1:]
    else:
        return False
    return not asked or asked[0] not in _OPENS_NOTHING


def _guard_process_starts(record: dict) -> None:
    """Refuse the start of esptool near a port, for every process the run starts from here on.

    The check sits in ``subprocess.Popen`` itself and not in a class put in its place, so that a
    class somebody made of it earlier goes through the check too. A refused start fails the way
    a missing program does, before a process exists.
    """
    record["start"] = subprocess.Popen.__init__

    def start(process, args, *more, **options):
        if esptool_on_a_port(args):
            record["started"].append(args if isinstance(args, str) else " ".join(map(str, args)))
            raise FileNotFoundError(2, "the test suite does not start esptool near a port")
        return record["start"](process, args, *more, **options)

    subprocess.Popen.__init__ = start


def _guard_serial_ports(record: dict) -> None:
    """Refuse the open of pyserial's own port class, whatever the port is called.

    The open fails the way a missing port does. Ports that are not of the machine are other
    classes and open as always: ``loop://``, and the simulated boards of ``tests/support``. The
    one port that is let through is the one the run was started with in ``CC_LIVE_PORT``, which
    is how a developer asks for the tests on a real board. It is read once, when the run starts:
    a test that sets the variable opens nothing by it.
    """
    try:
        import serial
    except ImportError:  # the suite runs without pyserial too
        return
    record["open"] = serial.Serial.open

    def open_port(port, *args, **kwargs):
        name = str(getattr(port, "port", None))
        if record["live_port"] and name.casefold() == record["live_port"].casefold():
            return record["open"](port, *args, **kwargs)
        record["opened"].append(name)
        raise serial.SerialException(
            f"could not open port {name!r}: the test suite opens no serial port of this machine")

    serial.Serial.open = open_port


def _device_guards() -> dict:
    """The record of the two guards, which are put in place once for the whole run.

    This file is imported twice in one run (see ``_isolate_home``), so the record is kept on
    ``sys``, where the second import finds what the first one made.
    """
    record = getattr(sys, "_cc_device_guards", None)
    if record is None:
        record = {"started": [], "opened": [],
                  "live_port": os.environ.get("CC_LIVE_PORT", "").strip()}
        _guard_process_starts(record)
        _guard_serial_ports(record)
        sys._cc_device_guards = record
    return record


_device_guards()


def _watching(kind: str, said: str):
    """Give the list of what was tried from here on, and fail at the end if anything was."""
    record = _device_guards()
    before, tried = record[kind], []
    record[kind] = tried
    try:
        yield tried
        assert not tried, said + ": " + " | ".join(tried)
    finally:
        record[kind] = before


def refusing_esptool():
    """Fail at the end if esptool was started near a serial port since this began.

    esptool opens the port it is given, resets the board on it, and writes to it when it is told
    to. With no port it tries every serial port of the machine. A test that reaches the real
    tool by mistake would do that to a board that is plugged in. Such a start is refused for the
    whole run (``_guard_process_starts``). This is the part that makes the test fail: what was
    refused while it ran, by the test itself or by a thread an earlier test left running.

    A test of the code that runs a tool puts a process of its own in the place of
    ``subprocess.Popen``, and ``esptool version``, which opens nothing, is let through. Gives
    the list of what was refused, for the one test that is meant to try.
    """
    yield from _watching("started", "the test started esptool on a serial port")


def refusing_serial_ports():
    """Fail at the end if a serial port of this machine was tried since this began.

    The open is refused for the whole run (``_guard_serial_ports``). This is the part that makes
    the test fail: the ports that were tried while it ran, by the test itself or by a thread an
    earlier test left running. Gives the list of them, for the one test that is meant to try.
    """
    yield from _watching("opened", "the test opened a serial port of this machine")


@pytest.fixture(autouse=True)
def _no_esptool_on_a_real_port():
    """No test starts esptool on a serial port: see ``refusing_esptool``."""
    yield from refusing_esptool()


@pytest.fixture(autouse=True)
def _no_serial_port_of_this_machine():
    """No test opens a serial port of this machine: see ``refusing_serial_ports``."""
    yield from refusing_serial_ports()


@pytest.fixture(autouse=True)
def _no_drives_of_this_machine(monkeypatch):
    """Keep every test off the drives of the machine it runs on.

    The gate looks for a key file in the top folder of every removable drive, and of every fixed
    drive that its own data is not on. A test that asked without naming its folders would read
    whatever is plugged in, and a second disk. Here the system has no drives. A test that needs
    one gives ``_windows_drives`` or ``list_removable_drives`` folders of its own.
    """
    from src.security import physical_key

    monkeypatch.setattr(physical_key, "_windows_drives", lambda: [])
    monkeypatch.setattr(physical_key, "_mounted_media", lambda: [])


@pytest.fixture(autouse=True)
def _no_real_input_dialogs(monkeypatch):
    """Keep every test away from a real input dialog.

    ``QInputDialog.getText`` waits for typing. In a test run nobody types, so the test never
    ends, and the file is killed minutes later with nothing to say which test it was. Here a
    test that reaches the dialog fails at once. One that expects the dialog replaces
    ``getText`` with its own answer.
    """
    widgets = sys.modules.get("PyQt5.QtWidgets")
    if widgets is None:
        return

    def nobody_types(*_args, **_kwargs):
        raise AssertionError("the test reached a real input dialog: replace "
                             "QInputDialog.getText with the answer it should get")

    monkeypatch.setattr(widgets.QInputDialog, "getText", nobody_types)


@pytest.fixture(autouse=True)
def _nothing_left_by_the_gate():
    """Keep what a start leaves in the gate's module from outliving the test.

    A test that passes the access gate leaves the session's vault open in a module global. The
    next test, in whatever file, would then run as an unlocked app, over a vault whose folder
    is already gone.

    A start that is refused leaves its reason there too. A later test that stands in for the
    gate and asks the real module why it refused would be told about another test's refusal.
    """
    yield
    from src.security import access_gate

    access_gate.revoke_current_vault()
    access_gate._REFUSED = ""


@contextlib.contextmanager
def nothing_left_on_the_root_logger():
    """Run a block, then take off the root logger what the block attached and set its level back.

    A file handler the block attached is closed as well: its file is in a folder that is about
    to be deleted. A handler that was there before the block is left as it is.
    """
    root = logging.getLogger()
    level, found = root.level, list(root.handlers)
    try:
        yield
    finally:
        for handler in [handler for handler in root.handlers if handler not in found]:
            root.removeHandler(handler)
            if isinstance(handler, logging.FileHandler):
                handler.close()
        root.setLevel(level)


@pytest.fixture(autouse=True)
def _no_logging_left_behind():
    """Keep the logging one test sets up from reaching the next.

    A test that starts the app for real attaches the app's handlers to the root logger and sets
    its level to INFO. Left there, every later test in the process logs through them. A test
    that looks at what was logged then passes or fails by which test ran before it, and each
    start adds one more handler that prints every line again.
    """
    with nothing_left_on_the_root_logger():
        yield


@pytest.fixture(autouse=True)
def _no_dialog_on_the_screen(monkeypatch):
    """Keep every test from putting a native dialog on the screen.

    The Windows build draws its dialogs itself (``src/ui/native``). A test that reached one
    would open a window on the desktop of whoever runs the tests, and wait there for an answer
    that nobody gives. Here a dialog is made only by a thread that has joined a desktop that is
    never shown (``tests/support/hidden_desktop.py``). On any other thread it fails the test at
    once, and no window is made.
    """
    if sys.platform != "win32":
        return
    from src.ui.native import win32_dialog
    from tests.support import hidden_desktop

    real = win32_dialog.run

    def only_off_screen(*args, **kwargs):
        if not hidden_desktop.this_thread_is_off_screen():
            raise AssertionError(
                "the test reached a real dialog on the screen: run it on a thread of "
                "tests.support.hidden_desktop.HiddenDesktop, or stand in for "
                "src.ui.native.win32_dialog.run")
        return real(*args, **kwargs)

    monkeypatch.setattr(win32_dialog, "run", only_off_screen)


def reap_qt_workers() -> None:
    """Join background QThreads left running on any built-but-never-closed top-level widget.

    Some widgets start a worker QThread at CONSTRUCTION — clearest is ``FlashTab`` whose
    ``_VariantLoader`` hits the network for variants (DeviceTab/CrackLabTab workers are the same
    shape). A test that BUILDS such a widget but never closes it leaves the thread running; when
    CPython later GCs the widget, Qt aborts ("QThread: Destroyed while thread is still running") —
    a native EXIT=127 with no traceback. It is a RACE: random/CI order usually lets a later test's
    ``processEvents`` finish the thread first, so it only bites in fixed order (the intermittent
    flake). Production is correct (``closeEvent`` -> ``shutdown()`` joins every worker); this reaps
    the TEST-only leak so it can't crash a *later* test.

    ORDER MATTERS: join every reapable widget's workers FIRST, THEN pump, THEN drop leftovers.
    Pumping before joining is the crash window — a still-running worker's queued cross-thread signal
    to a widget the next test is about to GC segfaults ``processEvents`` (an intermittent native
    EXIT=127/139 with a nondeterministic crash site). Joining first stops new emissions; the pump
    then delivers already-queued signals to still-alive widgets; ``removePostedEvents`` clears what
    is left so a later test's pump can't hit a GC-freed target. Never "fix" this by rewiring a
    worker's ``finished`` to a ``self``-touching lambda — the safe lever is joining at teardown.
    """
    try:
        from PyQt5.QtWidgets import QApplication
    except Exception:  # noqa: BLE001 — PyQt5 not installed: no Qt test ran, nothing to reap
        return
    app = QApplication.instance()
    if app is None:
        return
    # 1) Join workers first (no new cross-thread emissions after this).
    for w in list(app.topLevelWidgets()):
        shut = getattr(w, "shutdown", None)
        if callable(shut):
            try:
                shut()
            except Exception:  # noqa: BLE001 — a reaper must never fail an otherwise-green test
                pass
    # 2) Deliver any already-queued signals to the (still-alive) widgets, then 3) drop the rest so a
    #    later test's processEvents can't hit a GC-freed target.
    app.processEvents()
    app.removePostedEvents(None)


# Qt objects have to be destroyed on the thread that owns them. CPython's cyclic collector runs
# on whichever thread happens to allocate next, so a widget that a test dropped can be torn down
# in the middle of a later test, on a helper thread that ``subprocess`` or the code under test
# just started. That kills the interpreter with a native exception and no Python traceback, long
# after the test that built the widget passed. With PyQt5 installed the suite therefore collects
# only at one known point: here, on the main thread, after each test's workers are joined.
#
# Whatever survives a collection is then frozen, which takes it out of every later collection.
# Each collection so only walks what the test just run allocated. Without that, a full pass over
# everything the process has imported, once per test, makes the suite three times slower. A
# frozen object that turns into garbage later is never collected, which costs a little memory
# and is exactly as safe: it is never destroyed on the wrong thread.
_QT_INSTALLED = importlib.util.find_spec("PyQt5") is not None
if _QT_INSTALLED:
    gc.disable()


@pytest.fixture(autouse=True)
def _join_leaked_qt_workers():
    """Autouse teardown that runs :func:`reap_qt_workers` after every test (see it for the why),
    then collects garbage while still on the main thread."""
    yield
    reap_qt_workers()
    if _QT_INSTALLED:
        gc.collect()
        gc.freeze()


def pytest_sessionfinish(session, exitstatus):
    """Stash the real exit code so :func:`pytest_unconfigure` can force a clean Qt exit with it.

    Also removes the throwaway home here, because the forced Qt exit skips ``atexit``.
    """
    session.config._qt_exitstatus = int(exitstatus) if exitstatus is not None else 0
    shutil.rmtree(TEST_HOME, ignore_errors=True)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """Force a clean process exit after a Qt session, so the exit code reflects the TESTS — never
    Qt's teardown.

    The suite builds many QWidgets + background QThreads. When pytest returns and CPython finalizes,
    Qt destroys a lingering QThread C++ object while its OS thread is still alive — an intermittent
    native SIGSEGV/abort (EXIT=127/139), and sometimes instead a HANG where the process never exits
    (a real, observed leak: dozens of orphaned py/python pairs accumulated over prior runs). The
    per-test reaper joins workers with bounded waits, but interpreter shutdown still races Qt. This
    runs LAST (unconfigure is after the terminal summary printed), so it flushes and ``os._exit``
    with the stashed code — shutdown can't turn a green run red or hang it, and no output is lost.
    Scoped to Qt runs only (no QApplication -> normal exit); skips atexit/coverage, unused here.
    """
    code = getattr(config, "_qt_exitstatus", None)
    if code is None:
        return
    try:
        from PyQt5.QtWidgets import QApplication
    except Exception:  # noqa: BLE001 — no PyQt5 -> no Qt teardown race -> normal exit
        return
    if QApplication.instance() is None:
        return
    import os
    import sys
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 — never let a flush error block the forced exit
        pass
    os._exit(int(code))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root (contains the ``src`` package)."""
    return _REPO_ROOT


@pytest.fixture(scope="session")
def profiles_dir() -> Path:
    """Absolute path to ``src/config/profiles`` (the shipped JSON profiles)."""
    return PROFILES_DIR


@pytest.fixture
def an_esp32_on_the_port(monkeypatch):
    """Stand in for the reading of the board: a classic ESP32 with 4MB of flash answers.

    The flash engine asks the board what it is before every flash through esptool. A test of
    what comes after that asks for this fixture.
    """
    from src.core import flash_core

    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", 4))


def shipped_profile_paths() -> list[Path]:
    """Return every shipped ``src/config/profiles/*.json`` path (sorted, stable order)."""
    return sorted(PROFILES_DIR.glob("*.json"))
