"""Backup reads honor Flash Baud and default to 921600. The fake esptool runner performs no
serial I/O.
"""

from __future__ import annotations

from src.core import flash_core
from src.core.flash_engine import FlashEngine


def _capture_backup_argv(monkeypatch, *, baud):
    seen = {}

    def fake_run_stream(argv, on_line, *, result=False):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    engine = FlashEngine()
    # Supplying chip and size avoids both hardware probes.
    monkeypatch.setattr(engine, "_write_backup_meta", lambda *a, **k: None)
    ok = engine.backup("COM7", "out.bin", chip="esp32", size="4MB", baud=baud)
    assert ok is True
    return seen["argv"]


def test_backup_uses_the_passed_baud(monkeypatch):
    argv = _capture_backup_argv(monkeypatch, baud=115200)
    i = argv.index("--baud")
    assert argv[i + 1] == "115200"


def test_backup_defaults_to_921600(monkeypatch):
    seen = {}
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, *, result=False: seen.setdefault("argv", argv) or 0)
    engine = FlashEngine()
    monkeypatch.setattr(engine, "_write_backup_meta", lambda *a, **k: None)
    engine.backup("COM7", "out.bin", chip="esp32", size="4MB")
    argv = seen["argv"]
    assert argv[argv.index("--baud") + 1] == "921600"
