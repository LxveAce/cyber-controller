"""Every place that can put bytes on a board's serial port is known.

A board waiting at a Dead Man's Switch prompt can count any line as a wrong password, so one
write that skips ``DeviceManager.send_text`` is enough to cost a board an attempt. This test walks
``src/`` for every use of a serial writer and fails on any that is not in the serial layer, not a
file or pipe, and not listed below with its reason. A new write site has to be argued for here.

It reads names, so it has one blind spot: a serial connection held in a variable named like one of
the file handles in ``NOT_A_BOARD`` would pass. The writers only a serial connection has are
caught whatever the variable is called.
"""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

WRITERS = {"write", "write_receipt", "write_bytes", "write_bytes_receipt",
           "write_bound_bytes_receipt", "send_interrupt", "send_interrupt_receipt"}
SERIAL_ONLY = WRITERS - {"write", "write_bytes"}

# The serial layer: the connection itself, the manager that admits every write, and the drivers
# the manager calls once a write is admitted.
LAYER = {"core/serial_handler.py", "core/device_manager.py", "core/drivers/__init__.py"}

# What the tree calls its files, pipes, archives and paths today.
NOT_A_BOARD = {"f", "fh", "fout", "out", "os", "tmp", "stream", "self.out", "proc.stdin"}

# The Qt tab window. No launch path imports it (proven below), so its direct writes cannot run.
# It is the reference for features still to be brought into the workspace, and goes when they are.
QT_WINDOW = {"ui/qt/device_tab.py", "ui/qt/macro_tab.py", "ui/qt/main_window.py",
             "ui/qt/operate_tab.py", "ui/qt/targets_tab.py", "ui/qt/wardrive_tab.py"}

# Built for a Meshtastic unit that is not wired in. Its one way in is
# SerialConnection.prepare_mesh_session, and nothing in src calls that (proven below). Whoever
# does has to get its writes admitted by the device manager first: a prepared connection starts
# writing by itself as soon as it opens.
NOT_WIRED_IN = {"core/meshtastic_owner.py"}
MESH_OWNER_NAMES = {"prepare_mesh_session", "MeshConnectionSession", "MeshWireOwner",
                    "OrderedSerialBinding"}

ALLOWED = {
    ("core/handshake.py", "_probe_write_completed"):
        "the probe's one write of one line. probe_device hands it to the caller's admitted() "
        "wrapper, which is DeviceManager.identify checking the port under its write lock",
    ("core/handshake.py", "_probe_meshtastic_stream"):
        "the stream probe's one frame, handed to the same admitted() wrapper",
    ("core/node_link.py", "NodeLink._send_sealed"):
        "a NodeLink is itself a connection. The manager admits a send to it against its "
        "gateway's port before calling its write, which lands here",
    ("core/host_shell.py", "HostShellSession.send_line"):
        "the host shell's own write(), to a local process's stdin",
    ("ui/web/app.py", "create_app.on_host_shell_input"):
        "a host shell session, a local process",
    ("app.py", "main"):
        "an empty write to stdout or stderr to find out whether the stream works",
    ("core/recon/service.py", "ReconService._on_output"):
        "a scan's output file on disk",
    ("core/recon/builtin_scan.py", "_http"):
        "an HTTP request to a TCP connection the built-in scanner opened to a scan target. An "
        "asyncio stream to the network, never a serial port",
    ("core/log_files.py", "KeptLogHandler._put"):
        "a line of the app's own log, to its log file on disk",
    # An allowance of four names one call (receiver and writer) and no other write there.
    ("core/action_resolver.py", "_write_lines", "dm", "send_interrupt"):
        "DeviceManager.send_interrupt, the manager's own press of Ctrl+C in a run, which admits "
        "it as send_text admits a line",
}


def _sites():
    """(file, enclosing function, receiver, writer) for every use of a writer name in src."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        scope: list[str] = []

        class Visitor(ast.NodeVisitor):
            def _scoped(self, node):
                scope.append(node.name)
                self.generic_visit(node)
                scope.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

            def visit_Attribute(self, node):
                if node.attr in WRITERS:
                    found.append((rel, ".".join(scope), ast.unparse(node.value), node.attr))
                self.generic_visit(node)

            def visit_Call(self, node):
                # getattr(conn, "write_bytes", None) reaches a writer without naming it as one.
                if (isinstance(node.func, ast.Name) and node.func.id == "getattr"
                        and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                        and node.args[1].value in WRITERS):
                    found.append((rel, ".".join(scope), ast.unparse(node.args[0]),
                                  node.args[1].value))
                self.generic_visit(node)

        Visitor().visit(ast.parse(path.read_text(encoding="utf-8")))
    return found


def _unexplained(sites):
    out = []
    for rel, function, receiver, writer in sites:
        if rel in LAYER or rel in QT_WINDOW or rel in NOT_WIRED_IN:
            continue
        if writer not in SERIAL_ONLY and receiver in NOT_A_BOARD:
            continue
        if (rel, function, receiver, writer) in ALLOWED:
            continue
        # A function nested in an allowed one (a closure that performs the write) is the same site.
        if any((rel, function[:end]) in ALLOWED
               for end in [len(function)] + [i for i, c in enumerate(function) if c == "."]):
            continue
        out.append(f"{rel}  [{function or '<module>'}]  {receiver}.{writer}")
    return out


def test_no_write_to_a_board_bypasses_the_device_manager():
    unexplained = _unexplained(_sites())
    assert not unexplained, (
        "these can write to a board's serial port without DeviceManager.send_text deciding. "
        "Route them through it with an Origin, or add them to ALLOWED with the reason:\n  "
        + "\n  ".join(unexplained))


def test_the_inventory_fails_on_a_write_added_outside_the_list():
    tree_sites = _sites()
    for added in (("core/cross_comm_hub.py", "CrossCommHub.send_to_port", "conn", "write"),
                  ("core/new_feature.py", "poll", "self._conn", "write"),
                  ("core/new_feature.py", "", "link", "write_bytes"),
                  ("core/flock.py", "FlockSession.checkpoint", "f", "write_receipt"),
                  ("ui/web/app.py", "create_app.api_command", "conn", "send_interrupt")):
        flagged = _unexplained(tree_sites + [added])
        assert len(flagged) == 1 and added[0] in flagged[0], added


def test_every_allowance_still_names_a_real_site():
    calls = set(_sites())
    sites = {(rel, function) for rel, function, _receiver, _writer in calls}
    files = {rel for rel, _function in sites}
    stale = [key for key in ALLOWED if key not in calls and not any(
        rel == key[0] and (function == key[1] or function.startswith(key[1] + "."))
        for rel, function in sites if len(key) == 2)]
    assert not stale, f"ALLOWED lists a site that no longer writes: {stale}"
    assert (QT_WINDOW | NOT_WIRED_IN) <= files, "a file allowance no longer has a write in it"


# ── the two file allowances rest on those files being unreachable ─────

def _module_of(path: Path) -> str:
    parts = ("src", *path.relative_to(SRC).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _imports():
    """module -> the src modules it imports, anywhere in its body."""
    modules = {_module_of(path): path for path in SRC.rglob("*.py")}
    graph: dict[str, set[str]] = {name: set() for name in modules}

    def known(name: str):
        return [name] if name in modules else []

    for name, path in modules.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    graph[name].update(known(alias.name))
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    anchor = package.split(".")[:len(package.split(".")) - (node.level - 1)]
                    base = ".".join([*anchor, base] if base else anchor)
                graph[name].update(known(base))
                for alias in node.names:
                    graph[name].update(known(f"{base}.{alias.name}"))
    return modules, graph


def _reached_from(graph, roots):
    seen, queue = set(), list(roots)
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        queue.extend(graph[name])
    return seen


def test_no_launch_path_reaches_the_qt_tab_window():
    modules, graph = _imports()
    sealed = {name for name, path in modules.items()
              if path.relative_to(SRC).as_posix() in QT_WINDOW}
    assert len(sealed) == len(QT_WINDOW)
    # Everything outside src/ui/qt is a possible start: the app, the web workspace, the core.
    roots = [name for name in modules if not name.startswith("src.ui.qt") and name not in sealed]
    reached = _reached_from(graph, roots) & sealed
    assert not reached, (
        f"{sorted(reached)} can now be imported from the app. Their direct serial writes are "
        "allowed only while nothing can run them: route them through DeviceManager.send_text")


def test_nothing_uses_the_unwired_mesh_owner():
    # The only names that lead to its writes, used nowhere but where they are defined.
    home = {"core/meshtastic_owner.py", "core/serial_handler.py"}
    users = []
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel in home:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = (node.attr if isinstance(node, ast.Attribute)
                    else node.id if isinstance(node, ast.Name)
                    else node.name if isinstance(node, ast.alias) else None)
            if name in MESH_OWNER_NAMES:
                users.append(f"{rel}: {name}")
    assert not users, (
        f"{users} now reach the Mesh owner, which writes to its port by itself once the port "
        "opens. Its writes must be admitted by the device manager before this is allowed")
    serial_layer = ast.parse((SRC / "core/serial_handler.py").read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(serial_layer) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == "prepare_mesh_session"]
    assert not calls, "the serial layer now prepares a mesh session on its own"


def test_nothing_outside_the_qt_package_names_a_sealed_module_in_a_string():
    # importlib.import_module("src.ui.qt.main_window") would not show up as an import.
    names = {"src." + rel[:-3].replace("/", ".") for rel in QT_WINDOW}
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("ui/qt/"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in names, f"{rel} names {node.value} in a string"
