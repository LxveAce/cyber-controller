"""No log call at INFO or above hands the log a name that holds something private: a network's
name, a password, a key, a token, a command or a line sent to or read from a board, a payload, a
place. What is written at INFO goes into the log file and the recent-log buffer that a report is
made from.

Every file under src is read, but the Qt and Tk windows, which nothing starts. A call found here
that is right as it is goes into ALLOWED with why it holds nothing private. An entry that matches
no call fails too, so the list only shrinks."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEFT_OUT = ("src/ui/qt/", "src/ui/tk/")
LEVELS = {"info", "warning", "error", "exception", "critical"}
PRIVATE = {"ssid", "essid", "password", "passwd", "psk", "pwd", "token", "secret", "key",
           "command", "cmd", "pre_cmd", "command_template", "line", "payload", "raw", "lat",
           "lon", "latitude", "longitude", "bbox", "hashline"}

#: (file, the call as written with its spaces made single, why it holds nothing private)
ALLOWED = [
    ("src/core/deadman_auth.py",
     """log.warning("Dead Man's Switch auth failed: %s", line.strip())""",
     "The gate's own refusal or erase question, which gate_line read from the line's start. "
     "The firmware writes it whole, and it holds no password."),
]
#: Functions that hand on less than they are given: what goes into them is not read.
WRITES_LESS = {"first_word"}


def _named(node: ast.AST) -> str:
    """The last part of a name or an attribute, or of what a call calls."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _handed_over(call: ast.Call) -> list[ast.AST]:
    """What a log call hands the log besides its words: each argument after the format, and
    each value inside an f-string format."""
    if not call.args:
        return []
    values = list(call.args[1:])
    if isinstance(call.args[0], ast.JoinedStr):
        values += [part.value for part in call.args[0].values
                   if isinstance(part, ast.FormattedValue)]
    return values


def _names_in(node: ast.AST):
    """Each name and attribute inside *node*, but not inside a call of WRITES_LESS."""
    if isinstance(node, ast.Call) and _named(node) in WRITES_LESS:
        return
    if isinstance(node, (ast.Name, ast.Attribute)):
        yield node
    for inner in ast.iter_child_nodes(node):
        yield from _names_in(inner)


def private_calls(root: Path) -> list[tuple[str, str]]:
    """Each log call at INFO or above under *root*/src that hands over a private name, as
    (file, the call's text)."""
    found = []
    for path in sorted((root / "src").rglob("*.py")):
        file = path.relative_to(root).as_posix()
        if file.startswith(LEFT_OUT):
            continue
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in LEVELS and "log" in _named(node.func.value).lower()):
                continue
            if any(_named(inner) in PRIVATE for value in _handed_over(node)
                   for inner in _names_in(value)):
                found.append((file, " ".join(ast.get_source_segment(source, node).split())))
    return found


def unlisted_and_stale(found, allowed):
    listed = {(file, text) for file, text, _why in allowed}
    return sorted(set(found) - listed), sorted(listed - set(found))


def test_no_log_call_under_src_hands_over_a_private_name_but_the_listed_ones():
    unlisted, stale = unlisted_and_stale(private_calls(ROOT), ALLOWED)
    assert unlisted == [], "a log call hands over a private name; write less, or list it with why"
    assert stale == [], "a listed call is no longer there; take it off the list"


def test_every_listed_call_says_why():
    assert all(why.strip() for _file, _text, why in ALLOWED)


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, source in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp_path


def test_a_name_after_the_format_and_a_value_in_an_f_string_are_found(tmp_path):
    root = _tree(tmp_path, {"src/core/sends.py": (
        "import logging\n"
        "log = logging.getLogger(__name__)\n"
        "def send(port, ssid, cmd, target):\n"
        '    log.info("x %s", ssid)\n'
        '    log.warning(f"{cmd}")\n'
        '    log.error("to %s: %s", port, target.ssid)\n'
        '    log.critical("%s", cmd.strip())\n'
        '    log.info("sent to %s", port)\n'
        '    log.info("sent: %s", first_word(cmd))\n'
        '    log.debug("%s", cmd)\n'
        '    print("%s", ssid)\n'
    )})

    assert [text for _file, text in private_calls(root)] == [
        'log.info("x %s", ssid)',
        'log.warning(f"{cmd}")',
        'log.error("to %s: %s", port, target.ssid)',
        'log.critical("%s", cmd.strip())',
    ]


def test_the_qt_and_tk_windows_are_not_read(tmp_path):
    line = 'import logging\nlogging.getLogger("x").info("%s", ssid)\n'
    root = _tree(tmp_path, {"src/ui/qt/tab.py": line, "src/ui/tk/tab.py": line,
                            "src/ui/web/page.py": line})

    assert private_calls(root) == [
        ("src/ui/web/page.py", 'logging.getLogger("x").info("%s", ssid)')]


def test_a_listed_call_that_is_no_longer_there_is_stale():
    found = [("src/a.py", 'log.info("%s", ssid)')]
    allowed = [("src/a.py", 'log.info("%s", ssid)', "why"),
               ("src/b.py", 'log.info("%s", cmd)', "why")]

    assert unlisted_and_stale(found, allowed) == ([], [("src/b.py", 'log.info("%s", cmd)')])
