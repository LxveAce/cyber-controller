"""A runner notice survives the flash stream and prevents an unseen tree from succeeding."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from src.core import flash_core, qflipper_tool, tool_process
from src.core.flash_engine import FlashEngine


@contextmanager
def fake_tree(monkeypatch, *, gone):
    class Process:
        returncode = 0
        stdout = SimpleNamespace(close=lambda: None)

    class Tree:
        process = Process()

        def __init__(self, argv, env):
            pass

        def close(self):
            pass

        def gone(self):
            return gone

    def pass_on(tree, say, silence, *, whole=None):
        say("Success: firmware written")
        return None, gone

    with monkeypatch.context() as patch:
        patch.setattr(tool_process, "_Tree", Tree)
        patch.setattr(tool_process, "_pass_on", pass_on)
        patch.setattr(flash_core, "_warn_esptool_version_once", lambda on_line: None)
        yield


@pytest.mark.parametrize("gone", [False, True])
def test_stream_result_keeps_runner_answer_and_notice_kind(monkeypatch, gone):
    lines = []
    with fake_tree(monkeypatch, gone=gone):
        result = flash_core._run_stream(["cli-stand-in", "firmware", "file.dfu"],
                                        lines.append, result=True)

    assert isinstance(result, flash_core.StreamResult)
    assert result.code == 0
    assert result.seen_gone is gone
    assert any(isinstance(line, tool_process.RunnerNotice) for line in lines) is not gone
    assert ("[exit 0]" in lines) is gone


@pytest.mark.parametrize("gone", [False, True])
def test_engine_esptool_flash_uses_tree_result(monkeypatch, gone):
    engine = FlashEngine()
    lines = []
    with fake_tree(monkeypatch, gone=gone):
        outcome = engine._tool_writes("esptool", ["cli-stand-in", "firmware", "file.bin"],
                                      lines.append, None)

    assert outcome.ok is gone
    if not gone:
        assert outcome.wrote is None
        assert tool_process.NOT_SEEN_GONE in outcome.message
        assert "What is on the board now is not known" in outcome.message


@pytest.mark.parametrize("gone", [False, True])
def test_esptool_write_path_uses_tree_result(monkeypatch, gone):
    engine = FlashEngine()
    lines = []
    with fake_tree(monkeypatch, gone=gone):
        outcome = engine._flash_with_size_warning(
            None, lines.append, None,
            lambda capture, mark: flash_core._run_stream(tool_process.Command(
                flash_core.esptool_argv("--chip", "esp32", "--port", "PORT-OF-A-TEST",
                                        "write_flash", "0x0", "file.bin"), mark), capture),
            flash_mb=None, chip="esp32")

    assert outcome.ok is gone
    if not gone:
        assert outcome.wrote is None
        assert tool_process.NOT_SEEN_GONE in outcome.message
        assert "What is on the board now is not known" in outcome.message


@pytest.mark.parametrize("gone", [False, True])
def test_injected_qflipper_install_uses_tree_result(monkeypatch, gone):
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda: qflipper_tool.QFlipperTools(
        cli="cli-stand-in", gui="gui-window-stand-in", source="PATH"))
    lines = []
    with fake_tree(monkeypatch, gone=gone):
        code = flash_core._qflipper_install("firmware.dfu", lines.append,
                                            tool_process._write_mark("a write of the test", lambda: True))

    assert (code == 0) is gone
    if not gone:
        assert any(tool_process.NOT_SEEN_GONE in line for line in lines)
        assert any("What is on the board now is not known" in line for line in lines)
