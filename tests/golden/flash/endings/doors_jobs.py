import ctypes
import errno
import hashlib
import importlib.util
import json
import os
import sys
from contextlib import contextmanager, nullcontext
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from src.core import (
    downloads,
    firmware_file,
    flash_backends,
    flash_core,
    flash_engine,
    os_catalog,
    tails,
)
from src.core.backends import sd_backend as sd
from src.core.flash_engine import ASKED, CANNOT_STOP, FirmwareProfile, FlashEngine
from tests.golden.flash.endings.harness import Case, Ended
from tests.tool_file_vectors import INTEL_HEX, uf2_file

UF2 = (
    "copied", "chosen-drive", "flush-fails", "short-copy", "cannot-stop", "no-digest",
    "file-changed", "not-opened", "failed-after-open", "raises-outside", "two-info-files",
    "chosen-drive-gone", "no-drive", "two-drives", "stopped-before-mark", "stopped-in-download",
    "tool-busy", "wrong-digest", "empty-file", "wrong-kind",
)


def _in_folder(job, ending, monkeypatch, tmp_path):
    def check_exception(*args, **kwargs):
        error = sys.exception()
        if (ending == "raises-outside" and type(error) is RuntimeError
                and str(error) == "Copy interrupted"):
            return
        if job.startswith("pi-image") and isinstance(error, (OSError, ValueError)):
            return
        pytest.fail(f"{job}/{ending}: unexpected {error!r}")

    monkeypatch.setattr(flash_engine.log, "exception", check_exception)
    # A run otherwise leaves a copy of every image and medium in pytest's retained folders.
    with TemporaryDirectory(dir=tmp_path) as folder:
        if job == "uf2":
            return _uf2(ending, monkeypatch, Path(folder))
        return _drive_image(job, ending, monkeypatch, Path(folder))


def _stop(engine, port, expected):
    answer = engine.cancel(port, meant=True)
    if answer != expected:
        pytest.fail(f"Stop on {port}: expected {expected!r}, got {answer!r}")


def _uf2(ending: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Ended:
    engine = FlashEngine()
    port = flash_backends.held_as("uf2")
    image = tmp_path / "board.uf2"
    data = {"empty-file": b"", "wrong-kind": INTEL_HEX}.get(ending, uf2_file())
    build = dict(name=image.name, label=image.name, chip="rp2040",
                 url="https://example.invalid/board.uf2")
    if ending != "no-digest":
        build["sha256"] = hashlib.sha256(b"other" if ending == "wrong-digest" else data).hexdigest()
    release = SimpleNamespace(latest_release=lambda: ("v1", [build]),
                              variants_for_chip=lambda assets, chip: assets)

    def download(variant, cache, on_line):
        if ending == "stopped-in-download":
            _stop(engine, port, ASKED)
            downloads._check_stop()
        image.write_bytes(data)
        return str(image)

    monkeypatch.setattr(flash_core, "PROFILES", {"fw": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda core_id: release)
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(flash_core, "download_variant_image", download)
    if ending in ("file-changed", "stopped-before-mark"):
        read = firmware_file.read_path

        def read_then_act(path):
            result = read(path)
            if ending == "file-changed":
                image.write_bytes(b"changed")
            else:
                _stop(engine, port, ASKED)
            return result

        monkeypatch.setattr(firmware_file, "read_path", read_then_act)

    first, second = tmp_path / "first", tmp_path / "second"
    drives = [] if ending == "no-drive" else [first]
    if ending in ("two-drives", "chosen-drive"):
        drives.append(second)
    info = {"INFO_UF2.TXT": b"Model: Pico\n"}
    for drive in drives:
        drive.mkdir()
        (drive / "INFO_UF2.TXT").write_bytes(info["INFO_UF2.TXT"])
    monkeypatch.setattr(engine, "_uf2_candidate_volumes", lambda: [str(d) for d in drives])
    if ending == "two-info-files":
        monkeypatch.setattr(flash_engine, "_uf2_information_files",
                            lambda drive: ["INFO_UF2.TXT", "info_uf2.txt"])
    profile = FirmwareProfile(backend="uf2", core_id="fw", chip="rp2040")
    if ending in ("chosen-drive", "chosen-drive-gone"):
        profile.raw["uf2_selected_drive"] = str(second)

    events = []

    def copy(source, dest):
        events.append("copy")
        if source != str(image) or dest not in [str(d / image.name) for d in drives]:
            pytest.fail(f"Unexpected copy: {source} -> {dest}")
        if ending == "cannot-stop":
            _stop(engine, port, CANNOT_STOP)
        if ending == "raises-outside":
            raise RuntimeError("Copy interrupted")
        if ending == "not-opened":
            raise OSError(5, "Copy failed")
        content = image.read_bytes()
        if ending in ("short-copy", "failed-after-open"):
            content = content[:len(content) // 2]
        Path(dest).write_bytes(content)
        if ending == "failed-after-open":
            raise OSError(5, "Copy failed")
        return dest

    def sync():
        events.append("flush")
        if ending == "flush-fails":
            raise OSError(5, "Flush failed")

    monkeypatch.setattr(flash_engine.shutil, "copyfile", copy)
    monkeypatch.setattr(flash_engine.os, "sync", sync, raising=False)

    def short(message):
        for folder, name in ((first, "FIRST"), (second, "SECOND")):
            message = message.replace(str(folder / image.name), f"{name}-COPY")
            message = message.replace(str(folder), name)
        return message.replace(str(image), "SOURCE")

    said = []

    def progress(percent, message):
        if not message.startswith(("[release] ", "[variant] ")):
            said.append((percent, short(message)))

    with engine._port_guard(port) if ending == "tool-busy" else nullcontext():
        outcome = engine.flash_outcome("", profile, progress)
    copied = ending in ("copied", "chosen-drive", "flush-fails", "short-copy", "cannot-stop",
                        "no-digest", "file-changed")
    interrupted = ending in ("not-opened", "failed-after-open", "raises-outside")
    expected = ["copy", "flush"] if copied else ["copy"] if interrupted else []
    assert events == expected, f"uf2/{ending}: expected {expected}, got {events}"
    chosen = second if ending == "chosen-drive" else first
    for drive in (first, second):
        files = dict(info) if drive in drives else {}
        if drive == chosen and (copied or ending == "failed-after-open"):
            content = b"changed" if ending == "file-changed" else data
            if ending in ("short-copy", "failed-after-open"):
                content = data[:len(data) // 2]
            files[image.name] = content
        actual = {p.name: p.read_bytes() for p in drive.iterdir()} if drive.exists() else {}
        assert actual == files, f"uf2/{ending}: unexpected contents of {drive.name}"

    fields = ("ok", "stopped", "busy", "wrote", "verified")
    gave = {field: getattr(outcome, field) for field in fields}
    gave["message"] = short(outcome.message)
    return Ended(gave, said[-1] if said else None, tuple(said))


def _images(*, nothing=(), part=(), full=()):
    return {**dict.fromkeys(nothing, "nothing"), **dict.fromkeys(part, "part"),
            **dict.fromkeys(full, "all")}


HOLDS = {
    "pi-image": _images(
        nothing=("not-confirmed", "drive-busy", "stopped-in-download", "other-drive",
                 "download-failed", "image-gone", "drive-not-listed", "system-drive",
                 "no-identity", "drive-changed", "not-removable", "over-256-gb", "too-large",
                 "unsupported-system"),
        full=("not-read-back", "cannot-stop", "file-changed", "read-back-differs")),
    "pi-image-linux": _images(
        nothing=("no-permission", "mounts-not-listed", "mounts-refused", "mounts-not-read",
                 "unmount-not-started", "unmount-refused", "still-mounted", "drive-held",
                 "not-opened", "not-a-disk", "another-size", "another-id", "first-write-fails"),
        part=("short-write",),
        full=("flush-fails", "written", "read-back-raises", "read-back-not-started",
              "read-back-refused")),
    "pi-image-macos": _images(
        nothing=("unmount-not-started", "unmount-refused", "not-opened", "not-a-disk"),
        part=("short-write",),
        full=("written", "read-back-denied")),
    "pi-image-windows": _images(
        nothing=("volume-not-opened", "volume-not-locked", "not-opened", "id-not-read",
                 "not-rewound", "another-id", "first-write-fails"),
        part=("short-write",),
        full=("flush-fails", "written", "read-back-not-opened", "read-back-cut")),
    "os-image": _images(
        nothing=("not-confirmed", "other-drive", "image-changed", "write-refused",
                 "write-failed-before-open"),
        part=("raises-after-open", "write-failed"),
        full=("read-back-raises", "written", "image-changed-later", "read-back-differs")),
    "tails-image": _images(
        nothing=("write-refused", "signature-refused"),
        part=("write-failed",),
        full=("read-back-raises", "read-back-differs", "written", "no-digest",
              "image-changed-later")),
}

IMAGE = b"image" * 307 + b"!!"
CHANGED = b"X" * len(IMAGE)
VOLUME = "VOLUME-OF-A-TEST"
DEVICES = {"Linux": "/dev/drive-of-a-test", "Darwin": "/dev/disk-of-a-test",
           "Windows": "DRIVE-OF-A-TEST"}


class FakeDrive:
    def __init__(self, monkeypatch, tmp_path, system: str, fails: str = "") -> None:
        self.system = system
        self.fails = fails
        self.device = DEVICES.get(system, DEVICES["Linux"])
        self.raw = self.device.replace("/dev/disk", "/dev/rdisk")
        self.fd = None
        self.file = tmp_path / "medium"
        self.image = tmp_path / "image.img"
        header = bytearray(b"\xcc" * 4096)
        header[440:444] = bytes.fromhex("78563412" if fails != "another-id" else "12345678")
        header[510:512] = b"\x55\xaa"
        self.original = bytes(header)
        self.file.write_bytes(header)
        size = {"too-large": 1024, "over-256-gb": 257 << 30}.get(fails, len(header))
        card = dict(device=self.device, name="Card", size=size, removable=True,
                    identity="reader", disk_id="12345678", volume_paths=[VOLUME])
        self.target = sd.DriveTarget.from_card(card)
        card.update({
            "system-drive": {"system": True},
            "no-identity": {"identity": ""},
            "drive-changed": {"identity": "another"},
            "not-removable": {"removable": False},
        }.get(fails, {}))

        def detect(on_line):
            if fails in ("file-changed", "image-changed-later"):
                self.image.write_bytes(CHANGED)
            return [] if fails == "drive-not-listed" else [card]

        monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: system))
        monkeypatch.setattr(sd, "detect_sd_cards", detect)
        monkeypatch.setattr(sd, "subprocess", SimpleNamespace(
            run=self._run, Popen=self._popen, PIPE=-1, DEVNULL=-3))
        monkeypatch.setattr(sd, "os", SimpleNamespace(**vars(os)))
        monkeypatch.setattr(sd.os, "open", self._open)
        monkeypatch.setattr(sd, "open", self._read, raising=False)
        if system == "Windows":
            self._windows(monkeypatch)
        else:
            self.mounted = True
            monkeypatch.setattr(sd.os, "geteuid", lambda: int(fails == "no-permission"),
                                raising=False)
            monkeypatch.setattr(sd.os, "fdopen", self._fdopen)
            if fails != "not-a-disk":
                actual = 8192 if fails == "another-size" else len(header)
                monkeypatch.setattr(sd, "_device_size", lambda fd, path: actual)
            if fails == "flush-fails":
                monkeypatch.setattr(sd.os, "fsync", self._flush_fails)

    @property
    def holds(self) -> str:
        contents = self.file.read_bytes()
        if contents == self.original:
            return "nothing"
        changed = self.fails in ("file-changed", "image-changed-later", "image-changed")
        data = CHANGED if changed else IMAGE
        if self.system == "Windows":
            data += bytes(-len(data) % 512)
        if contents == data + self.original[len(data):]:
            return "all"
        half = len(data) // 2
        assert contents == data[:half] + self.original[half:], "Unexpected bytes on the drive"
        return "part"

    def _run(self, command, **kwargs):
        mounts = ["lsblk", "-J", "-o", "NAME,MOUNTPOINT", self.device]
        if self.system == "Linux" and command == mounts:
            if self.fails == "mounts-not-listed":
                raise OSError(5, "Cannot list mounts")
            nodes = [{"name": "partition-of-a-test", "mountpoint": "MOUNT"}] if self.mounted else []
            output = "?" if self.fails == "mounts-not-read" else json.dumps({"blockdevices": nodes})
            return SimpleNamespace(returncode=int(self.fails == "mounts-refused"),
                                   stdout=output, stderr="Listing refused")
        unmount = {"Linux": ["umount", "MOUNT"], "Darwin": ["diskutil", "unmountDisk", self.device]}
        if self.system in unmount and command == unmount[self.system]:
            if self.fails == "unmount-not-started":
                raise OSError(5, "Cannot start unmount")
            self.mounted = self.fails in ("unmount-refused", "still-mounted")
            return SimpleNamespace(returncode=int(self.fails == "unmount-refused"),
                                   stdout="", stderr="Unmount refused")
        pytest.fail(f"Unexpected command: {command}")

    def _popen(self, command, **kwargs):
        if self.system != "Linux" or command != [
                "sudo", "dd", f"if={self.raw}", f"bs={sd._CHUNK}", "count=1", "iflag=direct"]:
            pytest.fail(f"Unexpected command: {command}")
        if self.fails == "read-back-not-started":
            raise OSError(5, "Cannot start read-back")
        return SimpleNamespace(stdout=None, wait=lambda: 1, returncode=1)

    def _is_device(self, path):
        name = os.fsdecode(path)
        if name == self.raw and self.system in ("Linux", "Darwin"):
            return True
        raw = name.replace("\\", "/").startswith(("/dev/", "//./", "//?/"))
        if raw or name in DEVICES.values():
            pytest.fail(f"Unexpected device: {name}")
        return False

    def _open(self, path, flags, *args, **kwargs):
        if not self._is_device(path):
            return os.open(path, flags, *args, **kwargs)
        if self.fails == "drive-held":
            raise OSError(errno.EBUSY, "Drive held")
        if self.fails == "not-opened":
            raise OSError(5, "Open failed")
        self.fd = os.open(self.file, os.O_RDWR | getattr(os, "O_BINARY", 0))
        return self.fd

    def _fdopen(self, fd, *args, **kwargs):
        if fd != self.fd:
            return os.fdopen(fd, *args, **kwargs)
        return self._writer(fd, *args, **kwargs)

    @contextmanager
    def _writer(self, fd, *args, **kwargs):
        with os.fdopen(fd, *args, **kwargs) as stream:
            def write(data):
                if self.fails == "first-write-fails":
                    raise OSError(5, "Write failed")
                if self.fails == "short-write":
                    data = data[:len(data) // 2]
                return stream.write(data)

            yield SimpleNamespace(fileno=stream.fileno, read=stream.read, seek=stream.seek,
                                  write=write, flush=stream.flush)

    def _flush_fails(self, fd):
        if fd == self.fd:
            raise OSError(5, "Flush failed")
        return os.fsync(fd)

    def _read(self, path, *args, **kwargs):
        if not self._is_device(path):
            return open(path, *args, **kwargs)
        if self.fails in ("read-back-denied", "read-back-refused", "read-back-not-started"):
            raise PermissionError(13, "Read-back denied")
        if self.fails == "read-back-raises":
            raise OSError(5, "Read-back failed")
        stream = self.file.open("rb")
        if self.fails == "read-back-differs":
            stream.seek(1)
        return stream

    def _windows(self, monkeypatch):
        invalid = ctypes.c_void_p(-1).value

        def create(path, access, *_):
            if path == VOLUME:
                return invalid if self.fails == "volume-not-opened" else VOLUME
            if path != self.device:
                pytest.fail(f"Unexpected device: {path}")
            if access == 0x80000000:
                return invalid if self.fails == "read-back-not-opened" else self.file.open("rb")
            return invalid if self.fails == "not-opened" else self.file.open("r+b")

        def read(handle, buf, length, count, _):
            if handle.writable() and self.fails == "id-not-read":
                return False
            if not handle.writable() and self.fails == "read-back-cut":
                if handle.tell():
                    return False
                length //= 2
            data = handle.read(length)
            ctypes.memmove(buf, data, len(data))
            ctypes.cast(count, ctypes.POINTER(ctypes.c_ulong)).contents.value = len(data)
            return True

        def rewind(handle, offset, *_):
            if self.fails == "not-rewound":
                return False
            handle.seek(offset)
            return True

        def write(handle, buf, length, count, _):
            if self.fails == "first-write-fails":
                return False
            if self.fails == "short-write":
                length //= 2
            size = handle.write(buf[:length])
            ctypes.cast(count, ctypes.POINTER(ctypes.c_ulong)).contents.value = size
            return True

        def close(handle):
            if handle != VOLUME:
                handle.close()
            return True

        kernel = SimpleNamespace(
            CreateFileW=create, DeviceIoControl=lambda *_: self.fails != "volume-not-locked",
            ReadFile=read, SetFilePointerEx=rewind, WriteFile=write,
            FlushFileBuffers=lambda handle: self.fails != "flush-fails", CloseHandle=close)
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
        monkeypatch.setattr(ctypes, "GetLastError", lambda: 5, raising=False)
        monkeypatch.setattr(sd, "_configure_kernel32", lambda k: None)

        # During a record update the suite has already replaced the Windows writer.
        spec = importlib.util.spec_from_file_location("fake_medium_backend", sd.__file__)
        backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend)
        backend._configure_kernel32 = sd._configure_kernel32
        backend.open = self._read
        backend.os = sd.os
        backend.subprocess = sd.subprocess
        monkeypatch.setattr(sd, "_write_windows", backend._write_windows)


def _pi_image(drive, device, ending, monkeypatch, progress) -> bool:
    engine = FlashEngine()
    folder = drive.image.parent
    stop_checked = False

    def during_write(percent, message):
        nonlocal stop_checked
        progress(percent, message)
        if ending == "cannot-stop" and percent and not stop_checked:
            _stop(engine, device, CANNOT_STOP)
            stop_checked = True

    def download(*args):
        if ending == "download-failed":
            raise OSError(5, "Download failed")
        if ending == "stopped-in-download":
            _stop(engine, device, ASKED)
        return str(folder / "archive.gz")

    def decompress(*args):
        if ending != "image-gone":
            drive.image.write_bytes(IMAGE)
        return str(drive.image)

    monkeypatch.setattr(sd, "sd_cache_dir", lambda on_line: str(folder))
    monkeypatch.setattr(sd, "download_image", download)
    monkeypatch.setattr(sd, "decompress", decompress)
    asset = {"name": "archive.gz", "url": "https://example.invalid/archive.gz"}
    with engine._port_guard(device) if ending == "drive-busy" else nullcontext():
        ok = engine.flash_sd_image("pi", asset, device, during_write,
                                   confirmed=ending != "not-confirmed",
                                   verify=ending != "not-read-back", expected_target=drive.target)
    if ending == "cannot-stop":
        assert stop_checked
    return ok


def _drive_image(job: str, ending: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Ended:
    system = {"pi-image-macos": "Darwin", "pi-image-windows": "Windows"}.get(job, "Linux")
    if ending in ("write-failed-before-open", "write-failed"):
        system = "Windows"
    if ending == "unsupported-system":
        system = "Unsupported"
    fails = {"write-failed-before-open": "not-opened", "write-refused": "not-removable",
             "write-failed": "short-write", "raises-after-open": "short-write"}.get(ending, ending)
    drive = FakeDrive(monkeypatch, tmp_path, system, fails)
    image = str(drive.image)
    device = "OTHER-DRIVE" if ending == "other-drive" else drive.device
    said = []
    opened = False

    def short(message):
        return (message.replace(image, "IMAGE").replace("/dev/partition-of-a-test", "PARTITION")
                .replace(drive.device, "DRIVE").replace(drive.raw, "RAW-DRIVE"))

    def progress(percent, message):
        said.append((percent, short(message)))

    def on_open():
        nonlocal opened
        opened = True

    pi = job.startswith("pi-image")
    if pi:
        call = partial(_pi_image, drive, device, ending, monkeypatch, progress)
    else:
        line = partial(progress, -1)
        drive.image.write_bytes(CHANGED if ending == "image-changed" else IMAGE)
        digest = hashlib.sha256(IMAGE).hexdigest()
        if job == "os-image":
            entry = os_catalog.OSImage.from_dict(dict(id="test", name="Test OS", resolver="arch"))
            resolved = os_catalog.Resolved(entry.id, "1", "", entry.image_type, entry.verify_model)
            prepared = os_catalog.PreparedImage(entry, resolved, image, digest, len(IMAGE), "checked")
            if ending != "not-confirmed":
                call = partial(os_catalog.write_prepared_image, prepared, device, line,
                               expected_target=drive.target, on_open=on_open)
            else:
                call = partial(os_catalog.flash_os_image, entry, resolved, image, drive.target, line,
                               confirmed=False)
        else:
            monkeypatch.setattr(tails, "verify_gpg", lambda *args: False)
            call = partial(tails.flash_local_image, image, drive.target, line, confirmed=True,
                           expected_sha256=None if ending == "no-digest" else digest,
                           sig_path=image + ".sig" if ending == "signature-refused" else None)

    try:
        answer = call()
    except (OSError, ValueError) as exc:
        gave = {"raised": type(exc).__name__, "message": short(str(exc))}
    else:
        gave = {"ok" if pi else "code": answer}
    if job == "os-image":
        gave["opened"] = opened
    held = drive.holds
    expected = HOLDS[job][ending]
    assert held == expected, f"{job}/{ending}: expected {expected}, got {held}"
    return Ended(gave, said[-1] if said else None, tuple(said))


CASES: dict[str, dict[str, Case]] = {
    job: {ending: Case(None, partial(_in_folder, job, ending)) for ending in endings}
    for job, endings in {"uf2": UF2, **HOLDS}.items()
}
