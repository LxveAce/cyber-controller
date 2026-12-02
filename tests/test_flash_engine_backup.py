"""FlashEngine.backup — must read the chip's REAL flash size, not a hardcoded 4 MB.

Regression for the truncated-backup data-loss bug: a fixed 0x400000 read silently produced a partial
recovery image on any >4 MB board (S3 DevKit 8 MB, T-Deck 16 MB, …). No hardware — esptool is stubbed."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from src.core import backup, flash_core, flash_engine
from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FlashEngine, FlashStatus, RestoreOutcome
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol
from tests.test_bytes_are_heard import _Reads


def test_unseen_plain_backup_tree_does_not_publish_its_stage(monkeypatch, tmp_path):
    out = tmp_path / "bk.bin"
    out.write_bytes(b"previous")

    def fake_run_stream(argv, on_line, **kwargs):
        assert kwargs["result"] is True
        Path(argv[-1]).write_bytes(b"12345678")
        return flash_core.StreamResult(0, False)

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    said = []
    engine = FlashEngine()

    assert engine.backup("TEST-PORT", out,
                         lambda percent, message: said.append((percent, message)),
                         chip="esp32", size="0x8") is False
    assert engine.status == FlashStatus.ERROR
    assert out.read_bytes() == b"previous"
    assert sorted(tmp_path.iterdir()) == [out]
    assert said[-1][0] == 0 and said[-1][1].startswith("No backup was made.")


def test_restore_writes_the_bytes_whose_sha_was_checked(tmp_path, monkeypatch):
    path = tmp_path / "backup.bin"
    path.write_bytes(b"original")
    backup.write_meta(str(path), chip="esp32", port="PORT-OF-A-TEST",
                      flash_size="0x8", size_detected=True)
    monkeypatch.setattr(backup, "path_of", lambda _name: str(path))
    handed = []
    copies = []

    def board(_port, _on_line):
        path.write_bytes(b"changed!")
        return flash_core.Board("esp32", 1)

    def tool(argv, _on_line, **_kwargs):
        handed.append(Path(argv[-1]).read_bytes())
        copies.append(Path(argv[-1]))
        return 0

    monkeypatch.setattr(flash_core, "read_board", board)
    monkeypatch.setattr(flash_core, "_run_stream", tool)
    outcome = FlashEngine().restore_outcome("PORT-OF-A-TEST", "backup.bin")
    assert (outcome.ok, handed) == (True, [b"original"])
    assert all(not copy.exists() for copy in copies)


def test_restore_refuses_with_its_own_outcome_when_copy_folder_cannot_be_made(monkeypatch):
    monkeypatch.setattr(flash_engine.tempfile, "mkdtemp", lambda **_kwargs: (_ for _ in ()).throw(
        OSError(28, "no space")))
    outcome = FlashEngine().restore_outcome("PORT-OF-A-TEST", "backup.bin")
    assert isinstance(outcome, RestoreOutcome)
    assert outcome.wrote is False


def test_restore_checks_the_private_copy_after_the_backup_changes(tmp_path, monkeypatch):
    path = tmp_path / "backup.bin"
    path.write_bytes(b"original")
    backup.write_meta(str(path), chip="esp32", port="PORT-OF-A-TEST",
                      flash_size="0x8", size_detected=True)
    monkeypatch.setattr(backup, "path_of", lambda _name: str(path))

    def copying(source, folder):
        copy = shutil.copyfile(source, Path(folder) / Path(source).name)
        path.write_bytes(b"changed!")
        return copy

    monkeypatch.setattr(flash_core, "copy_into", copying)
    monkeypatch.setattr(
        flash_core, "read_board", lambda _port, _on_line: flash_core.Board("esp32", 1)
    )
    handed = []
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, _on_line, **_kwargs: (
        handed.append(Path(argv[-1]).read_bytes()) or 0))
    outcome = FlashEngine().restore_outcome("PORT-OF-A-TEST", "backup.bin")
    assert (outcome.ok, handed) == (True, [b"original"])


@pytest.mark.parametrize("end", [1, -1, OSError(5, "tool stopped")])
def test_failed_plain_backup_keeps_the_chosen_file_and_removes_its_stage(
        monkeypatch, tmp_path, end):
    out = tmp_path / "bk.bin"
    out.write_bytes(b"previous image")
    meta = tmp_path / "bk.bin.meta"
    meta.write_text("previous metadata", encoding="utf-8")
    said = []

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"part")
        if isinstance(end, Exception):
            raise end
        return end

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    engine = FlashEngine()

    assert engine.backup("TEST-PORT", out, lambda percent, message: said.append(message),
                         chip="esp32", size="0x8") is False
    assert out.read_bytes() == b"previous image"
    assert meta.read_text(encoding="utf-8") == "previous metadata"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bk.bin", "bk.bin.meta"]
    assert said[-1] != "Backup complete"
    assert engine.status == FlashStatus.ERROR


def test_failed_stage_that_cannot_be_removed_is_named(monkeypatch, tmp_path):
    out = tmp_path / "bk.bin"
    stage = None

    def fake_run_stream(argv, on_line, **_kwargs):
        nonlocal stage
        stage = Path(argv[-1])
        stage.write_bytes(b"part")
        return 1

    def refuse_remove(path):
        raise PermissionError("still in use")

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    monkeypatch.setattr(flash_engine.os, "remove", refuse_remove)
    said = []

    assert FlashEngine().backup("TEST-PORT", out,
                                lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is False
    assert stage is not None and stage.is_file()
    assert stage.name in said[-1]
    assert str(stage) not in said[-1]
    assert "incomplete" in said[-1].lower()
    assert not out.exists()


def test_non_os_runner_fault_is_not_reported_as_a_backup_failure(monkeypatch, tmp_path):
    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"part")
        raise RuntimeError("runner bug")

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    out = tmp_path / "bk.bin"

    with pytest.raises(RuntimeError, match="runner bug"):
        FlashEngine().backup("TEST-PORT", out, chip="esp32", size="0x8")
    assert sorted(tmp_path.iterdir()) == []


def test_qt_worker_logs_a_non_os_fault(caplog):
    from src.ui.qt.flash_tab import _OpWorker

    def fail(_progress):
        raise RuntimeError("runner bug")

    _OpWorker(fail).run()

    assert "Flash operation failed" in caplog.text
    assert "runner bug" in caplog.text


@pytest.mark.parametrize("size, expected", [
    ("8", 8), ("0x8", 8), ("1MB", 1024 * 1024), ("4MB", 4 * 1024 * 1024),
])
def test_backup_size_bytes(size, expected):
    assert flash_engine._backup_size_bytes(size) == expected


@pytest.mark.parametrize("prior", [False, True], ids=["new name", "prior pair"])
def test_publish_pair_moves_both_files_and_removes_the_prior_pair(tmp_path, prior):
    stage = tmp_path / ".stage"
    stage.write_bytes(b"new image")
    Path(str(stage) + ".meta").write_bytes(b"new metadata")
    out = tmp_path / "bk.bin"
    meta = tmp_path / "bk.bin.meta"
    if prior:
        out.write_bytes(b"old image")
        meta.write_bytes(b"old metadata")

    try:
        left = flash_engine._publish_backup_pair(str(stage), str(out))
    except OSError as exc:
        pytest.fail(f"A complete pair was refused: {exc.strerror}")
    assert left == []
    assert out.is_file() and meta.is_file()
    assert out.read_bytes() == b"new image"
    assert meta.read_bytes() == b"new metadata"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bk.bin", "bk.bin.meta"]


@pytest.mark.parametrize("prior, fail_at", [
    (False, 1), (False, 2), (True, 1), (True, 2), (True, 3), (True, 4),
])
def test_publish_pair_restores_each_file_after_a_failed_rename(
        monkeypatch, tmp_path, prior, fail_at):
    stage = tmp_path / ".stage"
    stage.write_bytes(b"new image")
    staged_meta = Path(str(stage) + ".meta")
    staged_meta.write_bytes(b"new metadata")
    out = tmp_path / "bk.bin"
    meta = tmp_path / "bk.bin.meta"
    if prior:
        out.write_bytes(b"old image")
        meta.write_bytes(b"old metadata")
    replace = flash_engine.os.replace
    calls = 0

    def fail_one(src, dst):
        nonlocal calls
        calls += 1
        if calls == fail_at:
            raise OSError(5, "rename refused")
        return replace(src, dst)

    monkeypatch.setattr(flash_engine.os, "replace", fail_one)

    with pytest.raises(OSError) as failed:
        flash_engine._publish_backup_pair(str(stage), str(out))
    assert "rename refused" in str(failed.value)
    assert ".stage exists" in str(failed.value)
    assert f"bk.bin {'exists' if prior else 'is missing'}" in str(failed.value)
    assert stage.read_bytes() == b"new image"
    assert staged_meta.read_bytes() == b"new metadata"
    assert out.exists() is prior
    assert meta.exists() is prior
    if prior:
        assert out.read_bytes() == b"old image"
        assert meta.read_bytes() == b"old metadata"
    assert sorted(p.name for p in tmp_path.iterdir()) == (
        [".stage", ".stage.meta", "bk.bin", "bk.bin.meta"] if prior else
        [".stage", ".stage.meta"])


def test_backup_failure_uses_system_reason_without_raw_exception_path(monkeypatch, tmp_path):
    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"part")
        raise OSError(13, "Access denied", str(tmp_path / "private-name"))

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    said = []

    assert FlashEngine().backup("TEST-PORT", tmp_path / "bk.bin",
                                lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is False
    assert "Access denied" in said[-1]
    assert str(tmp_path) not in said[-1]
    assert "[Errno" not in said[-1]


@pytest.mark.parametrize("length", [0, 4, 8, 9])
def test_plain_backup_publishes_only_the_requested_length(monkeypatch, tmp_path, length):
    out = tmp_path / "bk.bin"

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"x" * length)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    made = FlashEngine().backup("TEST-PORT", out, chip="esp32", size="0x8")

    assert made is (length == 8)
    assert out.exists() is (length == 8)
    assert (tmp_path / "bk.bin.meta").exists() is (length == 8)
    assert sorted(p.name for p in tmp_path.iterdir()) == (
        ["bk.bin", "bk.bin.meta"] if length == 8 else [])


@pytest.mark.parametrize("existing", [False, True])
def test_metadata_failure_publishes_neither_artifact(monkeypatch, tmp_path, existing):
    out = tmp_path / "bk.bin"
    meta = tmp_path / "bk.bin.meta"
    if existing:
        out.write_bytes(b"old image")
        meta.write_text("old metadata", encoding="utf-8")

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"12345678")
        return 0

    def fail_meta(path, **kwargs):
        Path(path + ".meta").write_text("partial", encoding="utf-8")
        raise OSError(5, "metadata refused")

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    monkeypatch.setattr(backup, "write_meta", fail_meta)
    said = []

    assert FlashEngine().backup("TEST-PORT", out,
                                lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is False
    assert out.exists() is existing
    assert meta.exists() is existing
    if existing:
        assert out.read_bytes() == b"old image"
        assert meta.read_text(encoding="utf-8") == "old metadata"
    assert sorted(p.name for p in tmp_path.iterdir()) == (
        ["bk.bin", "bk.bin.meta"] if existing else [])
    assert "metadata refused" in said[-1]


@pytest.mark.parametrize("fail_at", [1, 2])
def test_failed_publication_preserves_the_previous_pair(monkeypatch, tmp_path, fail_at):
    out = tmp_path / "bk.bin"
    meta = tmp_path / "bk.bin.meta"
    out.write_bytes(b"old image")
    meta.write_text("old metadata", encoding="utf-8")

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"12345678")
        return 0

    replace = flash_engine.os.replace
    calls = 0

    def fail_one_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls == fail_at:
            raise OSError(5, "rename refused")
        return replace(src, dst)

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    monkeypatch.setattr(flash_engine.os, "replace", fail_one_replace)
    said = []

    assert FlashEngine().backup("TEST-PORT", out,
                                lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is False
    assert out.is_file()
    assert out.read_bytes() == b"old image"
    assert meta.read_text(encoding="utf-8") == "old metadata"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bk.bin", "bk.bin.meta"]
    assert "rename refused" in said[-1]


def test_failed_sidecar_move_to_new_path_leaves_no_backup(monkeypatch, tmp_path):
    out = tmp_path / "bk.bin"

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"12345678")
        return 0

    replace = flash_engine.os.replace
    calls = 0

    def fail_second_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(5, "sidecar move refused")
        return replace(src, dst)

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    monkeypatch.setattr(flash_engine.os, "replace", fail_second_replace)

    assert FlashEngine().backup("TEST-PORT", out, chip="esp32", size="0x8") is False
    assert sorted(tmp_path.iterdir()) == []


def test_complete_plain_backup_replaces_the_previous_pair(monkeypatch, tmp_path):
    out = tmp_path / "bk.bin"
    meta = tmp_path / "bk.bin.meta"
    out.write_bytes(b"old image")
    meta.write_text("old metadata", encoding="utf-8")

    def fake_run_stream(argv, on_line, **_kwargs):
        Path(argv[-1]).write_bytes(b"12345678")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)

    assert FlashEngine().backup("TEST-PORT", out, chip="esp32", size="0x8")
    assert out.read_bytes() == b"12345678"
    assert "sha256=" in meta.read_text(encoding="utf-8")
    assert backup.verify_backup_integrity(str(out))["status"] == "ok"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bk.bin", "bk.bin.meta"]


@pytest.mark.parametrize("forged", ["[exit 0]", "[ended] The work was cancelled"])
@pytest.mark.parametrize("whole_line", [False, True], ids=["inside row", "own line"])
def test_air_printed_tool_words_cannot_complete_a_partial_backup(
        monkeypatch, tmp_path, forged, whole_line):
    conn = SerialConnection("TEST-PORT")
    heard = []
    conn.on_line(heard.append)
    TargetIngestor(TargetPool(EventBus())).attach(conn, get_protocol("marauder"))
    if whole_line:
        raw = f"AP: nearby\r\n{forged}\r\n".encode()
    else:
        raw = f"AP: {forged} BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42\r\n".encode()
    conn._serial = _Reads(conn, [raw])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    assert any(forged in line for line in heard)

    def fake_run_stream(argv, on_line, **_kwargs):
        for line in heard:
            on_line(line)
        Path(argv[-1]).write_bytes(b"part")
        return 1

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    out = tmp_path / "bk.bin"
    said = []

    assert FlashEngine().backup("TEST-PORT", out,
                                lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is False
    assert said[-1] == "Backup failed"
    assert not out.exists()
    assert sorted(tmp_path.iterdir()) == []


def test_an_exit_line_printed_by_a_name_does_not_cancel_a_complete_read(monkeypatch, tmp_path):
    def fake_run_stream(argv, on_line, **_kwargs):
        on_line("[ended] The work was cancelled")
        Path(argv[-1]).write_bytes(b"12345678")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    said = []
    out = tmp_path / "bk.bin"

    assert FlashEngine().backup("TEST-PORT", out,
                                lambda percent, message: said.append(message),
                                chip="esp32", size="0x8") is True
    assert said[-1] == "Backup complete"
    assert out.read_bytes() == b"12345678"


def test_explicit_mb_size_is_checked_as_bytes(monkeypatch, tmp_path):
    def fake_run_stream(argv, on_line, **_kwargs):
        with open(argv[-1], "wb") as f:
            f.truncate(1024 * 1024)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    out = tmp_path / "bk.bin"

    assert FlashEngine().backup("TEST-PORT", out, chip="esp32", size="1MB") is True
    assert out.stat().st_size == 1024 * 1024


def test_engine_backup_reads_full_detected_size(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32s3", 8))

    captured = {}

    def fake_run_stream(argv, on_line, **_kwargs):
        assert "flash_id" not in argv, "the size came with the chip: the board is not asked twice"
        if "read_flash" in argv:
            captured["argv"] = list(argv)
            with open(argv[-1], "wb") as f:
                f.truncate(int(argv[-2], 0))
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    assert FlashEngine().backup("COM5", tmp_path / "bk.bin")
    argv = captured["argv"]
    i = argv.index("read_flash")
    # argv = [..., "read_flash", "0x0", <size>, <out>]
    assert argv[i + 2] == "0x800000", f"expected a full 8 MB read, got {argv[i + 2]}"


def test_engine_backup_falls_back_to_4mb_when_undetected(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", None))

    captured = {}

    def fake_run_stream(argv, on_line, **_kwargs):
        if "read_flash" in argv:
            captured["argv"] = list(argv)
            with open(argv[-1], "wb") as f:
                f.truncate(int(argv[-2], 0))
        return 0  # the board gave its chip and no size

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    assert FlashEngine().backup("COM5", tmp_path / "bk.bin")
    a = captured["argv"]
    i = a.index("read_flash")
    assert a[i + 2] == "0x400000"  # no regression for undetectable / 4 MB boards


def test_engine_backup_warns_loudly_when_size_undetected(monkeypatch, tmp_path):
    """A detection MISS must be loud: the completion status carries a truncation caveat instead of a
    clean "Backup complete" — a silent 4 MB read of a larger board is the data-loss this path guards."""
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", None))
    def fake_run_stream(argv, on_line, **_kwargs):
        with open(argv[-1], "wb") as f:
            f.truncate(int(argv[-2], 0))
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)

    statuses: list[str] = []
    ok = FlashEngine().backup("COM5", tmp_path / "bk.bin",
                              progress_callback=lambda pct, msg: statuses.append(msg))
    assert ok
    assert any("truncated" in s.lower() for s in statuses), statuses
    assert not any(s == "Backup complete" for s in statuses)  # must NOT read as a clean full backup


def test_engine_backup_honors_explicit_size(monkeypatch, tmp_path):
    """An explicit size still wins (no detection call needed)."""
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", None))
    captured = {}

    def fake_run_stream(argv, on_line, **_kwargs):
        if "flash_id" in argv:
            raise AssertionError("must not detect when size is explicit")
        if "read_flash" in argv:
            captured["argv"] = list(argv)
            with open(argv[-1], "wb") as f:
                f.truncate(int(argv[-2], 0))
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    assert FlashEngine().backup("COM5", tmp_path / "bk.bin", size="0x200000")
    a = captured["argv"]
    i = a.index("read_flash")
    assert a[i + 2] == "0x200000"


def test_engine_backup_writes_a_self_documenting_meta_sidecar(monkeypatch, tmp_path):
    """A successful backup drops a <backup>.meta so the image isn't an opaque blob — chip, flash size,
    whether the size was detected, and a SHA-256 — the same key=value format src.core.backup reads."""
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32s3", 8))

    def fake_run_stream(argv, on_line, **_kwargs):
        if "flash_id" in argv:
            on_line("Detected flash size: 8MB")
        if "read_flash" in argv:
            with open(argv[-1], "wb") as f:   # a real file so the sha256 can be computed
                f.truncate(int(argv[-2], 0))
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
    """When the flash size was a 4 MB GUESS, the sidecar records size_detected=False so a later restore
    can warn that a >4 MB board's image may be truncated."""
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32", None))

    def fake_run_stream(argv, on_line, **_kwargs):
        if "read_flash" in argv:
            with open(argv[-1], "wb") as f:
                f.truncate(int(argv[-2], 0))
        return 0  # the board gave no size -> the size is a guess

    monkeypatch.setattr(flash_core, "_run_stream", fake_run_stream)
    out = tmp_path / "bk2.bin"
    assert FlashEngine().backup("COM5", out)
    text = (tmp_path / "bk2.bin.meta").read_text(encoding="utf-8")
    assert "size_detected=False" in text
    assert "flash_size=0x400000" in text


# -- the board is asked first, and is not taken for an ESP32 -------------------------------------

PORT = "PORT-OF-A-TEST"
REASONS = (flash_core.NO_ANSWER, flash_core.NO_PORT, flash_core.NO_TOOL, flash_core.UNKNOWN_CHIP,
           flash_core.NOT_READ, "")


def _asked(monkeypatch, board):
    """Stand in for the reading of the board and for every esptool call, and give what ran. A
    board of None is a board that must not be asked."""
    ran: list[list[str]] = []

    def read_board(port, on_line):
        if board is None:
            pytest.fail("the board was asked although the chip was given")
        return board

    def run_stream(argv, on_line, **_kwargs):
        ran.append(list(argv))
        if "flash_id" in argv:
            on_line("Detected flash size: 16MB")
        if "read_flash" in argv:
            with open(argv[-1], "wb") as f:
                f.truncate(int(argv[-2], 0))
        return 0

    monkeypatch.setattr(flash_core, "read_board", read_board)
    monkeypatch.setattr(flash_core, "detect_chip",
                        lambda port, on_line: pytest.fail("the older question was asked"))
    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    return ran


@pytest.mark.parametrize("why", REASONS)
def test_a_backup_of_a_board_that_cannot_be_read_reads_nothing(monkeypatch, tmp_path, why):
    """It used to go on as if the board were an ESP32."""
    ran = _asked(monkeypatch, flash_core.Board(None, None, why, "its own word"))
    said: list = []
    engine = FlashEngine()

    made = engine.backup(PORT, tmp_path / "bk.bin", progress_callback=lambda *now: said.append(now))

    assert made is False and ran == [], "no esptool call follows a reading that named no chip"
    assert said[-1][0] == 0 and said[-1][1].startswith("No backup was made. ")
    assert engine.status == FlashStatus.ERROR
    assert not (tmp_path / "bk.bin.meta").exists()


@pytest.mark.parametrize("why", REASONS)
def test_an_erase_of_a_board_that_cannot_be_read_erases_nothing(monkeypatch, why):
    ran = _asked(monkeypatch, flash_core.Board(None, None, why, "its own word"))
    said: list = []
    engine = FlashEngine()

    erased = engine.erase(PORT, progress_callback=lambda *now: said.append(now))

    assert erased is False and ran == []
    assert said[-1][0] == 0 and said[-1][1].startswith("Nothing was erased. ")
    assert engine.status == FlashStatus.ERROR


def test_the_words_of_a_backup_and_an_erase_that_did_not_start(monkeypatch, tmp_path):
    silent = flash_core.Board(None, None, flash_core.NO_ANSWER, "No serial data received.")
    taken = flash_core.Board(None, None, flash_core.NO_PORT, "Access is denied.")
    said: list = []
    _asked(monkeypatch, silent)
    FlashEngine().backup(PORT, tmp_path / "bk.bin", progress_callback=lambda *now: said.append(now))
    _asked(monkeypatch, taken)
    FlashEngine().erase(PORT, progress_callback=lambda *now: said.append(now))

    assert [words for _percent, words in said] == [
        "No backup was made. The board did not answer, so its chip is not known. Hold BOOT while "
        "you start it again, and check the cable and the port.",
        "Nothing was erased. The port PORT-OF-A-TEST could not be opened, so the board was not "
        "asked. Another program may have it open, or the board is no longer plugged in. The "
        "system said: Access is denied."]


@pytest.mark.parametrize("doing", ["flash", "backup", "erase"])
@pytest.mark.parametrize("why", REASONS)
def test_holding_boot_is_said_for_a_board_that_did_not_answer_and_for_nothing_else(doing, why):
    from src.core import flash_engine

    words = flash_engine._board_not_read(PORT, flash_core.Board(None, None, why, "x"), doing)

    assert ("BOOT" in words) is (why in (flash_core.NO_ANSWER, ""))
    assert words.startswith(flash_engine._NOT_DONE[doing] + " ")


def test_a_backup_takes_the_size_of_the_flash_from_the_reading_of_the_board(monkeypatch, tmp_path):
    """One connection to the board where there were two. And a size the old table of sizes did
    not have is read in full, where it used to be cut to 4 MB."""
    ran = _asked(monkeypatch, flash_core.Board("esp32s3", 64))

    assert FlashEngine().backup(PORT, tmp_path / "bk.bin", baud=115200)

    assert ran[0][:-1] == flash_core.esptool_argv(
        "--chip", "esp32s3", "--port", PORT, "--baud", "115200",
        "read_flash", "0x0", "0x4000000")
    assert Path(ran[0][-1]).parent == tmp_path
    assert Path(ran[0][-1]) != tmp_path / "bk.bin"
    assert (tmp_path / "bk.bin").stat().st_size == 0x4000000


def test_an_erase_goes_to_the_chip_the_board_said_it_is(monkeypatch):
    ran = _asked(monkeypatch, flash_core.Board("esp32c3", 4))
    said: list = []

    assert FlashEngine().erase(PORT, progress_callback=lambda *now: said.append(now))

    assert ran == [flash_core.esptool_argv("--chip", "esp32c3", "--port", PORT, "erase_flash")]
    assert said[-1] == (100, "Erase complete")


def test_a_chip_that_is_given_is_taken_as_given(monkeypatch, tmp_path):
    """The board is not asked what it is. A backup still asks for the size of the flash."""
    ran = _asked(monkeypatch, None)

    assert FlashEngine().erase(PORT, chip="esp32c6")
    assert FlashEngine().backup(PORT, tmp_path / "bk.bin", chip="esp32c6", baud=115200)

    assert ran == [
        flash_core.esptool_argv("--chip", "esp32c6", "--port", PORT, "erase_flash"),
        flash_core.esptool_argv("--chip", "esp32c6", "--port", PORT, "flash_id"),
        flash_core.esptool_argv("--chip", "esp32c6", "--port", PORT, "--baud", "115200",
                                "read_flash", "0x0", "0x1000000", ran[-1][-1])]
    assert Path(ran[-1][-1]).parent == tmp_path
    assert Path(ran[-1][-1]) != tmp_path / "bk.bin"
    assert (tmp_path / "bk.bin").stat().st_size == 0x1000000
