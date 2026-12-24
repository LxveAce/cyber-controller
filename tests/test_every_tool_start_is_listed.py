"""STARTS classifies tool launches by function. Mark writes and erases before launch so an
unconfirmed close or cancellation cannot interrupt them. Source order alone cannot prove a
mark runs or its refusal is honored. test_a_write_is_marked_when_its_tool_starts.py checks
both at runtime. Dynamic getattr lookups and calls through renamed callbacks can escape
this check.
"""
from __future__ import annotations

import ast
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from src.core import flash_badges, flash_core
from src.core.flash_engine import FirmwareProfile, FlashEngine

ROOT = Path(__file__).resolve().parent.parent

#: The app's own runner of a tool. Its callers are listed in their turn.
RUNNER = "RUNNER"
#: It reads a board, a tool's version or this computer, and writes to no board.
READS = "READS"
#: It makes files or asks for settings on this computer, and writes to no board.
ON_THIS_COMPUTER = "ON_THIS_COMPUTER"
#: It writes or erases a board, and the board work that runs it marks it first. Each has its
#: row in ``tests/test_a_write_is_marked_when_its_tool_starts.py``.
WRITES = "WRITES"
#: It runs with no board work, so no mark can exist for it: a close neither lists it nor
#: waits for it.
NO_BOARD_WORK = "NO_BOARD_WORK"
#: It runs inside a request that reserves it as work that must finish, so the close lists it
#: and waits for it. No board work holds it, so no mark exists for it and nothing stops it. Its
#: entry names the place that reserves it, as a write's names its mark, and that place has to
#: reserve it before it calls the way to the start. Each has its witness, which runs it, in
#: ``tests/test_a_flipper_or_orbic_write_holds_the_close.py``.
RESERVED = "RESERVED"
#: It writes a board, and nothing of the app reaches it today: no other file names it. The
#: qFlipper write of a core profile is reached by no name but by a firmware's profile, and
#: ``firmwares_that_reach_the_qflipper_write`` holds that way shut.
NOT_CALLED = "NOT_CALLED"
KINDS = (RUNNER, READS, ON_THIS_COMPUTER, WRITES, NO_BOARD_WORK, RESERVED, NOT_CALLED)

#: The engine's marks: the look at a stop and the mark in one step, and the end of a flash that
#: was asked to stop, which makes that mark.
MARKS = ("_writing", "_cancelled_at_the_write")
#: The reservation of work that must finish, in the web app's requests.
RESERVES = ("work.reserve",)

#: What a start that nobody has listed is asked.
QUESTION = ("Does this tool write or erase a board? If it does, the board work that runs it "
            "has to mark it first (_cancelled_at_the_write or _writing). Add it to STARTS "
            "with its kind.")

#: The runners, by the module that has them, and the names other modules call them by.
RUNNERS = {
    "src/core/tool_process.py": ("tool_process", ("run", "capture", "OwnedTree")),
    "src/core/flash_core.py": ("flash_core", ("_run_stream",)),
    "src/core/backends/rtl8720_backend.py": ("rtl8720_backend", ("_run_stream",)),
}
#: The names of the runners of each module.
NAMES_OF = dict(RUNNERS.values())


class Mark(NamedTuple):
    """Identify the mark or reservation and the call it must precede."""

    file: str
    place: str
    mark: str
    reaches: str


class Start(NamedTuple):
    """What the starts of one function do, how many of each runner it has, and for a write
    where it is marked."""

    kind: str
    calls: dict
    why: str
    marks: tuple = ()


ENGINE = "src/core/flash_engine.py"
WEB = "src/ui/web/app.py"
#: The mark of every esptool write but a restore's and an erase's: each such write is the *run*
#: handed to ``_flash_with_size_warning``.
BEFORE_AN_ESPTOOL_WRITE = Mark(ENGINE, "FlashEngine._flash_with_size_warning",
                               "_cancelled_at_the_write", "run")

STARTS = {
    "src/core/backends/adb_backend.py": {
        "_run_adb": Start(NO_BOARD_WORK, {"tool_process.run": 1},
                          "The old adb helpers, which no board work holds."),
        "_default_installer_runner": Start(
            RESERVED, {"tool_process.run": 1},
            "The Orbic installer, run inside the Rayhunter install request, which reserves it "
            "as work that must finish.",
            (Mark(WEB, "create_app.api_rayhunter_install", "work.reserve",
                  "adb_backend.install_orbic_network"),)),
    },
    "src/core/backends/rtl8720_backend.py": {
        "_run_stream": Start(RUNNER, {"tool_process.run": 1},
                             "The runner of the Realtek tools."),
        "read_flash": Start(READS, {"_run_stream": 1},
                            "rtltool reads the board's flash into a file."),
        "write_flash": Start(NOT_CALLED, {"_run_stream": 1},
                             "rtltool's write, reached only by this file's old flash, which "
                             "nothing calls."),
        "flash_ambd": Start(WRITES, {"_run_stream": 1},
                            "The AmebaD ImageTool writes the board, as a write that cannot be "
                            "cut.", (Mark(ENGINE, "FlashEngine._flash_rtl8720",
                                          "_cancelled_at_the_write", "rtl.flash_ambd"),)),
    },
    "src/core/crack_pipeline.py": {
        "_probe_version": Start(READS, {"tool_process.capture": 1},
                                "A crack tool's version."),
        "_run_tool": Start(ON_THIS_COMPUTER, {"tool_process.capture": 1},
                           "A crack tool reads a capture and writes its result files."),
    },
    "src/core/cyd_detect.py": {
        "_flash_probe": Start(WRITES, {"tool_process.run": 1},
                              "esptool writes the CYD probe to the board.",
                              (Mark(ENGINE, "FlashEngine.detect_cyd", "_writing",
                                    "_detect_cyd"),)),
    },
    "src/core/defender.py": {
        "_ps": Start(READS, {"tool_process.capture": 1},
                     "PowerShell reads Defender's settings."),
        "exe_runs": Start(READS, {"tool_process.capture": 1},
                          "A tool's help, to see that it runs."),
    },
    "src/core/flash_core.py": {
        "esptool_available": Start(READS, {"tool_process.capture": 1}, "esptool's version."),
        "_run_stream": Start(RUNNER, {"tool_process.run": 1},
                             "The runner of esptool and of the other flash tools."),
        "_detect_chip": Start(READS, {"_run_stream": 1}, "esptool reads the chip."),
        "read_board": Start(READS, {"_run_stream": 1},
                            "esptool reads the chip and the size of its flash."),
        "erase": Start(WRITES, {"_run_stream": 1}, "esptool erases the whole flash.",
                       (Mark(ENGINE, "FlashEngine._erase_the_board", "_writing",
                             "flash_core.erase"),)),
        "read_partition_table": Start(READS, {"_run_stream": 1},
                                      "esptool reads the partition table into a file."),
        "FirmwareProfile.flash_assets": Start(WRITES, {"_run_stream": 1},
                                              "esptool writes a firmware of the list.",
                                              (BEFORE_AN_ESPTOOL_WRITE,)),
        "_qflipper_install": Start(NOT_CALLED, {"_run_stream": 1},
                                   "qFlipper writes a Flipper as a core profile's flash_assets, "
                                   "and the engine hands every Flipper firmware to _tool_writes "
                                   "and none to esptool's flash."),
        "flash_suicide": Start(NOT_CALLED, {"_run_stream": 1},
                               "esptool writes a Suicide Marauder bundle, and nothing calls "
                               "it."),
    },
    "src/core/flash_engine.py": {
        "FlashEngine._tool_writes": Start(
            WRITES, {"flash_core._run_stream": 1},
            "qFlipper, dfu-util, cc2538-bsl, hackrf_spiflash or nrfutil writes the board.",
            (Mark(ENGINE, "FlashEngine._tool_writes", "_cancelled_at_the_write",
                  "flash_core._run_stream"),)),
        "FlashEngine._nrf_dfu_pkg_from_hex": Start(
            ON_THIS_COMPUTER, {"flash_core._run_stream": 1},
            "nrfutil makes a package of a hex file on this computer."),
        "FlashEngine._backup_into_the_store": Start(
            READS, {"flash_core._run_stream": 1}, "esptool reads the flash into the store."),
        "FlashEngine._restore_from_the_store": Start(
            WRITES, {"flash_core._run_stream": 1}, "esptool writes a backup back.",
            (Mark(ENGINE, "FlashEngine._restore_from_the_store", "_writing",
                  "flash_core._run_stream"),)),
        "FlashEngine._flash_a_file.as_it_is": Start(
            WRITES, {"flash_core._run_stream": 1},
            "esptool writes a file of the person's own as it is.", (BEFORE_AN_ESPTOOL_WRITE,)),
        "FlashEngine.backup": Start(READS, {"flash_core._run_stream": 1},
                                    "esptool reads the flash into a file."),
        "FlashEngine._detect_flash_size": Start(READS, {"flash_core._run_stream": 1},
                                                "esptool reads the size of the flash."),
    },
    "src/core/flash_inventory.py": {
        "_version": Start(READS, {"tool_process.run": 1}, "A flash tool's version."),
    },
    "src/core/hostradio/deepscan.py": {
        "_tshark": Start(READS, {"tool_process.capture": 1}, "The configured TShark version."),
        "DeepScan.capabilities": Start(READS, {"tool_process.capture": 1},
                                       "The link types the adapter supports."),
        "DeepScan.start": Start(READS, {"tool_process.capture": 1},
                                "The selected adapter's link types before starting."),
        "DeepScan._run": Start(ON_THIS_COMPUTER,
                               {"tool_process.OwnedTree": 1, "tool_process.capture": 3},
                               "Runs a listener and changes and restores local adapter settings."),
        "DeepScan._hop": Start(ON_THIS_COMPUTER, {"tool_process.capture": 1},
                               "Changes the local adapter's channel."),
    },
    "src/core/hostradio/wifi_inventory.py": {
        "_phy_info": Start(READS, {"tool_process.capture": 1}, "The adapter's capabilities."),
        "_windows": Start(READS, {"tool_process.capture": 2},
                          "The wireless interfaces and their drivers."),
    },
    "src/core/hostradio/wifi_sweep.py": {
        "_capture": Start(READS, {"tool_process.capture": 1},
                          "The local wireless service's network list."),
    },
    "src/core/lora/sender.py": {
        "Sender._clock": Start(READS, {"tool_process.capture": 1},
                               "Whether this computer's clock is synchronized."),
    },
    "src/core/os_catalog.py": {
        "verify_gpg_detached": Start(READS, {"tool_process.capture": 1},
                                     "GPG checks a signature on this computer."),
        "verify_gpg_clearsigned": Start(READS, {"tool_process.capture": 1},
                                        "GPG checks a signature on this computer."),
    },
    "src/core/qflipper_tool.py": {
        "_launches": Start(READS, {"tool_process.run": 1}, "qFlipper's version."),
        "_default_runner": Start(NOT_CALLED, {"tool_process.run": 1},
                                 "qFlipper writes a Flipper when flash_bundle is handed no "
                                 "runner, and its one caller hands one."),
    },
    "src/core/recon/nmap_runner.py": {
        "find_nmap": Start(READS, {"tool_process.capture": 1}, "Nmap's version."),
        "run_scan": Start(READS, {"tool_process.OwnedTree": 1},
                          "Nmap scans the hosts a person names and writes its report."),
    },
    "src/core/sdr/discovery.py": {
        "_rtl_receivers": Start(READS, {"tool_process.capture": 1}, "The RTL receiver list."),
        "list_receivers": Start(READS, {"tool_process.capture": 1}, "The receiver inventory."),
        "check": Start(READS, {"tool_process.capture": 1}, "A receiver diagnostic."),
    },
    "src/core/sdr/programs.py": {
        "_probe": Start(READS, {"tool_process.capture": 1}, "A receiver program's banner."),
    },
    "src/core/sdr/runner.py": {
        "run_program": Start(READS, {"tool_process.OwnedTree": 1},
                             "Reads the output of a receiver program."),
    },
    "src/core/suicide_setup.py": {
        "_nvs_generator_interface_error": Start(READS, {"tool_process.capture": 1},
                                                "The NVS generator's help."),
    },
    "src/core/tool_process.py": {
        "<module>": Start(RUNNER, {"OwnedTree": 1}, "The tree the runner builds."),
    },
    "src/core/uploads/connectivity.py": {
        "_read": Start(READS, {"tool_process.capture": 1},
                       "netsh or nmcli lists this computer's Wi-Fi interfaces and saved networks."),
    },
    "src/ui/web/app.py": {
        "create_app.api_qflipper_control": Start(
            RESERVED, {"flash_core._run_stream": 1},
            "The web qFlipper control runs an update, restore, erase, wipe or backup on the "
            "request's thread, and the request reserves each as work that must finish.",
            (Mark(WEB, "create_app.api_qflipper_control", "work.reserve",
                  "flash_core._run_stream"),)),
    },
    "src/ui/web/hostradio_api.py": {
        "_is_tshark": Start(READS, {"tool_process.capture": 1}, "The proposed TShark version."),
    },
}

@lru_cache(maxsize=None)
def _parsed(source: str) -> ast.Module:
    """*source* read once: a copy of the app is read by every test of the list."""
    return ast.parse(source)


def _dotted(node) -> str | None:
    """The name a call is made by, as the source writes it (``flash_core.erase``), or None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        of = _dotted(node.value)
        return f"{of}.{node.attr}" if of else None
    return None


def _places(tree) -> dict[str, ast.AST]:
    """Every function and class of *tree* by its name inside the file (``Class.method``)."""
    found = {}

    def walk(node, place: str):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inside = child.name if place == "<module>" else f"{place}.{child.name}"
                found[inside] = child
                walk(child, inside)
            else:
                walk(child, place)

    walk(tree, "<module>")
    return found


def _module_names(tree, module: str) -> set[str]:
    """The names *tree* has for the module *module* (``tool_process``)."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name.rsplit(".", 1)[-1] == module:
                    names.add(alias.asname or alias.name.rsplit(".", 1)[-1])
    return names


@lru_cache(maxsize=None)
def starts_in_source(file: str, source: str) -> dict[str, Counter]:
    """Count runner references per function, including runners passed as values."""
    tree = _parsed(source)
    own = RUNNERS.get(file, ("", ()))[1]
    called_as = {name: module for module, names in RUNNERS.values()
                 for name in _module_names(tree, module)}
    found: dict[str, Counter] = {}

    def start(node) -> str | None:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in own:
            return node.id
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module = called_as.get(node.value.id)
            if module and node.attr in NAMES_OF[module]:
                return f"{node.value.id}.{node.attr}"
        return None

    def walk(node, place: str):
        for child in ast.iter_child_nodes(node):
            inside = place
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inside = child.name if place == "<module>" else f"{place}.{child.name}"
            name = start(child)
            if name:
                found.setdefault(inside, Counter())[name] += 1
            walk(child, inside)

    walk(tree, "<module>")
    return found


@lru_cache(maxsize=None)
def imported_by_their_own_names(file: str, source: str) -> list[str]:
    """The runners *source* imports by their own names, whose starts the reading cannot find."""
    wrong = []
    for node in ast.walk(_parsed(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            for module, names in RUNNERS.values():
                if node.module.rsplit(".", 1)[-1] == module:
                    wrong += [f"{file} imports {alias.name} from {node.module}. Call it as "
                              f"{module}.{alias.name}, so that each of its starts is found."
                              for alias in node.names if alias.name in names]
    return wrong


def mark_comes_first(source: str, place: str, mark: str, reaches: str,
                     does: str = "marks") -> str:
    """Check source order within one function. Nested functions execute separately, and a
    conditional mark can appear first without running.
    """
    node = _places(_parsed(source)).get(place)
    if node is None:
        return f"there is no function {place}"
    calls = []

    def walk(of):
        for child in ast.iter_child_nodes(of):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call):
                calls.append(((child.lineno, child.col_offset), _dotted(child.func)))
            walk(child)

    walk(node)
    marked = [at for at, name in calls
              if name == (mark if mark in RESERVES else f"self.{mark}")]
    reached = [at for at, name in calls if name == reaches]
    if not reached:
        return f"{place} no longer calls {reaches}"
    if not marked:
        return f"{place} no longer {does} the work with {mark} before it calls {reaches}"
    if min(marked) > min(reached):
        return f"{place} calls {reaches} before it {does} the work with {mark}"
    return ""


@lru_cache(maxsize=None)
def _names_used(source: str) -> set[str]:
    names = set()
    for node in ast.walk(_parsed(source)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
    return names


def sources_under(root: Path) -> dict[str, str]:
    """Every ``.py`` under ``root/src``, by its path from *root*."""
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted((root / "src").rglob("*.py"))}


def what_is_wrong(sources: dict[str, str], listed: dict) -> list[str]:
    """Report differences between the recorded and observed launches."""
    found = {}
    wrong = []
    for file, source in sources.items():
        if in_file := starts_in_source(file, source):
            found[file] = in_file
        wrong += imported_by_their_own_names(file, source)
    for file in sorted(set(found) | set(listed)):
        here, said = found.get(file, {}), listed.get(file, {})
        for place in sorted(set(here) | set(said)):
            calls = dict(sorted(here.get(place, {}).items()))
            if place not in said:
                wrong.append(f'{file}, in {place}: {calls}. {QUESTION} Under "{file}" add\n'
                             f'    "{place}": Start(<{", ".join(KINDS)}>, {calls}, '
                             '"<what it does, in one sentence>", <its marks, for a write>),')
            elif not calls:
                wrong.append(f"{file}, in {place}: listed in STARTS, and the source has no start "
                             "there now. Take the entry out of STARTS.")
            elif calls != said[place].calls:
                wrong.append(f"{file}, in {place}: the source has {calls} where STARTS says "
                             f"{said[place].calls}. {QUESTION}")
    for file, places in sorted(listed.items()):
        for place, entry in sorted(places.items()):
            if entry.kind == WRITES and not entry.marks:
                wrong.append(f"{file}, in {place}: a write that names no mark.")
            if entry.kind == RESERVED and not entry.marks:
                wrong.append(f"{file}, in {place}: a reserved start that names no place that "
                             "reserves it.")
            if entry.kind not in (WRITES, RESERVED) and entry.marks:
                wrong.append(f"{file}, in {place}: only a write or a reserved start has marks.")
            marks, does = (RESERVES, "reserves") if entry.kind == RESERVED else (MARKS, "marks")
            for mark in entry.marks:
                if mark.mark not in marks:
                    wrong.append(f"{file}, in {place}: {mark.mark} is none of the marks {marks}.")
                elif why := mark_comes_first(sources.get(mark.file, ""), mark.place, mark.mark,
                                             mark.reaches, does):
                    wrong.append(
                        f"{file}, in {place}, writes a board, and {mark.file}: {why}. "
                        "Unmarked, a close or a cancel cuts the write in its middle."
                        if entry.kind == WRITES else
                        f"{file}, in {place}, is reserved, and {mark.file}: {why}. Unreserved, "
                        "the close says nothing runs while it does.")
            if entry.kind == NOT_CALLED:
                name = place.rsplit(".", 1)[-1]
                wrong += [f"{file}, in {place}: a write that nothing called, and {other} names "
                          f"{name} now. Name the function that marks the work before it, and "
                          "make the entry a write."
                          for other, source in sorted(sources.items())
                          if other != file and name in _names_used(source)]
    return wrong


class Reference(NamedTuple):
    """Count both calls and references passed as values."""

    file: str
    place: str
    line: int
    called: bool


def named_as(sources: dict[str, str], file: str, place: str) -> tuple:
    """Match methods by attribute name regardless of receiver. Resolve module functions by
    local name, module or import alias.
    """
    outer, _, name = place.rpartition(".")
    if not outer:
        return ("module", file, name)
    if isinstance(_places(_parsed(sources[file]))[outer], ast.ClassDef):
        return ("method", name)
    return ("inside", file, outer, name)


def references(sources: dict[str, str], file: str, place: str) -> list[Reference]:
    """Find direct references. Dynamic getattr lookups are invisible here."""
    named = named_as(sources, file, place)
    found = []
    for other, source in sources.items():
        tree = _parsed(source)
        bare, modules = set(), set()
        if named[0] == "module" and other == file:
            bare = {named[2]}
        elif named[0] == "module":
            module = Path(file).stem
            modules = _module_names(tree, module)
            bare = {alias.asname or alias.name for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.module
                    and node.module.rsplit(".", 1)[-1] == module
                    for alias in node.names if alias.name == named[2]}
        elif named[0] == "inside" and other == file:
            bare = {named[3]}

        def names_it(node, at: str) -> bool:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                return node.id in bare and (named[0] != "inside" or at == named[2]
                                            or at.startswith(named[2] + "."))
            if not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)):
                return False
            if named[0] == "method":
                return node.attr == named[1]
            return (node.attr == named[2] and isinstance(node.value, ast.Name)
                    and node.value.id in modules)

        def walk(node, at: str):
            for child in ast.iter_child_nodes(node):
                inside = at
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inside = child.name if at == "<module>" else f"{at}.{child.name}"
                if names_it(child, inside):
                    found.append(Reference(other, inside, child.lineno,
                                           isinstance(node, ast.Call) and node.func is child))
                walk(child, inside)

        walk(tree, "<module>")
    return found


def callers_wrong(sources: dict[str, str], pinned: dict) -> list[str]:
    """Compare reference counts by caller, including functions passed as values."""
    wrong = []
    for (file, place), said in pinned.items():
        found = Counter((ref.file, ref.place) for ref in references(sources, file, place))
        for where in sorted(set(found) | set(said)):
            if found[where] != said.get(where, 0):
                wrong.append(f"{where[0]}, in {where[1]}: {found[where]} call(s) of {place} of "
                             f"{file}, where the list of its callers holds "
                             f"{said.get(where, 0)}. A write reached by a way that no test "
                             "runs is not seen to be marked: give the place a way that runs it, "
                             "and pin it.")
    return wrong


def reached_by_nothing(sources: dict[str, str], file: str, place: str) -> bool:
    """Check whether the enclosing class or module function has any visible callers."""
    return not references(sources, file, place.split(".")[0])


def test_every_start_of_a_tool_is_listed_and_every_write_is_marked_first():
    wrong = what_is_wrong(sources_under(ROOT), STARTS)

    assert not wrong, "\n".join(wrong)


def test_each_entry_has_one_of_the_kinds_and_a_sentence():
    for file, places in STARTS.items():
        for place, entry in places.items():
            assert entry.kind in KINDS, (file, place)
            assert entry.why.endswith("."), (file, place)


def firmwares_that_reach_the_qflipper_write(paths) -> list[str]:
    """Find profiles routed through the esptool path whose flash_assets call actually writes
    with qFlipper.
    """
    engine = FlashEngine()
    reach = []
    for path in paths:
        profile = FirmwareProfile.from_file(path)
        core = flash_core.PROFILES.get(profile.core_id)
        if (engine._backends.get(engine._backend_for(profile)) == engine._flash_esptool
                and getattr(core, "backend", "") == "qflipper"):
            reach.append(path.name)
    return reach


def test_no_firmware_of_the_app_reaches_the_qflipper_write_of_a_core_profile():
    assert firmwares_that_reach_the_qflipper_write(flash_badges.profiles().values()) == []


def test_a_firmware_written_by_esptool_with_a_qflipper_core_reaches_the_qflipper_write(
        monkeypatch, tmp_path):
    """Confirm that the profile reaches qFlipper through flash_assets."""
    path = tmp_path / "a-flipper-flashed-by-esptool.json"
    path.write_text('{"id": "flipper_momentum", "name": "A Flipper flashed by esptool", '
                    '"backend": "esptool"}', encoding="utf-8")
    core, written = flash_core.PROFILES["momentum"], []

    def download(build, cache, on_line):
        package = tmp_path / build["name"]
        package.write_bytes(b"\x1f\x8b" + bytes(64))
        return str(package)

    def qflipper_install(app_path, on_line):
        written.append(Path(app_path).name)
        return 0

    monkeypatch.setattr(flash_core, "read_board", lambda port, on_line: flash_core.Board(
        "esp32", 4))
    monkeypatch.setattr(core, "latest_release", lambda: ("v1", [
        {"name": "flipper-z-f7-update.tgz", "url": "https://example.invalid/f7.tgz",
         "chip": "flipper"}]))
    monkeypatch.setattr(flash_core, "download_variant_image", download)
    monkeypatch.setattr(flash_core, "_qflipper_install", qflipper_install)

    assert firmwares_that_reach_the_qflipper_write([path]) == [path.name]
    FlashEngine().flash_outcome("PORT-OF-A-TEST", FirmwareProfile.from_file(path))
    assert written == ["flipper-z-f7-update.tgz"]


def test_the_end_of_a_flash_that_was_asked_to_stop_makes_the_mark():
    place = _places(_parsed((ROOT / ENGINE).read_text(encoding="utf-8")))[
        "FlashEngine._cancelled_at_the_write"]

    assert "self._writing" in {_dotted(node.func) for node in ast.walk(place)
                               if isinstance(node, ast.Call)}


def test_the_reading_finds_each_start_by_its_place():
    source = (
        "from src.core import tool_process as tp, flash_core\n"
        "from src.core.backends import rtl8720_backend as rtl\n"
        "class Job:\n"
        "    def go(self):\n"
        "        tp.run(['x'], print, echo='', name='x', silence=1)\n"
        "        def inner():\n"
        "            return tp.capture(['x'], whole=1)\n"
        "def hand_on(runner=tp.OwnedTree):\n"
        "    return lambda argv, heard: flash_core._run_stream(argv, heard)\n"
        "def realtek():\n"
        "    rtl._run_stream(['x'], print, 1)\n"
        "    rtl._run_stream(['y'], print, 1)\n"
    )

    assert starts_in_source("src/core/a.py", source) == {
        "Job.go": Counter({"tp.run": 1}),
        "Job.go.inner": Counter({"tp.capture": 1}),
        "hand_on": Counter({"tp.OwnedTree": 1, "flash_core._run_stream": 1}),
        "realtek": Counter({"rtl._run_stream": 2}),
    }


def test_a_runners_own_module_is_read_by_the_bare_name():
    source = "def erase(port):\n    return _run_stream(['esptool', port], print)\n"

    assert starts_in_source("src/core/flash_core.py", source) == {
        "erase": Counter({"_run_stream": 1})}
    assert starts_in_source("src/core/other.py", source) == {}


def test_the_reading_passes_over_what_starts_nothing():
    source = (
        "from src.core import tool_process\n"
        "def f(job, runner):\n"
        "    '''tool_process.run(argv) is named here and not called.'''\n"
        "    # tool_process.capture(argv)\n"
        "    job.run()\n"
        "    runner.capture()\n"
        "    tool_process.stop_asked()\n"
        "    with tool_process.off_the_port():\n"
        "        pass\n"
    )

    assert starts_in_source("src/core/a.py", source) == {}


def test_a_runner_imported_by_its_own_name_is_refused():
    source = ("from src.core.tool_process import run, CommandEcho\n"
              "from src.core.flash_core import _run_stream\n")

    assert len(imported_by_their_own_names("src/core/a.py", source)) == 2
    assert imported_by_their_own_names(
        "src/core/a.py", "from src.core.tool_process import CommandEcho\n") == []


def _wrong_in_a_copy(file: str, change) -> list[str]:
    sources = sources_under(ROOT)
    changed = change(sources[file])
    assert changed != sources[file], "the change has to change the copy"
    sources[file] = changed
    return what_is_wrong(sources, STARTS)


def test_a_new_start_in_a_function_the_list_does_not_hold_fails():
    wrong = _wrong_in_a_copy("src/core/cyd_detect.py", lambda source: source + (
        "\n\ndef a_new_tool(port):\n"
        "    return tool_process.run(['a-tool', port], print, echo='', name='a-tool',"
        " silence=1)\n"))

    assert wrong == [
        "src/core/cyd_detect.py, in a_new_tool: {'tool_process.run': 1}. " + QUESTION
        + ' Under "src/core/cyd_detect.py" add\n'
        '    "a_new_tool": Start(<' + ", ".join(KINDS) + ">, {'tool_process.run': 1}, "
        '"<what it does, in one sentence>", <its marks, for a write>),']


def test_a_second_start_in_a_function_the_list_holds_with_one_fails():
    wrong = _wrong_in_a_copy("src/core/flash_core.py", lambda source: source.replace(
        "def erase(port: str, chip: str, on_line: Line) -> int:\n",
        "def erase(port: str, chip: str, on_line: Line) -> int:\n"
        "    _run_stream(['esptool', 'version'], on_line)\n"))

    assert len(wrong) == 1 and "in erase: the source has {'_run_stream': 2}" in wrong[0]


def test_an_entry_whose_start_is_gone_fails():
    wrong = _wrong_in_a_copy("src/core/flash_core.py", lambda source: source.replace(
        "def flash_suicide(", "def flash_a_suicide_bundle("))

    assert ("src/core/flash_core.py, in flash_suicide: listed in STARTS, and the source has no "
            "start there now. Take the entry out of STARTS.") in wrong


def test_a_write_whose_mark_is_taken_out_fails():
    wrong = _wrong_in_a_copy(ENGINE, lambda source: source.replace(
        "        if not self._writing():\n"
        "            message = _cancelled(\"erase\")\n",
        "        if False:\n"
        "            message = _cancelled(\"erase\")\n"))

    assert wrong == [
        "src/core/flash_core.py, in erase, writes a board, and src/core/flash_engine.py: "
        "FlashEngine._erase_the_board no longer marks the work with _writing before it calls "
        "flash_core.erase. Unmarked, a close or a cancel cuts the write in its middle."]


def test_a_write_marked_after_its_start_fails():
    wrong = _wrong_in_a_copy(ENGINE, lambda source: source.replace(
        "        if held := self._left_on_the_port():\n"
        "            if progress:\n"
        "                progress(0, held)\n"
        "            return EraseOutcome(False, message=held, chip=chip)\n",
        "        if held := self._left_on_the_port():\n"
        "            if progress:\n"
        "                progress(0, held)\n"
        "            return EraseOutcome(False, message=held, chip=chip)\n"
        "        flash_core.erase(port, chip, capture)\n"))

    assert wrong == [
        "src/core/flash_core.py, in erase, writes a board, and src/core/flash_engine.py: "
        "FlashEngine._erase_the_board calls flash_core.erase before it marks the work with "
        "_writing. Unmarked, a close or a cancel cuts the write in its middle."]


def test_a_write_whose_way_to_its_start_is_gone_fails():
    wrong = _wrong_in_a_copy(ENGINE, lambda source: source.replace(
        "rtl.flash_ambd(port, bundle_dir", "rtl.flash_bundle(port, bundle_dir"))

    assert wrong == [
        "src/core/backends/rtl8720_backend.py, in flash_ambd, writes a board, and "
        "src/core/flash_engine.py: FlashEngine._flash_rtl8720 no longer calls rtl.flash_ambd. "
        "Unmarked, a close or a cancel cuts the write in its middle."]


def _with_entry(file: str, place: str, **changed) -> dict:
    listed = {name: dict(places) for name, places in STARTS.items()}
    listed[file][place] = listed[file][place]._replace(**changed)
    return listed


def test_a_start_put_before_its_reservation_fails_though_its_count_is_raised():
    """Even with both launches listed, an early launch leaves the first process invisible to
    close handling.
    """
    sources = sources_under(ROOT)
    before = '        writes = op != "backup"\n'
    assert sources[WEB].count(before) == 1
    sources[WEB] = sources[WEB].replace(before, (
        "        flash_core._run_stream(['a-tool'], capture, result=True)\n" + before))
    listed = _with_entry(WEB, "create_app.api_qflipper_control",
                         calls={"flash_core._run_stream": 2})

    assert what_is_wrong(sources, listed) == [
        "src/ui/web/app.py, in create_app.api_qflipper_control, is reserved, and "
        "src/ui/web/app.py: create_app.api_qflipper_control calls flash_core._run_stream before "
        "it reserves the work with work.reserve. Unreserved, the close says nothing runs while "
        "it does."]


def test_a_reserved_start_that_names_no_reservation_fails():
    listed = _with_entry("src/core/backends/adb_backend.py", "_default_installer_runner",
                         marks=())

    assert what_is_wrong(sources_under(ROOT), listed) == [
        "src/core/backends/adb_backend.py, in _default_installer_runner: a reserved start that "
        "names no place that reserves it."]


def test_a_reservation_taken_out_of_its_request_fails():
    wrong = _wrong_in_a_copy(WEB, lambda source: source.replace(
        '            release = work.reserve("Rayhunter install", must_finish=True,\n',
        '            release = (lambda *a, **k: lambda: None)("Rayhunter install", '
        'must_finish=True,\n'))

    assert wrong == [
        "src/core/backends/adb_backend.py, in _default_installer_runner, is reserved, and "
        "src/ui/web/app.py: create_app.api_rayhunter_install no longer reserves the work with "
        "work.reserve before it calls adb_backend.install_orbic_network. Unreserved, the close "
        "says nothing runs while it does."]


def test_a_write_nothing_called_that_another_file_now_names_fails():
    wrong = _wrong_in_a_copy(ENGINE, lambda source: source + (
        "\n\ndef suicide(port, chip, folder, on_line):\n"
        "    return flash_core.flash_suicide(port, chip, folder, on_line)\n"))

    assert wrong == [
        "src/core/flash_core.py, in flash_suicide: a write that nothing called, and "
        "src/core/flash_engine.py names flash_suicide now. Name the function that marks the "
        "work before it, and make the entry a write."]


def test_a_mark_inside_a_function_defined_in_the_place_is_not_its_mark():
    source = (
        "class E:\n"
        "    def w(self):\n"
        "        def later():\n"
        "            self._writing()\n"
        "        flash_core.erase('p', 'c', print)\n"
        "        later()\n"
    )

    assert mark_comes_first(source, "E.w", "_writing", "flash_core.erase") == (
        "E.w no longer marks the work with _writing before it calls flash_core.erase")
