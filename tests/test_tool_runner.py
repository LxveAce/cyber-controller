from __future__ import annotations

import sys
import threading

from src.core import tool_runner


def test_is_tool_command_scoping():
    assert tool_runner.is_tool_command("aircrack-ng")
    assert tool_runner.is_tool_command("HASHCAT.exe")
    assert tool_runner.is_tool_command("hcxpcapngtool")
    assert not tool_runner.is_tool_command("scanap")
    assert not tool_runner.is_tool_command("reboot")
    assert not tool_runner.is_tool_command("rm")


def test_resolve_from_bundle_dir(tmp_path, monkeypatch):
    import src.core.tool_bundle as tb
    (tmp_path / "aircrack-ng").mkdir()
    (tmp_path / "aircrack-ng" / "aircrack-ng.exe").write_bytes(b"x")
    (tmp_path / "aircrack-ng" / "aireplay-ng.exe").write_bytes(b"x")
    monkeypatch.setattr(tb, "enable_dir", lambda: str(tmp_path))
    assert tool_runner.resolve_tool("aircrack-ng").endswith("aircrack-ng.exe")
    assert tool_runner.resolve_tool("aireplay-ng").endswith("aireplay-ng.exe")
    assert tool_runner.resolve_tool("not-a-tool-here") in (None, tool_runner.shutil.which("not-a-tool-here"))


def test_run_tool_streams_and_exits(monkeypatch):
    monkeypatch.setattr(tool_runner, "resolve_tool", lambda _n: sys.executable)
    lines: list[str] = []
    done: list[int] = []
    ev = threading.Event()
    tool_runner.run_tool(["hashcat", "-c", "print('hello-tool')"],
                         on_line=lines.append,
                         on_exit=lambda rc: (done.append(rc), ev.set()))
    assert ev.wait(20), "tool did not finish in time"
    assert done == [0]
    assert any("hello-tool" in ln for ln in lines)


def test_run_tool_missing_is_honest(monkeypatch):
    monkeypatch.setattr(tool_runner, "resolve_tool", lambda _n: None)
    lines: list[str] = []
    done: list[int] = []
    tool_runner.run_tool(["aircrack-ng"], on_line=lines.append, on_exit=done.append)
    assert done == [127]
    assert any("isn't available" in ln for ln in lines)


def test_route_terminal_send_auto():
    assert tool_runner.route_terminal_send("auto", "aircrack-ng") == "tool"
    assert tool_runner.route_terminal_send("auto", "hashcat.exe") == "tool"
    assert tool_runner.route_terminal_send("auto", "scanap") == "serial"
    assert tool_runner.route_terminal_send("auto", "") == "serial"


def test_route_terminal_send_force_serial():
    # Firmware verbs can share names with local tools. An explicit serial selection takes
    # precedence.
    assert tool_runner.route_terminal_send("serial", "aircrack-ng") == "serial"
    assert tool_runner.route_terminal_send("serial", "scanap") == "serial"
    assert tool_runner.route_terminal_send("serial", "") == "serial"


def test_route_terminal_send_force_computer():
    # The computer shell is limited to known tools. An unknown command must never leak to a
    # board.
    assert tool_runner.route_terminal_send("computer", "hashcat") == "tool"
    assert tool_runner.route_terminal_send("computer", "reboot") == "no-tool"
    assert tool_runner.route_terminal_send("computer", "rm") == "no-tool"


def test_route_terminal_send_unknown_target_is_auto():
    assert tool_runner.route_terminal_send("", "aircrack-ng") == "tool"
    assert tool_runner.route_terminal_send("nonsense", "scanap") == "serial"
