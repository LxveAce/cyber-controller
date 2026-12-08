"""The answer of a qFlipper op says whether the app can tell what is on the Flipper.

``wrote`` is None where the app cannot tell: a run that was cut, or one that ended with 0 while
the app could not see the tool end. The board routes answer it so. A backup writes nothing to the
Flipper, so a backup that was cut says nothing of what is on it. The tool's runner is stood in
for, as the test of the route's outcome in ``tests/test_tool_process.py`` does: no program is
started.
"""
from __future__ import annotations

import pytest

from src.core import flash_core, qflipper_tool, tool_process
from tests.test_web_send_gate import _creds, rig, settings  # noqa: F401

CLI = "C:/tools/qFlipper-cli.exe"


@pytest.fixture
def here(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(CLI, None, "PATH"))
    rig.start()
    return rig


def runs(monkeypatch, code, gone):
    def run(argv, on_line, **_how):
        if not gone:
            on_line(tool_process.RunnerNotice(f"[note] {tool_process.NOT_SEEN_GONE}"))
        return code

    monkeypatch.setattr(tool_process, "run", run)


@pytest.mark.parametrize("code, gone", [
    (0, True), (0, False), (tool_process.CANCELLED, True), (tool_process.TIMED_OUT, True),
    (tool_process.SILENT, True), (2, True), (tool_process.NOT_STARTED, True),
])
def test_an_erase_says_whether_the_app_can_tell_what_it_wrote(here, monkeypatch, code, gone):
    runs(monkeypatch, code, gone)

    body = here.post("/api/qflipper/control", {"op": "erase", "confirm": True}).get_json()

    expected = flash_core.tool_ended(code, CLI, seen_gone=gone)
    assert (body["ok"], body["rc"], body["wrote"]) == (expected.ok, code, expected.wrote)


@pytest.mark.parametrize("op", ["update", "restore", "wipe"])
def test_every_write_that_was_cut_says_what_is_on_the_flipper_is_not_known(
        here, monkeypatch, tmp_path, op):
    runs(monkeypatch, tool_process.TIMED_OUT, True)

    body = here.post("/api/qflipper/control",
                     {"op": op, "path": str(tmp_path), "confirm": True}).get_json()

    assert (body["ok"], body["wrote"]) == (False, None)
    assert body["log"][-1].endswith("What is on the board now is not known.")


def test_a_backup_that_was_cut_says_nothing_of_what_is_on_the_flipper(here, monkeypatch,
                                                                     tmp_path):
    runs(monkeypatch, tool_process.TIMED_OUT, True)

    body = here.post("/api/qflipper/control",
                     {"op": "backup", "path": str(tmp_path)}).get_json()

    assert (body["ok"], body["wrote"]) == (False, False)
    assert "What is on the board now is not known." not in body["log"][-1]
