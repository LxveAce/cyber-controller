"""Every value handed to a Qt call that reads markup is shown as text, or is listed with its reason.

A QLabel, a QMessageBox, ``QTextEdit.append`` and a tooltip read their text as HTML when Qt
guesses it is HTML, and HTML makes Qt load the files it names. ``src.ui.qt.plain_text`` is the
one way to show text the app did not write. This reads every module under ``src/`` that imports
PyQt5 or calls a widget's method, finds each call that reads markup, and lets a value through
only when it is

- a literal, or a line built from literals,
- ``as_text(...)``,
- a line that starts with the app's own tag and in which every value is ``escaped(...)``,
- handed to a label made plain (``plain(...)`` or ``setTextFormat(Qt.PlainText)``) earlier in
  the same class, for ``self.label``, or in the same function, and not assigned again since,
- or an entry of ``tests/qt_text_known_values.py``, which says why.

No file a launch reaches holds an entry, whatever reason the entry gives: the reasons are a
guide for whoever mends a call, and are not what keeps text from outside off a window a person
can open. The files are found by following every import and every module named in a string,
from each module the packaging or the source starts.

The list can only shrink: an entry that matches no call fails too. A function that hands its
own parameter to such a call passes its text on, so each call of it, and each signal it is
connected to, is checked as a call of the widget it feeds, and so on up. Nobody has to name it.

What this cannot see, and is left to whoever reads a change: a value that reaches the call by
``getattr``, by a widget built in another file and set there, by a ``setTextFormat`` that runs
after the text was set, by an ``append`` on a receiver whose type it cannot tell, by a function
that passes on a value it made from its parameter, or by a function that passes text on and is
connected to a signal through ``functools.partial`` or a lambda.
"""
from __future__ import annotations

import ast
import tomllib
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.qt_text_known_values import APP_OWN, KINDS, KNOWN

ROOT = Path(__file__).resolve().parents[1]

#: Qt classes whose ``setText`` shows text as it is.
PLAIN_SET_TEXT = {"QLineEdit", "QPushButton", "QToolButton", "QCheckBox", "QRadioButton",
                  "QListWidgetItem", "QTreeWidgetItem", "QTableWidgetItem", "QStandardItem",
                  "QAction", "QClipboard"}
#: Qt classes whose ``append`` reads markup.
RICH_APPEND = {"QTextEdit", "QTextBrowser"}
QT_CLASSES = PLAIN_SET_TEXT | RICH_APPEND | {
    "QLabel", "QMessageBox", "QPlainTextEdit", "QGroupBox", "QComboBox", "QProgressDialog",
    "QStatusBar", "QSystemTrayIcon", "QMenu", "QTabWidget", "QListWidget", "QTreeWidget",
    "QTableWidget", "QDialog", "QWidget", "QFrame", "QProgressBar", "QSpinBox", "QToolBar",
    "QMainWindow", "QSplashScreen"}
#: Calls that read markup whatever they are called on. Their text is the first argument.
ANY_RECEIVER = {"setHtml", "insertHtml", "appendHtml", "setMarkdown", "setToolTip",
                "setWhatsThis", "setInformativeText", "setLabelText"}
#: Calls of a class that read markup, and the position of their text.
OF_A_CLASS = {("QMessageBox", name): 2 for name in
              ("warning", "information", "question", "critical", "about")}
OF_A_CLASS.update({("QInputDialog", name): 2 for name in
                   ("getText", "getItem", "getInt", "getDouble", "getMultiLineText")})
OF_A_CLASS[("QToolTip", "showText")] = 1


@dataclass(frozen=True)
class Shown:
    """A value handed to a call that reads markup."""

    file: str
    function: str
    text: str
    line: int
    call: str

    @property
    def key(self) -> tuple[str, str, str]:
        return self.file, self.function, self.text


def _name(node: ast.AST) -> str:
    """The last name of a thing: ``QLabel`` for ``QtWidgets.QLabel``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _target(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def _called(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Call) and _name(node.func) == name


def _is_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.JoinedStr):
        return all(isinstance(value, ast.Constant) for value in node.values)
    if isinstance(node, ast.BinOp):
        return _is_literal(node.left) and _is_literal(node.right)
    if isinstance(node, ast.IfExp):
        return _is_literal(node.body) and _is_literal(node.orelse)
    if isinstance(node, ast.Call) and _name(node.func) in ("tr", "translate"):
        return all(_is_literal(arg) for arg in node.args)
    return False


def _parts(node: ast.AST) -> list[ast.AST]:
    """The pieces of a line built with ``+`` and f-strings, in order."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _parts(node.left) + _parts(node.right)
    if isinstance(node, ast.JoinedStr):
        return [part.value if isinstance(part, ast.FormattedValue) else part
                for part in node.values]
    return [node]


def _in_content(before: str) -> bool:
    """Whether what follows the markup *before* stands as the content of an element. Inside a
    tag, in an attribute or right after ``<``, and in a ``<style>`` sheet, escaping does not stop
    a link, a style that loads a file, or a tag."""
    in_tag, quote = False, ""
    for char in before:
        if quote:
            quote = "" if char == quote else quote
        elif in_tag:
            quote = char if char in "\"'" else ""
            in_tag = char != ">"
        else:
            in_tag = char == "<"
    low = before.lower()
    return not in_tag and low.rfind("<style") <= low.rfind("</style")


def _is_escaped_line(node: ast.AST) -> bool:
    """A line that starts with the app's own tag and whose every value is ``escaped(...)``, as
    the content of an element."""
    parts = _parts(node)
    if not (isinstance(parts[0], ast.Constant) and str(parts[0].value).startswith("<")):
        return False
    before = ""
    for part in parts:
        if isinstance(part, ast.Constant):
            before += str(part.value)
        elif not (_called(part, "escaped") and _in_content(before)):
            return False
    return True


def _is_text(node: ast.AST) -> bool:
    return _is_literal(node) or _called(node, "as_text") or _is_escaped_line(node)


class _Module:
    """What one module tells of its own widgets: their Qt class, and which labels are made
    plain where they are built."""

    def __init__(self, tree: ast.Module):
        self.classes = {node.name: _name(base) for node in ast.walk(tree)
                        if isinstance(node, ast.ClassDef)
                        for base in node.bases if _name(base) in QT_CLASSES}
        self.types: dict[str, str] = {}
        self.plain_made: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and _called(node, "plain"):
                self.plain_made.add(id(node.args[0]))
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if _called(value, "plain") and value.args:
                    value = value.args[0]
                kind = self.made(value)
                for target in filter(None, map(_target, targets)) if kind else ():
                    self.types[target] = kind
                    self.types.setdefault(target.split(".")[-1], kind)

    def made(self, value: ast.AST) -> str | None:
        """The Qt class *value* makes, when it is a constructor this module can tell."""
        if not isinstance(value, ast.Call):
            return None
        name = _name(value.func)
        if name == "clipboard":
            return "QClipboard"
        return name if name in QT_CLASSES else self.classes.get(name)

    def type_of(self, receiver: ast.AST) -> str | None:
        key = _target(receiver) or ast.unparse(receiver)
        return (self.made(receiver) or self.types.get(key)
                or self.types.get(key.split(".")[-1]))


@dataclass(frozen=True)
class PassedOn:
    """A function that hands its own parameter to a call that reads markup. A call of it shows
    what it is handed at that parameter's place, and is checked as a call of the widget."""

    function: str
    called: str
    owner: str | None
    position: int | None
    parameter: str


def _parameters(function, method: bool) -> tuple[list[str], list[str]]:
    """The positional parameters a caller of *function* hands over, and its keyword-only ones.
    A method's first one is its object, unless it is a static method."""
    arguments = function.args
    positional = [a.arg for a in arguments.posonlyargs + arguments.args]
    static = any(_name(decorator) == "staticmethod" for decorator in function.decorator_list)
    return (positional[1:] if method and not static else positional,
            [a.arg for a in arguments.kwonlyargs])


class _Walk(ast.NodeVisitor):
    """Walks one module, with the class and function around each call."""

    def __init__(self, rel: str, tree: ast.Module, passed_on: dict, methods: dict):
        self.rel, self.module, self.passed_on = rel, _Module(tree), passed_on
        self.methods = methods
        self.stack: list[ast.AST] = []
        self.shown: list[Shown] = []
        self.passing: dict[tuple, PassedOn] = {}
        self.plain: set[tuple[str, str]] = set()

    def qualname(self) -> str:
        return ".".join(node.name for node in self.stack) or "<module>"

    def _scoped(self, node):
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scoped

    def _class(self) -> str | None:
        return next((n.name for n in reversed(self.stack) if isinstance(n, ast.ClassDef)), None)

    def _plain_key(self, node: ast.AST) -> tuple[str, str] | None:
        """A label's name with the place where it being plain holds: its class for
        ``self.label``, else the function it is in."""
        target = _target(node)
        if target is None:
            return None
        return (target.startswith("self.") and self._class()) or self.qualname(), target

    def visit_Assign(self, node) -> None:
        """A label assigned with ``plain(...)`` is plain from here on, in its place. Assigned
        anything else, it is not."""
        self.generic_visit(node)
        if node.value is None:
            return
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for key in filter(None, map(self._plain_key, targets)):
            if _called(node.value, "plain"):
                self.plain.add(key)
            else:
                self.plain.discard(key)

    visit_AnnAssign = visit_Assign

    def _made_plain(self, call: ast.Call) -> None:
        """``plain(label)`` or ``label.setTextFormat(Qt.PlainText)``: *label* is plain from here."""
        if _called(call, "plain") and call.args:
            label = call.args[0]
        elif (_called(call, "setTextFormat") and isinstance(call.func, ast.Attribute)
                and call.args and _name(call.args[0]) == "PlainText"):
            label = call.func.value
        else:
            return
        self.plain.update(filter(None, [self._plain_key(label)]))

    def _passed_on_by(self, func: ast.AST):
        """The functions that pass text on which a call of *func* can be. ``self._log`` in a
        class with a ``_log`` of its own is that one."""
        name, here = _name(func), self._class()
        for how in self.passed_on.values():
            own = (isinstance(func, ast.Attribute) and _name(func.value) == "self"
                   and here not in (None, how.owner) and name in self.methods.get(here, ()))
            if how.called == name and not own:
                yield how

    def texts(self, call: ast.Call) -> list[tuple[ast.AST, str]]:
        """The text arguments of *call* that are shown by a call that reads markup."""
        func, args = call.func, call.args
        name = _name(func)
        kind = self.module.classes.get(name, name)
        if kind == "QLabel" and id(call) not in self.module.plain_made:
            text = args[0] if args else next(
                (kw.value for kw in call.keywords if kw.arg == "text"), None)
            parent = isinstance(text, ast.Name) and text.id in ("self", "parent")
            return [] if text is None or parent else [(text, "QLabel")]
        if kind == "QMessageBox" and len(args) >= 3:
            return [(args[2], "QMessageBox")]
        if isinstance(func, ast.Attribute):
            receiver = func.value
            position = OF_A_CLASS.get((_name(receiver), name))
            if position is not None:
                return [(args[position], name)] if len(args) > position else []
            if name == "setItemData" and len(args) >= 3 and _name(args[2]) == "ToolTipRole":
                return [(args[1], name)]
            if name in ANY_RECEIVER and args:
                return [(args[0], name)]
            if name in ("setText", "append") and args:
                kind = self.module.type_of(receiver)
                if (self._plain_key(receiver) in self.plain
                        or (name == "append" and kind not in RICH_APPEND)
                        or (name == "setText" and kind in PLAIN_SET_TEXT)):
                    return []
                return [(args[0], name)]
        found = {}
        for how in self._passed_on_by(func):
            texts = ((args[how.position:how.position + 1] if how.position is not None else [])
                     or [kw.value for kw in call.keywords if kw.arg == how.parameter])
            found.update({id(text): (text, how.function) for text in texts})
        return list(found.values())

    def visit_Call(self, node: ast.Call) -> None:
        self._made_plain(node)
        function = self.stack[-1] if self.stack else None
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = None
        method = len(self.stack) > 1 and isinstance(self.stack[-2], ast.ClassDef)
        positional, keyword = _parameters(function, method) if function else ([], [])
        for text, call in self.texts(node):
            if _is_text(text):
                continue
            if isinstance(text, ast.Name) and text.id in positional + keyword:
                called = self._class() if method and function.name == "__init__" else function.name
                self.passing[(self.rel, self.qualname(), text.id)] = PassedOn(
                    self.qualname(), called, self._class() if method else None,
                    positional.index(text.id) if text.id in positional else None, text.id)
                continue
            self.shown.append(Shown(self.rel, self.qualname(), ast.unparse(text),
                                    node.lineno, call))
        if _name(node.func) == "connect":
            for slot in node.args[:1]:
                self._slot(slot)
        self.generic_visit(node)

    def _slot(self, slot: ast.AST) -> None:
        """A method that reads markup connected to a signal: what the signal carries is shown.
        It is a value of its own, written as the method."""
        if not isinstance(slot, (ast.Attribute, ast.Name)):
            return
        stand_in = ast.Call(func=slot, args=[ast.Name("_")] * 3, keywords=[])
        if any(not _is_text(text) for text, _call in self.texts(stand_in)):
            self.shown.append(Shown(self.rel, self.qualname(), ast.unparse(slot),
                                    slot.lineno, "connect"))


def sweep(sources: dict[str, str]) -> tuple[list[Shown], dict[tuple, PassedOn]]:
    """Every value in *sources* (path -> source) handed to a call that reads markup and not
    shown as text, and every function that passes its own parameter on to one.

    A function that hands its own parameter to such a call shows whatever its callers hand it,
    so its callers are checked in its place, and so on up, until no new function is found.
    Every module is read, also one that does not import PyQt5: it can still call a method of
    a widget it was handed."""
    trees = {rel: ast.parse(text) for rel, text in sorted(sources.items())}
    methods: dict[str, set[str]] = {}
    for tree in trees.values():
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            methods.setdefault(cls.name, set()).update(
                node.name for node in cls.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
    passed_on: dict[tuple, PassedOn] = {}
    while True:
        shown, passing = [], {}
        for rel, tree in trees.items():
            walk = _Walk(rel, tree, passed_on, methods)
            walk.visit(tree)
            shown += walk.shown
            passing.update(walk.passing)
        if passing.keys() <= passed_on.keys():
            return shown, passing
        passed_on = passing


def _sources() -> dict[str, str]:
    return {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted((ROOT / "src").rglob("*.py"))}


def unlisted(shown: list[Shown], known=KNOWN) -> list[Shown]:
    """The values *shown* that no entry of *known* lets through."""
    left = Counter(entry[:3] for entry in known)
    out = []
    for value in shown:
        if left[value.key]:
            left[value.key] -= 1
        else:
            out.append(value)
    return out


def stale(shown: list[Shown], known=KNOWN) -> list[tuple]:
    """The entries of *known* that match no value."""
    left = Counter(value.key for value in shown)
    out = []
    for entry in known:
        if left[entry[:3]]:
            left[entry[:3]] -= 1
        else:
            out.append(entry)
    return out


@pytest.fixture(scope="module")
def tree():
    return sweep(_sources())


def test_every_value_shown_by_qt_is_text_or_listed_with_its_reason(tree):
    shown, _ = tree
    new = unlisted(shown)

    assert new == [], (
        "A value reaches a Qt call that reads markup. Show it with src.ui.qt.plain_text "
        "(as_text, escaped in a line of the app's own tags, plain, or warn, inform, ask and "
        "critical), or, for words the app wrote itself, add it to tests/qt_text_known_values.py "
        "with its reason:\n" + "\n".join(f"{v.file}:{v.line} {v.function} {v.call}({v.text})"
                                         for v in new))


def test_no_entry_of_the_list_is_left_without_its_call(tree):
    shown, _ = tree

    assert stale(shown) == [], "These entries match no call any more: take them out."


def test_every_entry_says_why_in_words_the_list_knows():
    assert all(len(entry) == 4 for entry in KNOWN)
    assert {entry[3] for entry in KNOWN} <= {APP_OWN, *KINDS.values()}


def _names_in(text: str) -> set[str]:
    """The names and dotted names an entry's source text reads."""
    return {ast.unparse(node) for node in ast.walk(ast.parse(text, mode="eval"))
            if isinstance(node, (ast.Name, ast.Attribute))}


@pytest.mark.parametrize("file, function, name, kind", [
    ("src/ui/qt/operate_home.py", "_HomeSummary.set_summary", "lc", "AIR"),
    ("src/ui/qt/software_tab.py", "SoftwareTab._on_flash", "name", "BOARD"),
    ("src/ui/qt/software_tab.py", "SoftwareTab._on_resolved", "resolved.version", "REPLY"),
    ("src/ui/qt/crack_lab_tab.py", "CrackLabTab._refresh_tools", "parts", "TOOL"),
])
def test_text_from_outside_is_not_called_the_apps_own_words(file, function, name, kind):
    kinds = {entry[3] for entry in KNOWN
             if entry[:2] == (file, function) and name in _names_in(entry[2])}

    assert kinds == {KINDS[kind]}


def test_a_port_is_text_from_a_board_wherever_it_is_shown():
    kinds = {entry[3] for entry in KNOWN if "port" in _names_in(entry[2])}

    assert KINDS["BOARD"] in kinds
    assert kinds <= {KINDS["BOARD"], KINDS["ERROR"], KINDS["TYPED"]}


# The files a launch reaches. None of them lets a value through by the list.

#: The files of the packaging that name a module to start.
PACKAGING = ("pyproject.toml", "build.py")


def _modules(sources: dict[str, str]) -> dict[str, str]:
    """Each module of *sources* by its dotted name, to its file."""
    named = {}
    for rel in sources:
        parts = rel.removesuffix(".py").split("/")
        named[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = rel
    return named


def _module_named(text: str, modules: dict[str, str]) -> str | None:
    """The longest module *text* begins with: ``src.ui.qt.main_window:launch_qt`` names
    ``src.ui.qt.main_window``."""
    return max((name for name in modules
                if text == name or text.startswith((name + ".", name + ":"))),
               key=len, default=None)


def _with_packages(name: str, modules: dict[str, str]) -> list[str]:
    """*name* and every package above it: importing a module runs the file of each first."""
    parts = name.split(".")
    above = (".".join(parts[:i]) for i in range(1, len(parts) + 1))
    return [module for module in above if module in modules]


def _imported(rel: str, tree: ast.Module, modules: dict[str, str]) -> list[str]:
    """Every module *tree* imports, at any place in it, or names in a string."""
    package = rel.split("/")[:-1]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found += _with_packages(alias.name, modules)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                above = package[:len(package) - node.level + 1]
                base = ".".join(above + [base] if base else above)
            found += _with_packages(base, modules)
            found += [f"{base}.{alias.name}" for alias in node.names
                      if f"{base}.{alias.name}" in modules]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found += _with_packages(_module_named(node.value, modules) or "", modules)
    return found


def _path_built(node: ast.AST) -> str | None:
    """A file named as ``root / "src" / "app.py"``: its path from the root."""
    pieces = []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        if not (isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)):
            return None
        pieces.insert(0, node.right.value)
        node = node.left
    return "/".join(pieces) if pieces and pieces[-1].endswith(".py") else None


def _runs_on_its_own(tree: ast.Module) -> bool:
    return any(isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)
               for node in tree.body)


def entry_points(sources: dict[str, str], packaging: dict[str, str]) -> dict[str, str]:
    """Each module a launch starts, with what names it: a script of ``pyproject.toml``, a module
    or a file ``build.py`` names (its entry and its hidden imports), and a module of *sources*
    that runs when it is started on its own."""
    modules = _modules(sources)
    found: dict[str, str] = {}
    project = tomllib.loads(packaging["pyproject.toml"]).get("project", {})
    for table in ("scripts", "gui-scripts"):
        for script, target in project.get(table, {}).items():
            named = _module_named(target, modules)
            if named:
                found.setdefault(named, f"pyproject.toml [project.{table}] {script}")
    for node in ast.walk(ast.parse(packaging["build.py"])):
        path = _path_built(node)
        named = (_module_named(path.removesuffix(".py").replace("/", "."), modules) if path
                 else isinstance(node, ast.Constant) and isinstance(node.value, str)
                 and _module_named(node.value, modules))
        if named:
            found.setdefault(named, f"build.py:{node.lineno} {ast.unparse(node)}")
    for name, rel in modules.items():
        if _runs_on_its_own(ast.parse(sources[rel])):
            found.setdefault(name, f"{rel} runs when started on its own")
    return found


def reached(sources: dict[str, str], packaging: dict[str, str]) -> dict[str, list[str]]:
    """Each file a launch reaches, with the shortest way there: what names the entry point,
    then each module on the way."""
    modules = _modules(sources)
    ways: dict[str, list[str]] = {}
    todo = deque((name, [why]) for name, why in entry_points(sources, packaging).items())
    while todo:
        name, way = todo.popleft()
        if name in ways:
            continue
        ways[name] = way + [name]
        rel = modules[name]
        todo += ((next_one, ways[name]) for next_one in
                 _imported(rel, ast.parse(sources[rel]), modules) if next_one not in ways)
    return {modules[name]: way for name, way in ways.items()}


def doors(known, sources: dict[str, str], packaging: dict[str, str]) -> list[str]:
    """Each entry of *known*, whatever its reason, in a file a launch reaches, with the way."""
    ways = reached(sources, packaging)
    return [f"{entry[0]} {entry[1]}: {entry[2]}\n    reached: {' > '.join(ways[entry[0]])}"
            for entry in known if entry[0] in ways]


def _packaging() -> dict[str, str]:
    return {name: (ROOT / name).read_text(encoding="utf-8") for name in PACKAGING}


def test_no_file_a_launch_reaches_holds_an_entry_of_the_list():
    opened = doors(KNOWN, _sources(), _packaging())

    assert opened == [], (
        "A launch reaches a file that lets a value through by tests/qt_text_known_values.py. "
        "A reason in the list is no proof the text is the app's own: show each value through "
        "src.ui.qt.plain_text and take its entry out:\n" + "\n".join(opened))


def test_the_entry_points_are_read_from_the_packaging_and_the_source():
    found = entry_points(_sources(), _packaging())

    assert found["src.app"].startswith("pyproject.toml [project.")
    assert {"src.ui.launcher", "src.ui.dialogs", "src.ui.native.chooser_dialog",
            "src.ui.native.gate_dialog", "src.ui.web"} <= {
        name for name, why in found.items() if why.startswith("build.py")}
    assert {"src.core.mission_runner", "src.core.suicide_setup"} <= set(found)


# The guard itself, on made-up modules.

TAB = "src/ui/qt/some_tab.py"
HEAD = "from PyQt5.QtWidgets import QLabel, QTextEdit\nfrom src.ui.qt.plain_text import *\n"


def _found(body: str) -> list[str]:
    shown, _ = sweep({TAB: HEAD + body})
    return [f"{value.call}({value.text})" for value in shown]


def _in_a_method(*lines: str) -> str:
    """*lines* in a method that takes the name from a board first, so it passes nothing on."""
    return "def f(self, w, m, sig):\n    name = w.name\n" + "".join(f"    {s}\n" for s in lines)


@pytest.mark.parametrize("line, found", [
    ("QLabel(name)", "QLabel(name)"),
    ("QLabel(text=name)", "QLabel(name)"),
    ("w.setToolTip(name)", "setToolTip(name)"),
    ("w.setHtml(name)", "setHtml(name)"),
    ("self._label.setText(name)", "setText(name)"),
    ("QMessageBox.warning(self, 'Title', name)", "warning(name)"),
    ("QMessageBox(QMessageBox.Warning, 'Title', name)", "QMessageBox(name)"),
    ("QInputDialog.getText(self, 'Title', name)", "getText(name)"),
    ("QToolTip.showText(w.pos(), name)", "showText(name)"),
    ("m.setItemData(0, name, Qt.ToolTipRole)", "setItemData(name)"),
    ("sig.connect(self._label.setText)", "connect(self._label.setText)"),
    ("self._label.setText(escaped(name))", "setText(escaped(name))"),
    ("self._label.setText(f'{escaped(name)} <b>x</b>')", "setText(f'{escaped(name)} <b>x</b>')"),
    ("self._label.setText(f'<b>{escaped(name)}</b> {name}')",
     "setText(f'<b>{escaped(name)}</b> {name}')"),
    ("self._l.setText(f'<a href=\"{escaped(name)}\">x</a>')",
     "setText(f'<a href=\"{escaped(name)}\">x</a>')"),
    ("self._l.setText(f'<span style=\"color:{escaped(name)}\">x</span>')",
     "setText(f'<span style=\"color:{escaped(name)}\">x</span>')"),
    ("self._l.setText(f'<span style=color:{escaped(name)}>x</span>')",
     "setText(f'<span style=color:{escaped(name)}>x</span>')"),
    ("self._l.setText('<' + escaped(name) + '>')", "setText('<' + escaped(name) + '>')"),
    ("self._l.setText(f'<a title=\"x>\" href=\"{escaped(name)}\">x</a>')",
     "setText(f'<a title=\"x>\" href=\"{escaped(name)}\">x</a>')"),
    ("self._l.setText(f'<b>x</b><style>{escaped(name)}</style>')",
     "setText(f'<b>x</b><style>{escaped(name)}</style>')"),
])
def test_the_guard_finds_a_value_handed_to_a_call_that_reads_markup(line, found):
    assert _found(_in_a_method(line)) == [found]


def test_the_guard_finds_a_value_appended_to_a_text_edit():
    body = _in_a_method("self._out = QTextEdit()", "self._out.append(name)")

    assert _found(body) == ["append(name)"]


@pytest.mark.parametrize("lines", [
    ["QLabel('words')", "QLabel('a' + 'b' if w else 'c')"],
    ["QLabel(as_text(name))"],
    ["self._out = QTextEdit()",
     "self._out.append(f\"<span style='color:red'>[x]</span> {escaped(name)}\")"],
    ["self._out = QTextEdit()", "self._out.append('<b>' + escaped(name) + '</b>')"],
    ["self._l.setText(f'<style>b {{}}</style><b title=\"x>y\">{escaped(name)}</b>')"],
    ["plain(QLabel(name))"],
    ["self._l = plain(QLabel())", "self._l.setText(name)"],
    ["self._l.setTextFormat(Qt.PlainText)", "self._l.setText(name)"],
    ["self._l = QLineEdit()", "self._l.setText(name)"],
    ["QApplication.clipboard().setText(name)"],
    ["m.setItemData(0, name, Qt.UserRole)"],
    ["self._items.append(name)"],
    ["QLabel(self)"],
])
def test_the_guard_lets_text_through(lines):
    assert _found(_in_a_method(*lines)) == []


@pytest.mark.parametrize("body", [
    ("class A:\n    def __init__(self):\n        self._s = plain(QLabel())\n"
     "class B:\n    def __init__(self):\n        self._s = QLabel()\n"
     "    def f(self, w):\n        self._s.setText(w.name)\n"),
    ("class A:\n    def __init__(self):\n        self._s = plain(QLabel())\n"
     "    def rebuild(self):\n        self._s = QLabel()\n"
     "    def f(self, w):\n        self._s.setText(w.name)\n"),
    ("def f():\n    label = plain(QLabel())\n"
     "def g(w):\n    label.setText(w.name)\n"),
])
def test_a_label_is_plain_only_where_it_was_made_plain_and_until_it_is_made_again(body):
    assert _found(body) == ["setText(w.name)"]


def test_a_label_made_plain_stays_plain_in_the_other_methods_of_its_class():
    body = ("class A:\n    def __init__(self):\n        self._s = plain(QLabel())\n"
            "        self._t = QLabel()\n        self._t.setTextFormat(Qt.PlainText)\n"
            "    def f(self, w):\n        self._s.setText(w.name)\n"
            "        self._t.setText(w.name)\n")

    assert _found(body) == []


def test_a_function_that_shows_its_own_parameter_is_checked_at_each_call_of_it():
    primer = ("from PyQt5.QtWidgets import QLabel\n\n"
              "def chip(text):\n    label = QLabel(text)\n    label.setObjectName('chip')\n"
              "    return label\n")
    launcher = "from src.ui.qt.primer import chip\n\ndef card(dev):\n    return chip(dev.name)\n"

    shown, _ = sweep({"src/ui/qt/primer.py": primer, "src/ui/launcher.py": launcher})

    assert [(v.file, v.function, v.text) for v in shown] == [
        ("src/ui/launcher.py", "card", "dev.name")]


def test_a_call_of_a_method_that_shows_its_own_parameter_is_checked_as_a_call_of_its_widget():
    body = ("class T:\n"
            "    def __init__(self):\n        self._out = QTextEdit()\n"
            "    def _log(self, msg):\n        self._out.append(msg)\n        print(msg)\n"
            "    def g(self, w):\n        name = w.name\n"
            "        self._log(name)\n        self._log('words')\n"
            "    def h(self, sig):\n        sig.connect(self._log)\n"
            "class Other:\n"
            "    def _log(self, msg):\n        print(msg)\n"
            "    def g(self, w):\n        self._log(w.name)\n")

    shown, passing = sweep({TAB: HEAD + body})

    assert [(v.function, v.call, v.text) for v in shown] == [
        ("T.g", "T._log", "name"), ("T.h", "connect", "self._log")]
    assert [(how.function, how.position) for how in passing.values()] == [("T._log", 0)]


@pytest.mark.parametrize("call", ["chip(1, w.name)", "chip(1, text=w.name)",
                                  "primer.chip(1, w.name)"])
def test_a_function_is_checked_at_its_call_by_place_by_keyword_and_through_its_module(call):
    body = f"def chip(size, text):\n    return QLabel(text)\ndef f(w):\n    return {call}\n"
    shown, passing = sweep({TAB: HEAD + body})

    assert [(v.function, v.text) for v in shown] == [("f", "w.name")]
    assert [(how.called, how.position, how.parameter) for how in passing.values()] == [
        ("chip", 1, "text")]


def test_a_class_that_shows_a_parameter_of_its_own_is_checked_where_it_is_made():
    body = ("class Tile:\n    def __init__(self, value, label):\n"
            "        self._v = QLabel(value)\n        self._l = QLabel(label)\n"
            "def f(w):\n    return Tile(w.count, 'Devices')\n")

    assert _found(body) == ["Tile.__init__(w.count)"]


def test_a_function_that_hands_its_parameter_to_one_that_shows_it_is_checked_at_its_calls():
    body = ("class P:\n    def toast(self, text):\n        self._l = QLabel(text)\n"
            "class W:\n    def toast(self, msg):\n        self._page.toast(msg)\n"
            "    def f(self, w):\n        self.toast(w.name)\n")

    assert _found(body) == ["W.toast(w.name)"]


def test_a_static_method_that_shows_its_first_parameter_is_checked_at_its_calls():
    body = ("class H:\n    @staticmethod\n    def _heading(text):\n        return QLabel(text)\n"
            "    def f(self, w):\n        return self._heading(w.name)\n")

    assert _found(body) == ["H._heading(w.name)"]


def test_a_function_that_passes_its_text_on_and_is_never_called_shows_nothing():
    assert _found("def say(text):\n    return QLabel(text)\n") == []


def test_a_new_value_in_a_tab_is_not_let_through_by_the_list():
    added = Shown(TAB, "T.f", "name", 1, "QLabel")

    assert unlisted([added]) == [added]


def test_an_entry_taken_out_of_the_list_lets_its_value_fail(tree):
    shown, _ = tree
    entry = KNOWN[len(KNOWN) // 2]
    fewer = [e for e in KNOWN if e is not entry]

    assert [v.key for v in unlisted(shown, fewer)] == [entry[:3]]


def test_an_entry_whose_call_went_away_is_named():
    entry = (TAB, "T.f", "name", APP_OWN)

    assert stale([], [entry]) == [entry]


TABS = "src/ui/qt/gate_setup_dialog.py"
DEBT = [(TABS, "GateSetupDialog._save", "str(exc)", KINDS["ERROR"])]
PYPROJECT = '[project.scripts]\ncyber-controller = "src.app:main"\n'


def _doors_of(sources: dict[str, str], known=DEBT) -> list[str]:
    return doors(known, {TABS: "", **sources}, {"pyproject.toml": PYPROJECT, "build.py": ""})


@pytest.mark.parametrize("sources", [
    {"src/app.py": "from src.ui.qt.gate_setup_dialog import GateSetupDialog\n"
                   "GateSetupDialog().exec_()\n"},
    {"src/app.py": "from src.ui.qt import gate_setup_dialog\n"},
    {"src/app.py": "import src.ui.qt.gate_setup_dialog\n"},
    {"src/app.py": "WINDOW = 'src.ui.qt.gate_setup_dialog:GateSetupDialog'\n"},
    {"src/app.py": "WINDOW = 'src.ui.qt.gate_setup_dialog.GateSetupDialog'\n"},
    {"src/app.py": "def main():\n    from src.ui import dialogs\n",
     "src/ui/dialogs.py": "import importlib\nimportlib.import_module('src.ui.qt.chooser')\n",
     "src/ui/qt/chooser.py": "from . import gate_setup_dialog\n"},
])
def test_a_file_that_holds_an_entry_is_a_door_when_a_launch_reaches_it(sources):
    assert len(_doors_of(sources)) == 1


def test_a_door_names_its_entry_and_the_way_a_launch_reaches_it():
    found = _doors_of({"src/app.py": "def main():\n    from src.ui import dialogs\n",
                       "src/ui/dialogs.py": "from src.ui.qt.gate_setup_dialog import Dialog\n"})

    assert found == [
        "src/ui/qt/gate_setup_dialog.py GateSetupDialog._save: str(exc)\n    reached: "
        "pyproject.toml [project.scripts] cyber-controller > src.app > src.ui.dialogs > "
        "src.ui.qt.gate_setup_dialog"]


def test_an_entry_of_the_apps_own_words_is_a_door_too():
    own = [(TABS, "GateSetupDialog._refresh", "access_gate.state_line()", APP_OWN)]

    assert _doors_of({"src/app.py": "import src.ui.qt.gate_setup_dialog\n"}, own)


def test_a_file_that_holds_an_entry_and_that_no_launch_reaches_is_no_door():
    tabs = {"src/ui/qt/main_window.py": "from src.ui.qt import gate_setup_dialog\n"}

    assert _doors_of({"src/app.py": "from src.ui import dialogs\n", "src/ui/dialogs.py": "",
                      **tabs}) == []


@pytest.mark.parametrize("pyproject, build, source", [
    ('[project.gui-scripts]\ncc-gui = "src.ui.qt.gate_setup_dialog:main"\n', "", ""),
    ("", "cmd = ['--hidden-import', 'src.ui.qt.gate_setup_dialog']\n", ""),
    ("", "_ENTRY = _ROOT / 'src' / 'ui' / 'qt' / 'gate_setup_dialog.py'\n", ""),
    ("", "", "if __name__ == '__main__':\n    GateSetupDialog().exec_()\n"),
])
def test_a_file_that_holds_an_entry_is_a_door_when_the_packaging_starts_it(pyproject, build,
                                                                           source):
    found = doors(DEBT, {TABS: source}, {"pyproject.toml": pyproject, "build.py": build})

    assert len(found) == 1
