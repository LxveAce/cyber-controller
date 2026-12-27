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
import functools
import gc
import importlib
import importlib.util
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

#: ``CC_LIVE_PORT`` is how a developer opts in to the tests that talk to a real board.
_KEPT_ENVIRONMENT = ("CC_TEST_HOME", "CC_LIVE_PORT")


def _temp_folder_of_the_run() -> dict:
    """Give the whole run a temp folder of its own, before any test runs and before any ``src``
    module is imported: the folder the run was started with is ``outer``, its own is ``run``.

    A flash removes the folders of the app's names that earlier flashes left in the temp
    folder, and tests leave folders behind. Neither is for the temp folder of the machine. So
    the run makes a folder of its own in the one it was started with, and from here on
    ``tempfile`` and every process the run starts (``TMP``, ``TEMP``, ``TMPDIR``) use that. The
    run removes it when it ends (``pytest_sessionfinish``), and nothing else is made or removed
    in the outer folder (``_guard_the_outer_temp_folder``).

    This file is imported twice in one run (see ``_isolate_home``), so the record is kept on
    ``sys``, where the second import finds what the first one made. Another process (a worker
    of pytest-xdist, a Python a test starts) is started with the run's folder for its temp
    folder, and makes a folder of its own in it.

    ``within`` holds the folders of the run, for ``_limit_the_data_folder``.
    """
    record = getattr(sys, "_cc_temp_folders", None)
    if record is None:
        outer = os.path.realpath(tempfile.gettempdir())
        run = os.path.realpath(tempfile.mkdtemp(prefix="cc-tests-", dir=outer))
        for name in ("TMP", "TEMP", "TMPDIR"):
            os.environ[name] = run
        tempfile.tempdir = run
        record = sys._cc_temp_folders = {"outer": outer, "run": run, "within": [run]}
    return record


_temp_folder_of_the_run()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """Put the folders of ``tmp_path`` in the run's temp folder under a short name, unless the
    run was told where (``--basetemp``, and a worker of pytest-xdist by its main process).

    pytest would put them in the run's folder too, in a folder of the user's name and one
    numbered for the run: one level deeper than before the run had a folder of its own, and
    closer to the 260 signs a path on Windows may have. A test that builds deep folders under
    ``tmp_path`` fails there. A folder the run was told lies elsewhere, so it is one more that
    the app's data may lie in.
    """
    folders = _temp_folder_of_the_run()
    if config.option.basetemp is None:
        config.option.basetemp = os.path.join(folders["run"], "tmp")
    base = os.path.realpath(config.option.basetemp)
    if not any(Path(base).is_relative_to(folder) for folder in folders["within"]):
        folders["within"].append(base)
        _limit_the_data_folder()


def writable_and_again(function, path, _error) -> None:
    """For ``shutil.rmtree``: remove what could not be removed once more, made writable first.
    git makes the files of a repository's objects read-only, tests make repositories, and
    Windows removes no read-only file. What still cannot be removed is left."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE)
        function(path)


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

    The home lies in the run's temp folder (``_temp_folder_of_the_run``), and goes with it.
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


def _limit_the_data_folder() -> None:
    """Keep the app's data folder inside the folders of this run, whatever becomes of the home.

    With ``CC_DATA_WITHIN`` set, ``src/core/storage/paths.py`` refuses a data folder that lies
    anywhere else. The throwaway home keeps a test out of a real folder while it is the home. This
    holds when a test, or a fault in ``_isolate_home``, makes the home another folder, and in every
    Python a test starts, which inherits the variable. It is set once the ``CC_`` variables of the
    shell are gone, and the second import of this file sets it to the same folders.
    """
    os.environ["CC_DATA_WITHIN"] = os.pathsep.join(_temp_folder_of_the_run()["within"])


_limit_the_data_folder()


_REPO_ROOT = Path(__file__).resolve().parent.parent

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

PROFILES_DIR = _REPO_ROOT / "src" / "config" / "profiles"


@pytest.fixture(autouse=True)
def _isolate_desktop_ports(monkeypatch):
    """Simulated connections share reservations within one test, never across desktops."""
    from src.core.port_arbitration import desktop_ports

    monkeypatch.setattr(desktop_ports, "_states", {})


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


@pytest.fixture(scope="session", autouse=True)
def _load_the_modules_that_fix_a_path():
    """Load the modules that work a path out when they are loaded, before any test runs.

    A test can move the data folder with ``CC_DATA_DIR``. A module that is loaded for the first
    time in such a test would keep that test's folder for the rest of the run.
    """
    for name in ("src.config.settings", "src.core.firmware_vault", "src.core.install",
                 "src.core.macro_recorder", "src.security.physical_key",
                 "src.security.secure_store", "src.security.vault", "src.security.web_auth"):
        importlib.import_module(name)


@pytest.fixture(autouse=True)
def _root_has_the_throwaway_home(monkeypatch):
    """Give root the throwaway home too.

    As root on Linux and macOS the app keeps the images it writes to a drive in root's own home,
    which it asks the password database for and not ``HOME``. That is a real folder, outside the
    run's own, and a run as root would be refused it.
    """
    from src.core.storage import paths

    monkeypatch.setattr(paths, "own_home", lambda uid: str(TEST_HOME))


@pytest.fixture()
def data_root(tmp_path, monkeypatch):
    """Move the app's data folder to an empty one for this test, and give its path.

    What still answers under the throwaway home: the names that are filled when their module is
    loaded (``settings.SETTINGS_DIR`` and ``SETTINGS_PATH``, ``_CONFIG_DIR`` of ``install``,
    ``web_auth`` and ``physical_key``, ``web_auth._SECRET_KEY_FILE`` and ``_WEB_AUTH_FILE``,
    ``vault._DEFAULT_DIR``, ``secure_store._DIR`` and ``_MACRO_DIR``,
    ``firmware_vault._DEFAULT_VAULT_DIR``, ``macro_recorder._DEFAULT_MACROS_DIR``) and the getters
    built on them: ``install.config_dir`` and the eight folders of ``install``, ``vault._dir``,
    ``physical_key._config_path`` and ``secure_store.container_dir``. A test of one of those
    replaces the name.
    """
    root = tmp_path / "data"
    monkeypatch.setenv("CC_DATA_DIR", str(root))
    return root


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
    # No one answers the start-over dialog in a test. Default to no.
    monkeypatch.setattr(app, "_ask_box", lambda text: False)


# Opening a serial port can reset a board, and the firmware treats any bytes written as input.
# A fake only protects the calls it replaces. Block access to ports, drives, the network and
# the air even if a test misses a call or starts a tool. Keep the guards for the whole run
# because a worker can outlive its test. Child Python processes need their own precautions.

#: The programs that reach a device, a drive, the network or the air, by the name each goes by,
#: and the first words with which one of them reaches nothing all the same. Asked anything else,
#: none of them is started by a test. ``tests/test_device_tool_guard.py`` reads the app's source
#: for the programs it can start, and fails for one that is neither here nor on its own list of
#: programs that reach nothing.
_DEVICE_TOOLS = {
    # A serial port. esptool opens the one it is given and, given none, every port there is.
    # espefuse burns fuses, which cannot be undone.
    "esptool": ("version", "--help", "-h"),
    "espefuse": (),
    "rtltool": (), "upload_image_tool_windows": (), "upload_image_tool_linux": (),
    "upload_image_tool_macos": (), "cc2538-bsl": (), "adafruit-nrfutil": (), "nrfutil": (),
    # A device on USB.
    "dfu-util": (), "hackrf_spiflash": (), "qflipper-cli": (), "qflipper": (), "adb": (),
    "rtl_433": ("--version",), "rtl_power": ("--help",), "rtl_sdr": ("--help",),
    "rtl_test": ("--help",), "rtl_fm": ("--help",), "rtl_adsb": ("--help",),
    "readsb": ("--version",), "dump1090": ("--help",), "dump1090-fa": ("--help",),
    "hackrf_info": ("--help",), "hackrf_sweep": ("--help",),
    # A drive.
    "dd": (), "umount": (), "diskutil": ("list", "info"),
    # The network, and the table of who is on it.
    "nmap": ("--version", "-V", "--help", "-h"),
    "tshark": ("--version",), "iw": ("--version",), "nmcli": ("--version",),
    "netsh": (), "timedatectl": ("--version",),
    # Opening a URL can start a real browser and send a request outside the test.
    "xdg-open": (),
    "ip": ("neigh", "neighbour", "neighbor"), "arp": ("-a", "-an"),
    # The air: the programs of the aircrack-ng suite that send, listen or serve one that does.
    "aireplay-ng": (), "airbase-ng": (), "airodump-ng": (), "airserv-ng": (), "airtun-ng": (),
    "airventriloquist-ng": (), "besside-ng": (), "easside-ng": (), "wesside-ng": (),
    "tkiptun-ng": (), "buddy-ng": (),
}
#: What no test tells a PowerShell: to ask for administrator rights, which puts a prompt on the
#: screen, and to change what Defender leaves alone.
_POWERSHELL_REFUSED = ("-verb runas", "add-mppreference", "set-mppreference",
                       "remove-mppreference")
_PYTHON = re.compile(r"py|python[\d.]*w?")
#: The options of Python that are followed by a word of their own.
_PYTHON_OPTION_WITH_A_WORD = ("-W", "-X", "--check-hash-based-pycs")


def _program(word: str) -> str:
    """The name a program goes by: its file's name in small letters, without the folder and
    without ``.exe``, ``.py``, ``.cmd`` or ``.bat``."""
    name = re.split(r"[\\/]", word)[-1].lower()
    for ending in (".exe", ".py", ".cmd", ".bat"):
        if name.endswith(ending):
            return name[:-len(ending)]
    return name


def _words(args, executable=None) -> list:
    """The words of a command, in whatever shape it is handed to ``Popen``.

    One text is a command line: it is split at its blanks, and what stands in quotes is kept
    together. Bytes and paths are read as text. A program that is named apart from the words
    (``executable=``) is the one that runs, whatever the first word says.
    """
    if isinstance(args, (bytes, os.PathLike)):
        words = [os.fsdecode(args)]
    elif isinstance(args, str):
        words = [word.strip("\"'") for word in re.findall(r'"[^"]*"|\'[^\']*\'|\S+', args)]
    else:
        words = [os.fsdecode(word) if isinstance(word, (bytes, os.PathLike)) else str(word)
                 for word in args]
    if executable is not None:
        words = [os.fsdecode(executable), *words[1:]]
    return words


def _run_by_python(words: list):
    """What a Python is told to run and the words that are for it, as (name, words), or None.

    ``-m esptool`` and ``-mesptool`` name a module. The first word that is no option names a
    script. After ``-c`` that word is code, which is the name of no tool.
    """
    at = 1
    while at < len(words):
        word = words[at]
        if word == "-m":
            return (words[at + 1], words[at + 2:]) if at + 1 < len(words) else None
        if word.startswith("-m"):
            return word[2:], words[at + 1:]
        if not word.startswith("-"):
            return word, words[at + 1:]
        at += 2 if word in _PYTHON_OPTION_WITH_A_WORD else 1
    return None


def _device_tool_asked(words: list):
    """The tool of ``_DEVICE_TOOLS`` that *words* start and what it is asked, or None."""
    while words and _program(words[0]) == "sudo":
        words = words[1:]
        while words and words[0].startswith("-"):
            words = words[1:]
    if not words:
        return None
    program = _program(words[0])
    if program in _DEVICE_TOOLS:
        return program, words[1:]
    if "--_run-esptool" in words:  # the packaged app, told to run the esptool inside it
        return "esptool", words[words.index("--_run-esptool") + 1:]
    told = _run_by_python(words) if _PYTHON.fullmatch(program) else None
    if told and _program(told[0]) in _DEVICE_TOOLS:
        return _program(told[0]), told[1]
    return None


def _shell_tool(words: list) -> str:
    """Read the command handed to a shell, refusing a form whose child is not visible."""
    shell = _program(words[0])
    # The host-shell tests start an interactive cmd; its later stdin is outside this guard.
    if shell == "cmd" and len(words) == 1:
        return ""
    if shell == "cmd":
        markers = ("/c", "/k")
    elif shell in ("powershell", "pwsh"):
        markers = ("-command", "-c")
    else:
        markers = ("-c",)
    at = next((i for i, word in enumerate(words[1:], 1)
               if word.lower() in markers), None)
    if at is None or at + 1 == len(words):
        return f"{shell} with an unreadable command"
    command = " ".join(words[at + 1:])
    parts = _words(command)
    if not parts:
        return f"{shell} with an unreadable command"
    if shell in ("powershell", "pwsh") and any(
            phrase in command.lower() for phrase in _POWERSHELL_REFUSED):
        phrase = next(phrase for phrase in _POWERSHELL_REFUSED if phrase in command.lower())
        return f"powershell with {phrase}"
    for word in parts:
        program = _program(word.strip(";&|()"))
        if program in _DEVICE_TOOLS:
            return program
    if re.search(r"[%$`;\n&]|\|\|", command) or (shell == "cmd" and "|" in command):
        return f"{shell} with an unreadable command"
    first = parts[0].strip("\"'()")
    if shell == "cmd" and first.lower() == "mklink":
        return ""
    if shell in ("powershell", "pwsh") and (first.lower() == "get-disk" or
            command.lower() in ("(get-mppreference).puaprotection",
                                "(get-mpcomputerstatus).realtimeprotectionenabled")):
        return ""
    return f"{shell} with an unreadable command"


def device_tool(args, executable=None) -> str:
    """The reason a test does not start a command, or "" when it may.

    The reason is the name of the tool the command starts, where that is one of
    ``_DEVICE_TOOLS`` and it is asked for more than the few things that reach nothing. A text
    that is the path of a file is also read as that one program, since a path can hold a blank.
    A PowerShell is read for what it is told.
    """
    words = _words(args, executable)
    readings = [words]
    if isinstance(args, str) and executable is None and os.path.isfile(args.strip("\"'")):
        readings.append([args.strip("\"'")])
    for reading in readings:
        asked = _device_tool_asked(reading)
        if asked and (not asked[1] or asked[1][0] not in _DEVICE_TOOLS[asked[0]]):
            return asked[0]
    if words and _program(words[0]) in ("cmd", "powershell", "pwsh", "bash", "sh"):
        return _shell_tool(words)
    return ""


def esptool_on_a_port(args) -> bool:
    """True for a command that starts esptool in a way that can open a serial port.

    That is every command but its version and its help. One that names no port is among them:
    esptool then tries every serial port of the machine, one after the other.
    """
    return device_tool(args) == "esptool"


def _guard_process_starts(record: dict) -> None:
    """Refuse the start of a tool that reaches a device, for every process from here on.

    The check sits in ``subprocess.Popen`` itself and not in a class put in its place, so that a
    class somebody made of it earlier goes through the check too. A refused start fails the way
    a missing program does, before a process exists.
    """
    record["start"] = subprocess.Popen.__init__

    def start(process, args, *more, **options):
        executable = options.get("executable", more[1] if len(more) > 1 else None)
        tool = device_tool(args, executable)
        if tool:
            record["started"].append(" ".join(_words(args, executable)))
            raise FileNotFoundError(2, f"the test suite does not start {tool} near a device")
        return record["start"](process, args, *more, **options)

    subprocess.Popen.__init__ = start


def _guard_serial_ports(record: dict) -> None:
    """Refuse the open of pyserial's own port class, whatever the port is called.

    The open fails the way a missing port does. Ports that are not of the machine are other
    classes and open as always: ``loop://``, and the simulated boards of ``tests/support``. The
    one port that is let through is the one the run was started with in ``CC_LIVE_PORT``, which
    is how a developer asks for the tests on a real board. It is read once, when the run starts:
    a test that sets the variable opens nothing by it.

    The machine also has no ports to list, but for that one. Listing touches no board. It makes
    a test depend on what is plugged in, and code that goes on to open what it found is stopped
    only at the open. A test that needs ports puts a list of its own in the place of
    ``comports``.
    """
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:  # the suite runs without pyserial too
        return
    record["open"], record["ports"] = serial.Serial.open, list_ports.comports

    def open_port(port, *args, **kwargs):
        name = str(getattr(port, "port", None))
        if record["live_port"] and name.casefold() == record["live_port"].casefold():
            return record["open"](port, *args, **kwargs)
        record["opened"].append(name)
        raise serial.SerialException(
            f"could not open port {name!r}: the test suite opens no serial port of this machine")

    def comports(*args, **kwargs):
        live = record["live_port"].casefold()
        if not live:
            return []
        return [port for port in record["ports"](*args, **kwargs)
                if str(port.device).casefold() == live]

    serial.Serial.open = open_port
    list_ports.comports = comports


def _top_of_a_drive(folder: str) -> bool:
    """Whether *folder* is the top folder of a drive: the root of a drive on Windows, and on
    Linux and macOS anything in the folders where a removable drive is mounted, which is where
    ``FlashEngine._uf2_candidate_volumes`` looks for one."""
    if os.name == "nt":
        return os.path.splitdrive(folder)[1] in ("\\", "/")
    parts = Path(folder).parts
    return parts[1:2] in (("media",), ("Volumes",)) or parts[1:3] == ("run", "media")


#: The copies of ``shutil`` that the guard holds. ``copytree`` puts a folder where the others
#: put a file.
_HELD_COPIES = ("copyfile", "copy", "copy2", "move", "copytree")


def _guard_drive_copies(record: dict) -> None:
    """Keep every flash off the drive of a board in bootloader mode, for the whole run.

    Such a board shows itself as a drive with ``INFO_UF2.TXT`` in its top folder, and whatever
    is copied there is written to the board. Here the machine has no such drive:
    ``_uf2_candidate_volumes`` gives none. The search of the machine it stands for is kept in
    the record as ``drives``, to be tried over a tree a test makes up, and the stand-in as
    ``no_drives``. A test that needs a drive puts folders of its own in its place.

    A copy into the top folder of a drive is refused all the same, before a byte is written,
    and the test fails when it ends. Each copy of ``_HELD_COPIES`` is held by itself: on Windows
    ``copy2`` copies with the system's own call, and ``move`` and ``copytree`` call the ``copy2``
    they were made with. What the guard cannot hold: a file opened and written by hand,
    ``os.rename`` or ``os.replace``, and a copy made by another program. So the copy the app
    makes to such a drive is held to one of these copies, by a test that reads its source
    (``tests/test_device_tool_guard.py``).
    """
    from src.core.flash_engine import FlashEngine

    record["drives"] = FlashEngine._uf2_candidate_volumes
    record["no_drives"] = FlashEngine._uf2_candidate_volumes = lambda self: []

    def holding(name):
        copy = getattr(shutil, name)

        def guarded(src, dst, *args, **kwargs):
            placed = os.fsdecode(dst)
            if name != "copytree" and os.path.isdir(placed):
                placed = os.path.join(placed, os.path.basename(os.fsdecode(src)))
            if _top_of_a_drive(os.path.dirname(os.path.abspath(placed))):
                record["raw"].append(placed)
                raise OSError(f"the test suite copies to no drive of this machine: {placed}")
            return copy(src, dst, *args, **kwargs)

        return guarded

    for name in _HELD_COPIES:
        setattr(shutil, name, holding(name))


def _guard_the_outer_temp_folder(record: dict) -> None:
    """Keep every test from making or removing anything in the temp folder the run was started
    with (``outer`` of ``_temp_folder_of_the_run``), for the whole run.

    Every way ``tempfile`` makes a file or a folder decides the folder in ``_sanitize_params``,
    and one made in the outer folder is refused there, before it exists. So is a
    ``shutil.rmtree`` of the outer folder or of anything directly in it, and the test fails
    when it ends. The run removes its own folder with the ``rmtree`` kept in the record as it
    was. What the guard cannot hold: a file made or removed by hand, with ``open``, ``os.mkdir``
    or ``os.remove``, and what another program does.
    """
    remove, decide = shutil.rmtree, tempfile._sanitize_params
    record["rmtree"] = remove

    def is_outer(folder) -> bool:
        return (os.path.normcase(os.path.realpath(os.fsdecode(folder)))
                == os.path.normcase(_temp_folder_of_the_run()["outer"]))

    def refused(what: str) -> OSError:
        record["temp"].append(what)
        return OSError("the test suite makes or removes nothing in the temp folder it was "
                       f"started with: {what}")

    def deciding(prefix, suffix, folder):
        decided = decide(prefix, suffix, folder)
        if is_outer(decided[2]):
            raise refused(f"tempfile in {os.fsdecode(decided[2])}")
        return decided

    @functools.wraps(remove)
    def removing(path, *args, **kwargs):
        at = os.path.abspath(os.fsdecode(path))
        if is_outer(at) or is_outer(os.path.dirname(at)):
            raise refused(f"rmtree {at}")
        return remove(path, *args, **kwargs)

    tempfile._sanitize_params, shutil.rmtree = deciding, removing


#: What each guard holds against a test, by the list it notes it in.
_GUARDED = {
    "started": "started a tool that reaches a device",
    "opened": "opened a serial port of this machine",
    "raw": "wrote to a drive of this machine",
    "temp": "made or removed something in the temp folder the run was started with",
}


def _device_guards() -> dict:
    """The record of the guards, which are put in place once for the whole run.

    This file is imported twice in one run (see ``_isolate_home``), so the record is kept on
    ``sys``, where the second import finds what the first one made.
    """
    record = getattr(sys, "_cc_device_guards", None)
    if record is None:
        record = {"live_port": os.environ.get("CC_LIVE_PORT", "").strip(), "workers": [],
                  **{kind: [] for kind in _GUARDED}}
        #: Where a thing is noted while no test is running.
        record["unwatched"] = {kind: record[kind] for kind in _GUARDED}
        _guard_the_outer_temp_folder(record)
        _guard_process_starts(record)
        _guard_serial_ports(record)
        _guard_drive_copies(record)
        sys._cc_device_guards = record
    return record


_device_guards()


def _watching(kind: str):
    """Give the list of what was tried from here on, and fail at the end if anything was.

    What was tried while no test was running, by a thread that an earlier test left behind, is
    held against the test that begins next: it fails before it starts, and says so.
    """
    record = _device_guards()
    outer, tried, earlier = record[kind], [], []
    if outer is record["unwatched"][kind]:
        earlier, outer[:] = list(outer), []
    record[kind] = tried
    try:
        assert not earlier, (f"something {_GUARDED[kind]} while no test was running: "
                             + " | ".join(earlier))
        yield tried
        assert not tried, f"the test {_GUARDED[kind]}: " + " | ".join(tried)
    finally:
        record[kind] = outer


def refusing_device_tools():
    """Fail at the end if a tool that reaches a device was started since this began.

    esptool opens the port it is given, resets the board on it, and writes to it when it is told
    to. With no port it tries every serial port of the machine. A test that reaches the real
    tool by mistake would do that to a board that is plugged in, and the other tools of
    ``_DEVICE_TOOLS`` do as much to what they are for. Such a start is refused for the whole run
    (``_guard_process_starts``). This is the part that makes the test fail: what was refused
    while it ran, by the test itself or by a thread an earlier test left running.

    A test of the code that runs a tool puts a process of its own in the place of
    ``subprocess.Popen``, and ``esptool version``, which opens nothing, is let through. Gives
    the list of what was refused, for the one test that is meant to try.
    """
    yield from _watching("started")


def refusing_serial_ports():
    """Fail at the end if a serial port of this machine was tried since this began.

    The open is refused for the whole run (``_guard_serial_ports``). This is the part that makes
    the test fail: the ports that were tried while it ran, by the test itself or by a thread an
    earlier test left running. Gives the list of them, for the one test that is meant to try.
    """
    yield from _watching("opened")


def refusing_raw_writes():
    """Fail at the end if a write to a drive of this machine was tried since this began.

    Gives the list of the drives that were tried, for the one test that is meant to try.
    """
    yield from _watching("raw")


def refusing_the_temp_folder_the_run_was_given():
    """Fail at the end if something was made or removed in the temp folder the run was started
    with since this began (``_guard_the_outer_temp_folder``). Gives the list of what was, for
    the one test that is meant to try."""
    yield from _watching("temp")


@pytest.fixture(autouse=True)
def _nothing_in_the_temp_folder_the_run_was_given():
    """No test makes or removes anything in the temp folder the run was started with: see
    ``refusing_the_temp_folder_the_run_was_given``."""
    yield from refusing_the_temp_folder_the_run_was_given()


@pytest.fixture(autouse=True)
def _no_tool_near_a_device():
    """No test starts a tool that reaches a device: see ``refusing_device_tools``."""
    yield from refusing_device_tools()


@pytest.fixture(autouse=True)
def _no_serial_port_of_this_machine():
    """No test opens a serial port of this machine: see ``refusing_serial_ports``."""
    yield from refusing_serial_ports()


@pytest.fixture(autouse=True)
def _no_card_of_this_machine(monkeypatch):
    """Keep every test off the removable drives of the machine it runs on.

    The SD backend asks the system which drives are removable, and writes an image only to one
    of those. Here the system has none. So nothing a test does can end in a write to a drive,
    and no test depends on what is plugged in. A test that needs a card gives
    ``detect_sd_cards`` one of its own.

    On Windows the write goes to the drive from inside this process. Should a test get that far
    all the same, the write is refused and the test fails when it ends. On Linux and macOS the
    write is ``dd``, which no test starts.
    """
    from src.core.backends import sd_backend

    record = _device_guards()

    def no_write(_image, device, *_more, **_options):
        record["raw"].append(str(device))
        raise OSError(f"the test suite writes to no drive of this machine: {device}")

    for lister in ("_detect_sd_windows", "_detect_sd_linux", "_detect_sd_macos"):
        monkeypatch.setattr(sd_backend, lister, lambda on_line: [])
    monkeypatch.setattr(sd_backend, "_write_windows", no_write)
    yield from refusing_raw_writes()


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


#: How long the end of a test waits for a thread of Qt's that is still running, in milliseconds.
THREAD_WAIT_MS = 5000


def _qt_threads() -> dict:
    """The thread objects of Qt that were started in this run: ``fresh`` since the last test
    ended, and ``stuck``, which were still running after the end of a test had waited for them.

    Qt ends the process when a thread object is destroyed before its thread has ended, with no
    traceback. A test that drops the widget that owns a worker destroys the worker with it, in
    the line that made the widget or on leaving the function, and whether the thread had ended
    by then is a matter of timing. A thread that has only just been started is held by nothing
    else at all: it has not been given the interpreter yet, so not even its own ``run`` holds
    it. So every thread object is held here from its start, where no test can drop it.
    ``reap_qt_workers`` waits for it when the test has ended, and lets it go once its thread
    has.

    A thread object that has a parent in Qt is destroyed with that parent, whatever holds it
    here.

    This file is imported twice in one run (see ``_isolate_home``), so the record is kept on
    ``sys``, where the second import finds what the first one made.
    """
    record = getattr(sys, "_cc_qt_threads", None)
    if record is None:
        record = sys._cc_qt_threads = {"fresh": [], "stuck": []}
        try:
            from PyQt5.QtCore import QThread
        except Exception:  # noqa: BLE001 - no PyQt5, so no thread of Qt's to hold
            return record
        start = QThread.start

        def start_and_hold(thread, *args, **kwargs):
            record["fresh"].append(thread)
            return start(thread, *args, **kwargs)

        QThread.start = start_and_hold
    return record


_qt_threads()


def _thread_runs(thread) -> bool:
    try:
        return thread.isRunning()
    except RuntimeError:  # Qt destroyed it with its parent
        return False


def _wait_for_started_threads() -> None:
    """Wait for every thread that was started since the last test ended, and let go of those
    that have ended. One that is still running after ``THREAD_WAIT_MS`` stays held, so that it
    is never destroyed while it runs, and is not waited for a second time."""
    threads = _qt_threads()
    for thread in threads["fresh"]:
        if _thread_runs(thread):
            thread.wait(THREAD_WAIT_MS)
    threads["stuck"][:] = [thread for thread in threads["stuck"] + threads["fresh"]
                           if _thread_runs(thread)]
    threads["fresh"][:] = []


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

    A worker whose widget is gone by now, or is no top-level widget, or has no ``shutdown``, is
    answered for by nobody here. Those are waited for next: every thread object is held from
    its start (``_qt_threads``), so none was destroyed with the widget that owned it.
    """
    try:
        from PyQt5.QtWidgets import QApplication
    except Exception:  # noqa: BLE001 — PyQt5 not installed: no Qt test ran, nothing to reap
        return
    app = QApplication.instance()
    # Workers must stop emitting signals before we drain the queue.
    for w in list(app.topLevelWidgets()) if app is not None else ():
        shut = getattr(w, "shutdown", None)
        if callable(shut):
            try:
                shut()
            except Exception:  # noqa: BLE001 — a reaper must never fail an otherwise-green test
                pass
    _wait_for_started_threads()
    if app is None:
        return
    # A later processEvents() could deliver a leftover signal to a freed widget.
    app.processEvents()
    app.removePostedEvents(None)


# Qt objects must die on their owning thread. CPython can run cyclic GC on any thread that
# allocates, so a helper in a later test could destroy a widget and crash the interpreter
# without a traceback. Collect on the main thread after the workers join. Freeze survivors so
# each pass only visits new objects. Scanning everything triples the suite time. Objects that
# become garbage after freezing cost some memory but stay safe from collection on another
# thread.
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


def left_when_the_run_ended() -> list:
    """What the guards against a device refused after the last test, when no test came after
    to answer for it, in this process and in the workers of pytest-xdist."""
    record = _device_guards()
    return [f"something {_GUARDED[kind]} after the last test: {what}"
            for kind in _GUARDED for what in record["unwatched"][kind]] + list(record["workers"])


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """Take what a worker of pytest-xdist had left when it ended."""
    _device_guards()["workers"].extend(getattr(node, "workeroutput", {}).get("cc_left", ()))


def threads_still_running() -> str:
    """The line for a run that ended with threads of Qt still running that a test had started
    and never ended, or "". Such a thread is held, so it takes nothing down. It is said
    because the widget that owns it was not shut down."""
    names = sorted(type(thread).__name__ for thread in _qt_threads()["stuck"]
                   if _thread_runs(thread))
    return ("threads of Qt that a test started were still running when the run ended: "
            + ", ".join(names)) if names else ""


def pytest_sessionfinish(session, exitstatus):
    """Stash the real exit code so :func:`pytest_unconfigure` can force a clean Qt exit with it.

    Also removes the run's temp folder, with the throwaway home in it, here, because the forced
    Qt exit skips ``atexit``. What cannot be removed is left.

    A run in which something reached for a device after its last test does not end well. A
    worker of pytest-xdist hands what it has to the main process, which says it.
    """
    left = left_when_the_run_ended()
    to_main = getattr(session.config, "workeroutput", None)
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if left and to_main is not None:
        to_main["cc_left"] = left
    elif left:
        for line in left:
            reporter.write_line(line, red=True) if reporter else print(line)
        if not exitstatus:
            session.exitstatus = exitstatus = pytest.ExitCode.TESTS_FAILED
    still = threads_still_running()
    if still:
        reporter.write_line(still, red=True) if reporter else print(still)
        if not exitstatus:
            session.exitstatus = exitstatus = pytest.ExitCode.TESTS_FAILED
    session.config._qt_exitstatus = int(exitstatus) if exitstatus is not None else 0
    _device_guards()["rmtree"](_temp_folder_of_the_run()["run"], onexc=writable_and_again)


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


@pytest.fixture(autouse=True)
def _esptool_of_the_old_names(monkeypatch):
    """Every test sees an esptool 4, whatever is installed on the machine it runs on.

    The app hands esptool 5 other names for its commands than esptool 4. A test that looks
    at a command would otherwise pass or fail by what the machine has. The tests of the
    names themselves ask for this fixture, which gives the real question back.
    """
    from src.core import flash_core

    installed = flash_core.esptool_major
    monkeypatch.setattr(flash_core, "esptool_major", lambda: 4)
    return installed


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
