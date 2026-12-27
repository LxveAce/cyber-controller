"""``src/core/storage/paths.py`` is the one place that knows where the app's data lies.

A path worked out anywhere else is one more path that every test has to know about: a test that
misses it writes wherever the home happens to be. So the source is read for the name of the
folder, for the variables that move a part of it, for a path that is fixed when a module is
loaded, and for a kept folder the owner does not list.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.core.storage import paths

ROOT = Path(__file__).resolve().parents[1]
OWNER = "src/core/storage/paths.py"
#: The older window has its own spelling of the folder and is not part of the app that starts.
APART = "src/ui/qt/"

#: The names that are still filled when their module is loaded, by the name they are given to.
AT_IMPORT = {
    ("src/config/settings.py", "DEFAULTS"),
}
#: The files that may build a name on ``install.config_dir()``, with the one that defines it.
ON_CONFIG_DIR = {
    "src/core/install.py",
    "src/core/capture_store.py",
    "src/core/lora/identity.py",
    "src/ui/web/app.py",
    "src/ui/web/workspace/handlers/parity_listening_preferences.py",
    "src/ui/web/workspace/handlers/route_setup.py",
    "src/ui/web/workspace/handlers/wire_appearance.py",
    "src/ui/web/workspace/handlers/wire_recording.py",
    "src/ui/web/workspace/kit/persistence.py",
}
#: The one function that hands on a name it was given.
HANDS_ON = ("src/core/backends/sd_backend.py", "private_cache_dir")
#: The folder's name as a whole part of a path, alone or inside a longer one.
SPELLED = re.compile(r"(?:^|[/\\])" + re.escape(paths.ROOT_NAME) + r"(?:[/\\]|$)")
VARIABLE = re.compile(r"CC_[A-Z0-9_]+_DIR|CC_DATA_WITHIN|CC_GATE_CONFIG")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

#: What the owner may load, and what it may ask of ``os``.
OWNER_LOADS = {"__future__", "os", "platform", "pwd", "collections.abc", "dataclasses", "pathlib",
               "typing"}
OWNER_ASKS = {"os.environ", "os.path", "os.path.realpath", "os.pathsep", "os.geteuid"}
#: The calls of ``pathlib`` and of Python itself that make, open or change something.
CHANGES = {"open", "touch", "mkdir", "write_text", "write_bytes", "read_text", "read_bytes",
           "chmod", "lchmod", "rename", "replace", "unlink", "rmdir", "symlink_to",
           "hardlink_to", "exec", "eval", "__import__"}


@functools.lru_cache(maxsize=1)
def sources() -> dict[str, ast.Module]:
    """Every module of the app but the owner and the older window, by its path from the top."""
    read = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name != OWNER and not name.startswith(APART):
            read[name] = ast.parse(path.read_text(encoding="utf-8"), name)
    return read


def constants(name: str, tree: ast.Module, wanted) -> Iterator[str]:
    # A text that is a statement of its own, as a docstring is, reaches no path.
    words = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and wanted(node.value)
                and id(node) not in words):
            yield f"{name}:{node.lineno}: {node.value}"


def spelled_roots(name: str, tree: ast.Module) -> Iterator[str]:
    return constants(name, tree, SPELLED.search)


def spelled_variables(name: str, tree: ast.Module) -> Iterator[str]:
    return constants(name, tree, VARIABLE.fullmatch)


def run_at_import(node: ast.AST, target: str = "") -> Iterator[tuple[ast.Call, str]]:
    """The calls made while the module is loaded, each with the name its value goes to. The body
    of a function is run later. Its decorators and the defaults of its arguments are not."""
    if isinstance(node, (*FUNCTIONS, ast.Lambda)):
        now = [*node.args.defaults, *filter(None, node.args.kw_defaults)]
        now += getattr(node, "decorator_list", [])
    else:
        now = list(ast.iter_child_nodes(node))
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        names = node.targets if isinstance(node, ast.Assign) else [node.target]
        target = ", ".join(ast.unparse(one) for one in names)
    if isinstance(node, ast.Call):
        yield node, target
    for child in now:
        yield from run_at_import(child, target)


def called(node: ast.Call) -> str:
    """The last word of what is called: ``home`` for ``Path.home()``."""
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def asks_the_owner(node: ast.Call) -> bool:
    return isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) == "paths"


def owner_calls_at_import(name: str, tree: ast.Module) -> list[tuple[str, str, int]]:
    return [(name, target, node.lineno) for node, target in run_at_import(tree)
            if asks_the_owner(node)]


def fixed_paths(name: str, tree: ast.Module) -> Iterator[str]:
    """Calls of the owner at import that are not the schema default, or a second call there."""
    seen = set()
    for file, target, line in owner_calls_at_import(name, tree):
        if (file, target) not in AT_IMPORT or target in seen:
            yield f"{file}:{line}: {target or 'a call'} is filled when the module is loaded"
        seen.add(target)


def fixed_homes(name: str, tree: ast.Module) -> Iterator[str]:
    for node, _target in run_at_import(tree):
        if called(node) == "expanduser" or ast.unparse(node.func).endswith("Path.home"):
            yield f"{name}:{node.lineno}: {ast.unparse(node)}"


def loads(tree: ast.Module) -> Iterator[tuple[ast.stmt, str, str, str]]:
    """Every import, as (statement, module, name taken from it, name it is given)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for one in node.names:
                yield node, one.name, "", one.asname or one.name
        elif isinstance(node, ast.ImportFrom):
            for one in node.names:
                yield node, "." * node.level + (node.module or ""), one.name, one.asname or one.name


def unseen_loads(name: str, tree: ast.Module) -> Iterator[str]:
    """An import of the owner under another name, whose calls the scan would not see."""
    for node, module, taken, given in loads(tree):
        whole = f"{module}.{taken}".strip(".")
        plain = (module, taken, given) == ("src.core.storage", "paths", "paths")
        if "storage" in whole.split(".") and not plain and "paths" in whole.split("."):
            yield f"{name}:{node.lineno}: {ast.unparse(node)}"


def folder_name(node: ast.Call) -> tuple[str, bool]:
    """The name a call gives a folder, and whether that is the whole of it. For a name that is
    put together it is the part that is fixed."""
    first = node.args[0] if node.args else None
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value, True
    if isinstance(first, ast.JoinedStr) and isinstance(first.values[0], ast.Constant):
        return first.values[0].value, False
    return "", False


def in_the_table(text: str, whole: bool, table: tuple[str, ...]) -> bool:
    families = [one[:-1] for one in table if one.endswith("*")]
    return whole and text in table or any(text.startswith(one) for one in families)


def unlisted_folders(name: str, tree: ast.Module) -> Iterator[str]:
    handing_on = {id(node) for function in ast.walk(tree)
                  if isinstance(function, FUNCTIONS) and (name, function.name) == HANDS_ON
                  for node in ast.walk(function)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in handing_on:
            continue
        table = {"Kept": paths.KEPT, "private_cache_dir": paths.CACHES}.get(called(node))
        if table and not in_the_table(*folder_name(node), table):
            yield f"{name}:{node.lineno}: {ast.unparse(node)}"


def other_config_dirs(name: str, tree: ast.Module) -> Iterator[str]:
    if name not in ON_CONFIG_DIR:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and called(node) == "config_dir":
                yield f"{name}:{node.lineno}: {ast.unparse(node)}"


SCANS = {
    "the folder is spelled in no other file": spelled_roots,
    "the variables are named in no other file": spelled_variables,
    "no path is fixed when a module is loaded": fixed_paths,
    "no home is asked for when a module is loaded": fixed_homes,
    "the owner is loaded under its own name": unseen_loads,
    "every folder that is made is in the owner's tables": unlisted_folders,
    "no other file builds on config_dir": other_config_dirs,
}


@pytest.mark.parametrize("scan", SCANS.values(), ids=SCANS)
def test_every_other_file_asks_the_owner(scan):
    read = sources()
    assert len(read) > 500, "the scan no longer reads the app's source"
    found = [place for name, tree in read.items() for place in scan(name, tree)]
    print(f"{len(read)} files read, {len(found)} places found")
    assert not found, f"{len(read)} files read, {len(found)} places found:\n" + "\n".join(found)


# These former module attributes outlived changes to the data folder in the same process.
OLD_PATHS = {
    "SETTINGS_PATH", "SETTINGS_DIR", "_SECRET_KEY_FILE", "_WEB_AUTH_FILE",
    "_DEFAULT_VAULT_DIR", "_DEFAULT_MACROS_DIR", "_MACRO_DIR",
}
LOCAL_PATHS = {
    "_CONFIG_DIR": {"src/core/install.py", "src/security/physical_key.py",
                    "src/security/web_auth.py"},
    "_DEFAULT_DIR": {"src/security/vault.py"},
    "_DIR": {"src/security/secure_store.py"},
}


def old_paths(name: str, tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            word = node.id
            if word in LOCAL_PATHS and name not in LOCAL_PATHS[word]:
                continue
        elif isinstance(node, ast.Attribute):
            word = node.attr
        elif isinstance(node, ast.alias):
            word = node.name
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            word = node.value.rsplit(".", 1)[-1]
        else:
            continue
        if word in OLD_PATHS or word in LOCAL_PATHS:
            yield f"{name}:{node.lineno}: {word}"


def old_path_uses() -> list[str]:
    found = []
    for top in ("src", "tests"):
        for file in sorted((ROOT / top).rglob("*.py")):
            name = file.relative_to(ROOT).as_posix()
            if name.startswith(APART) or file == Path(__file__).resolve():
                continue
            source = file.read_text(encoding="utf-8")
            if any(word in source for word in (*OLD_PATHS, *LOCAL_PATHS)):
                found.extend(old_paths(name, ast.parse(source, name)))
    return found


def test_the_names_filled_at_import_are_the_nine_that_are_listed():
    found = [(file, target) for name, tree in sources().items()
             for file, target, _line in owner_calls_at_import(name, tree)]
    assert sorted(found) == sorted(AT_IMPORT)
    uses = old_path_uses()
    assert not uses, "\n".join(uses)
    for word in OLD_PATHS | LOCAL_PATHS.keys():
        for code in (f"module.{word}", f"patch.setattr(module, '{word}', folder)"):
            assert list(old_paths("tests/example.py", ast.parse(code)))


def owner_faults(tree: ast.Module) -> list[str]:
    """What in the owner loads the app, or does more than work a path out."""
    faults = [ast.unparse(node) for node, module, _taken, _given in loads(tree)
              if module not in OWNER_LOADS]
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            text = ast.unparse(node)
            if text.startswith("os.") and not any(
                    text == one or text.startswith(one + ".") for one in OWNER_ASKS):
                faults.append(text)
        if isinstance(node, ast.Call) and called(node) in CHANGES:
            faults.append(ast.unparse(node))
    return faults


def test_the_owner_loads_nothing_of_the_app_and_changes_nothing():
    assert owner_faults(ast.parse((ROOT / OWNER).read_text(encoding="utf-8"))) == []


@pytest.mark.parametrize("line", [
    "from src.core import kept_files", "import src.security.win_acl", "from . import atomic",
    "os.makedirs(folder)", "open(path)", "path.mkdir()", "path.write_text('x')",
    "os.remove(path)", "import shutil",
])
def test_a_fault_in_the_owner_is_seen(line):
    assert owner_faults(ast.parse(line)) != []


@pytest.mark.parametrize("scan, source", [
    (spelled_roots, "HERE = Path.home() / '.cyber-controller'"),
    (spelled_roots, "def f():\n    return Path.home() / '.cyber-controller/new'"),
    (spelled_roots, "def f():\n    return os.path.expanduser('~/.cyber-controller/new')"),
    (spelled_roots, "def f():\n    return f'{home}/.cyber-controller/new'"),
    (spelled_roots, "def f():\n    return home + '\\\\.cyber-controller'"),
    (spelled_variables, "def f():\n    return os.environ.get('CC_TOOLS_DIR')"),
    (spelled_variables, "NAMES = ('CC_GATE_CONFIG',)"),
    (spelled_variables, "x = 'CC_DATA_WITHIN'"),
    (spelled_variables, "x = 'CC_DATA_DIR'"),
    (spelled_variables, "x = 'CC_NEW_DIR'"),
    (fixed_paths, "HERE = paths.root()"),
    (fixed_paths, "class Store:\n    folder = paths.kept('trails')"),
    (fixed_paths, "def f(folder=paths.dir('tools')):\n    pass"),
    (fixed_paths, "def f(*, folder=paths.dir('tools')):\n    pass"),
    (fixed_paths, "@kept_in(paths.dir('tools'))\ndef f():\n    pass"),
    (fixed_paths, "if True:\n    HERE = str(paths.root() / 'x')"),
    (fixed_homes, "HERE = Path.home()"),
    (fixed_homes, "HERE = os.path.expanduser('~/x')"),
    (fixed_homes, "HERE = Path('~/x').expanduser()"),
    (unseen_loads, "from src.core.storage import paths as where"),
    (unseen_loads, "from src.core.storage.paths import root"),
    (unseen_loads, "import src.core.storage.paths"),
    (unseen_loads, "from .storage import paths"),
    (unlisted_folders, "STORE = kept_files.Kept('new', '.json')"),
    (unlisted_folders, "Kept(name).folder()"),
    (unlisted_folders, "private_cache_dir('new')"),
    (unlisted_folders, "sd.private_cache_dir(f'new_{name}')"),
    (unlisted_folders, "sd.private_cache_dir(name)"),
    (other_config_dirs, "path = install.config_dir() / 'new.json'"),
])
def test_a_place_that_goes_past_the_owner_is_seen(scan, source):
    assert list(scan("src/core/a_new_file.py", ast.parse(source))) != []


@pytest.mark.parametrize("scan, source", [
    (spelled_roots, "KEY_FILENAME = '.cyber-controller-key.json'"),
    (spelled_roots, "def f():\n    '''Kept in ``~/.cyber-controller/new``, or in .cyber-controller'''"),
    (fixed_paths, "def f():\n    return paths.root()"),
    (fixed_paths, "class Store:\n    def folder(self):\n        return paths.kept('trails')"),
    (fixed_paths, "folder = lambda: paths.root()"),
    (fixed_homes, "def f():\n    return Path.home()"),
    (unseen_loads, "from src.core.storage import paths"),
    (unlisted_folders, "STORE = kept_files.Kept('trails', '.geojson')"),
    (unlisted_folders, "sd.private_cache_dir(f'os_{name}')"),
    (unlisted_folders, "sd.private_cache_dir('os_work')"),
])
def test_a_place_that_asks_the_owner_is_let_through(scan, source):
    assert list(scan("src/core/a_new_file.py", ast.parse(source))) == []
