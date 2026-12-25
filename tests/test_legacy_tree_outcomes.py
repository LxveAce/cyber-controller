"""Owned runner outcomes for the legacy RTL and Orbic write paths."""

import pytest

from src.core import flash_core, tool_process
from src.core.backends import adb_backend
from src.core.backends import rtl8720_backend as rtl


class FakeTree:
    def __init__(self, gone):
        self.seen_gone = gone

    def gone(self):
        return self.seen_gone


@pytest.mark.parametrize("operation", ["read", "write"])
@pytest.mark.parametrize("code,gone", [
    (0, True), (0, False), (tool_process.CANCELLED, True),
    (tool_process.TIMED_OUT, True),
])
def test_legacy_rtl_paths_use_tree_outcome(monkeypatch, tmp_path, operation, code, gone):
    program = "/fake/rtltool.py"
    tree = FakeTree(gone)
    monkeypatch.setattr(rtl, "find_rtltool", lambda explicit=None: program)
    monkeypatch.setattr(rtl, "find_flash_loader", lambda *args, **kwargs: None)

    def run(argv, on_line, **_kwargs):
        assert operation == ("read" if "rf" in argv else "write")
        if not tree.gone():
            on_line(tool_process.RunnerNotice(f"[note] {tool_process.NOT_SEEN_GONE}"))
        return code

    monkeypatch.setattr(tool_process, "run", run)
    lines = []
    if operation == "read":
        answer = rtl.read_flash("PORT-OF-A-TEST", str(tmp_path / "dump.bin"),
                                on_line=lines.append, tool=program)
    else:
        image = tmp_path / "image.bin"
        image.write_bytes(b"stand-in image")
        answer = rtl.write_flash("PORT-OF-A-TEST", str(image),
                                 on_line=lines.append, tool=program,
                                 mark=tool_process._write_mark("a write of the test", lambda: True))

    expected = flash_core.tool_ended(code, program, seen_gone=gone, whole=600,
                                     writes_board=operation == "write")
    assert answer == (code if code != 0 else (0 if gone else 1))
    if operation == "read":
        assert expected.wrote is False
        assert "board" not in expected.message
    if expected.ok:
        assert not any(line.startswith("[error] ") for line in lines)
    else:
        assert lines[-1] == f"[error] {expected.message}"


@pytest.mark.parametrize("code,gone", [
    (0, True), (0, False), (tool_process.CANCELLED, True),
    (tool_process.TIMED_OUT, True),
])
def test_orbic_installer_uses_tree_outcome(monkeypatch, code, gone):
    program = "installer-stand-in"
    tree = FakeTree(gone)
    monkeypatch.setattr(adb_backend, "find_installer", lambda *args, **kwargs: program)

    def run(argv, on_line, **_kwargs):
        assert argv[0] == program
        if not tree.gone():
            on_line(tool_process.RunnerNotice(f"[note] {tool_process.NOT_SEEN_GONE}"))
        return code

    monkeypatch.setattr(tool_process, "run", run)
    lines = []
    answer = adb_backend.install_orbic_network(
        "stand-in-password", lines.append, allow_provision=False,
        mark=tool_process._write_mark("an install of the test", lambda: True)).code
    expected = flash_core.tool_ended(code, program, seen_gone=gone)
    assert answer == (code if code != 0 else (0 if gone else 1))
    if expected.ok:
        assert not any(line.startswith("[error] ") for line in lines)
    else:
        assert lines[-1] == f"[error] {expected.message}"
