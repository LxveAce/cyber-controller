"""On every route that writes a Flipper's firmware, qFlipper-cli is found or fetched and the
firmware is taken out of its package first, then the Flipper is held, then the write is
marked, then qFlipper-cli is started. No tool runs and no port opens: the
board, the release, the download and qFlipper-cli are stood in for.
"""
from __future__ import annotations

import pytest

from src.core import flash_core, qflipper_tool, tool_process
from tests.test_tool_start_states_what_it_touches import PORT, a_flipper_flash


def a_flipper_profile_written_for_esptool(monkeypatch, tmp_path):
    """A Flipper firmware flashed the esptool way, with qFlipper-cli on the computer at the
    first look and gone at every look after it. Returns the engine, the profile, the CLI and
    the record of what happened, in order."""
    happened = []
    engine, profile, cli = a_flipper_flash(monkeypatch, tmp_path, "esptool",
                                           lambda: pytest.fail("qFlipper-cli was fetched"))
    looks = []

    def find(*_a, **_k):
        looks.append(cli)
        happened.append("looked")
        return qflipper_tool.QFlipperTools(cli=cli if len(looks) == 1 else None, gui=None,
                                           source="provisioned")

    make = tool_process._write_mark

    def marked(label, live):
        happened.append("marked")
        return make(label, live)

    def popen(argv, *args, **kwargs):
        if argv[0] != cli:
            raise OSError("no process is created in this test")
        held = True
        try:
            with qflipper_tool.the_flipper("a second run"):
                held = False
        except qflipper_tool.FlipperBusy:
            pass
        happened.append(("started", argv[0], argv[-1].endswith(".dfu"), held))
        raise OSError("no process is created in this test")

    monkeypatch.setattr(qflipper_tool, "find_qflipper", find)
    monkeypatch.setattr(tool_process, "_write_mark", marked)
    monkeypatch.setattr(tool_process.subprocess, "Popen", popen)
    monkeypatch.setattr(flash_core, "_qflipper_install",
                        lambda *a, **k: pytest.fail("the profile door was called"))
    return engine, profile, cli, happened


def test_the_esptool_route_holds_the_flipper_marks_after_its_one_look_and_starts_the_cli(
        monkeypatch, tmp_path):
    engine, profile, cli, happened = a_flipper_profile_written_for_esptool(monkeypatch, tmp_path)
    said = []

    outcome = engine.flash_outcome(PORT, profile, lambda pct, line: said.append(str(line)))

    assert happened == ["looked", "marked", ("started", cli, True, True)]
    assert outcome.ok is False and outcome.wrote is False and outcome.chip == "esp32"
    assert outcome.message == flash_core.tool_not_started(cli)
    assert flash_core.tool_not_started("esptool") not in said


def test_the_esptool_route_refuses_a_busy_flipper_with_nothing_marked_or_started(
        monkeypatch, tmp_path):
    engine, profile, cli, happened = a_flipper_profile_written_for_esptool(monkeypatch, tmp_path)

    with qflipper_tool.the_flipper("backup"):
        outcome = engine.flash_outcome(PORT, profile)

    assert happened == ["looked"]
    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message == ("Nothing was written. A backup is running on the Flipper. Wait "
                               "for it to end, then try again.")
    with qflipper_tool.the_flipper("firmware flash"):
        pass


def a_dfu(tmp_path) -> str:
    dfu = tmp_path / "firmware.dfu"
    dfu.write_bytes(b"DfuSe" + bytes(64))
    return str(dfu)


def test_a_write_without_a_mark_is_refused(tmp_path):
    with pytest.raises(TypeError):
        qflipper_tool.write_firmware("qFlipper-cli", a_dfu(tmp_path), print)


def test_a_write_with_the_mark_of_ended_work_starts_no_process(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(tool_process.subprocess, "Popen",
                        lambda argv, *a, **k: started.append(argv) or pytest.fail("started"))
    mark = tool_process._write_mark("a write of the test", lambda: False)

    with pytest.raises(tool_process.StaleMark):
        qflipper_tool.write_firmware("qFlipper-cli", a_dfu(tmp_path), print, mark)

    assert started == []


def test_a_write_with_no_cli_says_so_and_starts_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(tool_process, "run", lambda *a, **k: pytest.fail("started"))
    said = []

    code = qflipper_tool.write_firmware(
        "", a_dfu(tmp_path), said.append,
        tool_process._write_mark("a write of the test", lambda: True))

    assert code == 1
    assert said == ["[error] qFlipper-cli not found. CC can install it for you (Flipper tab → "
                    "Get qFlipper), or install qFlipper from https://flipperzero.one/update."]


def test_a_write_of_a_package_names_where_its_firmware_is_taken_out(monkeypatch, tmp_path):
    monkeypatch.setattr(tool_process, "run", lambda *a, **k: pytest.fail("started"))
    said = []

    code = qflipper_tool.write_firmware(
        "qFlipper-cli", str(tmp_path / "f7-update.tgz"), said.append,
        tool_process._write_mark("a write of the test", lambda: True))

    assert code == 1
    assert len(said) == 1 and "extract_firmware_dfu" in said[0]


def test_the_default_runner_is_handed_a_command_that_carries_the_mark(monkeypatch, tmp_path):
    handed = []

    def run(command, on_line, **how):
        handed.append(command)
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    mark = tool_process._write_mark("a write of the test", lambda: True)
    dfu = a_dfu(tmp_path)

    assert qflipper_tool.write_firmware("qFlipper-cli", dfu, print, mark) == 0

    [command] = handed
    assert isinstance(command, tool_process.Command)
    assert command.touches is mark
    assert command == ["qFlipper-cli", "-d", "1", "firmware", dfu]


def test_the_version_of_qflipper_is_asked_as_a_start_that_touches_this_computer(monkeypatch):
    handed = []

    def run(command, on_line, **how):
        handed.append(command)
        return 0

    monkeypatch.setattr(tool_process, "run", run)

    assert qflipper_tool._launches("qFlipper-cli") is True

    [command] = handed
    assert isinstance(command, tool_process.Command)
    assert command.touches is tool_process.Touch.COMPUTER
