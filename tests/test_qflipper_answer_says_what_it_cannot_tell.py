"""An interrupted run or an error can leave a partial write. Even exit code zero is inconclusive if
shutdown wasn't observed. In these cases wrote stays unknown. Backups never write to the
Flipper. The runner is a stub and starts no process.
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


@pytest.mark.parametrize("code, gone, wrote", [
    (0, True, True),
    (0, False, None),
    (2, True, None),
    (-1, True, None),
    (tool_process.SILENT, True, None),
    (tool_process.CANCELLED, True, None),
    (tool_process.TIMED_OUT, True, None),
    (tool_process.OUTPUT_HELD, True, None),
    (tool_process.NOT_STARTED, True, False),
], ids=["ended well", "ended well and not seen gone", "an error", "an error of -1", "silent",
        "cancelled", "cut by time", "output held", "not started"])
def test_a_started_write_has_written_only_where_it_ended_well(code, gone, wrote):
    ended = flash_core.tool_ended(code, CLI, seen_gone=gone)

    assert ended.wrote is wrote
    assert ("is not known" in ended.message) == (wrote is None)
    assert ended.message.startswith("Nothing was written.") == (wrote is False)


@pytest.mark.parametrize("code", [0, 2, tool_process.TIMED_OUT, tool_process.NOT_STARTED])
def test_a_tool_that_writes_no_board_has_written_none(code):
    ended = flash_core.tool_ended(code, CLI, writes_board=False)

    assert ended.wrote is False
    assert "is not known" not in ended.message


ERROR = "[error] The qFlipper-cli.exe tool ended with an error (exit 2)."
UNKNOWN = " What is on the board now is not known."
NOT_STARTED = f"[error] Nothing was written. The program {CLI} could not be started."
#: Each way a run of qFlipper-cli ends: the code the runner answers, whether it printed a line
#: first, and for a write and for a backup whether the answer is ok, what it says was written,
#: and the last line of its log, None where there is no error line.
ENDINGS = {
    "zero": (0, True, (True, True, None), (True, False, None)),
    "an error before any words": (2, False, (False, None, ERROR + UNKNOWN),
                                  (False, False, ERROR)),
    "an error after words": (2, True, (False, None, ERROR + UNKNOWN), (False, False, ERROR)),
    "cut by time": (tool_process.TIMED_OUT, True, (
        False, None, "[error] The app ended the qFlipper-cli.exe tool because it "
        f"{tool_process.END_WORDS[tool_process.TIMED_OUT]}." + UNKNOWN), (
        False, False, "[error] The app ended the qFlipper-cli.exe tool because it "
        f"{tool_process.END_WORDS[tool_process.TIMED_OUT]}.")),
    "not started": (tool_process.NOT_STARTED, False, (False, False, NOT_STARTED),
                    (False, False, NOT_STARTED)),
}


@pytest.mark.parametrize("op", ["update", "restore", "erase", "wipe", "backup"])
@pytest.mark.parametrize("ending", ENDINGS)
def test_the_answer_and_the_words_agree_on_what_was_written(here, monkeypatch, tmp_path, op,
                                                           ending):
    code, speaks, for_a_write, for_a_backup = ENDINGS[ending]

    def tool(argv, on_line, *, result=False):
        if speaks:
            on_line("qFlipper-cli said something")
        return flash_core.StreamResult(code, True)

    monkeypatch.setattr(flash_core, "_run_stream", tool)

    body = here.post("/api/qflipper/control",
                     {"op": op, "path": str(tmp_path), "confirm": True}).get_json()

    ok, wrote, last = for_a_backup if op == "backup" else for_a_write
    assert (body["ok"], body["rc"], body["wrote"]) == (ok, code, wrote)
    errors = [line for line in body["log"] if line.startswith("[error] ")]
    assert errors == ([] if last is None else [last])
    if last is not None:
        assert body["log"][-1] == last
