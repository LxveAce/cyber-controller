"""Backup reads honor Flash Baud and default to 921600. The fake esptool runner performs no
serial I/O.
"""

from __future__ import annotations

from src.core import flash_core
from src.core.flash_engine import FlashEngine


def _capture_backup_argv(monkeypatch, tmp_path, *, baud):
    seen = {}

    def fake_run_stream(argv, on_line, *, result=False):
        seen["argv"] = argv
        with open(argv[-1], "wb") as f:
            f.write(b"12345678")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    engine = FlashEngine()
    # Supplying chip and size avoids both hardware probes.
    ok = engine.backup("COM7", tmp_path / "out.bin", chip="esp32", size="0x8", baud=baud)
    assert ok is True
    assert seen["argv"][-1] != str(tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == b"12345678"
    return seen["argv"]


def test_backup_uses_the_passed_baud(monkeypatch, tmp_path):
    argv = _capture_backup_argv(monkeypatch, tmp_path, baud=115200)
    i = argv.index("--baud")
    assert argv[i + 1] == "115200"


def test_backup_defaults_to_921600(monkeypatch, tmp_path):
    seen = {}
    def fake_run_stream(argv, on_line, *, result=False):
        seen["argv"] = argv
        with open(argv[-1], "wb") as f:
            f.write(b"12345678")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    engine = FlashEngine()
    assert engine.backup("COM7", tmp_path / "out.bin", chip="esp32", size="0x8")
    argv = seen["argv"]
    assert argv[argv.index("--baud") + 1] == "921600"
    assert argv[-1] != str(tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == b"12345678"
