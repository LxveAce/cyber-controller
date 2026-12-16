"""Within a run, mask a password even when it appears on another line. Outside a run, consider
only the current line. Remembering passwords across runs would let a signed-in client test
guesses by looking for redactions. Account for every masking call under src and explain any
line-by-line exceptions.

In tests/rows/which_records_are_cleaned_one_line_at_a_time/report.json use
    [{"table":"IMPORTS","file":"src/report.py","name":"lines_without_secrets"},
     {"table":"calls","file":"src/report.py","place":"write","call":"lines_without_secrets",
      "scope":"AS_A_RUN","why":"the lines of one report"}]
Use ONE_LINE_AT_A_TIME only for a standalone without_secrets call. Explain why it has no run.
"""
from __future__ import annotations

import ast
from pathlib import Path

from src.core.recon.radio import _recorded
from tests.rows_loader import Rows

SRC = Path(__file__).resolve().parent.parent / "src"
MASKS = {"without_secrets", "lines_without_secrets", "Run"}

#: The places that mask the lines of one run as one, and the run.
AS_A_RUN = {
    ("src/core/action_resolver.py", "run_target_action", "lines_without_secrets"):
        "the lines one target action sends",
    ("src/core/broadcast.py", "BroadcastEngine.dispatch._send", "lines_without_secrets"):
        "the lines one board is sent",
    ("src/core/macro_recorder.py", "MacroRecorder._playback_loop", "lines_without_secrets"):
        "the resolved steps of a macro, before the first goes",
    ("src/core/macro_recorder.py", "MacroRecorder.__init__", "Run"):
        "the commands of a recording",
    ("src/core/macro_recorder.py", "MacroRecorder.stop_recording", "Run"):
        "the commands of the next recording",
    ("src/core/macro_recorder.py", "MacroRecorder.record_command",
     "self._record_run.without_secrets"): "the commands of a recording, one as it comes",
    ("src/ui/web/app.py", "create_app._audit_command", "lines_without_secrets"):
        "the lines of one run a route hands it, or one typed send alone",
    ("src/ui/web/macro_api.py", "_import_draft", "Run"):
        "the steps of one imported macro",
    ("src/ui/web/macro_api.py", "_import_draft", "run.without_secrets"):
        "the steps of one imported macro, one as it is read",
}
#: The places that mask one line with no run around it, and why there is none.
ONE_LINE_AT_A_TIME = {
    ("src/core/arm_gate.py", "note_sent", "without_secrets"):
        "one command this app sent, with no run around it",
    ("src/core/action_resolver.py", "_echo_routed", "without_secrets"):
        "it echoes each line of a target action as it is written, and no target action carries "
        "a password",
    ("src/core/action_resolver.py", "_log_sent", "without_secrets"):
        "it logs one send as it goes",
    ("src/core/cross_comm.py", "AutoRouter._on_target", "without_secrets"):
        "a rule fires one command for one target",
    ("src/core/diagnostics.py", "first_word", "without_secrets"):
        "it gives the first word of one send for a log line",
    ("src/core/recon/radio.py", "_recorded", "without_secrets"):
        "a survey's output is a board's lines, which a name from the air can write, and a run "
        "there would let a forged line hide a word of another",
    ("src/ui/terminal.py", "run", "without_secrets"):
        "it shows the one typed line a person is asked to confirm before it is sent",
    ("src/ui/web/activity_api.py", "_shown_details", "without_secrets"):
        "it shows one stored record, which holds the one command an older writer left in it",
    ("src/ui/web/macro_api.py", "_import_draft", "without_secrets"):
        "it asks of each label of an imported macro whether it holds a secret and refuses the "
        "file if one does, so nothing of it is kept",
}
IMPORTS = {
    ("src/core/arm_gate.py", "without_secrets"),
    ("src/core/action_resolver.py", "lines_without_secrets"),
    ("src/core/action_resolver.py", "without_secrets"),
    ("src/core/broadcast.py", "lines_without_secrets"),
    ("src/core/cross_comm.py", "without_secrets"),
    ("src/core/diagnostics.py", "without_secrets"),
    ("src/core/macro_recorder.py", "Run"),
    ("src/core/macro_recorder.py", "lines_without_secrets"),
    ("src/core/recon/radio.py", "without_secrets"),
    ("src/ui/terminal.py", "without_secrets"),
    ("src/ui/web/activity_api.py", "without_secrets"),
    ("src/ui/web/app.py", "lines_without_secrets"),
    ("src/ui/web/macro_api.py", "Run"),
    ("src/ui/web/macro_api.py", "without_secrets"),
}


def _masks(node, where: str, file: str, calls: set, imports: set) -> None:
    for child in ast.iter_child_nodes(node):
        inner = where
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inner = f"{where}.{child.name}" if where else child.name
        if isinstance(child, ast.Call):
            called = child.func
            name = (called.id if isinstance(called, ast.Name)
                    else called.attr if isinstance(called, ast.Attribute) else None)
            if name in MASKS:
                calls.add((file, where, ast.unparse(called)))
        if isinstance(child, ast.ImportFrom) and child.module == "src.core.command_secrets":
            imports.update((file, alias.name if alias.asname is None
                            else f"{alias.name} as {alias.asname}")
                           for alias in child.names if alias.name in MASKS)
        _masks(child, inner, file, calls, imports)


def places() -> tuple[set, set]:
    """Every call of a mask under ``src`` but its own module, by file, the function it is in and
    what it calls, and every mask imported by name."""
    calls: set = set()
    imports: set = set()
    for path in sorted(SRC.rglob("*.py")):
        file = path.relative_to(SRC.parent).as_posix()
        if file != "src/core/command_secrets.py":
            _masks(ast.parse(path.read_text("utf-8")), "", file, calls, imports)
    return calls, imports


def test_every_place_that_masks_a_command_is_named_with_its_run_or_why_it_has_none():
    calls, imports = places()
    rows = Rows(__file__, calls="file place call scope why", IMPORTS="file name")
    listed = AS_A_RUN.keys() | ONE_LINE_AT_A_TIME.keys()
    extra = rows.additions("calls", listed, "file", "place", "call")
    for where, row in rows.tables["calls"]:
        assert row["scope"] in {"AS_A_RUN", "ONE_LINE_AT_A_TIME"}, where
        if row["scope"] == "ONE_LINE_AT_A_TIME":
            assert row["call"] == "without_secrets", where
        assert row["why"] != "<explain>", where

    def suggest(key):
        file, place, call = key
        return ("Can a password appear on another line of this run? Name the run or explain "
                "why there is none. Choose AS_A_RUN or ONE_LINE_AT_A_TIME.\n"
                + rows.hint(file, "calls", file=file, place=place, call=call,
                            scope="<scope>", why="<explain>"))

    rows.check(calls, listed | extra.keys(), suggest)
    added = rows.additions("IMPORTS", IMPORTS, "file", "name")
    rows.check(imports, IMPORTS | added.keys(), lambda key:
               "Does this import keep passwords within their own run?\n"
               + rows.hint(key[0], "IMPORTS", file=key[0], name=key[1]))
    assert all(called == "without_secrets" for _file, _where, called in ONE_LINE_AT_A_TIME)


def test_a_limit_a_survey_s_echo_is_cleaned_by_its_own_line_alone():
    assert _recorded("#join -a 0 -p ZXECHO19B7") == "#join -a 0 -p [removed]"
    assert _recorded("#ssid -a -n ZXECHO19B7") == "#ssid -a -n ZXECHO19B7"
