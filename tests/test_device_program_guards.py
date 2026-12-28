"""Tests must never start tools that can write to nearby or connected devices. The guard
rejects them before process creation. Calls that could reach a real launcher use a version
check or a PowerShell comment in case the guard fails.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import MappingProxyType

import conftest
import pytest

device_tool = conftest.device_tool
ROOT = Path(__file__).resolve().parent.parent
#: No port can be called this.
PORT = "NO-SUCH-PORT-FOR-A-TEST"
#: No drive can be numbered this.
DRIVE = r"\\.\PhysicalDrive999"


def _said(failed) -> str:
    """What a failed assertion of the guard says, without what pytest adds below it."""
    return str(failed.value).splitlines()[0]


@pytest.mark.parametrize("command, tool", [
    # esptool, in every shape a command comes in.
    ([sys.executable, "-m", "esptool", "--port", PORT, "chip_id"], "esptool"),
    ([sys.executable, "-mesptool", "--port", PORT, "chip_id"], "esptool"),
    ([sys.executable, "-u", "-m", "esptool", "chip_id"], "esptool"),
    ([sys.executable, "-u", "C:/tools/esptool.py", "--port", PORT, "flash_id"], "esptool"),
    ([sys.executable, "-X", "utf8", "-W", "ignore", "-m", "esptool"], "esptool"),
    (["python3", "C:/tools/esptool.py", "--port", PORT, "flash_id"], "esptool"),
    (["py", "-3.12", "-m", "esptool", "erase_flash"], "esptool"),
    (["C:/Python312/pythonw.exe", "-m", "esptool", "erase_flash"], "esptool"),
    (["/usr/bin/python3.12", "-m", "esptool", "erase_flash"], "esptool"),
    (["esptool.cmd", "erase_flash"], "esptool"), (["esptool.bat", "erase_flash"], "esptool"),
    ([b"esptool", b"--port", PORT.encode(), b"write_flash"], "esptool"),
    ([Path("C:/tools/esptool.exe"), "--port", PORT, "read_mac"], "esptool"),
    (Path("C:/Program Files/Espressif/esptool.exe"), "esptool"),
    (b"esptool", "esptool"),
    ('"C:\\Program Files\\Espressif\\esptool.exe" --port ' + PORT + " flash_id", "esptool"),
    ("'/opt/esp tools/esptool' erase_flash", "esptool"),
    (["sudo", "esptool", "erase_flash"], "esptool"),
    (["sudo", "-E", "python3", "-m", "esptool", "erase_flash"], "esptool"),
    # Its relative that burns fuses, as a program and as a module.
    (["espefuse", "--port", PORT, "burn_efuse", "DIS_USB_JTAG"], "espefuse"),
    (["espefuse.py", "summary"], "espefuse"),
    ([sys.executable, "-m", "espefuse", "summary"], "espefuse"),
    # The flashers of the other backends.
    (["dfu-util", "-D", "fw.bin"], "dfu-util"), (["dfu-util", "--version"], "dfu-util"),
    (["C:/tools/cc2538-bsl.py", "-p", PORT, "-w", "fw.hex"], "cc2538-bsl"),
    ([sys.executable, "C:/tools/cc2538-bsl.py", "-w", "fw.hex"], "cc2538-bsl"),
    (["hackrf_spiflash", "-w", "fw.bin"], "hackrf_spiflash"),
    (["adafruit-nrfutil", "dfu", "serial", "-p", PORT], "adafruit-nrfutil"),
    (["nrfutil", "dfu", "serial"], "nrfutil"),
    (["C:/Program Files/qFlipper/qFlipper-cli.exe", "firmware", "fw.dfu"], "qflipper-cli"),
    (["qFlipper"], "qflipper"),
    (["adb", "devices"], "adb"), (["adb.exe", "version"], "adb"),
    (["rtltool.py", "-p", PORT, "wf", "0", "fw.bin"], "rtltool"),
    ([sys.executable, "tools/rtltool.py", "-p", PORT], "rtltool"),
    (["upload_image_tool_windows.exe", ".", PORT], "upload_image_tool_windows"),
    (["./upload_image_tool_linux", ".", PORT], "upload_image_tool_linux"),
    # A drive.
    (["dd", "if=a.img", "of=/dev/nothing-of-a-test", "bs=4M"], "dd"),
    (["sudo", "dd", "if=/dev/nothing-of-a-test", "bs=4M"], "dd"),
    (["umount", "/media/nothing-of-a-test"], "umount"),
    (["diskutil", "unmountDisk", "/dev/nothing-of-a-test"], "diskutil"),
    (["diskutil"], "diskutil"),
    # The network and the air.
    (["nmap", "-sn", "192.0.2.0/24"], "nmap"), (["C:/Program Files/Nmap/nmap.exe"], "nmap"),
    (["ip", "link", "set", "wlan0", "down"], "ip"), (["arp", "-d", "192.0.2.1"], "arp"),
    (["aireplay-ng", "--deauth", "1", "wlan0mon"], "aireplay-ng"),
    (["airodump-ng", "wlan0mon"], "airodump-ng"), (["besside-ng.exe", "wlan0mon"], "besside-ng"),
    # A PowerShell that asks for administrator rights, or changes what Defender leaves alone.
    (["powershell", "-NoProfile", "-Command", "Start-Process powershell -Verb RunAs -Wait"],
     "powershell with -verb runas"),
    (["pwsh", "-Command", "Add-MpPreference -ExclusionPath 'C:\\x'"],
     "powershell with add-mppreference"),
    ("powershell -Command \"Set-MpPreference -PUAProtection 0\"",
     "powershell with set-mppreference"),
    (["powershell", "-Command", "Remove-MpPreference -ExclusionPath C:/x"],
     "powershell with remove-mppreference"),
])
def test_a_command_that_reaches_a_device_is_known_for_one(command, tool):
    assert device_tool(command) == tool


@pytest.mark.parametrize("command", [
    # What reaches nothing, of a tool that can.
    [sys.executable, "-m", "esptool", "version"], ["esptool.exe", "--help"], ["esptool", "-h"],
    [sys.executable, "-mesptool", "version"], [sys.executable, "-mesptool", "--help"],
    ["CyberController.exe", "--_run-esptool", "version"],
    ["diskutil", "list", "-plist", "external"], ["diskutil", "info", "-plist", "disk9"],
    ["nmap", "--version"], ["nmap", "-V"], ["ip", "neigh"], ["arp", "-a"],
    ["C:\\Windows\\System32\\arp.exe", "-a"], ["arp", "-an"],
    # Programs that only carry the name of one somewhere in their words.
    ["git", "commit", "-m", "esptool"], [sys.executable, "-m", "pip", "install", "esptool"],
    [sys.executable, "-c", "print('esptool --port COM5 erase_flash')"],
    [sys.executable, "-cimport esptool"], ["where", "esptool"], ["git", "add", "tools/esptool.py"],
    "git add tools/esptool", ["icacls", "C:/tmp/dd", "/grant:r", "x"], ["notadb", "devices"],
    ["esptool-notes.txt"], [sys.executable, "-m", "nmapthing"], [sys.executable],
    [sys.executable, "-m"], [sys.executable, "-W", "ignore"],
    ["pypy3", "notes.py"], ["esptool.txt", "erase_flash"], ["pythonista", "-m", "esptool"],
    # The ones the suite does start.
    ["git", "status"], ["node", "harness.js"], ["cmd"],
    ["cmd", "/c", "mklink", "/J", "a", "b"],
    ["lsblk", "-J"], ["gpg", "--verify", "a.sig", "a"], ["aircrack-ng", "--help"],
    ["hashcat", "--version"], ["hcxpcapngtool", "--version"],
    ["powershell", "-NoProfile", "-Command", "Get-Disk | ConvertTo-Json -Compress"],
    ["powershell", "-NoProfile", "-NonInteractive", "-Command",
     "(Get-MpPreference).PUAProtection"],
    [], "", (),
])
def test_a_command_that_reaches_nothing_is_let_through(command):
    assert device_tool(command) == ""


def test_the_program_that_runs_is_the_one_named_apart_from_the_words():
    """``Popen(args, executable=...)`` runs the second and shows the first as its name."""
    assert device_tool(["a-harmless-name", "--port", PORT, "chip_id"],
                       executable="C:/tools/esptool.exe") == "esptool"
    assert device_tool(["esptool", "--port", PORT], executable=sys.executable) == ""
    assert device_tool("a-harmless-name erase_flash", executable=b"/usr/bin/esptool") == "esptool"


def test_a_text_that_is_the_path_of_a_file_is_read_as_one_program(tmp_path):
    """Without a shell, a single string can be an executable path containing spaces. Only
    existing files qualify.
    """
    folder = tmp_path / "esp tools"
    folder.mkdir()
    (folder / "esptool").write_text("")
    (folder / "notes").write_text("")

    assert device_tool(str(folder / "esptool")) == "esptool"
    assert device_tool(str(folder / "notes")) == ""
    assert device_tool(str(tmp_path / "no such folder" / "esptool")) == ""


def test_every_tool_is_refused_whatever_it_is_asked_but_for_its_few_words():
    for tool, harmless in conftest._DEVICE_TOOLS.items():
        assert device_tool([tool]) == tool, "with no words at all"
        assert device_tool([tool, "--a-word-of-a-test"]) == tool
        assert device_tool([tool.upper() + ".EXE", "x"]) == tool, "a name is not held to its case"
        for word in harmless:
            assert device_tool([tool, word]) == "", (tool, word)
            assert device_tool([tool, "x", word]) == tool, "only the first word counts"


#: Commands the guard refuses that would do nothing if it ever failed.
WOULD_DO_NOTHING = [
    ["dfu-util", "--version"], ["adb", "version"], ["dd", "--version"], ["umount", "--version"],
    ["nmap", "--a-word-of-a-test"], ["espefuse", "--help"], ["aireplay-ng", "--help"],
    ["powershell", "-NoProfile", "-Command", "# -Verb RunAs"],
]


@pytest.mark.parametrize("command", WOULD_DO_NOTHING,
                         ids=[command[0] for command in WOULD_DO_NOTHING])
def test_the_start_of_a_tool_is_refused(_no_tool_near_a_device, command):
    """Consume the expected refusal so it cannot fail the next test."""
    with pytest.raises(FileNotFoundError, match="the test suite does not start .* near a device"):
        subprocess.run(command, capture_output=True)
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(" ".join(f'"{word}"' if " " in word else word for word in command))

    assert _no_tool_near_a_device == [" ".join(command)] * 2
    _no_tool_near_a_device.clear()


def test_a_program_named_apart_from_its_words_is_refused_too(_no_tool_near_a_device):
    with pytest.raises(FileNotFoundError, match="does not start esptool near a device"):
        subprocess.Popen(["a-harmless-name", "--port", PORT, "chip_id"], executable="esptool")
    with pytest.raises(FileNotFoundError, match="does not start esptool near a device"):
        subprocess.Popen(["a-harmless-name", "--port", PORT, "chip_id"], -1, "esptool")

    assert _no_tool_near_a_device == [f"esptool --port {PORT} chip_id"] * 2
    _no_tool_near_a_device.clear()


@pytest.mark.parametrize("command", [
    ["cmd", "/c", "adb version"],
    ["powershell", "-Command", "adb version"],
    ["pwsh", "-Command", "& adb version"],
    ["bash", "-c", "adb version"],
    ["sh", "-c", "adb version"],
])
def test_a_device_tool_inside_a_shell_is_refused_without_starting_it(
        _no_tool_near_a_device, monkeypatch, command):
    reached = []
    monkeypatch.setitem(conftest._device_guards(), "start",
                        lambda *args, **kwargs: reached.append(args))

    with pytest.raises(FileNotFoundError, match="does not start adb near a device"):
        subprocess.Popen.__init__(object(), command)

    assert reached == []
    assert _no_tool_near_a_device == [" ".join(command)]
    _no_tool_near_a_device.clear()


@pytest.mark.parametrize("command", [
    ["cmd", "/c", ""],
    ["cmd", "/c", "%CC_COMMAND%"],
    ["cmd", "/c", "mklink /J a b & inert-script.bat"],
    ["powershell", "-EncodedCommand", "inert-encoded-text"],
])
def test_a_shell_command_the_guard_cannot_read_is_refused(
        _no_tool_near_a_device, monkeypatch, command):
    reached = []
    monkeypatch.setitem(conftest._device_guards(), "start",
                        lambda *args, **kwargs: reached.append(args))

    with pytest.raises(FileNotFoundError, match="unreadable command"):
        subprocess.Popen.__init__(object(), command)

    assert reached == []
    assert _no_tool_near_a_device == [" ".join(command)]
    _no_tool_near_a_device.clear()


def test_a_test_that_started_a_tool_fails_when_it_ends():
    """A recorded attempt must fail the guard's teardown."""
    guard = conftest.refusing_device_tools()
    refused = next(guard)
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(["adb", "version"])

    with pytest.raises(AssertionError) as failed:
        next(guard)

    assert _said(failed) == "the test started a tool that reaches a device: adb version"
    assert refused == ["adb version"]


def test_programs_that_reach_nothing_start_as_always():
    ran = subprocess.run([sys.executable, "-c", "print('started')"], capture_output=True, text=True)
    by_name = subprocess.run(["a-name-of-a-test", "-c", "pass"], executable=sys.executable,
                             capture_output=True)

    assert (ran.returncode, ran.stdout.strip(), by_name.returncode) == (0, "started", 0)


def test_what_was_tried_between_two_tests_fails_the_next_before_it_starts(monkeypatch):
    """A leaked thread can outlive its test. The guard must refuse the attempt and report it
    to the next test.
    """
    record = sys._cc_device_guards
    between = ["adb version"]
    monkeypatch.setitem(record["unwatched"], "started", between)
    monkeypatch.setitem(record, "started", between)
    next_test = conftest.refusing_device_tools()

    with pytest.raises(AssertionError) as failed:
        next(next_test)

    assert _said(failed) == ("something started a tool that reaches a device while no test was "
                             "running: adb version")
    assert between == [], "it is held against one test and not against every test after it"
    assert record["started"] is between, "and the next thing is noted where it belongs again"


def test_what_a_test_tried_itself_is_not_taken_for_that(_no_tool_near_a_device):
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(["adb", "version"])
    inner = conftest.refusing_device_tools()

    assert next(inner) == []
    with pytest.raises(StopIteration):
        next(inner)
    assert _no_tool_near_a_device == ["adb version"]
    _no_tool_near_a_device.clear()


def _nothing_left(**left) -> dict:
    return {"started": [], "opened": [], "raw": [], "temp": [], **left}


def test_what_was_tried_after_the_last_test_is_said_when_the_run_ends(monkeypatch):
    record = sys._cc_device_guards
    monkeypatch.setitem(record, "unwatched", _nothing_left(started=["adb version"], opened=[PORT]))
    monkeypatch.setitem(record, "workers", ["from a worker"])

    assert conftest.left_when_the_run_ended() == [
        "something started a tool that reaches a device after the last test: adb version",
        f"something opened a serial port of this machine after the last test: {PORT}",
        "from a worker"]


def test_a_run_with_nothing_left_has_nothing_to_say():
    assert conftest.left_when_the_run_ended() == []


class _Session:
    def __init__(self, worker: bool):
        said = self.said = []

        class Reporter:
            def write_line(self, line, **_how):
                said.append(line)

        class Plugins:
            def get_plugin(self, name):
                return Reporter() if name == "terminalreporter" else None

        class Config:
            pluginmanager = Plugins()

        self.config, self.exitstatus = Config(), 0
        if worker:
            self.config.workeroutput = {}


@pytest.fixture
def run_end(monkeypatch):
    """Simulate a port attempt after the last test without removing the run's temp directory."""
    monkeypatch.setitem(sys._cc_device_guards, "unwatched", _nothing_left(opened=[PORT]))
    monkeypatch.setitem(sys._cc_device_guards, "rmtree", lambda *args, **kwargs: None)
    return f"something opened a serial port of this machine after the last test: {PORT}"


def test_a_run_that_reached_for_a_device_after_its_last_test_does_not_end_well(run_end):
    session = _Session(worker=False)

    conftest.pytest_sessionfinish(session, 0)

    assert session.said == [run_end]
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    assert session.config._qt_exitstatus == 1, "the forced end of a Qt run carries it too"


def test_a_run_that_had_failed_already_keeps_its_own_ending(run_end):
    session = _Session(worker=False)
    session.exitstatus = 2

    conftest.pytest_sessionfinish(session, 2)

    assert session.said == [run_end] and session.exitstatus == 2
    assert session.config._qt_exitstatus == 2


def test_a_worker_hands_what_it_has_to_the_main_process(run_end, monkeypatch):
    worker = _Session(worker=True)

    conftest.pytest_sessionfinish(worker, 0)

    assert worker.config.workeroutput == {"cc_left": [run_end]}
    assert worker.said == [] and worker.exitstatus == 0, "the main process says it and fails"

    class Node:
        workeroutput = worker.config.workeroutput

    monkeypatch.setitem(sys._cc_device_guards, "workers", [])
    monkeypatch.setitem(sys._cc_device_guards, "unwatched", _nothing_left())
    conftest.pytest_testnodedown(Node(), None)
    main = _Session(worker=False)
    conftest.pytest_sessionfinish(main, 0)

    assert main.said == [run_end] and main.exitstatus == pytest.ExitCode.TESTS_FAILED


def test_a_run_that_ends_well_ends_well(monkeypatch):
    monkeypatch.setitem(sys._cc_device_guards, "rmtree", lambda *args, **kwargs: None)
    session = _Session(worker=False)

    conftest.pytest_sessionfinish(session, 0)

    assert session.said == [] and session.exitstatus == 0 and session.config._qt_exitstatus == 0


def test_the_machine_has_no_removable_drive_to_write_to(monkeypatch):
    """The SD backend must find no cards without querying the host for drives."""
    from src.core.backends import sd_backend

    monkeypatch.setattr(sd_backend.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sd_backend.subprocess, "run",
                        lambda *args, **kwargs: pytest.fail(f"the system was asked: {args}"))
    lines: list[str] = []
    for lister in (sd_backend._detect_sd_windows, sd_backend._detect_sd_linux,
                   sd_backend._detect_sd_macos, sd_backend.detect_sd_cards):
        assert lister(lines.append) == []


def test_an_image_is_written_to_no_drive_the_backend_did_not_find(tmp_path):
    from src.core.backends import sd_backend

    image = tmp_path / "an.img"
    image.write_bytes(b"\0" * 512)

    with pytest.raises(ValueError, match="not found once among detected removable drives"):
        sd_backend.write_image(str(image), sd_backend.DriveTarget.from_card({"device": DRIVE}),
                               lambda line: None, confirmed=True)


def test_a_write_from_inside_the_process_is_refused(_no_card_of_this_machine, tmp_path):
    """Use a nonexistent drive and consume the expected write refusal."""
    from src.core.backends import sd_backend

    with pytest.raises(OSError, match="writes to no drive of this machine"):
        sd_backend._write_windows(str(tmp_path / "an.img"), DRIVE, lambda line: None,
                                  expected_disk_id="")

    assert _no_card_of_this_machine == [DRIVE]
    _no_card_of_this_machine.clear()


def test_a_test_that_wrote_to_a_drive_fails_when_it_ends():
    guard = conftest.refusing_raw_writes()
    tried = next(guard)
    tried.append(DRIVE)

    with pytest.raises(AssertionError) as failed:
        next(guard)

    assert _said(failed) == "the test wrote to a drive of this machine: " + DRIVE


#: The programs the app can start that reach no device, and why. A program the source names is
#: either in ``conftest._DEVICE_TOOLS`` or here.
REACHES_NOTHING = {
    "aircrack-ng": "works on a capture file",
    "hashcat": "works on a file of hashes",
    "hcxpcapngtool": "works on a capture file",
    "gpg": "checks a signature", "gpg2": "checks a signature",
    "lsblk": "lists the drives", "cmd": "the shell of the machine, told what a test tells it",
    "powershell": "read for what it is told (conftest._POWERSHELL_REFUSED)",
}
STARTS = {"run", "Popen", "check_output", "check_call", "call"}


def _text(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _texts(node, constants):
    """Resolve literal strings, lists and tuples, including module constants. Return None for
    dynamic values.
    """
    if _text(node) is not None:
        return [_text(node)]
    if isinstance(node, (ast.Tuple, ast.List)):
        parts = [_texts(part, constants) for part in node.elts]
        return None if None in parts else [word for part in parts for word in part]
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def _is_a_start(node) -> bool:
    """True for a call of ``subprocess`` that starts the program its first word names."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr not in STARTS:
        return False
    first = node.args[0]
    return (ast.unparse(node.func.value).endswith("subprocess")
            and isinstance(first, (ast.List, ast.Tuple)) and bool(first.elts)
            and _text(first.elts[0]) is not None)


def programs_named_in(source: str):
    """Locate program names in which calls and subprocess argument lists. Track lookups that
    cannot be resolved from literals or loops over literals.
    """
    tree = ast.parse(source)
    constants = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            words = _texts(node.value, constants)
            if words is not None:
                constants[node.targets[0].id] = words
    loops = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.For, ast.comprehension)) and isinstance(node.target, ast.Name):
            loops.setdefault(node.target.id, []).append(_texts(node.iter, constants))
    named, unsaid = set(), []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = getattr(node.func, "attr", None) or getattr(node.func, "id", "")
        if called == "get_exec_path":
            unsaid.append(node.lineno)
            continue
        if not node.args:
            continue
        first = node.args[0]
        if called == "which":
            words = _texts(first, constants)
            looped = loops.get(first.id, [None]) if isinstance(first, ast.Name) else [None]
            if words is None and None not in looped:
                words = [word for part in looped for word in part]
            if words is None:
                unsaid.append(node.lineno)
            else:
                named.update(words)
        elif _is_a_start(node):
            named.add(_text(first.elts[0]))
    return named, sorted(unsaid)


def test_the_reading_of_a_file_for_its_programs():
    named, unsaid = programs_named_in(
        'import shutil, subprocess\n'
        'NAMES = ("one.py", "one")\n'
        'MORE = NAMES + ("never",)\n'
        'def f(asked, profile):\n'
        '    shutil.which("two")\n'
        '    for name in NAMES:\n'
        '        shutil.which(name)\n'
        '    next(shutil.which(n) for n in ("three", "four"))\n'
        '    for cand in profile.names:\n'
        '        shutil.which(cand)\n'
        '    shutil.which(asked)\n'
        '    subprocess.run(["five", "-x"])\n'
        '    subprocess.Popen(["six"] + asked)\n'
        '    subprocess.run(asked)\n'
        '    other.run(["seven"])\n')

    assert named == {"one.py", "one", "two", "three", "four", "five"}
    assert unsaid == [10, 11]


def test_a_manual_path_search_needs_a_list_of_programs():
    assert programs_named_in("for folder in os.get_exec_path(): pass") == (set(), [1])


def _names_from_elsewhere() -> dict:
    """List the possible names for each dynamic lookup so new lookup sites require review."""
    from src.core import crack_pipeline, flash_backends
    from src.core.sdr import programs

    crackers = {crack_pipeline.CONVERTER, crack_pipeline.HASHCAT, crack_pipeline.AIRCRACK}
    asked_by_a_profile = set()
    for path in (ROOT / "src" / "config" / "profiles").glob("*.json"):
        tool = json.loads(path.read_text(encoding="utf-8")).get("nrf_dfu_tool")
        if tool:
            asked_by_a_profile.add(tool)
    of_a_backend = {name for backend in flash_backends.BACKENDS.values()
                    for name in backend.programs}
    return {
        "src/core/sdr/programs.py": set(programs.PROGRAM_NAMES),
        "src/core/crack_pipeline.py": crackers,
        "src/core/tool_installer.py": crackers,
        "src/core/flash_backends.py": asked_by_a_profile | of_a_backend,
        "src/core/firmware/backend.py": asked_by_a_profile | of_a_backend,
    }


@pytest.fixture(scope="module")
def programs_of_the_app():
    """Map programs to example files and flag files with unlisted dynamic lookups."""
    elsewhere = _names_from_elsewhere()
    names, unlisted, looked_up_elsewhere = {}, [], set()
    for path in sorted((ROOT / "src").rglob("*.py")):
        file = path.relative_to(ROOT).as_posix()
        if file == "src/core/tool_runner.py":
            continue
        named, unsaid = programs_named_in(path.read_text(encoding="utf-8"))
        if unsaid:
            looked_up_elsewhere.add(file)
            named |= elsewhere.get(file, set())
            if file not in elsewhere:
                unlisted.append(f"{file}:{unsaid[0]}")
        for name in named:
            names.setdefault(conftest._program(name), file)
    stale = tuple(sorted(set(elsewhere) - looked_up_elsewhere))
    return MappingProxyType(names), tuple(unlisted), stale


def test_every_program_the_app_can_start_is_refused_or_known_to_reach_nothing(programs_of_the_app):
    """Each program, including those chosen from tables, must be blocked or explicitly listed
    as harmless.
    """
    names, unlisted, stale = programs_of_the_app
    unknown = {name: file for name, file in names.items()
               if name not in conftest._DEVICE_TOOLS and name not in REACHES_NOTHING}

    assert not unlisted, f"a program is looked up by a name nobody has listed: {unlisted}"
    assert not stale, f"listed, and no longer looked up by a name the file does not say: {stale}"
    assert not unknown, f"does it reach a device? Say so in the guard or in this file: {unknown}"
    assert len(names) > 30, "the reading finds the programs the app has today"
    assert not set(REACHES_NOTHING) & set(conftest._DEVICE_TOOLS), "a program is one or the other"


def test_the_names_that_reach_nothing_are_names_the_app_has(programs_of_the_app):
    """Remove unused exceptions from the guard."""
    names, _unlisted, _stale = programs_of_the_app

    assert set(REACHES_NOTHING) <= set(names), sorted(set(REACHES_NOTHING) - set(names))


#: The top folder of a drive that cannot be there.
UF2_DRIVE = ("\\\\?\\Volume{00000000-0000-0000-0000-000000000000}\\" if sys.platform == "win32"
             else "/media/NO-SUCH-DRIVE-FOR-A-TEST")


def test_the_machine_has_no_drive_of_a_board_in_bootloader_mode():
    """The suite-wide replacement for UF2 drive discovery must hide all attached drives."""
    from src.core.flash_engine import FlashEngine

    guards = conftest._device_guards()

    assert FlashEngine._uf2_candidate_volumes is guards["no_drives"]
    assert FlashEngine._uf2_candidate_volumes is not guards["drives"]
    assert FlashEngine()._uf2_candidate_volumes() == []


def test_a_copy_to_the_top_folder_of_a_drive_is_refused(_no_card_of_this_machine, tmp_path):
    """Use a nonexistent drive and consume the expected copy refusal."""
    image = tmp_path / "fw.uf2"
    image.write_bytes(b"\0" * 512)
    target = os.path.join(UF2_DRIVE, "fw.uf2")

    with pytest.raises(OSError, match="copies to no drive of this machine"):
        shutil.copy2(image, target)

    assert _no_card_of_this_machine == [target]
    _no_card_of_this_machine.clear()


def test_a_copy_into_a_folder_goes_as_always(tmp_path):
    image = tmp_path / "fw.uf2"
    image.write_bytes(b"UF2")
    (tmp_path / "into").mkdir()

    shutil.copy2(image, tmp_path / "into")

    assert (tmp_path / "into" / "fw.uf2").read_bytes() == b"UF2"


def test_the_search_for_drives_looks_where_a_drive_is_mounted_on_linux_and_macos(monkeypatch):
    import posixpath
    import types

    from src.core import flash_engine

    tree = {"/media": ["user", "RPI-RP2"], "/media/user": ["NICENANO"], "/media/RPI-RP2": [],
            "/Volumes": ["CPLAYBOOT", "notes.txt"], "/Volumes/CPLAYBOOT": []}

    def listdir(folder):
        if folder not in tree:
            raise NotADirectoryError(20, "Not a directory", folder)
        return tree[folder]

    engine = flash_engine.FlashEngine()
    monkeypatch.setattr(flash_engine, "os", types.SimpleNamespace(
        name="posix", listdir=listdir, path=posixpath))

    assert conftest._device_guards()["drives"](engine) == [
        "/media/user", "/media/RPI-RP2", "/media/user/NICENANO", "/Volumes/CPLAYBOOT",
        "/Volumes/notes.txt"]


def test_the_search_for_drives_looks_at_every_drive_letter_on_windows(monkeypatch):
    import types

    from src.core import flash_engine

    engine = flash_engine.FlashEngine()
    monkeypatch.setattr(flash_engine, "os", types.SimpleNamespace(name="nt"))

    assert conftest._device_guards()["drives"](engine) == [
        f"{letter}:\\" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]


@pytest.mark.parametrize("copy", ["copyfile", "copy", "copy2", "move", "copytree"])
@pytest.mark.parametrize("given", ["a folder", "a path"])
def test_each_copy_the_guard_holds_is_refused_into_the_top_folder_of_a_drive(
        _no_card_of_this_machine, tmp_path, monkeypatch, copy, given):
    """Cover both destination directories and full file paths using a simulated drive."""
    source = tmp_path / ("fw" if copy == "copytree" else "fw.uf2")
    if copy == "copytree":
        source.mkdir()
        (source / "fw.uf2").write_bytes(b"\0" * 512)
    else:
        source.write_bytes(b"\0" * 512)
    real_isdir = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda path: path == UF2_DRIVE or real_isdir(path))
    target = UF2_DRIVE if given == "a folder" else os.path.join(UF2_DRIVE, source.name)

    with pytest.raises(OSError, match="copies to no drive of this machine"):
        getattr(shutil, copy)(source, target)

    placed = UF2_DRIVE if (copy, given) == ("copytree", "a folder") else os.path.join(
        UF2_DRIVE, source.name)
    assert _no_card_of_this_machine == [placed]
    assert source.exists()
    _no_card_of_this_machine.clear()


#: The names by which a function of the app finds or reads the drive of a board.
_OF_A_DRIVE = {"_UF2_INFO", "_uf2_candidate_volumes"}


def drive_writes_in(source: str) -> tuple[list, list]:
    """Find guarded copies and other file writes in functions that access board drives."""
    held, other = [], []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any((isinstance(node, ast.Name) and node.id in _OF_A_DRIVE)
                   or (isinstance(node, ast.Attribute) and node.attr in _OF_A_DRIVE)
                   for node in ast.walk(function)):
            continue
        for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
            called = call.func
            if not isinstance(called, (ast.Name, ast.Attribute)):
                continue
            name = called.id if isinstance(called, ast.Name) else called.attr
            of = called.value.id if isinstance(called, ast.Attribute) and isinstance(
                called.value, ast.Name) else ""
            if of == "shutil":
                (held if name in conftest._HELD_COPIES else other).append(call.lineno)
            elif of == "os" and name in ("open", "rename", "replace", "link", "symlink"):
                other.append(call.lineno)
            elif name in ("write_bytes", "write_text"):
                other.append(call.lineno)
            elif name == "open":
                mode = call.args[1] if len(call.args) > 1 else next(
                    (word.value for word in call.keywords if word.arg == "mode"), None)
                if mode is not None and not (isinstance(mode, ast.Constant)
                                             and not set(str(mode.value)) & set("wax+")):
                    other.append(call.lineno)
    return sorted(set(held)), sorted(set(other))


def test_the_reading_tells_a_copy_the_guard_holds_from_a_write_by_hand():
    named, other = drive_writes_in(
        "def flash(drive):\n"
        "    shutil.copyfile(a, os.path.join(drive, _UF2_INFO))\n"
        "    shutil.copyfileobj(a, b)\n"
        "    open(os.path.join(drive, 'x'), 'wb')\n"
        "    open(os.path.join(drive, _UF2_INFO))\n"
        "    open(p, mode='ab')\n"
        "    os.replace(a, b)\n"
        "    Path(p).write_bytes(b'')\n"
        "    open(p, chosen)\n"
        "    other.open(p, 'r+b')\n"
        "def unrelated(drive):\n"
        "    open(drive, 'wb')\n"
        "    shutil.copyfileobj(a, b)\n")

    assert (named, other) == ([2], [3, 4, 6, 7, 8, 9, 10])


def test_the_copy_to_the_drive_of_a_board_is_one_the_guard_holds():
    """The guard intercepts shutil copies. Direct writes to a board drive would bypass it."""
    held, other = {}, {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        named, unheld = drive_writes_in(path.read_text(encoding="utf-8"))
        file = path.relative_to(ROOT).as_posix()
        held.update({f"{file}:{line}": file for line in named})
        other.update({f"{file}:{line}": file for line in unheld})

    assert not other, f"a write to the drive of a board that the guard does not hold: {other}"
    assert set(held.values()) == {"src/core/flash_engine.py"}, held
