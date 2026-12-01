"""No call that can touch the file system, the network or a process is ever made with the path a
board named, anywhere under ``src``: a capture's ``pcap_path``, or the ``path`` a parsed event
carries in its data before the ingestor stores it there.

The source of every file is read, and the path is followed wherever it can flow: into names,
attributes and dict keys, through what a function returns, into the functions of ``src`` it is
handed to and into functions defined inside others, and out of a dict literal (a record's
``to_dict()``) read by a key held in a name or through its values or items. A call counts when
it is a call of a reaching module, of a listed Qt class or any of that class's functions, or
when a reaching function is handed to it as a value (``map(os.path.isfile, ...)``, a thread's
target, an executor's ``submit``). A new reader fails this test the day it hands the path, or
anything made from it, to such a call.

What is followed is an over-estimate: a value made from the path by any call is taken to still
hold it, an attribute or a key of the same name is the same everywhere, and a call reaches every
function of ``src`` of that name.

This test is a net and not a proof. These shapes are not followed, and a pass says nothing of
them:

- a function of ``src`` handed to a runner from outside ``src``, with the path as the runner's
  argument: ``socketio.start_background_task(check, rec.pcap_path)``,
  ``threading.Thread(target=check, args=(rec.pcap_path,))``, ``executor.submit(check, path)``.
  Nothing flows into ``check``'s parameter;
- a method of ``src`` named like a method of a built-in type, a file, a thread or a queue
  (``reader.read(rec.pcap_path)``, ``.write``, ``.get``, ``.update``, ``.run``, ``.start``,
  ``.put``, ``.add``): it is taken for that method, and not followed into;
- ``vars(rec)``, ``dataclasses.asdict(rec)``, ``rec.__dict__``, a dict made other than as a
  literal, a key read by anything but a name, and the object a dataclass is made with (its
  fields hold the path, the object itself does not);
- the raw line a board printed (``rec.raw``, ``ev.raw``) and text taken out of it by a pattern,
  and a new field or event key that holds the same text under another name;
- a value kept in a widget or an object outside ``src`` and read back later, and a key or
  attribute named at run time;
- the page's script, which is not Python: the routes give it no path, and the tests of
  ``/api/captures`` and its export hold that.
"""
from __future__ import annotations

import ast
import collections
import io
import queue
import threading
from collections import defaultdict
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
FIELD = ("member", "pcap_path")
#: The path a parsed event of a board carries in its data, before it is stored in the field:
#: ``ev.data["path"]``, or ``.get("path")`` of what an event's ``data`` was put in.
EVENT_PATH = ("event", "path")
#: Where the board's path starts.
STARTS = (FIELD, EVENT_PATH)

#: Modules whose calls can open a file or a share, reach the network or start a process.
REACHING_MODULES = frozenset({
    "os", "nt", "posix", "ntpath", "posixpath", "pathlib", "shutil", "subprocess", "glob", "io",
    "tempfile", "zipfile", "tarfile", "sqlite3", "socket", "ssl", "urllib", "http", "ftplib",
    "requests", "webbrowser", "ctypes", "asyncio", "mmap", "fileinput", "filecmp",
})
#: Names that reach the same when they are called, whatever module they come from.
#: A call of a Qt class here, or of any of its functions (``QUrl.fromLocalFile``), counts.
REACHING_NAMES = frozenset({
    "open", "QFile", "QFileInfo", "QDir", "QDesktopServices", "QFileSystemWatcher", "QProcess",
    "QUrl", "QSaveFile", "QLockFile", "QSettings", "QFileDialog", "QPixmap", "QImage", "QIcon",
    "QImageReader", "QMovie",
})
#: Methods that reach the file system when the object they are called on holds the path.
REACHING_METHODS = frozenset({
    "open", "exists", "is_file", "is_dir", "is_symlink", "stat", "lstat", "read_text",
    "read_bytes", "write_text", "write_bytes", "unlink", "resolve", "iterdir", "glob", "rglob",
    "touch", "mkdir", "rmdir", "rename", "samefile", "chmod", "owner", "readlink",
})
#: A method call of one of these names is taken for the method of a built-in type, a file, a
#: thread or a queue, and not for a function of ``src`` of the same name: ``fh.write(text)`` is
#: not every ``write`` of the app.
BUILT_IN_METHODS = frozenset(
    name for kind in (str, bytes, bytearray, list, dict, set, tuple, int, float, object,
                      io.TextIOWrapper, io.BufferedWriter, io.BufferedReader, io.BytesIO,
                      io.StringIO, threading.Thread, threading.Event, queue.Queue,
                      collections.deque)
    for name in dir(kind))
#: Methods that put what they are given into the object they are called on.
FILLING_METHODS = frozenset({
    "append", "extend", "insert", "add", "update", "setdefault", "appendleft", "extendleft",
})


def _dotted(node: ast.AST) -> list[str] | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return parts[::-1]


def _constant_text(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


class _Def:
    def __init__(self, node, qualname: str, method: bool) -> None:
        self.node, self.qualname = node, qualname
        args = node.args
        params = [a.arg for a in args.posonlyargs + args.args]
        self.params = params[1:] if method and params else params
        self.keywords = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
        self.vararg = args.vararg.arg if args.vararg else None
        self.kwarg = args.kwarg.arg if args.kwarg else None

    def param_for(self, position: int | None, keyword: str | None) -> str | None:
        if keyword is not None:
            return keyword if keyword in self.keywords else self.kwarg
        if position is not None and position < len(self.params):
            return self.params[position]
        return self.vararg


class _Module:
    """One file: its imports and every scope in it (the module, each class body, each function
    and lambda), each with the scope that encloses it for names it does not bind."""

    def __init__(self, path: str, tree: ast.Module) -> None:
        self.path, self.tree = path, tree
        self.imports: dict[str, list[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.imports[alias.asname] = alias.name.split(".")
                    else:
                        first = alias.name.split(".")[0]
                        self.imports[first] = [first]
            elif isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    self.imports[alias.asname or alias.name] = (
                        node.module.split(".") + [alias.name])

    def resolved(self, func: ast.AST) -> list[str] | None:
        parts = _dotted(func)
        if parts is None:
            return None
        return self.imports.get(parts[0], [parts[0]]) + parts[1:]


class Analysis:
    """The flow of values between labels, over every file it is given.

    A label is ``("member", name)`` for an attribute or a dict key of that name,
    ``("param", qualname, name)`` for a parameter, ``("ret", qualname)`` for what a function
    returns, ``("dict", key)`` for a dict literal with that key, ``("read", where)`` for what a
    read of a dict by a key held in a name gives, and ``EVENT_PATH``. An edge says a value of
    one label can become a value of another. A call that can reach the file system, the
    network or a process notes the labels of what it is handed."""

    def __init__(self, sources: dict[str, str]) -> None:
        self.modules = [_Module(path, ast.parse(text, filename=path))
                        for path, text in sorted(sources.items())]
        self.defs: dict[str, list[_Def]] = defaultdict(list)
        # The fields of a class with no __init__ of its own (a dataclass), in their order.
        self.fields: dict[str, list[str]] = {}
        for module in self.modules:
            self._index(module.tree, "", in_class=None)
        self.edges: dict[tuple, set[tuple]] = defaultdict(set)
        self.reaching: dict[tuple, list[str]] = defaultdict(list)
        self._key_reads: dict[tuple, set[tuple]] = defaultdict(set)
        self._returned_keys: dict[tuple, set[str]] = defaultdict(set)
        self.field_reads = 0
        for module in self.modules:
            self._scope(module, module.tree, {}, None)
        self._connect_key_reads()

    def _index(self, node, prefix: str, in_class: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                self.fields[child.name] = [
                    item.target.id for item in child.body
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)]
                self._index(child, prefix + child.name + ".", in_class=child.name)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                static = any(_dotted(d) == ["staticmethod"] for d in child.decorator_list)
                found = _Def(child, prefix + child.name, method=in_class is not None and not static)
                self.defs[child.name].append(found)
                if in_class is not None and child.name == "__init__":
                    self.defs[in_class].append(found)
                self._index(child, prefix + child.name + ".", in_class=None)
            else:
                self._index(child, prefix, in_class)

    # -- one scope -------------------------------------------------------------------------

    def _scope(self, module: _Module, node, outer: dict[str, set], qualname: str | None) -> None:
        env: dict[str, set] = {name: set(labels) for name, labels in outer.items()}
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            for a in args.posonlyargs + args.args + args.kwonlyargs + [
                    x for x in (args.vararg, args.kwarg) if x]:
                env[a.arg] = {("param", qualname, a.arg)} if qualname else set()
                if a.arg == FIELD[1]:
                    env[a.arg].add(FIELD)
        body = node.body if isinstance(node.body, list) else [node.body]
        own = list(self._own_nodes(body))
        changed = True
        while changed:
            changed = False
            for sub in own:
                changed |= self._bind(module, sub, env, qualname)
        for sub in own:
            if isinstance(sub, ast.Call):
                self._call(module, sub, env)
            elif isinstance(sub, ast.Return) and sub.value is not None and qualname:
                for label in self._labels(module, sub.value, env):
                    self.edges[label].add(("ret", qualname))
                    if label[0] == "dict" and isinstance(sub.value, ast.Dict):
                        self._returned_keys[("ret", qualname)].add(label[1])
            elif (isinstance(sub, ast.Attribute) and sub.attr == FIELD[1]
                  and isinstance(sub.ctx, ast.Load)):
                self.field_reads += 1
        for sub in own:
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._scope(module, sub, env, self._qualname_of(sub))
            elif isinstance(sub, (ast.Lambda, ast.ClassDef)):
                self._scope(module, sub, env, None)

    def _qualname_of(self, node) -> str:
        for found in self.defs[node.name]:
            if found.node is node:
                return found.qualname
        raise AssertionError(node.name)

    @staticmethod
    def _own_nodes(body):
        """Every node of these statements, not entering a function, lambda or class inside them,
        which are yielded themselves."""
        stack = list(reversed(body))
        while stack:
            node = stack.pop()
            yield node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            stack.extend(reversed(list(ast.iter_child_nodes(node))))

    def _bind(self, module, node, env, qualname) -> bool:
        pairs: list[tuple[ast.AST, ast.AST]] = []
        if isinstance(node, ast.Assign):
            pairs = [(target, node.value) for target in node.targets]
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            pairs = [(node.target, node.value)]
        elif isinstance(node, ast.NamedExpr):
            pairs = [(node.target, node.value)]
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            pairs = [(node.target, node.iter)]
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            pairs = [(node.optional_vars, node.context_expr)]
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                name = _constant_text(key)
                if name is not None:
                    self._flow(self._labels(module, value, env), ("member", name))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in FILLING_METHODS):
            given = set().union(*(self._labels(module, arg, env) for arg in node.args))
            return self._store(node.func.value, given, env)
        changed = False
        for target, value in pairs:
            changed |= self._store(target, self._labels(module, value, env), env)
        return changed

    def _flow(self, labels: set, into: tuple) -> None:
        for label in labels:
            self.edges[label].add(into)

    def _store(self, target, labels: set, env) -> bool:
        if isinstance(target, ast.Name):
            held = env.setdefault(target.id, set())
            if labels <= held:
                return False
            held |= labels
            return True
        if isinstance(target, (ast.Tuple, ast.List)):
            return any([self._store(element, labels, env) for element in target.elts])
        if isinstance(target, ast.Starred):
            return self._store(target.value, labels, env)
        if isinstance(target, ast.Attribute):
            self._flow(labels, ("member", target.attr))
        elif isinstance(target, ast.Subscript):
            name = _constant_text(target.slice)
            if name is not None:
                self._flow(labels, ("member", name))
            elif isinstance(target.value, ast.Name):
                return self._store(target.value, labels, env)
        return False

    def _labels(self, module, node, env) -> set:
        if node is None:
            return set()
        if isinstance(node, ast.Name):
            return set(env.get(node.id, ()))
        if isinstance(node, ast.Attribute):
            return {("member", node.attr)}
        if isinstance(node, ast.Subscript):
            labels = self._labels(module, node.value, env)
            name = _constant_text(node.slice)
            if name is not None:
                labels |= self._key_read(labels, name)
            elif isinstance(node.slice, ast.Name):
                labels.add(self._any_key_read(module, node, labels))
            return labels
        if isinstance(node, ast.Call):
            return self._call_labels(module, node, env)
        if isinstance(node, ast.Dict):
            # A dict literal is known by its keys; a read of it by a key held in a name, or of
            # its values or items, gives the value of any of them (see _any_key_read).
            labels = {("dict", name) for name in map(_constant_text, node.keys) if name}
            for key, value in zip(node.keys, node.values):
                if key is None:
                    labels |= self._labels(module, value, env)
            return labels
        if isinstance(node, (ast.Compare, ast.Lambda, ast.Constant)):
            return set()
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return set()
        labels: set = set()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                labels |= self._labels(module, child, env)
            elif isinstance(child, ast.comprehension):
                labels |= self._labels(module, child.iter, env)
        return labels

    def _call_labels(self, module, call: ast.Call, env) -> set:
        labels: set = set()
        if isinstance(call.func, ast.Attribute):
            labels |= self._labels(module, call.func.value, env)
            method = call.func.attr
        elif isinstance(call.func, ast.Name):
            method = call.func.id
        else:
            method = None
        if method == "getattr" and len(call.args) >= 2:
            name = _constant_text(call.args[1])
            return {("member", name)} if name is not None else set()
        if method == "get" and isinstance(call.func, ast.Attribute) and call.args:
            name = _constant_text(call.args[0])
            if name is not None:
                labels |= self._key_read(labels, name)
            elif isinstance(call.args[0], ast.Name):
                labels.add(self._any_key_read(module, call, labels))
        elif method in ("values", "items") and isinstance(call.func, ast.Attribute):
            labels.add(self._any_key_read(module, call, labels))
        name = self._callee_name(call)
        if not (self.fields.get(name) and name not in self.defs):
            # What a dataclass is made with goes into its fields (see _call), not into itself.
            for arg in call.args:
                labels |= self._labels(module, arg, env)
            for keyword in call.keywords:
                labels |= self._labels(module, keyword.value, env)
        for found in self._callees(call):
            labels.add(("ret", found.qualname))
        return labels

    def _any_key_read(self, module, node, held: set) -> tuple:
        """The label of what a read by a key held in a name, or of the values or items, of a
        value that holds *held* gives (see _connect_key_reads)."""
        read = ("read", f"{module.path}:{node.lineno}:{node.col_offset}")
        self._key_reads[read] |= held
        return read

    def _connect_key_reads(self) -> None:
        """Each key of a dict literal flows into such a read of it: of the literal itself, or of
        what a function that returns the literal returns (``rec.to_dict()``). Only so far."""
        for read, held in self._key_reads.items():
            for label in held:
                names = {label[1]} if label[0] == "dict" else self._returned_keys.get(label, ())
                for name in names:
                    self.edges[("member", name)].add(read)

    @staticmethod
    def _key_read(held: set, name: str) -> set:
        """The labels of the key *name* read from a value that holds *held*."""
        if name == EVENT_PATH[1] and ("member", "data") in held:
            return {("member", name), EVENT_PATH}
        return {("member", name)}

    @staticmethod
    def _is_reaching(resolved: list[str] | None) -> bool:
        return resolved is not None and (
            resolved[0] in REACHING_MODULES or any(part in REACHING_NAMES for part in resolved))

    def _callee_name(self, call: ast.Call) -> str | None:
        if isinstance(call.func, ast.Name):
            name = call.func.id
        elif isinstance(call.func, ast.Attribute) and call.func.attr not in BUILT_IN_METHODS:
            name = call.func.attr
        else:
            return None
        return None if name.startswith("__") else name

    def _callees(self, call: ast.Call) -> list[_Def]:
        name = self._callee_name(call)
        return self.defs.get(name, []) if name else []

    def _call(self, module, call: ast.Call, env) -> None:
        handed: list[tuple[int | None, str | None, set]] = []
        for position, arg in enumerate(call.args):
            labels = self._labels(module, arg, env)
            handed.append((None if isinstance(arg, ast.Starred) else position, None, labels))
        for keyword in call.keywords:
            handed.append((None, keyword.arg, self._labels(module, keyword.value, env)))
        everything = set().union(*(labels for _p, _k, labels in handed))
        where = f"{module.path}:{call.lineno}: {ast.unparse(call)[:120]}"
        # A reaching function handed over as a value (to map, a thread, an executor) is taken
        # to be called with everything else the call is handed.
        values = call.args + [keyword.value for keyword in call.keywords]
        handed_over = [module.resolved(value) for value in values
                       if isinstance(value, (ast.Name, ast.Attribute))]
        if self._is_reaching(module.resolved(call.func)) or any(
                self._is_reaching(resolved) for resolved in handed_over):
            for label in everything:
                self.reaching[label].append(where)
        if isinstance(call.func, ast.Attribute) and call.func.attr in REACHING_METHODS:
            for label in self._labels(module, call.func.value, env):
                self.reaching[label].append(where)
        name = self._callee_name(call)
        if name in self.fields and name not in self.defs:
            fields = self.fields[name]
            for position, keyword, labels in handed:
                if keyword is not None:
                    self._flow(labels, ("member", keyword))
                elif position is not None and position < len(fields):
                    self._flow(labels, ("member", fields[position]))
                else:
                    for field in fields:
                        self._flow(labels, ("member", field))
        for found in self._callees(call):
            for position, keyword, labels in handed:
                if position is None and keyword is None:
                    targets = found.params + [found.vararg] if found.vararg else found.params
                else:
                    targets = [found.param_for(position, keyword)]
                for param in targets:
                    if param is not None:
                        self._flow(labels, ("param", found.qualname, param))

    # -- the answer ------------------------------------------------------------------------

    def calls_reached_from(self, start: tuple) -> list[str]:
        """Every reaching call a value of *start* can be handed to, the nearest first, each with
        the labels the value goes through to get there."""
        came_from: dict[tuple, tuple | None] = {start: None}
        order = [start]
        for label in order:
            for nxt in sorted(self.edges.get(label, ()), key=repr):
                if nxt not in came_from:
                    came_from[nxt] = label
                    order.append(nxt)
        found: list[str] = []
        for label in order:
            chain, at = [], label
            while at is not None:
                chain.append(":".join(at[1:]))
                at = came_from[at]
            for where in dict.fromkeys(self.reaching.get(label, ())):
                found.append(f"{where}  [by {' <- '.join(chain)}]")
        return found

    def calls_reached_from_the_board(self) -> list[str]:
        """Every reaching call the board's path can be handed to, from each place it starts."""
        return [where for start in STARTS for where in self.calls_reached_from(start)]


def _sources_of(root: Path) -> dict[str, str]:
    return {path.relative_to(root.parent).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(root.rglob("*.py"))}


def test_the_path_a_board_named_reaches_no_call_that_can_open_a_file_anywhere_in_src():
    analysis = Analysis(_sources_of(SRC))

    assert analysis.field_reads >= 4, "the field is not read where it was: is it still its name?"
    found = analysis.calls_reached_from_the_board()
    assert not found, "\n".join(found[:12] + [f"{len(found)} calls in all"])


# -- the reading itself, on code made for it -----------------------------------------------

READS_THE_BOARD_PATH = {
    "a file test": """
import os
def crackable(rec):
    return os.path.isfile(rec.pcap_path)
""",
    "a file test of its module's own name": """
from os.path import isfile as there
def crackable(rec):
    return there(rec.pcap_path)
""",
    "a path object through a name": """
from pathlib import Path
def crackable(rec):
    path = rec.pcap_path
    return Path(path).exists()
""",
    "open by getattr": """
def load(rec):
    with open(getattr(rec, "pcap_path"), "rb") as f:
        return f.read()
""",
    "a copy from a dict's key": """
import shutil
def keep(row, there):
    shutil.copy(row["pcap_path"], there)
""",
    "a stat from a dict's get": """
import os
def size(row):
    return os.stat(row.get("pcap_path", "")).st_size
""",
    "a process's argument in a list": """
import subprocess
def convert(rec):
    subprocess.run(["hcxpcapngtool", "-o", "out", rec.pcap_path.strip()])
""",
    "a process's command in words": """
import subprocess
def convert(rec):
    subprocess.Popen(f"aircrack-ng {rec.pcap_path}")
""",
    "a function of another file that opens what it is given": """
#--- one.py
def read(path):
    with open(path) as f:
        return f.read()
#--- two.py
from one import read
def load(rec):
    return read(rec.pcap_path)
""",
    "a function given it by keyword, two calls deep": """
import os
def check(*, where):
    return os.path.exists(where)
def ask(capture=""):
    return check(where=capture)
def load(rec):
    return ask(capture=rec.pcap_path)
""",
    "an attribute of another object": """
import os
class Job:
    def __init__(self, path):
        self.capture = path
    def run(self):
        return os.stat(self.capture)
def start(rec):
    return Job(rec.pcap_path).run()
""",
    "a function defined inside another": """
def start(rec, run):
    path = rec.pcap_path
    def work():
        return open(path).read()
    run(work)
""",
    "a lambda": """
import os
def start(rec, run):
    run(lambda: os.path.getsize(rec.pcap_path))
""",
    "what a function returns": """
import os
def board_path(rec):
    return rec.pcap_path or ""
def size(rec):
    return os.path.getsize(board_path(rec))
""",
    "a key of a dict made from it": """
import os
def row(rec):
    return {"file": rec.pcap_path}
def size(rec):
    return os.path.getsize(row(rec)["file"])
""",
    "a method of a path object kept in a name": """
import pathlib
def gone(rec):
    p = pathlib.Path(".")
    p = p / rec.pcap_path
    p.unlink()
""",
    "a field of a dataclass": """
import os
from dataclasses import dataclass
@dataclass
class Staged:
    ssid: str
    capture: str = ""
def size(rec):
    staged = Staged(rec.ssid, rec.pcap_path)
    return os.path.getsize(staged.capture)
""",
    "a list built by append": """
import subprocess
def convert(rec):
    argv = ["hcxpcapngtool"]
    argv.append(rec.pcap_path)
    subprocess.run(argv)
""",
    "a loop over a list of them": """
import os
def sizes(recs):
    paths = [r.pcap_path for r in recs]
    for path in paths:
        yield os.path.getsize(path)
""",
    "the parameter of the same name": """
import os
def attach(key, pcap_path=""):
    return os.path.isfile(pcap_path)
""",
    "a Qt class's own function": """
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtCore import QUrl
def show(rec):
    QDesktopServices.openUrl(QUrl.fromLocalFile(rec.pcap_path))
""",
    "a file dialog that starts there": """
from PyQt5.QtWidgets import QFileDialog
def pick(window, rec):
    return QFileDialog.getOpenFileName(window, "Choose", rec.pcap_path)
""",
    "an image read from it": """
from PyQt5.QtGui import QPixmap
def thumbnail(rec):
    return QPixmap(rec.pcap_path)
""",
    "a file function handed to map": """
import os
def any_there(caps):
    return any(map(os.path.isfile, [c.pcap_path for c in caps]))
""",
    "a file function as a thread's target": """
import os
import threading
def start(rec):
    threading.Thread(target=os.stat, args=(rec.pcap_path,)).start()
""",
    "a file function handed to an executor": """
import os
def start(executor, rec):
    return executor.submit(os.path.exists, rec.pcap_path)
""",
    "the record's dict read by a key held in a name": """
import os
COLUMNS = ("ssid", "pcap_path")
class CaptureRecord:
    def to_dict(self):
        return {"ssid": self.ssid, "pcap_path": self.pcap_path}
def paint(caps):
    for c in caps:
        d = c.to_dict()
        for name in COLUMNS:
            val = d.get(name)
            if os.path.isfile(val):
                yield name
""",
    "the values of the record's dict": """
from pathlib import Path
class CaptureRecord:
    def to_dict(self):
        return {"ssid": self.ssid, "pcap_path": self.pcap_path}
def any_there(rec):
    return [v for v in rec.to_dict().values() if Path(v).exists()]
""",
    "the event's path data": """
import os
def on_event(ev):
    return os.path.isfile(ev.data["path"])
""",
    "the event's path data, as the ingestor reads it": """
import os
def capture_of(ev):
    d = getattr(ev, "data", {}) or {}
    path = str(d.get("path", "")).strip()
    return os.path.getsize(path)
""",
}

READS_IT_AS_TEXT = {
    "a guarded cell": """
def _csv_field(s):
    s = "" if s is None else str(s)
    return "'" + s if s[:1] in "=+-@" else s
def row(rec):
    return _csv_field(rec.pcap_path)
""",
    "a field of a window outside src": """
def show(rec, edit):
    edit.setText(rec.pcap_path)
""",
    "a file of the app's own, beside the path as text": """
import json, os
class Store:
    def save(self, rec):
        payload = {"pcap_path": rec.pcap_path, "ssid": rec.ssid}
        with open(self._persist_path, "w") as f:
            json.dump(payload, f)
        os.replace(self._tmp, self._persist_path)
""",
    "whether it is set": """
import os
def pick(recs, fallback):
    rec = next((r for r in recs if r.pcap_path), None)
    return os.path.isfile(fallback) if rec is None else not rec.pcap_path
""",
}


def _split(text: str) -> dict[str, str]:
    if "#--- " not in text:
        return {"made.py": text}
    files, name = {}, None
    for line in text.splitlines():
        if line.startswith("#--- "):
            name = line[5:].strip()
            files[name] = ""
        elif name is not None:
            files[name] += line + "\n"
    return files


@pytest.mark.parametrize("text", READS_THE_BOARD_PATH.values(), ids=READS_THE_BOARD_PATH.keys())
def test_a_reader_that_hands_the_field_to_a_file_call_is_found(text):
    assert Analysis(_split(text)).calls_reached_from_the_board() != []


@pytest.mark.parametrize("text", READS_IT_AS_TEXT.values(), ids=READS_IT_AS_TEXT.keys())
def test_a_reader_that_keeps_the_field_as_text_is_not_found(text):
    assert Analysis(_split(text)).calls_reached_from_the_board() == []
