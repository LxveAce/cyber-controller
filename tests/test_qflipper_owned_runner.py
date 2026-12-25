"""qFlipper's CLI starts are owned without starting a windowed program or a board tool."""

import subprocess
import sys
import threading
from unittest.mock import Mock

import psutil
import pytest

from src.core import qflipper_tool, tool_process


def a_mark():
    return tool_process._write_mark("a write of the test", lambda: True)


def a_dfu(folder) -> str:
    """A firmware.dfu as one is taken out of its package: a file with something in it."""
    dfu = folder / "firmware.dfu"
    dfu.write_bytes(b"DfuSe" + bytes(64))
    return str(dfu)


def test_version_probe_uses_the_owned_cli_only(monkeypatch):
    calls = []

    def run(argv, on_line, **options):
        calls.append((argv, options))
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("direct process start")))

    assert qflipper_tool._launches("cli-stand-in") is True
    assert calls
    assert calls[0][0] == ["cli-stand-in", "--version"]
    assert calls[0][1]["name"] == "cli-stand-in"
    assert calls[0][1]["whole"] == 15


def test_version_probe_does_not_accept_an_ended_or_unseen_tree(monkeypatch):
    def ended(argv, on_line, **options):
        on_line(tool_process.RunnerNotice(tool_process.NOT_SEEN_END))
        return 0

    monkeypatch.setattr(tool_process, "run", ended)
    assert qflipper_tool._launches("cli-stand-in") is False
    monkeypatch.setattr(tool_process, "run", lambda *a, **k: tool_process.TIMED_OUT)
    assert qflipper_tool._launches("cli-stand-in") is False


def test_default_flash_runner_uses_owned_cli_and_keeps_the_ending_words(monkeypatch, tmp_path):
    calls = []

    def run(argv, on_line, **options):
        calls.append((argv, options))
        on_line("Success: firmware written")
        return tool_process.OUTPUT_HELD

    monkeypatch.setattr(tool_process, "run", run)
    lines = []

    code = qflipper_tool.write_firmware("cli-stand-in", str(tmp_path / "firmware.dfu"),
                                        lines.append, a_mark())

    assert code is tool_process.OUTPUT_HELD
    assert calls
    assert calls[0][0] == ["cli-stand-in", "-d", "1", "firmware",
                           str(tmp_path / "firmware.dfu")]
    assert calls[0][1]["name"] == "cli-stand-in"
    assert any("What is on the board now is not known" in line for line in lines)


def test_standalone_flash_refuses_success_when_its_tree_is_not_seen_gone(monkeypatch, tmp_path):
    def run(argv, on_line, **options):
        on_line(tool_process.RunnerNotice(f"[note] {tool_process.NOT_SEEN_GONE}"))
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    lines = []

    code = qflipper_tool.write_firmware("cli-stand-in", str(tmp_path / "firmware.dfu"),
                                        lines.append, a_mark())

    assert code != 0
    assert any(tool_process.NOT_SEEN_GONE in line for line in lines)
    assert any("What is on the board now is not known" in line for line in lines)


def test_engine_marks_qflipper_flash_as_a_write(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine

    engine = flash_engine.FlashEngine()
    asks = []
    monkeypatch.setattr(engine, "_tool_and_file", lambda *a, **k: flash_engine._Ready(
        "cli-stand-in", str(tmp_path / "package.tgz"), "package.tgz", "flipper"))
    dfu = a_dfu(tmp_path)
    monkeypatch.setattr(qflipper_tool, "extract_firmware_dfu", lambda *a: dfu)
    monkeypatch.setattr(qflipper_tool, "say_what_the_cli_leaves_out", lambda *a: None)

    def run(argv, on_line, **_kwargs):
        asks.append(engine.cancel("PORT-OF-A-TEST"))
        engine.cancel_all()
        asks.append(tool_process.stop_asked())
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", run)
    profile = flash_engine.FirmwareProfile(backend="qflipper", local_path="file.dfu")

    assert engine.flash_outcome("PORT-OF-A-TEST", profile).ok is True
    assert asks == [flash_engine.NOT_MEANT, False]


@pytest.mark.parametrize("port", ["fake-flipper", ""])
def test_close_and_takeover_wait_for_the_cli_tree(monkeypatch, tmp_path, port):
    from src.core import flash_backends, flash_engine
    from src.core.port_arbitration import PortArbiter, PortBusy

    ports = PortArbiter()
    engine = flash_engine.FlashEngine(arbiter=ports)
    held = port or flash_backends.held_as("qflipper")
    tree = Mock()
    tree.gone.return_value = False
    tree.process.returncode = 0
    start = Mock(return_value=tree)
    monkeypatch.setattr(tool_process, "_Tree", start)
    monkeypatch.setattr(tool_process, "_pass_on", lambda *a, **kw: (None, False))
    monkeypatch.setattr(engine, "_tool_and_file", lambda *a: flash_engine._Ready(
        "fake-cli", "package.tgz", "package.tgz", "flipper"))
    dfu = a_dfu(tmp_path)
    monkeypatch.setattr(qflipper_tool, "extract_firmware_dfu", lambda *a: dfu)
    monkeypatch.setattr(qflipper_tool, "say_what_the_cli_leaves_out", lambda *a: None)
    monkeypatch.setattr(flash_engine, "_in_a_scratch_folder",
                        lambda name, progress, work: work("fake-folder"))
    profile = flash_engine.FirmwareProfile(backend="qflipper")
    try:
        assert not engine.flash_outcome(port, profile).ok
        assert engine.active_ports() == []
        assert engine.held_ports() == [held]
        with pytest.raises(TimeoutError):
            engine.wait_for_close(0)
        with pytest.raises(PortBusy):
            ports.reserve(held)
        with pytest.raises(qflipper_tool.FlipperBusy), qflipper_tool.the_flipper("backup"):
            pytest.fail("The CLI tree still owns the board")
        assert engine.flash_outcome(port, profile).busy
        start.assert_called_once()
        tree.close.assert_not_called()
    finally:
        tree.gone.return_value = True
        engine.wait_for_close(0)
    tree.close.assert_called_once()
    with qflipper_tool.the_flipper("backup"):
        ports.reserve(held).close()


def test_default_flash_runner_ends_its_cli_child_on_cancel(tmp_path):
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], "
        "stdout=sys.stdout)\n"
        "print('started', os.getpid(), child.pid, flush=True)\n"
        "time.sleep(20)\n", encoding="utf-8")
    stop = threading.Event()
    lines = []
    pids = []

    def heard(line):
        lines.append(line)
        if str(line).startswith("started "):
            pids.extend(map(int, str(line).split()[1:]))
            stop.set()

    try:
        with tool_process.for_work(stop):
            answer = qflipper_tool._default_runner(
                tool_process.Command([sys.executable, str(parent)], a_mark()), heard)
        assert answer.code is tool_process.CANCELLED
        assert answer.seen_gone is True
        assert len(pids) == 2
        for pid in pids:
            try:
                psutil.Process(pid).wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
            assert not psutil.pid_exists(pid)
    finally:
        for pid in pids:
            try:
                psutil.Process(pid).kill()
            except psutil.NoSuchProcess:
                pass
