"""A fixed 4 MB read can silently truncate a larger board's backup. A stub replaces esptool
and no hardware is used.
"""

from __future__ import annotations

from src.core import flash_core
from src.core.flash_engine import FlashEngine


def test_engine_backup_reads_full_detected_size(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_core, "detect_chip", lambda port, on_line: "esp32s3")

    captured = {}

    def fake_run_stream(argv, on_line):
        if "flash_id" in argv:
            on_line("Detected flash size: 8MB")
            return 0
        if "read_flash" in argv:
            captured["argv"] = list(argv)
            return 0
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    assert FlashEngine().backup("COM5", tmp_path / "bk.bin")
    argv = captured["argv"]
    i = argv.index("read_flash")
    # argv = [..., "read_flash", "0x0", <size>, <out>]
    assert argv[i + 2] == "0x800000", f"expected a full 8 MB read, got {argv[i + 2]}"


def test_engine_backup_falls_back_to_4mb_when_undetected(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_core, "detect_chip", lambda port, on_line: "esp32")

    captured = {}

    def fake_run_stream(argv, on_line):
        if "read_flash" in argv:
            captured["argv"] = list(argv)
        return 0  # flash_id emits nothing parseable

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    assert FlashEngine().backup("COM5", tmp_path / "bk.bin")
    a = captured["argv"]
    i = a.index("read_flash")
    assert a[i + 2] == "0x400000"


def test_engine_backup_warns_loudly_when_size_undetected(monkeypatch, tmp_path):
    """Warn about possible truncation whenever size detection fails."""
    monkeypatch.setattr(flash_core, "detect_chip", lambda port, on_line: "esp32")
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line: 0)  # flash_id emits nothing

    statuses: list[str] = []
    ok = FlashEngine().backup("COM5", tmp_path / "bk.bin",
                              progress_callback=lambda pct, msg: statuses.append(msg))
    assert ok
    assert any("truncated" in s.lower() for s in statuses), statuses
    assert not any(s == "Backup complete" for s in statuses)


def test_engine_backup_honors_explicit_size(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_core, "detect_chip", lambda port, on_line: "esp32")
    captured = {}

    def fake_run_stream(argv, on_line):
        if "flash_id" in argv:
            raise AssertionError("must not detect when size is explicit")
        if "read_flash" in argv:
            captured["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    assert FlashEngine().backup("COM5", tmp_path / "bk.bin", size="0x200000")
    a = captured["argv"]
    i = a.index("read_flash")
    assert a[i + 2] == "0x200000"


def test_engine_backup_writes_a_self_documenting_meta_sidecar(monkeypatch, tmp_path):
    """Restore reads the chip, size, detection flag and digest from a key=value sidecar."""
    monkeypatch.setattr(flash_core, "detect_chip", lambda port, on_line: "esp32s3")

    def fake_run_stream(argv, on_line):
        if "flash_id" in argv:
            on_line("Detected flash size: 8MB")
        if "read_flash" in argv:
            with open(argv[-1], "wb") as f:   # a real file so the sha256 can be computed
                f.write(b"\xff" * 2048)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    out = tmp_path / "bk.bin"
    assert FlashEngine().backup("COM5", out)
    meta = tmp_path / "bk.bin.meta"
    assert meta.is_file(), "backup must write a .meta sidecar"
    text = meta.read_text(encoding="utf-8")
    assert "chip=esp32s3" in text
    assert "port=COM5" in text
    assert "flash_size=0x800000" in text
    assert "size_detected=True" in text
    assert "sha256=" in text and len([ln for ln in text.splitlines() if ln.startswith("sha256=")]) == 1


def test_engine_backup_meta_flags_an_undetected_size(monkeypatch, tmp_path):
    """Record a guessed size so restore can warn about possible truncation."""
    monkeypatch.setattr(flash_core, "detect_chip", lambda port, on_line: "esp32")

    def fake_run_stream(argv, on_line):
        if "read_flash" in argv:
            with open(argv[-1], "wb") as f:
                f.write(b"\x00" * 512)
        return 0  # flash_id emits nothing parseable -> size is a guess

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    out = tmp_path / "bk2.bin"
    assert FlashEngine().backup("COM5", out)
    text = (tmp_path / "bk2.bin.meta").read_text(encoding="utf-8")
    assert "size_detected=False" in text
    assert "flash_size=0x400000" in text
