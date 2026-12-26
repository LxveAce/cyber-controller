"""At a Dead Man's Switch prompt, any line can cost a password attempt. Check for serial writes
outside DeviceManager.send_text and require a reason for each exception. This name-based check
can miss a connection named like a file in NOT_A_BOARD. Serial-specific writer names are
always checked. List additional sites in tests/rows/serial_writer_inventory/*.json with
table ALLOWED (one call), TWO_WRITES (two) or COUNTED (exactly count calls, 3 or more), file
relative to src, function, receiver, writer, count for COUNTED, and why.
"""
from __future__ import annotations

import ast
import json
from collections import Counter
from functools import cache
from pathlib import Path
from types import MappingProxyType

import pytest

from tests.rows_loader import Rows

SRC = Path(__file__).resolve().parents[1] / "src"

WRITERS = {"write", "write_receipt", "write_bytes", "write_bytes_receipt",
           "write_bound_bytes_receipt", "send_interrupt", "send_interrupt_receipt"}
SERIAL_ONLY = WRITERS - {"write", "write_bytes"}
LAYER = {"core/serial_handler.py", "core/device_manager.py", "core/drivers/__init__.py"}

# What the tree calls its files, pipes, archives and paths today.
NOT_A_BOARD = {"f", "fh", "fout", "out", "os", "tmp", "stream", "self.out", "proc.stdin"}

# No launch path imports the Qt tab window. Its direct writes are unreachable.
QT_WINDOW = {"ui/qt/device_tab.py", "ui/qt/main_window.py",
             "ui/qt/operate_tab.py", "ui/qt/targets_tab.py", "ui/qt/wardrive_tab.py"}

# A prepared Meshtastic connection writes as soon as it opens. Nothing calls
# prepare_mesh_session in src. Any caller must first get approval for those writes from the
# device manager.
NOT_WIRED_IN = {"core/meshtastic_owner.py"}
MESH_OWNER_NAMES = {"prepare_mesh_session", "MeshConnectionSession", "MeshWireOwner",
                    "OrderedSerialBinding"}

ALLOWED = {
    ("core/toolkit/block_file.py", "BlockFile.to_bytes", "self", "write"):
        "encode a capture into an in-memory buffer",
    ("core/toolkit/capture_flow.py", "CaptureFlow.encode_classic", "ClassicFile", "write"):
        "encode a classic capture into an in-memory buffer",
    ("core/device_manager.py", "DeviceManager.unlock_gate.answer", "wire.conn", "write"):
        "the person's gate answer is the sole write allowed while the gate is held",
    ("core/device_manager.py", "DeviceManager._put", "conn", "write_bytes"):
        "the manager admits raw bytes against the port and gate before this write",
    ("core/drivers/__init__.py", "TextCliDriver.deliver_text", "conn", "write"):
        "the text driver's admitted command reaches the connection here",
    ("core/drivers/__init__.py", "TextCliDriver.deliver_interrupt", "conn", "write_bytes"):
        "the text driver's admitted interrupt reaches the connection here",
    ("core/drivers/__init__.py", "StreamDriver.deliver_raw", "conn", "write_bytes"):
        "the stream driver's admitted raw bytes reach the connection here",
    ("core/lora/ch341.py", "Ch341Bridge.transfer", "self._dev", "write"):
        "the CH341 USB-SPI bridge's bulk write to a LoRa radio; no serial port",
    ("core/serial_handler.py", "SerialConnection._run_write_payload_attempt",
     "serial_handle", "write"):
        "the connection writes the payload already admitted by its caller",
    ("core/serial_handler.py", "SerialConnection._perform_write_transport_attempt",
     "serial_handle", "write"):
        "the connection writes the transport attempt already admitted by its caller",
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
    # Match the file, enclosing function, receiver and writer together.
    ("core/netscan/probes.py", "_tcp", "writer", "write"):
        "the HTTP or PING request on an asyncio TCP stream the network scanner opened",
    ("core/action_resolver.py", "_write_lines", "dm", "send_interrupt"):
        "DeviceManager.send_interrupt, the manager's own press of Ctrl+C in a run, which admits "
        "it as send_text admits a line",
}


TWO_WRITES = {
    ("core/toolkit/classic_file.py", "ClassicFile.write", "staged", "write"):
        "stage a record header and payload in a temporary file",
}


_KEY = ("file", "function", "receiver", "writer")
_FIELDS = "file function receiver writer why"


def _rows_of(test_file):
    return Rows(test_file, ALLOWED=_FIELDS, TWO_WRITES=_FIELDS,
                COUNTED="file function receiver writer count why")


def _add_rows(rows, allowed, two_writes):
    """Add the rows files' sites to allowed and two_writes; return COUNTED, site -> (count, why)."""
    counted: dict = {}
    for name, table in (("ALLOWED", allowed), ("TWO_WRITES", two_writes), ("COUNTED", counted)):
        extra = rows.additions(name, allowed.keys() | two_writes.keys() | counted.keys(), *_KEY)
        for site, row in extra.items():
            if name != "COUNTED":
                table[site] = row["why"]
                continue
            # One and two calls have their own tables.
            assert row["count"] >= 3, (
                f"{site}: count {row['count']} is not 3 or more. List one call in ALLOWED "
                "and two in TWO_WRITES")
            table[site] = row["count"], row["why"]
    return counted


COUNTED = _add_rows(_rows_of(__file__), ALLOWED, TWO_WRITES)


def _sites():
    return list(_writer_sites(frozenset(WRITERS)))


@cache
def _writer_sites(writers: frozenset[str]):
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
                if node.attr in writers:
                    found.append((rel, ".".join(scope), ast.unparse(node.value), node.attr))
                self.generic_visit(node)

            def visit_Call(self, node):
                # getattr(conn, "write_bytes", None) reaches a writer without naming it as one.
                if (isinstance(node.func, ast.Name) and node.func.id == "getattr"
                        and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                        and node.args[1].value in writers):
                    found.append((rel, ".".join(scope), ast.unparse(node.args[0]),
                                  node.args[1].value))
                self.generic_visit(node)

        Visitor().visit(ast.parse(path.read_text(encoding="utf-8")))
    return tuple(found)


def _unexplained(sites):
    out = []
    seen = Counter()
    for rel, function, receiver, writer in sites:
        if rel in QT_WINDOW or rel in NOT_WIRED_IN:
            continue
        if rel not in LAYER and writer not in SERIAL_ONLY and receiver in NOT_A_BOARD:
            continue
        site = rel, function, receiver, writer
        limit = (COUNTED[site][0] if site in COUNTED else 2 if site in TWO_WRITES
                 else 1 if site in ALLOWED else 0)
        if seen[site] < limit:
            seen[site] += 1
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
                  ("core/device_manager.py", "DeviceManager.unadmitted", "conn", "write"),
                  ("core/device_manager.py", "DeviceManager.unadmitted", "f", "write"),
                  ("core/serial_handler.py", "SerialConnection.unadmitted", "conn", "write"),
                  ("core/drivers/__init__.py", "Driver.unadmitted", "conn", "write"),
                  ("core/new_feature.py", "poll", "self._conn", "write"),
                  ("core/new_feature.py", "", "link", "write_bytes"),
                  ("core/flock.py", "FlockSession.checkpoint", "f", "write_receipt"),
                  ("ui/web/app.py", "create_app.api_command", "conn", "send_interrupt")):
        flagged = _unexplained(tree_sites + [added])
        assert len(flagged) == 1 and added[0] in flagged[0], added


def test_the_inventory_fails_on_a_second_write_at_an_allowed_layer_site():
    site = ("core/device_manager.py", "DeviceManager._put", "conn", "write_bytes")

    assert _unexplained(_sites() + [site]) == [
        "core/device_manager.py  [DeviceManager._put]  conn.write_bytes"]


def test_a_place_export_lists_only_its_buffer_writes():
    tree_sites = _sites()
    for added in (("core/geo/place_geometry.py", "write_gpx", "conn", "send_interrupt"),
                  ("core/geo/place_geometry.py", "write_gpx", "waypoints", "write_receipt"),
                  ("core/geo/place_geometry.py", "write_gpx", "conn", "write"),
                  ("core/geo/place_geometry.py", "write_geojson", "conn", "send_interrupt"),
                  ("core/geo/place_geometry.py", "write_geojson", "output", "write_bytes"),
                  ("core/geo/place_geometry.py", "write_geojson.emit", "output", "write")):
        flagged = _unexplained(tree_sites + [added])
        assert flagged == [f"{added[0]}  [{added[1]}]  {added[2]}.{added[3]}"], added


def test_the_inventory_fails_on_one_call_more_than_a_counted_site_lists():
    assert COUNTED
    tree_sites = _sites()
    for site in COUNTED:
        rel, function, receiver, writer = site
        assert _unexplained(tree_sites + [site]) == [
            f"{rel}  [{function}]  {receiver}.{writer}"], site


@pytest.mark.parametrize("count", [2, 1, 0, -3, "4", 4.0, True, None])
def test_a_count_must_be_a_whole_number_of_three_or_more(tmp_path, count):
    folder = tmp_path / "rows/serial_writer_inventory"
    folder.mkdir(parents=True)
    row = {"table": "COUNTED", "file": "core/sample.py", "function": "emit",
           "receiver": "buffer", "writer": "write", "count": count, "why": "a buffer"}
    (folder / "sample.json").write_text(json.dumps([row]), encoding="utf-8")
    with pytest.raises(AssertionError, match="count"):
        _add_rows(_rows_of(tmp_path / "test_serial_writer_inventory.py"), {}, {})


def test_a_count_of_three_loads(tmp_path):
    folder = tmp_path / "rows/serial_writer_inventory"
    folder.mkdir(parents=True)
    row = {"table": "COUNTED", "file": "core/sample.py", "function": "emit",
           "receiver": "buffer", "writer": "write", "count": 3, "why": "a buffer"}
    (folder / "sample.json").write_text(json.dumps([row]), encoding="utf-8")
    counted = _add_rows(_rows_of(tmp_path / "test_serial_writer_inventory.py"), {}, {})
    assert counted == {("core/sample.py", "emit", "buffer", "write"): (3, "a buffer")}


def test_every_allowance_still_names_a_real_site():
    calls = Counter(_sites())
    for site in TWO_WRITES:
        assert calls[site] == 2, site
        assert len(_unexplained([site] * 3)) == 1
    for site, (count, _why) in COUNTED.items():
        assert calls[site] == count, site
        assert len(_unexplained([site] * (count + 1))) == 1
    sites = {(rel, function) for rel, function, _receiver, _writer in calls}
    files = {rel for rel, _function in sites}
    stale = [key for key in ALLOWED if key not in calls and not any(
        rel == key[0] and (function == key[1] or function.startswith(key[1] + "."))
        for rel, function in sites if len(key) == 2)]
    assert not stale, f"ALLOWED lists a site that no longer writes: {stale}"
    assert (QT_WINDOW | NOT_WIRED_IN) <= files, "a file allowance no longer has a write in it"


def _module_of(path: Path) -> str:
    parts = ("src", *path.relative_to(SRC).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


@cache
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
    return MappingProxyType(modules), MappingProxyType({
        name: frozenset(edges) for name, edges in graph.items()})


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
