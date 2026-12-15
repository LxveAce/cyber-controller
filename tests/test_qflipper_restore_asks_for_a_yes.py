"""Restore overwrites internal storage. The page uses the destructive flag and help text to request
confirmation. A stub replaces qFlipper-cli.
"""
from __future__ import annotations

import pytest

from src.core import flash_core, qflipper_tool
from tests.test_web_send_gate import _creds, rig, settings  # noqa: F401

CLI = "C:/tools/qFlipper-cli.exe"
HELP = ("Writes the backup in the folder you name onto the Flipper's internal storage. Files the "
        "Flipper holds now can be written over.")


@pytest.fixture
def here(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(CLI, None, "PATH"))
    rig.start()
    rig.argvs = []
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: (
        rig.argvs.append(argv) or flash_core.StreamResult(0, True)))
    return rig


def test_a_restore_with_no_yes_asks_for_one_and_runs_nothing(here, tmp_path):
    answer = here.post("/api/qflipper/control", {"op": "restore", "path": str(tmp_path)})

    assert answer.status_code == 428
    assert answer.get_json() == {"error": "confirm required", "needs_confirm": True,
                                 "warning": HELP}
    assert here.argvs == []


def test_a_restore_with_a_yes_runs_once(here, tmp_path):
    answer = here.post("/api/qflipper/control",
                       {"op": "restore", "path": str(tmp_path), "confirm": True})

    assert answer.status_code == 200
    assert here.argvs == [qflipper_tool.build_restore_argv(CLI, str(tmp_path))]


def test_a_restore_is_listed_as_destructive_with_its_words(here):
    assert qflipper_tool.CONTROL_OPS["restore"] == {
        "label": "Restore internal storage", "destructive": True, "help": HELP}

    listed = {row["op"]: row for row in here.client.get("/api/qflipper").get_json()["control_ops"]}

    assert (listed["restore"]["destructive"], listed["restore"]["help"]) == (True, HELP)
