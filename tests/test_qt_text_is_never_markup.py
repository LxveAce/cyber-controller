"""Every value handed to a Qt call that reads markup is shown as text, or is listed with its reason.

A QLabel, a QMessageBox, ``QTextEdit.append`` and a tooltip read their text as HTML when Qt
guesses it is HTML, and HTML makes Qt load the files it names. ``src.ui.qt.plain_text`` is the
one way to show text the app did not write. This reads every module under ``src/`` that imports
PyQt5 or calls a widget's method, finds each call that reads markup, and lets a value through
only when it is

- a literal, or a line built from literals,
- ``as_text(...)``,
- a line that starts with the app's own tag and in which every value is ``escaped(...)``,
- handed to a label made plain in the same file (``plain(...)`` or
  ``setTextFormat(Qt.PlainText)``),
- or an entry of ``tests/qt_text_known_values.py``, which says why.

No file a launch reaches holds an entry, whatever reason the entry gives: the reasons are a
guide for whoever mends a call, and are not what keeps text from outside off a window a person
can open. The files are found by following every import and every module named in a string,
from each module the packaging or the source starts.

The list can only shrink: an entry that matches no call fails too. A method named in
``WRAPPERS`` passes its text on, so each call of it, and each signal it is connected to, is
checked as a call of the widget it feeds. A method whose body is one such call of its own
argument fails until it is named.

What this cannot see, and is left to whoever reads a change: a value that reaches the call by
``getattr``, by a widget built in another file and set there, by a ``setTextFormat`` that runs
after the text was set, by an ``append`` on a receiver whose type it cannot tell, by a method
connected to a signal through ``functools.partial`` or a lambda, or by a method that passes
text on in more than one statement and is not named.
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

#: Methods that only pass their text on to a call that reads markup: (file, Class.method) ->
#: the position of the text among the arguments after ``self``.
WRAPPERS = {
    ("src/ui/qt/flash_tab.py", "FlashTab._log"): 0,
    ("src/ui/qt/software_tab.py", "SoftwareTab._log"): 0,
    ("src/ui/qt/operate_tab.py", "OperateTab._append_log"): 0,
    ("src/ui/qt/page_layout.py", "PageLayout.set_status"): 1,
    ("src/ui/qt/page_layout.py", "PageLayout.toast"): 0,
    ("src/ui/qt/main_window.py", "CyberControllerWindow.toast"): 0,
    ("src/ui/qt/broadcast_tab.py", "BroadcastBar._set_status"): 0,
}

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


def _is_escaped_line(node: ast.AST) -> bool:
    """A line that starts with the app's own tag and whose every value is ``escaped(...)``."""
    first, *rest = _parts(node)
    return (isinstance(first, ast.Constant) and str(first.value).startswith("<")
            and all(isinstance(part, ast.Constant) or _called(part, "escaped") for part in rest))


def _is_text(node: ast.AST) -> bool:
    return _is_literal(node) or _called(node, "as_text") or _is_escaped_line(node)


class _Module:
    """What one module tells of its own widgets: their Qt class, and which labels are plain."""

    def __init__(self, tree: ast.Module):
        self.classes = {node.name: _name(base) for node in ast.walk(tree)
                        if isinstance(node, ast.ClassDef)
                        for base in node.bases if _name(base) in QT_CLASSES}
        self.types: dict[str, str] = {}
        self.plain: set[str] = set()
        self.plain_made: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and _called(node, "plain"):
                self.plain_made.add(id(node.args[0]))
                self.plain.update(filter(None, [_target(node.args[0])]))
            if (isinstance(node, ast.Call) and node.args and _called(node, "setTextFormat")
                    and isinstance(node.func, ast.Attribute)
                    and _name(node.args[0]) == "PlainText"):
                self.plain.update(filter(None, [_target(node.func.value)]))
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if _called(value, "plain") and value.args:
                    self.plain.update(filter(None, map(_target, targets)))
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


class _Walk(ast.NodeVisitor):
    """Walks one module, with the class and function around each call."""

    def __init__(self, rel: str, tree: ast.Module, wrappers: dict, params: dict,
                 methods: dict):
        self.rel, self.module, self.wrappers = rel, _Module(tree), wrappers
        self.params, self.methods = params, methods
        self.stack: list[ast.AST] = []
        self.shown: list[Shown] = []
        self.forwarders: list[str] = []

    def qualname(self) -> str:
        return ".".join(node.name for node in self.stack) or "<module>"

    def _scoped(self, node):
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scoped

    def _wrapped(self, receiver: ast.AST, name: str):
        """The named methods a call of *name* on *receiver* can be, with their text's place.
        ``self._log`` in a class with a ``_log`` of its own is that one, and not named."""
        here = next((n.name for n in reversed(self.stack) if isinstance(n, ast.ClassDef)), None)
        for (_file, method), position in self.wrappers.items():
            cls, _, short = method.rpartition(".")
            own = (_name(receiver) == "self" and here not in (None, cls)
                   and short in self.methods.get(here, ()))
            if short == name and not own:
                yield method, position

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
        if not isinstance(func, ast.Attribute):
            return []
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
            if ((_target(receiver) or "") in self.module.plain
                    or (name == "append" and kind not in RICH_APPEND)
                    or (name == "setText" and kind in PLAIN_SET_TEXT)):
                return []
            return [(args[0], name)]
        found = {}
        for method, position in self._wrapped(receiver, name):
            names = self.params.get(method, [])
            texts = (args[position:position + 1] or
                     [kw.value for kw in call.keywords
                      if position < len(names) and kw.arg == names[position]])
            found.update({id(text): (text, method) for text in texts})
        return list(found.values())

    def visit_Call(self, node: ast.Call) -> None:
        function = self.stack[-1] if self.stack else None
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = None
        params = {a.arg for a in function.args.args[1:]} if function else set()
        for text, call in self.texts(node):
            if _is_text(text):
                continue
            forwarded = isinstance(text, ast.Name) and text.id in params
            if forwarded and (self.rel, self.qualname()) in self.wrappers:
                continue
            if forwarded and _only_statement(function) is node:
                self.forwarders.append(f"{self.rel}:{node.lineno} {self.qualname()}")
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
        if not isinstance(slot, ast.Attribute):
            return
        stand_in = ast.Call(func=slot, args=[ast.Name("_")] * 3, keywords=[])
        if any(not _is_text(text) for text, _call in self.texts(stand_in)):
            self.shown.append(Shown(self.rel, self.qualname(), ast.unparse(slot),
                                    slot.lineno, "connect"))


def _only_statement(function) -> ast.AST | None:
    """The call that is the whole body of *function*, after its docstring, or None."""
    if function is None:
        return None
    body = function.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if len(body) == 1 and isinstance(body[0], (ast.Expr, ast.Return)):
        return body[0].value
    return None


def sweep(sources: dict[str, str], wrappers: dict = WRAPPERS) -> tuple[list[Shown], list[str]]:
    """Every value in *sources* (path -> source) handed to a call that reads markup and not
    shown as text, and every method that passes its argument on to one and is not named.

    Every module is read, also one that does not import PyQt5: it can still call a named
    method of a widget it was handed."""
    trees = {rel: ast.parse(text) for rel, text in sorted(sources.items())}
    params, methods = {}, {}
    for rel, tree in trees.items():
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            for node in cls.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods.setdefault(cls.name, set()).add(node.name)
                    if (rel, f"{cls.name}.{node.name}") in wrappers:
                        params[f"{cls.name}.{node.name}"] = [a.arg for a in node.args.args[1:]]
    shown, forwarders = [], []
    for rel, tree in trees.items():
        walk = _Walk(rel, tree, wrappers, params, methods)
        walk.visit(tree)
        shown += walk.shown
        forwarders += walk.forwarders
    return shown, forwarders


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


def test_every_method_that_only_passes_text_on_is_named(tree):
    _, forwarders = tree

    assert forwarders == [], (
        "A method passes its argument on to a Qt call that reads markup. Name it in WRAPPERS, "
        "so that its callers are checked:\n" + "\n".join(forwarders))


def test_every_entry_says_why_in_words_the_list_knows():
    assert all(len(entry) == 4 for entry in KNOWN)
    assert {entry[3] for entry in KNOWN} <= {APP_OWN, *KINDS.values()}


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


def _found(body: str, wrappers=None) -> list[str]:
    shown, forwarders = sweep({TAB: HEAD + body}, {} if wrappers is None else wrappers)
    return [f"{value.call}({value.text})" for value in shown] + forwarders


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


def test_a_call_of_a_named_method_is_checked_as_a_call_of_its_widget():
    body = ("class T:\n"
            "    def _log(self, msg):\n        self._out.append(msg)\n        print(msg)\n"
            "    def g(self, name):\n        self._log(name)\n        self._log('words')\n"
            "    def h(self, sig):\n        sig.connect(self._log)\n"
            "class Other:\n"
            "    def _log(self, msg):\n        print(msg)\n"
            "    def g(self, name):\n        self._log(name)\n")
    shown, _ = sweep({TAB: HEAD + body}, {(TAB, "T._log"): 0})

    assert [(v.function, v.call, v.text) for v in shown] == [
        ("T.g", "T._log", "name"), ("T.h", "connect", "self._log")]


def test_a_method_that_only_passes_its_text_on_has_to_be_named():
    body = "class T:\n    def say(self, text):\n        self._label.setText(text)\n"

    assert _found(body) == [f"{TAB}:5 T.say"]
    assert _found(body, {(TAB, "T.say"): 0}) == []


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
