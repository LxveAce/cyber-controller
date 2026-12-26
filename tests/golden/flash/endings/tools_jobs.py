"""Flash outcomes and progress with simulated releases, programs and runner endings."""

import io
import shutil
import tarfile
import tempfile
from contextlib import nullcontext
from functools import partial
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core import (
    downloads,
    firmware_file,
    flash_backends,
    flash_core,
    qflipper_tool,
    releases,
    tool_process,
)
from src.core.backends import rtl8720_backend as rtl
from src.core.flash_engine import ASKED, CANNOT_STOP, NOT_MEANT, FirmwareProfile, FlashEngine
from tests import tool_file_vectors as files
from tests.golden.flash.endings.esptool_jobs import CHIP, PORT, SIZE
from tests.golden.flash.endings.harness import Case, Ended, FakeRunner, Run

BACKENDS = {
    "qflipper": "qflipper",
    "dfu-util": "dfu",
    "cc2538-bsl": "cc2538_bsl",
    "hackrf-spiflash": "hackrf_spiflash",
    "nrfutil": "nrf_dfu",
    "nrfutil-package": "nrf_dfu",
    "realtek": "rtl8720",
    "qflipper-esptool-way": "esptool",
    "no-handler": "unknown",
}
PORTLESS = ("dfu-util", "hackrf-spiflash")
WRITING = ("Writing firmware 25%",)
GOOD = {
    "qflipper": ("Success: firmware written",),
    "dfu-util": ("Download complete",),
    "cc2538-bsl": ("Write complete",),
    "hackrf-spiflash": ("Write complete",),
    "nrfutil": ("Upload complete",),
    "nrfutil-package": ("Package created",),
    "realtek": ("verifying km0 km4 and app blocks....ok.", "done."),
}
IMAGE = "km0_km4_image2.bin"


def _runs(job: str) -> dict[str, Run | None]:
    if job == "no-handler":
        return {"unknown-backend": None}
    if job == "qflipper-esptool-way":
        return {
            "ended-0": Run(GOOD["qflipper"], 0),
            "ended-2": Run((), 2),
            "cancelled": Run((), "cancelled"),
            "silent": Run((), "silent"),
        }

    good = GOOD[job]
    package = job == "nrfutil-package"
    realtek = job == "realtek"
    runs: dict[str, Run | None] = {
        "not-started": Run((), "not started"),
        "raises": Run((), "raises"),
    }
    if not realtek:
        runs["stopped-before-start"] = Run((), "stopped before the start")
        runs["raises-outside"] = None
    for gone, suffix in ((True, ""), (False, "-not-gone")):
        for cut in ("silent", "output held", "timed out" if realtek else "cancelled"):
            runs[cut.replace(" ", "-") + suffix] = Run((), cut, gone)
        runs["ended-0" + suffix] = Run(good, 0, gone, leaves=64 if package else None)
        runs["ended-2" + suffix] = Run((), 2, gone)

    if package:
        runs["ended-0-no-file"] = Run(good, 0)
        runs["write-not-started"] = Run((), "not started")
        runs["write-ended-2"] = Run((), 2)
        runs["write-cancelled"] = Run((), "cancelled")
        runs["write-silent"] = Run((), "silent")
        runs["write-ended-0-not-gone"] = Run(GOOD["nrfutil"], 0, gone=False)
        return runs

    runs["ended-2-writing"] = Run(WRITING, 2)
    runs["ended-2-good"] = Run(good, 2)
    runs["silent-writing"] = Run((*WRITING, "Writing firmware 75%"), "silent")
    if not realtek:
        runs["cancelled-writing"] = Run(WRITING, "cancelled")
    if job in PORTLESS:
        runs["tool-busy"] = None
    else:
        runs["port-busy"] = None
        runs["another-board"] = Run((), "another board")
    runs["no-tool"] = runs["stopped-before-mark"] = None
    runs["no-digest"] = runs["file-changed"] = Run(good, 0)
    runs["stopped-in-download"] = runs["wrong-digest"] = None
    if job in ("qflipper", "cc2538-bsl", "nrfutil"):
        runs["no-folder"] = None
    if job in ("cc2538-bsl", "realtek"):
        runs.update(dict.fromkeys((
            "stopped-before-release", "no-release", "stopped-in-release",
            "download-refused", "not-downloaded",
        )))
    if job == "cc2538-bsl":
        runs.update(dict.fromkeys((
            "pre-backup", "no-file-in-profile", "no-source", "several-builds",
            "empty-file", "wrong-kind", "named-bin",
        )))
    elif job == "qflipper":
        runs.update(dict.fromkeys((
            "flipper-busy", "stopped-in-fetch", "not-fetched", "no-firmware-in-package",
            "empty-firmware",
        )))
        runs["silent-not-gone-no-port"] = Run((), "silent", gone=False)
    elif job == "nrfutil":
        runs["transport"] = None
        runs["ended-0-failed"] = Run(("Failed to upgrade target.",), 0)
    elif realtek:
        runs.update(dict.fromkeys((
            "no-downloads-folder", "another-board-at-mark", "bundle-not-whole",
            "loader-missing", "tool-gone", "configured-tool-gone", "loader-not-copied",
        )))
        runs["ended-0-unread"] = Run((), 0)
        runs["ended-0-no-checksum"] = Run(good[1:], 0)
        runs["ended-0-no-done"] = Run(good[:1], 0)
        runs["wrong-digest-last"] = None
        runs["loader-copied"] = Run(good, 0)
        runs["ended-0-failed"] = Run((*good, "failed."), 0)
        runs["ended-0-no-sync"] = Run((*good, "** sync timeout."), 0)
        runs["cannot-stop"] = runs["empty-bundle-file"] = runs["no-dll"] = Run(good, 0)
    return runs


def _flipper(path: Path, firmware: bytes) -> bytes:
    with tarfile.open(path, "w:gz") as package:
        member = tarfile.TarInfo("f7-update-x/firmware.dfu")
        member.size = len(firmware)
        package.addfile(member, io.BytesIO(firmware))
    return path.read_bytes()


def _files(job, ending, folder):
    if job == "realtek":
        bundle = {name: b"Z" * 64 for name in (*rtl.AMBD_BUNDLE_FILES, rtl.FLASH_LOADER_NAME)}
        if ending == "bundle-not-whole":
            del bundle[IMAGE]
        if ending in ("loader-missing", "loader-not-copied", "loader-copied"):
            del bundle[rtl.FLASH_LOADER_NAME]
        if ending == "empty-bundle-file":
            bundle[IMAGE] = b""
        return bundle
    if job in ("qflipper", "qflipper-esptool-way"):
        path = folder / "update.tgz"
        if ending == "empty-firmware":
            return {path.name: _flipper(path, b"")}
        return {path.name: files.flipper_package(path).read_bytes()}
    if job == "nrfutil":
        return {"firmware.zip": files.nrf_package(folder / "firmware.zip").read_bytes()}
    if job == "dfu-util" or ending == "wrong-kind":
        return {"firmware.dfu": files.dfuse_file()}
    if job == "hackrf-spiflash":
        return {"firmware.bin": b"Z" * 64}
    if ending == "several-builds":
        return {"one.hex": files.INTEL_HEX, "two.hex": files.INTEL_HEX}
    name = "firmware.bin" if ending == "named-bin" else "firmware.hex"
    return {name: b"" if ending == "empty-file" else files.INTEL_HEX}


def _no_space(*args, **kwargs):
    raise OSError(28, "No space left on device")


def _release(job, ending, monkeypatch, folder, cancel, paths):
    data = _files(job, ending, folder)
    builds = []
    for name, content in data.items():
        build = {"name": name, "url": f"https://example.invalid/{name}"}
        if ending != "no-digest":
            digest = sha256(content).hexdigest()
            build["sha256"] = digest
            if ending == "wrong-digest" or (
                    ending == "wrong-digest-last" and name == rtl.FLASH_LOADER_NAME):
                build["sha256"] = "0" * 64
                # The archive headers contain the time the zip or tar was made.
                if job in ("qflipper", "nrfutil"):
                    paths[digest] = "<archive digest>"
        builds.append(build)

    def latest():
        if ending == "no-release":
            raise releases.NotAsked(releases.NO_RELEASE)
        if ending == "stopped-in-release":
            cancel()
        return "v1", builds

    def profile(core_id):
        if ending == "stopped-before-release":
            cancel()
        return SimpleNamespace(
            latest_release=latest, backend="qflipper" if job == "qflipper-esptool-way" else "",
            variants_for_chip=lambda assets, chip: assets, has_boot_chain=lambda chip: True,
            support_files=lambda chip, cache, on_line: {},
        )

    def download(url, cache, name, on_line):
        if ending == "stopped-in-download":
            cancel()
            raise downloads.Cancelled
        if ending == "download-refused":
            raise downloads.Refused("Nothing was written. The download was refused.")
        if ending == "not-downloaded":
            raise OSError("Download failed")
        path = Path(cache) / name
        path.write_bytes(data[name])
        copy = flash_core._handed(str(path))
        paths[str(Path(copy).parent)] = "<folder>"
        return copy

    def download_image(build, cache, on_line):
        # Only a kept copy gives the alternate Flipper route a final success message.
        if job == "qflipper-esptool-way":
            taken = flash_core._ONLY_KEPT.get()
            if taken is None:
                raise OSError("Offline")
            taken.append(downloads.Record(build["url"], build["sha256"], len(data[build["name"]]),
                                          "20240102_030405", release="v1"))
        return download(build["url"], cache, build["name"], on_line)

    monkeypatch.setattr(flash_core, "PROFILES", {"fw": object()})
    monkeypatch.setattr(flash_core, "get_profile", profile)
    monkeypatch.setattr(flash_core, "cache_dir",
                        _no_space if ending == "no-downloads-folder" else lambda: str(folder))
    monkeypatch.setattr(flash_core, "download_variant_image", download_image)
    monkeypatch.setattr(flash_core, "download_to", download)


def _programs(job, ending, monkeypatch, folder, cancel, paths):
    for variable in ("CC_QFLIPPER_AUTOFETCH", "CC_QFLIPPER", "CYBERC_AMEBAD_TOOL"):
        monkeypatch.delenv(variable, raising=False)

    def which(name):
        if ending == "no-tool":
            return None
        path = str(folder / name)
        paths[path] = name
        return path

    def fetch(on_line):
        if ending == "stopped-in-fetch":
            cancel()
        raise OSError("Fetch failed")

    cli = which("qFlipper-cli")
    if ending in ("stopped-in-fetch", "not-fetched"):
        cli = None
        monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")
    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda: qflipper_tool.QFlipperTools(
        cli=cli, gui=None, source="PATH"))
    monkeypatch.setattr(qflipper_tool, "provision_qflipper", fetch)
    if job != "realtek":
        return

    def cannot_copy(source, dest):
        raise PermissionError("Cannot copy loader")

    tool = which("ImageTool.exe")
    if ending == "configured-tool-gone":
        monkeypatch.setenv("CYBERC_AMEBAD_TOOL", tool)
    if ending in ("loader-copied", "loader-not-copied"):
        (folder / rtl.FLASH_LOADER_NAME).write_bytes(b"loader")
    if ending == "loader-not-copied":
        monkeypatch.setattr(shutil, "copy2", cannot_copy)
    if ending != "no-dll":
        (folder / "cygwin1.dll").touch()
    found = iter((tool, None if ending in ("tool-gone", "configured-tool-gone") else tool))
    monkeypatch.setattr(rtl, "find_ambd_tool", lambda *args: next(found))


def _change_file(job: str, path: Path) -> bytes:
    if job == "qflipper":
        firmware = files.dfuse_file(body=b"changed")
        _flipper(path, firmware)
        return firmware
    if job == "nrfutil":
        return files.zip_file(path, "manifest.json", "other.bin", "other.dat").read_bytes()
    if job == "dfu-util":
        content = files.dfuse_file(body=b"changed")
    elif job == "cc2538-bsl":
        content = files.INTEL_HEX.replace(b"01020304", b"04030201")
    else:
        content = b"Y" * 64
    path.write_bytes(content)
    return content


def _after_check(job, ending, monkeypatch, cancel):
    expected = []
    read = firmware_file.read_path
    verify = flash_core.verify_sha256

    def read_path(path):
        what = read(path)
        if ending == "stopped-before-mark":
            cancel()
        elif ending == "no-firmware-in-package":
            # Without the member at classification time this would fail as the wrong kind.
            files.tar_file(path, "update.fuf")
        else:
            original = Path(path).read_bytes()
            content = _change_file(job, Path(path))
            assert original != Path(path).read_bytes() and read(path).kind == what.kind
            expected.append(content)
        return what

    def verify_file(path, digest, on_line):
        verify(path, digest, on_line)
        if Path(path).name == rtl.FLASH_LOADER_NAME:
            if ending == "stopped-before-mark":
                cancel()
            else:
                image = Path(path).with_name(IMAGE)
                original = image.read_bytes()
                content = _change_file(job, image)
                assert original != content
                expected.append(content)

    if ending in ("file-changed", "stopped-before-mark", "no-firmware-in-package"):
        if job == "realtek":
            monkeypatch.setattr(flash_core, "verify_sha256", verify_file)
        else:
            monkeypatch.setattr(firmware_file, "read_path", read_path)
    return expected


def _input(job, command):
    if job == "realtek":
        return Path(command[1]) / IMAGE
    return next(Path(word) for word in command[1:] if Path(word).is_absolute())


def _drive(job: str, ending: str, run: Run | None, monkeypatch: pytest.MonkeyPatch,
           tmp_path: Path) -> Ended:
    engine = FlashEngine()
    backend = BACKENDS[job]
    port = "" if job in PORTLESS or ending == "silent-not-gone-no-port" else PORT
    held = port or flash_backends.held_as(backend)
    raw = {}
    if ending == "no-file-in-profile":
        raw = {"resolver": "github_release", "resolver_params": {"api_url": "<missing>"}}
    elif ending == "transport":
        raw = {"nrf_dfu_transport": "ble"}
    elif job == "nrfutil-package":
        raw = {"nrf_dfu_pkg_generate": {"hw_version": 52}}
    profile = FirmwareProfile(backend=backend, core_id="custom" if ending == "no-source" else "fw",
                              raw=raw)

    def cancel():
        if engine.cancel(held, meant=True) != ASKED:
            pytest.fail(f"{job}/{ending} did not accept the stop")

    def raises(*args, **kwargs):
        raise RuntimeError("Stream failure")

    runs = [run] if run else []
    if job == "qflipper-esptool-way":
        runs.insert(0, Run((CHIP, SIZE), 0))
    if job == "nrfutil-package":
        if ending.startswith("write-"):
            runs.insert(0, Run(GOOD[job], 0, leaves=64))
        elif ending in ("ended-0", "ended-0-no-file"):
            runs.append(Run(GOOD["nrfutil"], 0))
    runner = FakeRunner(*runs, cancel=cancel)
    monkeypatch.setattr(tool_process, "run", runner)
    monkeypatch.setattr(flash_core, "esptool_version", lambda: "4.7.0")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    if ending == "no-folder":
        monkeypatch.setattr(tempfile, "mkdtemp", _no_space)
    if ending == "raises-outside":
        monkeypatch.setattr(flash_core, "_run_stream", raises)

    paths = {}
    _release(job, ending, monkeypatch, tmp_path, cancel, paths)
    _programs(job, ending, monkeypatch, tmp_path, cancel, paths)
    expected = _after_check(job, ending, monkeypatch, cancel)
    observed = []
    stops = []
    said = []
    last_said = None

    def short(message):
        for path, name in paths.items():
            message = message.replace(path, name)
        return message

    def progress(percent, message):
        nonlocal last_said
        last_said = percent, short(message)
        if isinstance(message, tool_process.CommandEcho):
            return
        if job == "qflipper-esptool-way" and len(runner.limits) == 1 and message == "[exit 0]":
            said.clear()
            return
        if runner.started and message in runs[len(runner.started) - 1].lines:
            if ending == "cannot-stop" and not stops:
                stops.append(engine.cancel(held, meant=True))
            if ending == "silent-writing" and job != "realtek" and not stops:
                stops.append(engine.cancel(held))
            if ending == "loader-copied" and not observed:
                loader = Path(runner.started[-1][1]) / rtl.FLASH_LOADER_NAME
                observed.append(loader.read_bytes())
            if ending == "file-changed" and not observed:
                observed.append(_input(job, runner.started[-1]).read_bytes())
            return
        if not message.startswith(("[chip] ", "[release] ", "[variant] ")):
            said.append(last_said)

    same_board = runner.same_board if port else None
    if ending == "another-board-at-mark":
        same_board = iter((True, False)).__next__
    guard = nullcontext()
    if ending in ("port-busy", "tool-busy"):
        guard = engine._port_guard(held)
    elif ending == "flipper-busy":
        guard = qflipper_tool.the_flipper("firmware flash")
    with guard:
        outcome = engine.flash_outcome(port, profile, progress, same_board=same_board,
                                       pre_backup=ending == "pre-backup")

    runner.check_played()
    limits = [300 if job == "realtek" else None] * len(runs)
    assert runner.limits == limits, f"{job}/{ending} limits: {limits} became {runner.limits}"
    if job == "qflipper-esptool-way":
        assert "flash_id" in runner.started[0]
    if ending == "cannot-stop":
        assert stops == [CANNOT_STOP], f"Expected {[CANNOT_STOP]}, got {stops}"
    if ending == "silent-writing" and job != "realtek":
        assert stops == [NOT_MEANT], f"Expected {[NOT_MEANT]}, got {stops}"
    if ending == "loader-copied":
        assert observed == [b"loader"], "The bundle did not receive the loader beside the program"
    if ending == "file-changed":
        assert expected and observed == expected, f"{job} did not receive the changed bytes"
    fields = ("ok", "message", "stopped", "busy", "wrote", "verified")
    gave = {key: getattr(outcome, key) for key in fields}
    gave["message"] = short(outcome.message)
    return Ended(gave, last_said, tuple(said))


CASES: dict[str, dict[str, Case]] = {
    job: {ending: Case(run, partial(_drive, job, ending, run))
          for ending, run in _runs(job).items()}
    for job in BACKENDS
}
