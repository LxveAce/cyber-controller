from functools import partial
from pathlib import Path

import pytest

from src.core import backup, firmware_files, flash_core, kept_files, tool_process
from src.core.flash_engine import ASKED, FirmwareProfile, FlashEngine
from tests.esp_image_vectors import MIB, merged_image_bytes
from tests.golden.flash.endings.harness import Case, Ended, FakeRunner, Run

PORT = "PORT-OF-A-TEST"
PROFILE = Path(__file__).resolve().parents[4] / "src/config/profiles/m5launcher.json"
CHIP = "Chip is ESP32-S3 (QFN56) (revision v0.2)"
SIZE = "Detected flash size: 4MB"
WRITING = "Writing at 0x00000000... (100 %)"
ERASING = "Erasing flash (this may take a while)..."
WROTE = (WRITING, "Wrote 1048576 bytes at 0x00000000 in 1.0 seconds.")
VERIFIED = (*WROTE, "Hash of data verified.")
RESET = ("esptool.py can not exit the download mode over USB. To run the app, reset the chip "
         "manually.")
FAILURE = "A fatal error occurred: No serial data received."


def _runs(job: str) -> dict[str, Run | None]:
    runs = {
        "not-started": Run((), "not started"),
        "stopped-before-start": Run((), "stopped before the start"),
        "another-board": Run((), "another board"),
        "raises": Run((), "raises"),
        "raises-outside": None,
    }
    starts = {"": ()}
    if job != "backup":
        runs["stopped-before-mark"] = None
        starts["-writing"] = (ERASING if job == "erase" else WRITING,)

    if job == "backup":
        good = ("Read 4194304 bytes from 0x00000000 in 10.0 seconds.",)
        runs["short-file"] = Run((), 0, leaves=MIB)
    elif job == "erase":
        good = (ERASING, "Chip erase completed successfully in 1.0s")
    else:
        good = VERIFIED
        runs["ended-0-no-hash"] = Run(WROTE, 0)
        runs["ends-in-download-mode"] = Run((*VERIFIED, RESET), 1)
        if job != "restore":
            runs["needs-more-flash"] = Run((SIZE, *VERIFIED), 0)

    for gone, suffix in ((True, ""), (False, "-not-gone")):
        runs["ended-0" + suffix] = Run(good, 0, gone, 4 * MIB if job == "backup" else None)
        for stage, lines in starts.items():
            for cut in ("silent", "cancelled", "output held"):
                runs[cut.replace(" ", "-") + stage + suffix] = Run(lines, cut, gone)
            runs["ended-2" + stage + suffix] = Run((*lines, FAILURE), 2, gone)
    return runs


def _image(large: bool) -> bytes:
    return merged_image_bytes(chip="esp32s3", flash_size_bytes=(8 if large else 4) * MIB)[0]


def _release(monkeypatch, tmp_path, large):
    name = "Launcher-m5stack-cardputer.bin"

    def latest(api_url):
        return "v2.8.0", [{"name": name, "browser_download_url": f"https://example.invalid/{name}"}]

    def download(variant, cache, on_line):
        path = tmp_path / variant["name"]
        path.write_bytes(_image(large))
        return str(path)

    monkeypatch.setattr(flash_core, "_github_latest", latest)
    monkeypatch.setattr(flash_core, "download_variant_image", download)
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    return FirmwareProfile.from_file(PROFILE)


def _drive(job: str, ending: str, run: Run | None, monkeypatch: pytest.MonkeyPatch,
           tmp_path: Path) -> Ended:
    engine = FlashEngine()
    large = ending == "needs-more-flash"
    board = Run((CHIP,) if large else (CHIP, SIZE), 0)

    def cancel():
        if engine.cancel(PORT, meant=True) != ASKED:
            pytest.fail(f"{job}/{ending} did not accept the stop")

    runs = (board, run) if run else (board,)
    runner = FakeRunner(*runs, cancel=cancel)
    monkeypatch.setattr(tool_process, "run", runner)
    monkeypatch.setattr(flash_core, "esptool_version", lambda: "4.7.0")
    monkeypatch.setattr(kept_files.Kept, "folder", lambda self: str(tmp_path))
    said = []

    def raises(*args, **kwargs):
        raise RuntimeError("Stream failure")

    def progress(percent, message):
        said.append((percent, message))
        if message == "[exit 0]" and len(runner.limits) == 1:
            if ending == "stopped-before-mark":
                cancel()
            if ending == "raises-outside":
                monkeypatch.setattr(flash_core, "_run_stream", raises)

    options = dict(progress_callback=progress, same_board=runner.same_board)
    if job == "flash":
        outcome = engine.flash_outcome(PORT, _release(monkeypatch, tmp_path, large), **options)
    elif job == "backup":
        outcome = engine.backup_outcome(PORT, **options)
    elif job == "restore":
        path = Path(backup.folder()) / "kept.bin"
        path.write_bytes(bytes(MIB))
        digest = backup.write_meta(str(path), chip="esp32s3", port=PORT,
                                   flash_size=hex(MIB), size_detected=True)
        outcome = engine.restore_outcome(PORT, path.name, sha256=digest, **options)
    elif job == "erase":
        outcome = engine.erase_outcome(PORT, **options)
    else:
        path = Path(firmware_files.folder()) / "mine.bin"
        path.write_bytes(_image(large))
        digest = flash_core._sha256_file(str(path))
        outcome = engine.flash_file_outcome(PORT, path.name, sha256=digest, **options)

    assert all(limit is None for limit in runner.limits), (
        f"{job}/{ending} now needs timed out rows for {runner.limits}")
    assert len(runner.limits) == (2 if run else 1), (job, ending, outcome)
    assert "flash_id" in runner.started[0], (job, ending, runner.started[0])
    fields = ("ok", "message", "stopped", "wrote", "verified", "started")
    return Ended({k: getattr(outcome, k) for k in fields if hasattr(outcome, k)},
                 said[-1] if said else None)


CASES: dict[str, dict[str, Case]] = {
    job: {ending: Case(run, partial(_drive, job, ending, run))
          for ending, run in _runs(job).items()}
    for job in ("flash", "backup", "restore", "erase", "own-file")
}
