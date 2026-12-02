"""No log call at DEBUG or above hands the log a name that holds something private: a network's
name, a password, a key, a token, a command or a line sent to or read from a board, a payload, a
place, a device's address, a URL, a path, a host or a user. What is written at INFO goes into the
log file and the recent-log buffer that a report is made from.

Every file under src is read, but the Qt and Tk windows, which nothing starts. A call is a log
call when it calls debug, info, warning, warn, error, exception or critical on a
logger; log on a logger
with any level; or a helper of the app's own that hands a level it was given on
to a logger's log. Every argument of such a call is read, the format among them, and every
keyword's value. A name, an attribute and a key read with ["..."] or .get("...") are looked at.

What a reader of calls cannot see: a message put together before the call and handed over
under a name. One case of it is checked: a plain name handed to a log call that the same
function set from a value with a private name in it. A message built in another function, or
handed through a value that is not a plain name, is not seen.

A call found here that is right as it is goes into ALLOWED with why. An entry that matches no
call fails too, so the list only shrinks."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEFT_OUT = ("src/ui/qt/", "src/ui/tk/")
LEVELS = {"debug", "info", "warning", "warn", "error", "exception", "critical"}
PRIVATE = {"ssid", "essid", "password", "passwd", "psk", "pwd", "token", "secret", "key",
           "command", "cmd", "pre_cmd", "command_template", "line", "payload", "raw", "lat",
           "lon", "latitude", "longitude", "bbox", "hashline", "mac", "bssid", "target_key",
           "url", "addr", "address", "path", "user", "username", "host"}

OWN_FILE = ("A file of the app's own. The home folder in its path holds the person's user "
            "name, which a report takes out (diagnostics.redact).")
OWN_SERVER = ("An address of this computer's own server, as the person or the launch chose "
              "it, not another device's. The sign-in token is never in it.")

#: (file, the call as written with its spaces made single, why it is right as it is)
ALLOWED = [
    ("src/core/deadman_auth.py",
     """log.warning("Dead Man's Switch auth failed: %s", line.strip())""",
     "The gate's own refusal or erase question, which gate_line read from the line's start. "
     "The firmware writes it whole, and it holds no password."),
    ('src/app.py',
     'log.info("Web remote bind configuration: host %s, port %s; the usable URL is logged '
     'when " "the server reports serving.", host, port)',
     OWN_SERVER),
    ('src/app.py',
     'log.info("Web remote serving at %s", url)',
     OWN_SERVER),
    ('src/app.py',
     'log.warning("Browser did not open (%s); open %s yourself.", exc, ready.url)',
     OWN_SERVER),
    ('src/core/cross_comm.py',
     'log.warning("AutoRouter: rejecting {mac} target with malformed MAC %r", mac)',
     "A value that failed the MAC shape, written with %r so no control code gets through. "
     "It may be an NFC tag's id or a frequency. A person who set the rule needs to see "
     "what it could not use."),
    ('src/core/cross_comm.py',
     'log.warning("AutoRouter: rule %r did not fire for %s: %s", rule.name, target_key, '
     'refusal)',
     "Names the target a rule did not fire for: for a Wi-Fi target its MAC, which a report "
     "takes out (diagnostics.redact). A person who set the rule needs to see which one."),
    ('src/core/cross_comm.py',
     'log.debug("AutoRouter: rule %r matched target %s -> %s", rule.name, target_key, '
     'without_secrets(cmd)[0])',
     "The target key names the match for a person debugging a rule. It can hold a device "
     "identifier; the command beside it is cut at its first known secret."),
    ('src/core/macro_recorder.py',
     'log.info("Macro deleted: %s", path)',
     OWN_FILE),
    ('src/core/macro_recorder.py',
     'log.info("Macro saved: %s -> %s", macro.name, path)',
     OWN_FILE),
    ('src/core/macro_recorder.py',
     'log.info("Secured macro deleted: %s", path)',
     OWN_FILE),
    ('src/security/audit_trail.py',
     'log.exception("Audit persistence init failed for %s; continuing in-memory only", '
     'path)',
     OWN_FILE),
    ('src/security/audit_trail.py',
     'log.warning("A torn last line of %s was taken off: %d bytes", path.name, len(data) - '
     'len(mended))',
     "The name of a file of the activity log, with no folder, and how many bytes were taken "
     "off. No text of the line."),
    ('src/security/audit_trail.py',
     'log.warning("%d NUL bytes after the last record of %s were taken off", len(body) - cut '
     '- len(last), path.name)',
     "How many NUL bytes were taken off, and the name of a file of the activity log with no "
     "folder. No text of the record."),
    ('src/security/audit_trail.py',
     'log.warning("A torn last line of %s was not mended: the file is in use, and the lock " '
     '"other processes share could not be taken. The line is kept.", path.name)',
     "The name of a file of the activity log, with no folder. No text of the line."),
    ('src/security/audit_trail.py',
     'log.warning("The last record of %s could not be read", path)',
     OWN_FILE),
    ('src/security/audit_trail.py',
     'log.debug("The count of records not written is in %s", path)',
     "The path is the configured activity-log file with .unwritten appended. It names the "
     "count that could not be read, and may include the home folder in DEBUG."),
    ('src/security/encrypted_storage.py',
     'log.info("Secure storage loaded: %s", path)',
     OWN_FILE),
    ('src/security/encrypted_storage.py',
     'log.info("Secure storage saved: %s", path)',
     OWN_FILE),
    ('src/security/physical_key.py',
     'log.error("secure delete: %s changed while it was being opened, left untouched", '
     'path)',
     OWN_FILE),
    ('src/security/physical_key.py',
     'log.error("secure delete: %s is not a plain file with a single name, left '
     'untouched", path)',
     OWN_FILE),
    ('src/security/win_acl.py',
     'log.warning("win_acl: could not resolve current-user SID — %s is left on its '
     'INHERITED ACL " "(may be readable by other local accounts)", path)',
     OWN_FILE),
    ('src/security/win_acl.py',
     'log.warning("win_acl: icacls failed to launch for %s: %s — file left on its '
     'INHERITED ACL " "(may be readable by other local accounts)", path, exc)',
     OWN_FILE),
    ('src/security/win_acl.py',
     'log.warning("win_acl: icacls rc=%s for %s: %s — file left on its INHERITED ACL " '
     '"(may be readable by other local accounts)", proc.returncode, path, '
     'proc.stderr.strip())',
     OWN_FILE),
    ('src/ui/web/app.py',
     'log.error( "Refusing to bind the web remote to %s (non-local). The web UI controls '
     '" "attack hardware — only expose it deliberately. Set CC_WEB_ALLOW_LAN=1 to " "opt '
     'in, and provide TLS via CC_WEB_CERT/CC_WEB_KEY.", host, )',
     OWN_SERVER),
    ('src/ui/web/app.py',
     'log.error( "Refusing to serve the web remote to %s on the Werkzeug DEV server. It '
     'is not " "hardened for hostile exposure (single-process, weak request parsing), and '
     'the web UI " "drives attack hardware. Put a hardened TLS-terminating reverse proxy '
     'in front (and " "keep the bind on localhost), or set CC_WEB_ALLOW_DEV_SERVER=1 to '
     'accept the risk on a " "trusted/isolated LAN.", host, )',
     OWN_SERVER),
    ('src/ui/web/app.py',
     'log.info("Starting web UI on %s (bind %s, origins=%s)", url, host, '
     '_compute_allowed_origins(host, server.server_port))',
     OWN_SERVER),
    ('src/ui/web/app.py',
     'log.warning("Binding to %s WITHOUT TLS — credentials/serial output are in '
     'cleartext.", host)',
     OWN_SERVER),
    ('src/ui/web/app.py',
     'log.debug("WebSocket client authenticated as %s", session.get("user"))',
     "The value is the verified account name, or cc-desktop after local bootstrap. "
     "It is not the password or session token."),
]
#: Functions that hand on less than they are given: what goes into them is not read.
WRITES_LESS = {"first_word", "without_secrets"}


def _named(node: ast.AST) -> str:
    """The last part of a name or an attribute, or of what a call calls."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _key(node: ast.AST) -> str:
    """The key a value is read by, in ``x["user"]`` or ``x.get("user")``."""
    if isinstance(node, ast.Subscript):
        index = node.slice
    elif isinstance(node, ast.Call) and _named(node) == "get" and node.args:
        index = node.args[0]
    else:
        return ""
    return index.value if isinstance(index, ast.Constant) and isinstance(index.value, str) else ""


def _parts(node: ast.AST):
    """Each name, attribute and key read inside *node*, but not inside a call of WRITES_LESS."""
    if isinstance(node, ast.Call) and _named(node) in WRITES_LESS:
        return
    if isinstance(node, (ast.Name, ast.Attribute)):
        yield _named(node)
    if _key(node):
        yield _key(node)
    for inner in ast.iter_child_nodes(node):
        yield from _parts(inner)


def _on_a_logger(call: ast.Call, method: set[str]) -> bool:
    return (isinstance(call.func, ast.Attribute) and call.func.attr in method
            and "log" in _named(call.func.value).lower())


def _wrappers(trees) -> set[str]:
    """The functions that hand a level they were given on to a logger's log."""
    found = set()
    for tree in trees:
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            given = {a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)}
            if any(isinstance(call, ast.Call) and _on_a_logger(call, {"log"}) and call.args
                   and isinstance(call.args[0], ast.Name) and call.args[0].id in given
                   for call in ast.walk(fn)):
                found.add(fn.name)
    return found


def _handed_over(call: ast.Call, wrappers: set[str]) -> list[ast.AST]:
    """What a log call at DEBUG or above hands the log: every argument, the format among them,
    and every keyword's value. Any other call hands over nothing."""
    values = [*call.args, *(keyword.value for keyword in call.keywords)]
    if _on_a_logger(call, LEVELS):
        return values
    if _on_a_logger(call, {"log"}) or _named(call) in wrappers:
        return values[1:] if call.args else []
    return []


def _a_message(value: ast.AST) -> bool:
    """Whether *value* puts text together: an f-string, a ``%`` or a ``+``, or ``.format``."""
    return (isinstance(value, ast.JoinedStr)
            or (isinstance(value, ast.BinOp) and isinstance(value.op, (ast.Mod, ast.Add)))
            or (isinstance(value, ast.Call) and _named(value) == "format"))


def _built_from_private(fn: ast.AST) -> set[str]:
    """The names that *fn* sets to a message put together from a private name."""
    built = set()
    for node in ast.walk(fn):
        if (isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))
                and node.value is not None and _a_message(node.value)):
            if any(part in PRIVATE for part in _parts(node.value)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                built |= {target.id for target in targets if isinstance(target, ast.Name)}
    return built


def _calls(node: ast.AST, built: set[str]):
    """Each call under *node*, with the names its function built from a private name."""
    for inner in ast.iter_child_nodes(node):
        if isinstance(inner, ast.Call):
            yield inner, built
        within = (_built_from_private(inner)
                  if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)) else built)
        yield from _calls(inner, within)


def private_calls(root: Path) -> list[tuple[str, str]]:
    """Each log call at INFO or above under *root*/src that hands over a private name, as
    (file, the call's text)."""
    read = []
    for path in sorted((root / "src").rglob("*.py")):
        file = path.relative_to(root).as_posix()
        if not file.startswith(LEFT_OUT):
            source = path.read_text(encoding="utf-8")
            read.append((file, source, ast.parse(source)))
    wrappers = _wrappers(tree for _file, _source, tree in read)
    found = []
    for file, source, tree in read:
        for call, built in _calls(tree, set()):
            values = _handed_over(call, wrappers)
            if (any(part in PRIVATE for value in values for part in _parts(value))
                    or any(isinstance(value, ast.Name) and value.id in built
                           for value in values)):
                found.append((file, " ".join(ast.get_source_segment(source, call).split())))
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
        'log.debug("%s", cmd)',
    ]


def _found(tmp_path: Path, body: str) -> list[str]:
    root = _tree(tmp_path, {"src/core/sends.py": (
        "import logging\n"
        "log = logging.getLogger(__name__)\n"
        "def _safe_log(level, message, *args):\n"
        "    log.log(level, message, *args)\n"
        "def send(self, port, ssid, cmd, session, row, target_key, mac):\n" + body)})
    return [text for _file, text in private_calls(root)]


def test_a_call_of_log_with_its_level_and_of_a_helper_that_forwards_one_is_found(tmp_path):
    assert _found(tmp_path, (
        '    log.log(logging.INFO, "%s", ssid)\n'
        '    log.log(level, "%s", cmd)\n'
        '    self._safe_log(logging.WARNING, "%s", cmd)\n'
        '    _safe_log(logging.ERROR, "%s", ssid)\n'
        '    log.warn("%s", ssid)\n'
        '    log.log(logging.DEBUG, "%s", ssid)\n'
        '    self._safe_log(logging.DEBUG, "%s", cmd)\n'
        '    log.log(logging.INFO, "%s", port)\n'
    )) == [
        'log.log(logging.INFO, "%s", ssid)',
        'log.log(level, "%s", cmd)',
        'self._safe_log(logging.WARNING, "%s", cmd)',
        '_safe_log(logging.ERROR, "%s", ssid)',
        'log.warn("%s", ssid)',
        'log.log(logging.DEBUG, "%s", ssid)',
        'self._safe_log(logging.DEBUG, "%s", cmd)',
    ]


def test_debug_calls_check_commands_and_accept_the_command_secret_cleaner(tmp_path):
    assert _found(tmp_path, (
        '    log.debug("%s", cmd)\n'
        '    log.log(logging.DEBUG, "%s", line)\n'
        '    self._safe_log(logging.DEBUG, "%s", command)\n'
        '    log.debug("%s", without_secrets(command)[0])\n'
    )) == [
        'log.debug("%s", cmd)',
        'log.log(logging.DEBUG, "%s", line)',
        'self._safe_log(logging.DEBUG, "%s", command)',
    ]


def test_a_value_put_into_the_format_in_the_call_or_handed_as_a_keyword_is_found(tmp_path):
    assert _found(tmp_path, (
        '    log.info("x %s" % ssid)\n'
        '    log.info("x " + cmd)\n'
        '    log.info("{}".format(ssid))\n'
        '    log.info("x", extra={"ssid": ssid})\n'
        '    log.info("x %s" % port)\n'
    )) == [
        'log.info("x %s" % ssid)',
        'log.info("x " + cmd)',
        'log.info("{}".format(ssid))',
        'log.info("x", extra={"ssid": ssid})',
    ]


def test_a_place_a_device_or_a_user_is_found_by_its_name_or_its_key(tmp_path):
    assert _found(tmp_path, (
        '    log.info("%s", target_key)\n'
        '    log.warning("%r", mac)\n'
        '    log.info("%s", session.get("user"))\n'
        '    log.info("%s", row["bssid"])\n'
        '    log.info("%s", session.get("csrf_ok"))\n'
    )) == [
        'log.info("%s", target_key)',
        'log.warning("%r", mac)',
        'log.info("%s", session.get("user"))',
        'log.info("%s", row["bssid"])',
    ]


def test_a_message_the_same_function_built_from_a_private_name_is_found(tmp_path):
    assert _found(tmp_path, (
        '    joined = f"joined {ssid}"\n'
        '    log.info(joined)\n'
        '    opened = f"opened {port}"\n'
        '    log.info(opened)\n'
        '    log.debug(joined)\n'
    )) == ['log.info(joined)', 'log.debug(joined)']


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
