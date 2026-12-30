"""Who under ``src`` names a way to write a board or a drive that asks for no pass, who may make a
pass or spend one (``src/core/admission.py``), who may hold a port for a job, and what a backend
may import.

This catches accidental imports. For common names like ``enter`` and ``erase`` it follows
imports and plain assignments such as ``core = flash_core`` in a module or function.
It does not trace getattr, fields, lists, dictionaries or values handed on by another module.
Each list is what the source has today, so a new caller fails here, and so does a row whose
caller is gone.
"""
from __future__ import annotations

import ast
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import pytest

from src.core.admission import Admitted
from src.core.firmware.fetch import KeptFile
from src.core.firmware.images import Checked
from src.core.firmware.pipeline import Held
from src.core.firmware.request import Request
from tests.test_every_tool_start_is_listed import (
    Reference,
    _dotted,
    _parsed,
    _places,
    named_as,
    references,
    sources_under,
)

ROOT = Path(__file__).resolve().parent.parent

ADB = "src/core/backends/adb_backend.py"
ADMISSION = "src/core/admission.py"
APP = "src/ui/web/app.py"
CORE = "src/core/flash_core.py"
CYD = "src/core/cyd_detect.py"
ENGINE = "src/core/flash_engine.py"
LIFECYCLE = "src/ui/web/server_lifecycle.py"
OS_CATALOG = "src/core/os_catalog.py"
PIPELINE = "src/core/firmware/pipeline.py"
PROCESS = "src/core/tool_process.py"
QFLIPPER = "src/core/qflipper_tool.py"
REALTEK = "src/core/backends/rtl8720_backend.py"
SD_BACKEND = "src/core/backends/sd_backend.py"
SURVEY = "src/core/field/surveydb.py"
TAILS = "src/core/tails.py"

Place = tuple[str, str]

#: Who names the drive write that asks only for ``confirmed=True``, the makers of a mark, and the
#: functions that hand a mark on or write whatever arguments they are given under one: how many
#: times each function does. These are the ways from before a write needed a pass. None is added:
#: a new write goes through a door of ``admission.py``.
OLD_DOORS = {
    (SD_BACKEND, "write_image"): {
        (SD_BACKEND, "flash_sd"): 1,
        (OS_CATALOG, "write_prepared_image"): 1,
        (TAILS, "flash_local_image"): 1,
    },
    (ENGINE, "FlashEngine._writing"): {
        (ENGINE, "FlashEngine._cancelled_at_the_write"): 1,
        (ENGINE, "FlashEngine.flash_sd_image.before_open"): 1,
        (ENGINE, "FlashEngine.detect_cyd"): 1,
        (ENGINE, "FlashEngine._restore_from_the_store"): 1,
        (ENGINE, "FlashEngine._erase_the_board"): 1,
        # It puts the mark in a pass.
        (PIPELINE, "_clear"): 1,
    },
    (PROCESS, "_write_mark"): {
        (ENGINE, "FlashEngine._writing"): 2,
        (LIFECYCLE, "WorkTracker.reserve_write"): 1,
    },
    (LIFECYCLE, "WorkTracker.reserve_write"): {
        (APP, "create_app._run_qflipper"): 1,
        (APP, "create_app._run_rayhunter_install"): 1,
    },
    (ENGINE, "FlashEngine._cancelled_at_the_write"): {
        (ENGINE, "FlashEngine._tool_writes"): 1,
        (ENGINE, "FlashEngine._flash_with_size_warning"): 1,
        (ENGINE, "FlashEngine._flash_uf2"): 1,
        (ENGINE, "FlashEngine._flash_rtl8720"): 1,
    },
    (ENGINE, "FlashEngine._flash_with_size_warning"): {
        (ENGINE, "FlashEngine._flash_esptool"): 2,
        (ENGINE, "FlashEngine._flash_esptool.write"): 1,
        (ENGINE, "FlashEngine._flash_a_file.write"): 1,
    },
    (ENGINE, "FlashEngine._tool_writes"): {
        (ENGINE, "FlashEngine._flipper_writes"): 1,
        (ENGINE, "FlashEngine._flash_dfu"): 1,
        (ENGINE, "FlashEngine._flash_cc2538_bsl"): 1,
        (ENGINE, "FlashEngine._flash_hackrf_spiflash"): 1,
        (ENGINE, "FlashEngine._flash_nrf_dfu"): 1,
    },
}

#: The modules that have an old writer: a function that takes the ``mark`` of its write, which
#: says nothing of the port, the files or the checks. How many each has is not held.
OLD_WRITERS = frozenset({CORE, ENGINE, CYD, QFLIPPER, REALTEK, ADB})
#: It takes a mark too, to put it in a pass, and writes nothing. MAY_NAME says who may call it.
MAKES_A_PASS = (ADMISSION, "_admit")

#: Who names an old writer, by module and by the writer's name, and how many times.
NAMES_AN_OLD_WRITER = {
    ENGINE: {
        "flash_assets": 2,
        "flash_local": 2,
        "flash_ambd": 1,
        "detect_cyd": 1,
        "erase": 1,
        "as_it_is": 1,
        # The engine's own _flash_qflipper, which it hands to its table of backends. A method is
        # found by its name alone, and a profile of flash_core has a writer of this name.
        "_flash_qflipper": 1,
    },
    CYD: {"_flash_probe": 1},
    REALTEK: {"write_flash": 1},
    APP: {"install_orbic_network": 1},
}
#: Most of the writers are in it. They name each other, and come and go inside the file.
NOT_LISTED_BY_NAME = CORE

#: The functions that may make a pass and the doors that may spend one. Beside them, who may name
#: what lies under a door: the raw drive writers, which leave it to their caller to look whether
#: the drive is removable and no system disk, the key a mark is made with, and what each pass
#: stands for. And who may hold a port for a job. Each place names it, but for those of NOT_YET.
MAY_NAME = {
    (ADMISSION, "_admit"): {
        (PIPELINE, "_clear"),
    },
    (PIPELINE, "_hold"): {
        (PIPELINE, "run"),
    },
    (ADMISSION, "enter"): {
        ("src/core/firmware/toolrun.py", "run_write"),
        ("src/core/firmware/backends/uf2.py", "copy"),
        (SD_BACKEND, "write_drive"),
    },
    (ADMISSION, "_passes"): {
        (ADMISSION, "_admit"),
        (ADMISSION, "enter"),
    },
    (PROCESS, "_KEY"): {
        (PROCESS, "WriteMark.__init__"),
        (PROCESS, "_write_mark"),
    },
    (SD_BACKEND, "_write_posix"): {
        (SD_BACKEND, "write_image"),
        (SD_BACKEND, "write_drive"),
    },
    (SD_BACKEND, "_write_direct"): {
        (SD_BACKEND, "_write_posix"),
    },
    (SD_BACKEND, "_write_windows"): {
        (SD_BACKEND, "write_image"),
        (SD_BACKEND, "write_drive"),
    },
    (SD_BACKEND, "_write_windows_after_volume_locks"): {
        (SD_BACKEND, "_write_windows"),
    },
}

#: The places of MAY_NAME that the source does not have yet.
NOT_YET = frozenset({
    ("src/core/firmware/backends/uf2.py", "copy"),
    (SD_BACKEND, "write_drive"),
})

#: Of those, the names that other things go by too. They are looked for with their module.
COMMON_NAMES = frozenset({(ADMISSION, "enter"), (PIPELINE, "_hold")})

#: What ``admission.py`` imports beside the standard library. Every door imports it, so with
#: anything else of the app in it an import could come round in a circle.
ADMISSION_IMPORTS = Counter({"src.core.tool_process": 1})

BACKENDS = "src/core/firmware/backends/"
#: What a module of a backend may import beside the standard library: what says what a job needs,
#: and nothing that starts a tool, makes a pass or holds a port. An import for the type checker
#: alone runs nothing and is not asked about.
BACKEND_IMPORTS = frozenset({
    "src.core.firmware.backend",
    "src.core.firmware.outcome",
    "src.core.firmware.plan",
    "src.core.firmware.schema",
    "src.core.firmware_file",
})
#: The backends that take words and facts of their tool from the module of an old writer.
IMPORTS_AN_OLD_WRITER = {
    BACKENDS + "esptool.py": "src.core.flash_core",
    BACKENDS + "qflipper.py": "src.core.qflipper_tool",
}

#: What the pipeline names of the engine: its hold, the mark, and three questions. How the engine
#: keeps its holds is its own, so that one job stays one work whoever asks.
OF_THE_ENGINE = frozenset({"Busy", "_port_guard", "_writing", "_left_on_the_port", "uf2_drives"})


class Difference(NamedTuple):
    """One place where the source and a list of this file do not agree."""

    #: The list to read.
    rows: str
    file: str
    places: tuple[str, ...]
    name: str
    found: int
    listed: int

    def told(self) -> str:
        return (f"{self.file}, in {', '.join(self.places) or 'no function'}: {self.name} is "
                f"found {self.found} time(s), and the list has {self.listed}. Read {self.rows} "
                "in tests/test_firmware_contract.py."
                + (" It gets shorter with the source." if self.found < self.listed else ""))


def compared(rows: str, name: str, found: Mapping[Place, int],
             listed: Mapping[Place, int]) -> list[Difference]:
    """Each place whose count in the source is not the one in the list."""
    return [Difference(rows, where[0], (where[1],), name, found.get(where, 0),
                       listed.get(where, 0))
            for where in sorted({*found, *listed}) if found.get(where, 0) != listed.get(where, 0)]


@lru_cache(maxsize=None)
def kind_of(file: str, source: str, place: str) -> tuple:
    return named_as({file: source}, file, place)


def import_base(file: str, node: ast.ImportFrom) -> str:
    above = file.split("/")[:-node.level] if node.level else []
    return ".".join([*above, *filter(None, [node.module])])


def module_references(other: str, source: str, file: str, name: str,
                      rare: bool) -> list[Reference]:
    """Look up module functions in the order their names are bound in each scope."""
    tree = _parsed(source)
    home = file.removesuffix(".py").replace("/", ".")
    package, _, stem = home.rpartition(".")
    target = f"{home}.{name}"
    by_name = rare and name not in {place.rpartition(".")[2] for place in _places(tree)}
    read = {node.id for node in ast.walk(tree)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
    scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    found = []

    def resolve(node, names):
        first, dot, rest = (_dotted(node) or "").partition(".")
        return names.get(first, "") + dot + rest

    def names_it(node, names):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            return names.get(node.id) == target
        if not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and node.attr == name):
            return False
        module = resolve(node.value, names)
        # A path such as toolrun.admission may expose the module under its own name.
        return by_name or module == home or (
            isinstance(node.value, ast.Attribute) and node.value.attr == stem
            and isinstance(node.value.value, ast.Name)
            and names.get(node.value.value.id, "").startswith("src."))

    def walk(node, at, names, conditional=False):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.partition(".")[0]
                names[alias.asname or root] = alias.name if alias.asname else root
            return
        if isinstance(node, ast.ImportFrom):
            base = import_base(other, node)
            for alias in node.names:
                if alias.name == "*":
                    if base == home:
                        names[name] = target
                    elif base == package:
                        names[stem] = home
                    continue
                local = alias.asname or alias.name
                names[local] = f"{base}.{alias.name}"
                if alias.name == name and (rare or base == home):
                    names[local] = target
                    if local not in read:
                        found.append(Reference(other, "its imports", node.lineno, False))
            return
        if isinstance(node, scopes):
            at = node.name if at == "<module>" else f"{at}.{node.name}"
            names = names.copy()
            conditional = False
            if not isinstance(node, ast.ClassDef):
                for arg in ast.iter_child_nodes(node.args):
                    if isinstance(arg, ast.arg):
                        names.pop(arg.arg, None)
        if isinstance(node, (ast.If, ast.For, ast.While, ast.Try, ast.Match)):
            conditional = True
        children = ast.iter_child_nodes(node)
        if isinstance(node, ast.Module):
            # Function bodies normally see the bindings left by the module's last statement.
            children = sorted(children, key=lambda child: isinstance(child, scopes))
        for child in children:
            if names_it(child, names):
                found.append(Reference(other, at, child.lineno,
                                       isinstance(node, ast.Call) and node.func is child))
            walk(child, at, names, conditional)
        if isinstance(node, ast.Assign):
            value = resolve(node.value, names)
            for dest in node.targets:
                # A conditional replacement may leave the earlier binding in use.
                if isinstance(dest, ast.Name) and (not conditional or value == home):
                    names[dest.id] = home if value == home else ""

    walk(tree, "<module>", {})
    return found


@lru_cache(maxsize=None)
def naming_in(other: str, source: str, file: str, home: str, place: str,
              rare: bool) -> tuple[Reference, ...]:
    """Who names the function *place* of *file* in the one module *other*. The answer is kept: a
    test that changes one module reads all the others again."""
    if other != file and "." not in place:
        return tuple(module_references(other, source, file, place, rare))
    sources = {file: home, other: source} if home else {other: source}
    found = tuple(ref for ref in references(sources, file, place) if ref.file == other)
    if other == SURVEY and (file, place) == (ENGINE, "FlashEngine._writing"):
        # Method names match on any object. Survey uses a lock with the same name.
        lines = source.splitlines()
        return tuple(ref for ref in found
                     if ref.place not in {"Survey._transaction", "Survey.close"}
                     or lines[ref.line - 1].strip() != "with self._writing:")
    return found


@lru_cache(maxsize=None)
def has_the_word(source: str, word: str) -> bool:
    return word in source and re.search(rf"\b{word}\b", source) is not None


def naming(sources: Mapping[str, str], file: str, place: str, *,
           rare: bool = True) -> list[Reference]:
    """Who names the function *place* of *file*. *rare* says that nothing else goes by its name."""
    # Only a source with these words in it can name the function, and reading all of them for
    # each name takes seconds.
    inside = "." in place
    word = place.rpartition(".")[2]
    module = "" if inside or rare else Path(file).stem
    return [ref for other, source in sources.items()
            if other == file or has_the_word(source, word) and (
                not module or has_the_word(source, module))
            for ref in naming_in(other, source, file, sources[file] if inside else "", place,
                                 rare)]


def counted(found: Iterable[Reference]) -> Counter[Place]:
    return Counter((ref.file, ref.place) for ref in found)


@lru_cache(maxsize=None)
def old_writers(source: str) -> tuple[str, ...]:
    """Each function of *source* with a parameter ``mark`` whose annotation names ``WriteMark``."""
    if "WriteMark" not in source:
        return ()
    tree = _parsed(source)
    named = {"WriteMark", *(alias.asname for node in ast.walk(tree)
                            if isinstance(node, ast.ImportFrom)
                            for alias in node.names if alias.name == "WriteMark" and alias.asname)}
    return tuple(
        place for place, node in _places(tree).items() if not isinstance(node, ast.ClassDef)
        and any(parameter.arg == "mark" and parameter.annotation is not None
                and named & set(re.findall(r"\w+", ast.unparse(parameter.annotation)))
                for parameter in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)))


def for_the_type_checker(tree: ast.AST) -> set[ast.AST]:
    """The nodes of *tree* that stand under ``if TYPE_CHECKING:``."""
    return {inside for node in ast.walk(tree)
            if isinstance(node, ast.If) and _dotted(node.test) in (
                "TYPE_CHECKING", "typing.TYPE_CHECKING")
            for each in node.body for inside in ast.walk(each)}


def app_imports(sources: Mapping[str, str], file: str, *,
                leave_out: Callable[[ast.AST], set[ast.AST]] = lambda tree: set()) -> Counter[str]:
    """What *file* imports that is not of the standard library, anywhere in it, by module."""
    def is_module(name: str) -> bool:
        path = name.replace(".", "/")
        return f"{path}.py" in sources or f"{path}/__init__.py" in sources

    found: Counter[str] = Counter()
    tree = _parsed(sources[file])
    left_out = leave_out(tree)
    for node in ast.walk(tree):
        if node in left_out:
            continue
        if isinstance(node, ast.Import):
            modules = {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = import_base(file, node)
            modules = {f"{base}.{alias.name}" if is_module(f"{base}.{alias.name}") else base
                       for alias in node.names}
        else:
            continue
        found.update(module for module in modules
                     if module.split(".")[0] not in sys.stdlib_module_names)
    return found


def of_the_engine(source: str) -> Counter[Place]:
    """What a module names of the engine it is handed, by the function and the name. The engine goes
    on to the functions of the module itself, by the same name. Another way to use it, by which what
    is named of it would not be seen, counts as ``engine``."""
    tree = _parsed(source)
    places = _places(tree)
    seen: Counter[Place] = Counter()

    def place_of(node: ast.AST) -> str:
        around = [(inside.lineno, place) for place, inside in places.items()
                  if inside.lineno <= node.lineno <= inside.end_lineno]
        return max(around, default=(0, ""))[1]

    passed_on = {argument for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and _dotted(node.func) in places
                 for argument in (*node.args, *(each.value for each in node.keywords))}
    asked = {node.value: node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "engine" and node not in passed_on:
            seen[place_of(node), asked.get(node, "engine")] += 1
        elif (isinstance(node, ast.arg) and node.annotation is not None
              and "FlashEngine" in ast.unparse(node.annotation) and node.arg != "engine"):
            seen[place_of(node), node.arg] += 1
    return seen


def what_is_wrong(sources: Mapping[str, str]) -> list[Difference]:
    """Each difference between *sources* and the lists above."""
    wrong = []
    for (file, place), listed in OLD_DOORS.items():
        wrong += compared("OLD_DOORS", place, counted(naming(sources, file, place)), listed)

    writers = {file: places for file, source in sources.items()
               if (places := tuple(place for place in old_writers(source)
                                   if (file, place) != MAKES_A_PASS))}
    wrong += [Difference("OLD_WRITERS", file, writers.get(file, ()),
                         "a function that takes a mark", len(writers.get(file, ())),
                         int(file in OLD_WRITERS))
              for file in sorted(set(writers) ^ OLD_WRITERS)]

    # Methods of one name are found together, so each name is looked for once.
    named: defaultdict[Place, list[Reference]] = defaultdict(list)
    for file, place in {kind_of(file, sources[file], place): (file, place)
                        for file, places in writers.items() for place in places}.values():
        for ref in naming(sources, file, place, rare=False):
            if ref.file != NOT_LISTED_BY_NAME:
                named[ref.file, place.rpartition(".")[2]].append(ref)
    rows = Counter({(file, name): count for file, names in NAMES_AN_OLD_WRITER.items()
                    for name, count in names.items()})
    for file, name in sorted({*named, *rows}):
        found = named[file, name]
        if len(found) != rows[file, name]:
            wrong.append(Difference("NAMES_AN_OLD_WRITER", file,
                                    tuple(sorted({ref.place for ref in found})), name,
                                    len(found), rows[file, name]))

    for (file, place), allowed in MAY_NAME.items():
        rare = (file, place) not in COMMON_NAMES
        found = counted(naming(sources, file, place, rare=rare))
        elsewhere = {where: count for where, count in found.items() if where not in allowed}
        gone = {where: 1 for where in allowed - NOT_YET if where not in found}
        wrong += compared("MAY_NAME", place, elsewhere, gone)

    imports = app_imports(sources, ADMISSION)
    wrong += [Difference("ADMISSION_IMPORTS", ADMISSION, ("its imports",), module,
                         imports[module], ADMISSION_IMPORTS[module])
              for module in sorted({*imports, *ADMISSION_IMPORTS})
              if imports[module] != ADMISSION_IMPORTS[module]]

    wrong += [Difference("OF_THE_ENGINE", PIPELINE, (place,), name, count, 0)
              for (place, name), count in sorted(of_the_engine(sources[PIPELINE]).items())
              if name not in OF_THE_ENGINE]

    for file in sorted(file for file in sources if file.startswith(BACKENDS)):
        # The package lists its own modules, and each of them is held to this.
        wrong += [Difference("BACKEND_IMPORTS", file, ("its imports",), module, count, 0)
                  for module, count in sorted(app_imports(
                      sources, file, leave_out=for_the_type_checker).items())
                  if module not in BACKEND_IMPORTS
                  and module != IMPORTS_AN_OLD_WRITER.get(file)
                  and not (file == BACKENDS + "__init__.py"
                           and module.startswith("src.core.firmware.backends."))]
    return wrong


@pytest.fixture(scope="module")
def sources() -> dict[str, str]:
    return sources_under(ROOT)


def test_the_source_is_as_the_lists_say(sources):
    wrong = what_is_wrong(sources)

    assert not wrong, "\n".join(difference.told() for difference in wrong)


Change = Callable[[Mapping[str, str]], dict[str, str]]


def added(file: str, text: str) -> Change:
    """*text* at the end of *file*, which is a new module where the source has none."""
    return lambda sources: {file: sources.get(file, "") + "\n\n" + text}


def put(file: str, old: str, new: str) -> Change:
    def change(sources):
        assert sources[file].count(old) == 1, old
        return {file: sources[file].replace(old, new)}

    return change


def without(file: str, place: str) -> Change:
    """*file* with the function or class *place* cut out."""
    def change(sources):
        node = _places(_parsed(sources[file])).get(place)
        assert node is not None, place
        lines = sources[file].splitlines(keepends=True)
        first = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
        return {file: "".join(lines[:first - 1] + lines[node.end_lineno:])}

    return change


NEW = "src/core/a_new_module.py"
TOOLRUN = "src/core/firmware/toolrun.py"
HACKRF = BACKENDS + "hackrf.py"
THE_WRITE_IN_TAILS = (
    "    rc = sd.write_image(img_path, target, on_line, on_progress, confirmed=True)\n")

#: A change of the source, and what the lists then say of it.
FAILS = {
    "write_image called in a new module": (
        added(NEW, "from src.core.backends import sd_backend as sd\n"
                   "def go(path, target, on_line):\n"
                   "    return sd.write_image(path, target, on_line, confirmed=True)\n"),
        [("OLD_DOORS", NEW, ("go",), "write_image", 1, 0)]),
    "write_image called in another function of tails.py": (
        added(TAILS, "def go(path, target, on_line):\n"
                     "    return sd.write_image(path, target, on_line, confirmed=True)\n"),
        [("OLD_DOORS", TAILS, ("go",), "write_image", 1, 0)]),
    "write_image called a second time in a listed function": (
        put(TAILS, THE_WRITE_IN_TAILS, THE_WRITE_IN_TAILS * 2),
        [("OLD_DOORS", TAILS, ("flash_local_image",), "write_image", 2, 1)]),
    "write_image handed on as a value": (
        added(NEW, "from src.core.backends.sd_backend import write_image as burn\n"
                   "WRITERS = {'sd': burn}\n"),
        [("OLD_DOORS", NEW, ("<module>",), "write_image", 1, 0)]),
    "write_image imported and not used": (
        added(NEW, "from src.core.backends.sd_backend import write_image\n"),
        [("OLD_DOORS", NEW, ("its imports",), "write_image", 1, 0)]),
    "write_image imported by a module that calls it another way": (
        added(TAILS, "from src.core.backends.sd_backend import write_image\n"),
        [("OLD_DOORS", TAILS, ("its imports",), "write_image", 1, 0)]),
    "a listed call of write_image gone": (
        put(TAILS, THE_WRITE_IN_TAILS, "    rc = 0\n"),
        [("OLD_DOORS", TAILS, ("flash_local_image",), "write_image", 0, 1)]),
    "the engine's mark asked for in a new place": (
        added(NEW, "def go(engine):\n    return engine._writing()\n"),
        [("OLD_DOORS", NEW, ("go",), "FlashEngine._writing", 1, 0)]),
    "the survey lock replaced by a request for the engine's mark": (
        lambda sources: {SURVEY: sources[SURVEY].replace(
            "with self._writing:", "with engine._writing():")},
        [("OLD_DOORS", SURVEY, ("Survey._transaction",), "FlashEngine._writing", 1, 0),
         ("OLD_DOORS", SURVEY, ("Survey.close",), "FlashEngine._writing", 1, 0)]),
    "a write of any arguments under the web's mark": (
        added(APP, "def go(work, argv, on_line):\n"
                   "    release, mark = work.reserve_write('a write', kind='a write', target='')\n"
                   "    argv = tool_process.Command(argv, mark)\n"
                   "    return flash_core._run_stream(argv, on_line)\n"),
        [("OLD_DOORS", APP, ("go",), "WorkTracker.reserve_write", 1, 0)]),
    "a write of any arguments under the engine's mark": (
        added(ENGINE, "def go(engine, argv, on_line):\n"
                      "    mark = engine._cancelled_at_the_write(None)\n"
                      "    argv = tool_process.Command(argv, mark)\n"
                      "    return flash_core._run_stream(argv, on_line)\n"),
        [("OLD_DOORS", ENGINE, ("go",), "FlashEngine._cancelled_at_the_write", 1, 0)]),
    "a function of its own handed the engine's mark": (
        added(APP, "def go(engine, write, on_line):\n"
                   "    return engine._flash_with_size_warning(None, on_line, None, write)\n"),
        [("OLD_DOORS", APP, ("go",), "FlashEngine._flash_with_size_warning", 1, 0)]),
    "arguments of its own handed to the engine to write": (
        added(APP, "def go(engine, argv, on_line):\n"
                   "    return engine._tool_writes('esptool', argv, on_line, None)\n"),
        [("OLD_DOORS", APP, ("go",), "FlashEngine._tool_writes", 1, 0)]),
    "a mark made under another name": (
        added(NEW, "from src.core.tool_process import _write_mark as noted\n"
                   "def go():\n    return noted('a write', lambda: True)\n"),
        [("OLD_DOORS", NEW, ("go",), "_write_mark", 1, 0)]),
    "a mark made through a module under another name": (
        added(NEW, "from src.core import tool_process as runner\n"
                   "def go():\n    return runner._write_mark('a write', lambda: True)\n"),
        [("OLD_DOORS", NEW, ("go",), "_write_mark", 1, 0)]),
    "a writer in a seventh module": (
        added(NEW, "from src.core.tool_process import WriteMark\n"
                   "def burn(port, *, mark: WriteMark):\n    return 0\n"),
        [("OLD_WRITERS", NEW, ("burn",), "a function that takes a mark", 1, 0)]),
    "the one writer of a module gone": (
        without(ADB, "install_orbic_network"),
        [("OLD_WRITERS", ADB, (), "a function that takes a mark", 0, 1),
         ("NAMES_AN_OLD_WRITER", APP, (), "install_orbic_network", 0, 1)]),
    "a writer called that the engine does not call today": (
        added(ENGINE, "def go(port, on_line, mark):\n"
                      "    from src.core.backends import rtl8720_backend as rtl\n"
                      "    return rtl.write_flash(port, 0, 'image.bin', on_line, mark=mark)\n"),
        [("NAMES_AN_OLD_WRITER", ENGINE, ("go",), "write_flash", 1, 0)]),
    "a writer called once more by the engine": (
        added(ENGINE, "def go(port, on_line, mark):\n"
                      "    return flash_core.erase(port, 'esp32', on_line, mark)\n"),
        [("NAMES_AN_OLD_WRITER", ENGINE, ("FlashEngine._erase_the_board", "go"), "erase", 2, 1)]),
    "a function that asks for a mark and names a writer gone": (
        without(ENGINE, "FlashEngine._erase_the_board"),
        [("OLD_DOORS", ENGINE, ("FlashEngine._erase_the_board",), "FlashEngine._writing", 0, 1),
         ("NAMES_AN_OLD_WRITER", ENGINE, (), "erase", 0, 1)]),
    "a pass made elsewhere": (
        added(NEW, "from src.core import admission\n"
                   "def go(**write):\n    return admission._admit(**write)\n"),
        [("MAY_NAME", NEW, ("go",), "_admit", 1, 0)]),
    "a maker known by name alone": (
        added(NEW, "def go(source):\n    return source._admit\n"),
        [("MAY_NAME", NEW, ("go",), "_admit", 1, 0)]),
    "a key known by name alone": (
        added(NEW, "def go(source):\n    return source._KEY\n"),
        [("MAY_NAME", NEW, ("go",), "_KEY", 1, 0)]),
    "a pass made in another function of the pipeline": (
        added(PIPELINE, "from src.core.admission import _admit\n"
                        "def run(**write):\n    return _admit(**write)\n"),
        [("MAY_NAME", PIPELINE, ("run",), "_admit", 1, 0)]),
    "a pass spent elsewhere": (
        added(NEW, "from src.core.admission import Door, enter as spend\n"
                   "def go(given):\n    return spend(given, Door.TOOL, 'COM7')\n"),
        [("MAY_NAME", NEW, ("go",), "enter", 1, 0)]),
    "the maker of a pass imported and not used": (
        added(NEW, "from src.core.admission import _admit\n"),
        [("MAY_NAME", NEW, ("its imports",), "_admit", 1, 0)]),
    "what a pass stands for named elsewhere": (
        added(NEW, "from src.core import admission\n"
                   "def go(given, made):\n    admission._passes[given] = made\n"),
        [("MAY_NAME", NEW, ("go",), "_passes", 1, 0)]),
    "a mark made with the key of its module": (
        added(NEW, "from src.core import tool_process\n"
                   "def go(live):\n"
                   "    return tool_process.WriteMark(tool_process._KEY, 'a write', live)\n"),
        [("MAY_NAME", NEW, ("go",), "_KEY", 1, 0)]),
    "a raw drive writer called past the checks in its own module": (
        added(SD_BACKEND, "def go(path, target):\n"
                          "    return _write_direct(path, target.device, print, target=target)\n"),
        [("MAY_NAME", SD_BACKEND, ("go",), "_write_direct", 1, 0)]),
    "another module of the app in admission.py": (
        put(ADMISSION, "from src.core.tool_process import WriteMark\n",
            "from src.core import flash_core\nfrom src.core.tool_process import WriteMark\n"),
        [("ADMISSION_IMPORTS", ADMISSION, ("its imports",), "src.core.flash_core", 1, 0)]),
    "another module in admission.py by its place": (
        added(ADMISSION, "def go():\n    from .backends.sd_backend import DriveTarget\n"
                         "    return DriveTarget\n"),
        [("ADMISSION_IMPORTS", ADMISSION, ("its imports",), "src.core.backends.sd_backend",
          1, 0)]),
    "the maker of a pass gone": (
        put(PIPELINE, "return admission._admit(", "return admitted("),
        [("MAY_NAME", PIPELINE, ("_clear",), "_admit", 0, 1)]),
    "a port held for a job elsewhere": (
        added(NEW, "from src.core.firmware import pipeline\n"
                   "def go(*asked):\n    return pipeline._hold(*asked)\n"),
        [("MAY_NAME", NEW, ("go",), "_hold", 1, 0)]),
    "a port held in another function of the pipeline": (
        added(PIPELINE, "def go(*asked):\n    return _hold(*asked)\n"),
        [("MAY_NAME", PIPELINE, ("go",), "_hold", 1, 0)]),
    "the pipeline names the engine's holds": (
        added(PIPELINE, "def go(engine):\n    return engine._busy_ports\n"),
        [("OF_THE_ENGINE", PIPELINE, ("go",), "_busy_ports", 1, 0)]),
    "the pipeline gives the engine another name": (
        added(PIPELINE, "def go(engine):\n    held = engine\n    return held._busy_ports\n"),
        [("OF_THE_ENGINE", PIPELINE, ("go",), "engine", 1, 0)]),
    "the pipeline asks the engine for a name in words": (
        added(PIPELINE, "def go(engine):\n    return getattr(engine, '_busy_ports')\n"),
        [("OF_THE_ENGINE", PIPELINE, ("go",), "engine", 1, 0)]),
    "the pipeline is handed the engine as another name": (
        added(PIPELINE, "def go(it: FlashEngine):\n    return it._busy_ports\n"),
        [("OF_THE_ENGINE", PIPELINE, ("go",), "it", 1, 0)]),
    "a backend that imports the runner": (
        added(HACKRF, "from src.core import tool_process\n"),
        [("BACKEND_IMPORTS", HACKRF, ("its imports",), "src.core.tool_process", 1, 0)]),
    "a backend that imports what makes a pass": (
        added(HACKRF, "def go():\n    from src.core.admission import Door\n    return Door\n"),
        [("BACKEND_IMPORTS", HACKRF, ("its imports",), "src.core.admission", 1, 0)]),
    "a backend that imports the engine": (
        added(HACKRF, "import src.core.flash_engine\n"),
        [("BACKEND_IMPORTS", HACKRF, ("its imports",), "src.core.flash_engine", 1, 0)]),
    "a backend that imports the old writer of another": (
        added(HACKRF, "from src.core import flash_core\n"),
        [("BACKEND_IMPORTS", HACKRF, ("its imports",), "src.core.flash_core", 1, 0)]),
}


@pytest.mark.parametrize("change, wrong", FAILS.values(), ids=FAILS)
def test_a_change_the_lists_do_not_hold_fails(sources, change, wrong):
    assert what_is_wrong({**sources, **change(sources)}) == wrong


@pytest.mark.parametrize("name", [
    "_write_direct", "_write_posix", "_write_windows", "_write_windows_after_volume_locks"])
def test_a_raw_drive_writer_named_in_a_new_module_fails(sources, name):
    source = (f"from src.core.backends import sd_backend\ndef go(*write):\n"
              f"    return sd_backend.{name}(*write)\n")

    assert what_is_wrong({**sources, NEW: source}) == [("MAY_NAME", NEW, ("go",), name, 1, 0)]


#: A new module that calls a listed function in its ``go``, by a name that no import of the
#: function or of its module gives, and what the lists then say of it.
A_WRITE, A_PASS, AN_OLD_WRITER = (
    [("OLD_DOORS", NEW, ("go",), "write_image", 1, 0)],
    [("MAY_NAME", NEW, ("go",), "enter", 1, 0)],
    [("NAMES_AN_OLD_WRITER", NEW, ("go",), "erase", 1, 0)])
OTHER_NAMES = {
    "the whole path of the module": (
        "import src.core.backends.sd_backend\n"
        "def go(*write):\n    return src.core.backends.sd_backend.write_image(*write)\n", A_WRITE),
    "a star import": (
        "from src.core.backends.sd_backend import *\n"
        "def go(*write):\n    return write_image(*write)\n", A_WRITE),
    "the package of the module": (
        "from src.core import backends\n"
        "def go(*write):\n    return backends.sd_backend.write_image(*write)\n", A_WRITE),
    "a second name for the module": (
        "from src.core.backends import sd_backend\n"
        "def go(*write):\n    drives = sd_backend\n    return drives.write_image(*write)\n",
        A_WRITE),
    "the module kept on an object": (
        "from src.core.backends import sd_backend\n"
        "class Drives:\n    sd = sd_backend\n"
        "def go(*write):\n    return Drives().sd.write_image(*write)\n", A_WRITE),
    "the module as another module has it": (
        "from src.core import tails\n"
        "def go(*write):\n    return tails.sd.write_image(*write)\n", A_WRITE),
    "the module imported from another module": (
        "from src.core.tails import sd\n"
        "def go(*write):\n    return sd.write_image(*write)\n", A_WRITE),
    "the function imported from another module": (
        "from src.core.tails import write_image as burn\n"
        "def go(*write):\n    return burn(*write)\n", A_WRITE),
    "a pass spent by the whole path": (
        "import src.core.admission\n"
        "def go(*asked):\n    return src.core.admission.enter(*asked)\n", A_PASS),
    "a pass spent by a star import": (
        "from src.core.admission import *\ndef go(*asked):\n    return enter(*asked)\n", A_PASS),
    "a pass spent by a second name for the module": (
        "from src.core import admission\n"
        "def go(*asked):\n    door = admission\n    return door.enter(*asked)\n", A_PASS),
    "a pass spent through two module assignments": (
        "from src.core import admission as entry\nfirst = entry\ndoor = first\n"
        "def go(*asked):\n    return door.enter(*asked)\n", A_PASS),
    "a function reads a module alias bound below it": (
        "from . import admission\ndef go(*asked):\n    return door.enter(*asked)\n"
        "door = admission\n", A_PASS),
    "taking the function and then calling it names it once": (
        "from src.core import admission\n"
        "def go(*asked):\n    spend = admission.enter\n    return spend(*asked)\n", A_PASS),
    "a conditional reassignment might still leave the pass in use": (
        "from src.core import admission\n"
        "def go(other, *asked):\n    door = admission\n    if other:\n        door = other\n"
        "    return door.enter(*asked)\n", A_PASS),
    "a pass spent by the module another module has": (
        "from src.core.firmware import toolrun\n"
        "def go(*asked):\n    return toolrun.admission.enter(*asked)\n", A_PASS),
    "an old writer by the whole path": (
        "import src.core.flash_core\n"
        "def go(*write):\n    return src.core.flash_core.erase(*write)\n", AN_OLD_WRITER),
    "an old writer by a star import": (
        "from src.core.flash_core import *\ndef go(*write):\n    return erase(*write)\n",
        AN_OLD_WRITER),
    "an old writer by a second name for the module": (
        "from src.core import flash_core\ncore = flash_core\n"
        "def go(*write):\n    return core.erase(*write)\n", AN_OLD_WRITER),
    "an old writer through two local assignments": (
        "import src.core.flash_core as original\n"
        "def go(*write):\n    first = original\n    core = first\n    return core.erase(*write)\n",
        AN_OLD_WRITER),
    "an old writer by the module another module has": (
        "from src.core import flash_engine\n"
        "def go(*write):\n    return flash_engine.flash_core.erase(*write)\n", AN_OLD_WRITER),
}


@pytest.mark.parametrize("source, wrong", OTHER_NAMES.values(), ids=OTHER_NAMES)
def test_a_listed_function_called_by_another_name_is_found(sources, source, wrong):
    assert what_is_wrong({**sources, NEW: source}) == wrong


#: Removing a writer leaves the lists intact if its module still has a writer and no listed
#: caller loses a name. The lists also allow the designated places to make or spend a pass.
HOLDS = {
    "a class of flash_core.py cut out": without(CORE, "FirmwareProfile"),
    "a function of flash_core.py cut out": without(CORE, "flash_suicide"),
    "a backend that gains a plan": added(
        HACKRF, "from src.core.firmware.backend import Asked, Planned\n"
                "from src.core.firmware.plan import Expect, File, FileRef, RunTool\n"),
    "a backend that names a type of the runner for the type checker": added(
        HACKRF, "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
                "    from src.core.firmware.toolrun import Ended\n"),
    "the tool door spends one": added(
        TOOLRUN, "from src.core.admission import Door, enter\n"
                 "def run_write(given, port):\n    return enter(given, Door.TOOL, port)\n"),
    "the drive door spends one": added(
        SD_BACKEND, "from src.core import admission\n"
                    "def write_drive(given, disk):\n"
                    "    entry = admission.enter(given, admission.Door.DRIVE, disk)\n"
                    "    return entry, _write_windows, _write_posix\n"),
    "a second module calls the enter of another thing": added(
        NEW, "def go(controller):\n    return controller.enter()\n"),
    "a parameter shadows the module": added(
        NEW, "from src.core import admission\ndef go(admission):\n    return admission.enter()\n"),
    "a local object shadows a module alias": added(
        NEW, "from src.core import admission as door\n"
             "def go():\n    door = Gate()\n    return door.enter()\n"),
    "another package has its own admission": added(
        NEW, "from theatre import admission\ndef go():\n    return admission.enter()\n"),
    "another package exports its own enter": added(
        NEW, "from theatre.admission import enter\ndef go():\n    return enter()\n"),
    "another package under src has its own admission": added(
        NEW, "import src.other.admission\ndef go():\n    return src.other.admission.enter()\n"),
    "a module alias is replaced before a function uses it": added(
        NEW, "from src.core import admission\ndoor = admission\n"
             "def go():\n    return door.enter()\ndoor = Gate()\n"),
    "an alias is reassigned before use": added(
        NEW, "from src.core import admission\n"
             "def go(other):\n    door = admission\n    door = other\n    return door.enter()\n"),
    "a module that knows of passes calls the enter of another thing": added(
        NEW, "from src.core import admission\n"
             "def go(controller):\n    return controller.enter(), admission.NotAdmitted\n"),
    "another thing with a method of its own of a listed name": added(
        NEW, "class Gate:\n    def enter(self):\n        return True\n"
             "def go(gate: Gate):\n    return gate.enter()\n"),
}


@pytest.mark.parametrize("change", HOLDS.values(), ids=HOLDS)
def test_a_change_the_lists_allow_passes(sources, change):
    assert what_is_wrong({**sources, **change(sources)}) == []


@pytest.mark.parametrize("proof", [Held, Admitted, Checked, KeptFile, Request],
                         ids=lambda proof: proof.__name__)
def test_what_proves_a_step_is_made_by_that_step_alone(proof):
    with pytest.raises(TypeError):
        proof()
    with pytest.raises(TypeError):
        proof(*range(9))


@pytest.mark.parametrize("parameters, found", [
    ("port, mark: WriteMark", True),
    ("port, mark: tool_process.WriteMark, *, baud=0", True),
    ("port, *, mark: Optional[WriteMark] = None", True),
    ("port, mark: 'WriteMark | None'", True),
    ("port, mark: Noted", True),
    ("port, mark: str", False),
    ("port, mark", False),
    ("port, run: Callable[[WriteMark], int]", False),
])
def test_a_writer_is_known_by_what_its_mark_is_said_to_be(parameters, found):
    source = ("from src.core.tool_process import WriteMark as Noted\n"
              f"class Tool:\n    def burn({parameters}):\n        return 0\n")

    assert old_writers(source) == (("Tool.burn",) if found else ())


def test_a_difference_names_the_place_the_counts_and_the_list_to_read():
    said = Difference("OLD_DOORS", TAILS, ("flash_local_image",), "write_image", 2, 1).told()

    assert said.startswith(f"{TAILS}, in flash_local_image: write_image is found 2 time(s), and "
                           "the list has 1. Read OLD_DOORS in tests/test_firmware_contract.py.")
