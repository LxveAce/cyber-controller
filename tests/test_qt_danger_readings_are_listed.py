"""Every Qt function that hands text to a writer needs a board-specific safety check or a
documented exception. READS and NO_READING must match those functions exactly. KEPT records the
remaining direct calls to safety.classify.

Reads every ``.py`` under ``src/ui/qt`` with ``ast``. Every function that hands text to a writer
(a call named in ``HANDS_OVER``, or any call given a ``send_command=``) is listed: in ``READS``
with the reading it takes before the hand-over, or in ``NO_READING`` with why it takes none. A
function on neither list fails, and so does an entry that names no such function. A function
that asks a person before a write (it calls ``should_confirm`` or ``_confirm_offensive``) also
reads the line by the board it goes to. A call of ``safety.classify`` is kept only where
``KEPT`` names it, with why, and the list only shrinks.

What it cannot see: a call made through another name (``from src.core.safety import classify``,
an alias, ``getattr``), a writer reached through a name not in ``HANDS_OVER``, and whether the
reading it finds is the one the question is asked with.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

QT = Path(__file__).resolve().parent.parent / "src" / "ui" / "qt"

#: (file, function) of each call of ``safety.classify`` kept in the Qt window, and why.
KEPT = {
    ("operate_tab.py", "OperateTab._rebuild_grid"):
        "a label: a button's colour and whether it waits for the board to be armed",
    ("operate_tab.py", "OperateTab._op_ready_fn"):
        "a label: 'arm to transmit' on a command's Start",
    ("quick_actions_strip.py", "QuickActionsStrip._make_tile"):
        "a label: the text of a tile",
    ("operate_tab.py", "OperateTab._send"):
        "the arm lockout: it refuses with no yes, so it keeps the reading of the catalog entry",
}

#: Calls that ask a person before a write.
ASKS = {"should_confirm", "_confirm_offensive"}

#: Calls of the one reading of a line to a board.
ONE_READING = {"device_danger", "command_danger", "action_danger"}

#: Files that hold a gate before a write.
GATE_FILES = {"broadcast_tab.py", "device_tab.py", "macro_tab.py", "network_tab.py",
              "operate_tab.py", "targets_tab.py"}

#: Calls that hand text to a board, or to what writes it to one.
HANDS_OVER = {"write", "write_bytes", "send_text", "send_to_port", "send_interrupt", "_send_cmd",
              "_send_to_port", "execute_action", "_execute_action_fn", "dispatch",
              "_safe_serial_write"}

#: Each function that hands text to a writer after reading it by its board, and the reading
#: it calls before the hand-over.
READS = {
    ("device_tab.py", "DeviceTab._on_send"): "device_danger",
    ("operate_tab.py", "OperateTab._send"): "device_danger",
    ("network_tab.py", "NetworkTab._run_device_cmd"): "device_danger",
    ("network_tab.py", "NetworkTab._run_target_action"): "action_danger",
    ("targets_tab.py", "TargetsTab._execute_action"): "action_danger",
    ("macro_tab.py", "MacroTab._on_play"): "device_danger",
    ("main_window.py", "CyberControllerWindow._pterm_on_send"): "device_danger",
    ("main_window.py", "CyberControllerWindow._on_quick_send_command"): "device_danger",
}

#: Each function that hands text to a writer and reads none, and why it needs none.
NO_READING = {
    ("broadcast_tab.py", "BroadcastBar._dispatch_async"):
        "hands on a plan that BroadcastBar._launch, its one caller, read by plan.worst_danger "
        "and asked about first",
    ("main_window.py", "CyberControllerWindow._send_to_port"):
        "hands on the Network tab's send, which NetworkTab._run_device_cmd read and asked about",
    ("operate_tab.py", "OperateTab._poll_tick"):
        "writes the fixed status poll, and only to a board whose catalog has status",
    ("device_tab.py", "DeviceTab._on_line_received"):
        "writes the password a person typed in answer to a board's Dead Man's Switch prompt",
    ("main_window.py", "CyberControllerWindow._pterm_on_line"):
        "writes the password a person typed in answer to a board's Dead Man's Switch prompt",
    ("main_window.py", "CyberControllerWindow._safe_serial_write"):
        "the write of that answer to a Dead Man's Switch prompt",
    ("wardrive_tab.py", "_WardriveWorker.run"):
        "writes the wardrive's fixed scan and stop lines",
    ("wardrive_tab.py", "_WardriveCapture.start"):
        "writes the firmware's own fixed wardrive scan line",
    ("wardrive_tab.py", "_WardriveCapture.stop"):
        "writes the firmware's own fixed wardrive stop line",
    ("meshtastic_panel.py", "MeshtasticPanel._send"):
        "sends a person's message over the mesh, which no firmware reads as a command",
    ("ble_analyzer_tab.py", "BleScanController._safe_dispatch"):
        "dispatches the firmwares' own BLE scan and stop lines, whose plans carry no danger "
        "(test_ble_analyzer_sends_only_lines_of_no_danger)",
}


def _functions(tree):
    """(qualified name, node) of each function of a module and each method of its classes. A
    function nested in another is read as part of it."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"{node.name}.{item.name}", item


def _calls(node) -> list[tuple[int, str]]:
    """(line, name) of each call in *node*. A call given ``send_command=`` is a hand-over too,
    named ``send_command=``."""
    found = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            found.append((sub.lineno, func.attr if isinstance(func, ast.Attribute)
                          else getattr(func, "id", "")))
            if any(word.arg == "send_command" for word in sub.keywords):
                found.append((sub.lineno, "send_command="))
    return found


def _called(node) -> set[str]:
    return {name for _line, name in _calls(node)}


def _hand_overs(node) -> list[int]:
    return sorted(line for line, name in _calls(node)
                  if name in HANDS_OVER or name == "send_command=")


def _classify_calls(node) -> int:
    return sum(1 for sub in ast.walk(node)
               if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
               and sub.func.attr == "classify" and isinstance(sub.func.value, ast.Name)
               and sub.func.value.id == "safety")


def _reads_worst_danger(node) -> bool:
    return any(isinstance(sub, ast.Attribute) and sub.attr == "worst_danger"
               for sub in ast.walk(node))


def _qt_functions():
    for path in sorted(QT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name, node in _functions(tree):
            yield path.relative_to(QT).as_posix(), name, node


def test_every_call_of_classify_is_kept_with_a_reason():
    found = {(file, name) for file, name, node in _qt_functions() if _classify_calls(node)}
    assert found - set(KEPT) == set(), "a gate reads the line without its board"
    assert set(KEPT) - found == set(), "a kept call is gone: take it off the list"


def test_every_question_before_a_write_asks_the_one_reading():
    asking = {(file, name): node for file, name, node in _qt_functions()
              if _called(node) & ASKS}
    assert {file for file, _name in asking} >= GATE_FILES
    wrong = sorted(f"{file}: {name}" for (file, name), node in asking.items()
                   if not (_called(node) & ONE_READING or _reads_worst_danger(node)))
    assert wrong == []


def test_every_writer_is_listed_with_its_reading_or_why_it_takes_none():
    assert not set(READS) & set(NO_READING)
    writers = {(file, name) for file, name, node in _qt_functions() if _hand_overs(node)}
    unlisted = sorted(f"{file}: {name}" for file, name in writers - set(READS) - set(NO_READING))
    assert unlisted == [], (
        "These functions hand text to a writer and are on neither list. Read the line by the "
        "board it goes to (safety.device_danger, or action_danger for a target action) and ask "
        "with safety.should_confirm before the hand-over, then add the function to READS with "
        "that reading; or, for a line that is no command a person chose, add it to NO_READING "
        "with why it needs no reading: " + ", ".join(unlisted))
    gone = sorted(f"{file}: {name}" for file, name in (set(READS) | set(NO_READING)) - writers)
    assert gone == [], "These no longer hand text to a writer: take them off the list: " + \
        ", ".join(gone)


@pytest.mark.parametrize("file,name", sorted(READS))
def test_a_listed_writer_reads_the_line_before_it_hands_it_over(file, name):
    node = next(node for f, n, node in _qt_functions() if (f, n) == (file, name))
    read = [line for line, called in _calls(node) if called == READS[(file, name)]]
    assert read, f"{name} no longer calls {READS[(file, name)]}"
    assert min(read) < _hand_overs(node)[0], f"{name} hands the line over before it reads it"
    assert _called(node) & ASKS, f"{name} reads the line and asks nobody"


def test_ble_analyzer_sends_only_lines_of_no_danger(monkeypatch):
    """The BLE Analyzer sends without confirmation. If any planned scan or stop becomes dangerous,
    the analyzer must ask first.
    """
    from src.core.broadcast import BroadcastEngine, BroadcastVerb
    from src.protocols import PROTOCOLS, get_protocol_module
    from tests.test_web_send_gate import Rig

    planned = 0
    for firmware in sorted(PROTOCOLS):
        capable = getattr(get_protocol_module(firmware), "BROADCAST_CAPABILITIES", {})
        for verb in (BroadcastVerb.BLE_SCAN, BroadcastVerb.STOP_ALL):
            if verb not in capable:
                continue
            rig = Rig(monkeypatch, [])
            rig.open("COM3", firmware)
            plan = BroadcastEngine(rig.dm, rig.bus).plan(verb)
            assert [c.firmware for c in plan.concrete] == [firmware], (firmware, plan.skipped)
            assert plan.worst_danger == "", (firmware, verb, plan.concrete[0].lines)
            planned += 1
    assert planned
