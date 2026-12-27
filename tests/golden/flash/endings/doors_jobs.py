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
from uuid import UUID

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
        pytest.fail(f"{job}/{ending}: unexpected {error!r}")

    # Keep only one image and medium at a time, even during a full record update.
    with TemporaryDirectory(dir=tmp_path) as folder:
        if job == "uf2":
            monkeypatch.setattr(flash_engine.log, "exception", check_exception)
            return _uf2(ending, monkeypatch, Path(folder))
        return _drive_image(job, ending, monkeypatch, Path(folder))


def _check_bytes(where, want, got):
    if got == want:
        return
    offset = next((i for i, (a, b) in enumerate(zip(want, got)) if a != b),
                  min(len(want), len(got)))
    pytest.fail(f"{where}: byte {offset}, expected {want[offset:offset + 1]!r}, "
                f"got {got[offset:offset + 1]!r}")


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
        actual = {p.name for p in drive.iterdir()} if drive.exists() else set()
        if actual != files.keys():
            pytest.fail(f"uf2/{ending}/{drive.name}: expected {sorted(files)}, got {sorted(actual)}")
        for name, contents in files.items():
            _check_bytes(f"uf2/{ending}/{drive.name}/{name}", contents, (drive / name).read_bytes())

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
                 "unsupported-system", "empty-image"),
        full=("not-read-back", "cannot-stop", "file-changed", "read-back-differs")),
    "pi-image-linux": _images(
        nothing=("no-permission", "mounts-not-listed", "mounts-refused", "mounts-not-read",
                 "unmount-not-started", "unmount-refused", "unmount-timed-out",
                 "still-mounted", "drive-held",
                 "not-opened", "not-a-disk", "another-size", "another-id",
                 "gpt-id-changed", "first-write-fails"),
        part=("short-write", "later-write-short"),
        full=("flush-fails", "written", "read-back-raises", "read-back-not-started",
              "read-back-refused", "short-read", "short-read-not-read-back")),
    "pi-image-macos": _images(
        nothing=("unmount-not-started", "unmount-refused", "not-opened", "not-a-disk"),
        part=("short-write",),
        full=("written", "read-back-denied", "read-back-differs")),
    "pi-image-windows": _images(
        nothing=("volume-not-opened", "volume-not-locked", "not-opened", "id-not-read",
                 "not-rewound", "another-id", "first-write-fails"),
        part=("short-write", "later-write-fails"),
        full=("flush-fails", "written", "read-back-not-opened", "read-back-cut",
              "read-back-differs", "partial-sector", "partial-sector-not-read-back")),
    "os-image": _images(
        nothing=("not-confirmed", "other-drive", "image-changed", "size-changed", "write-refused",
                 "write-failed-before-open", "not-opened", "another-id", "first-write-fails",
                 "windows-another-id", "windows-first-write-fails", "empty-image"),
        part=("raises-after-open", "write-failed"),
        full=("read-back-raises", "written", "image-changed-later", "read-back-differs")),
    "tails-image": _images(
        nothing=("not-confirmed", "write-refused", "signature-refused", "empty-image"),
        part=("write-failed",),
        full=("read-back-raises", "read-back-differs", "written", "no-digest",
              "image-changed-later")),
}

# Regeneration must reject a different failure even when the engine would catch it too.
_ID_MISMATCH = ValueError("app read a different identity for this drive than the one confirmed; "
                          "the medium signature did not match; nothing was written")
_CHANGED = ValueError("image changed after verification; prepare it again")
_SHORT = OSError("short raw write; drive is incomplete")
_OPEN = OSError(5, "Open failed")
_WRITE = OSError(5, "Write failed")
_READ = OSError(5, "Read-back failed")
_REFUSED = ValueError("refusing to write to non-removable drive: DRIVE")
_CONFIRM = ValueError("flash requires confirmed=True — the entire target USB will be erased")

LOGGED = {
    "pi-image": {
        "other-drive": ValueError("the chosen drive is 'DRIVE', not 'OTHER-DRIVE'"),
        "download-failed": OSError(5, "Download failed"),
        "image-gone": FileNotFoundError("image not found: IMAGE"),
        "drive-not-listed": ValueError("device 'DRIVE' not found once among detected removable "
                                       "drives — re-scan first"),
        "system-drive": ValueError("refusing a system or boot drive: DRIVE"),
        "no-identity": ValueError("drive identity is unavailable"),
        "drive-changed": ValueError("drive identity changed since selection"),
        "not-removable": _REFUSED,
        "over-256-gb": ValueError("refusing to write: drive size 275951648768 "
                                  "exceeds 256 GB limit"),
        "too-large": ValueError("refusing to write: image is 4196352 bytes but target card Card is "
                                "only 1024 bytes — it will not fit. Use a larger card or "
                                "a smaller image."),
    },
    "pi-image-linux": {
        "no-permission": PermissionError("Writing an OS image needs this app to run with "
                                         "administrator rights on this system."),
        "mounts-not-listed": ValueError("could not list the mounts on DRIVE: [Errno 5] Cannot "
                                        "list mounts; nothing was written"),
        "mounts-refused": ValueError("could not list the mounts on DRIVE: Listing refused; "
                                     "nothing was written"),
        "mounts-not-read": ValueError("could not read the mounts on DRIVE: Expecting value: "
                                      "line 1 column 1 (char 0); nothing was written"),
        "unmount-not-started": ValueError("could not unmount PARTITION at MOUNT: [Errno 5] "
                                          "Cannot start unmount; nothing was written"),
        "unmount-refused": ValueError("could not unmount PARTITION at MOUNT: Unmount refused; "
                                      "nothing was written"),
        "unmount-timed-out": ValueError("could not unmount PARTITION at MOUNT: Command "
                                        "'['umount', 'MOUNT']' timed out after 10 seconds; "
                                        "nothing was written"),
        "still-mounted": ValueError("still mounted after unmounting: PARTITION at MOUNT; "
                                    "nothing was written"),
        "drive-held": ValueError("DRIVE is mounted or held by the system; nothing was written"),
        "not-opened": _OPEN,
        "not-a-disk": ValueError("DRIVE is not a block device; nothing was written"),
        "another-size": ValueError("DRIVE holds 8192 bytes as opened, but the chosen drive "
                                   "held 8388608; nothing was written"),
        "another-id": _ID_MISMATCH,
        "gpt-id-changed": _ID_MISMATCH,
        "first-write-fails": _WRITE,
        "short-write": _SHORT,
        "later-write-short": _SHORT,
        "flush-fails": OSError(5, "Flush failed"),
        "read-back-raises": _READ,
    },
    "pi-image-macos": {
        "unmount-not-started": ValueError("could not unmount DRIVE: [Errno 5] Cannot start "
                                          "unmount; nothing was written"),
        "unmount-refused": ValueError("could not unmount DRIVE: Unmount refused; "
                                      "nothing was written"),
        "not-opened": _OPEN,
        "not-a-disk": ValueError("RAW-DRIVE is not a raw disk device; nothing was written"),
        "short-write": _SHORT,
    },
    "pi-image-windows": {
        "id-not-read": OSError("could not read the medium signature through its write handle"),
        "not-rewound": OSError("could not reset the write handle after checking the medium"),
        "another-id": _ID_MISMATCH,
    },
}

RAISED = {
    "pi-image": {"not-confirmed": ValueError("flash_sd_image requires confirmed=True — "
                                             "the entire target drive will be erased")},
    "os-image": {
        "not-confirmed": _CONFIRM,
        "other-drive": ValueError("the chosen drive is 'DRIVE', not 'OTHER-DRIVE'; "
                                  "nothing was written"),
        "image-changed": _CHANGED,
        "size-changed": _CHANGED,
        "write-refused": _REFUSED,
        "raises-after-open": _SHORT,
        "read-back-raises": _READ,
        "not-opened": _OPEN,
        "another-id": _ID_MISMATCH,
        "first-write-fails": _WRITE,
        "windows-another-id": _ID_MISMATCH,
    },
    "tails-image": {
        "not-confirmed": _CONFIRM,
        "write-refused": _REFUSED,
        "read-back-raises": _READ,
        "signature-refused": ValueError("GPG signature is NOT valid for the Tails signing key "
                                        "— refusing to write."),
    },
}

MEDIUM_SIZE = 8 << 20
WRITE_SIZE = 4 << 20
# Distinct sectors expose a second write that repeats or overwrites the first one.
IMAGE = b"".join(i.to_bytes(4, "little") * 128 for i in range(WRITE_SIZE // 512 + 4))
CHANGED = IMAGE[::-1]
VOLUMES = ("VOLUME-OF-A-TEST", "SECOND-VOLUME-OF-A-TEST")
DEVICES = {"Linux": "/dev/drive-of-a-test", "Darwin": "/dev/disk-of-a-test",
           "Windows": "DRIVE-OF-A-TEST"}


class FakeDrive:
    def __init__(self, monkeypatch, tmp_path, system: str, fails: str = "") -> None:
        self.system = system
        self.fails = fails
        self.device = DEVICES.get(system, DEVICES["Linux"])
        self.raw = self.device.replace("/dev/disk", "/dev/rdisk")
        self.fd = None
        self.stream = None
        self.reader = None
        self.volumes = {}
        self.sent = 0
        self.written = 0
        self.flushed = False
        self.dropped = False
        self.file = tmp_path / "medium"
        self.image = tmp_path / "image.img"
        self.data = b"" if fails == "empty-image" else IMAGE
        if fails in ("partial-sector", "partial-sector-not-read-back"):
            self.data = IMAGE[:WRITE_SIZE + 1536] + b"\x7f"
        self.padding = bytes(-len(self.data) % 512) if system == "Windows" else b""
        header = bytearray(b"\xcc" * 1024)
        header[440:444] = bytes.fromhex("78563412" if fails != "another-id" else "12345678")
        header[510:512] = b"\x55\xaa"
        disk_id = "12345678"
        if fails == "gpt-id-changed":
            disk_id = "01234567-89ab-cdef-8012-3456789abcde"
            header[512:520] = b"EFI PART"
            header[568:584] = UUID("fedcba98-7654-4321-8123-456789abcdef").bytes_le
        self.original = bytes(header)
        size = {"too-large": 1024, "over-256-gb": 257 << 30}.get(fails, MEDIUM_SIZE)
        card = dict(device=self.device, name="Card", size=size, removable=True,
                    identity="reader", disk_id=disk_id, volume_paths=list(VOLUMES))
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
            self.mounted = {"MOUNT": "partition-of-a-test", "SECOND": "other-partition"}
            if system == "Linux":
                sd.os.POSIX_FADV_DONTNEED = 4
                sd.os.posix_fadvise = self._advise
            monkeypatch.setattr(sd.os, "geteuid", lambda: int(fails == "no-permission"),
                                raising=False)
            monkeypatch.setattr(sd.os, "fdopen", self._fdopen)
            if fails != "not-a-disk":
                actual = 8192 if fails == "another-size" else MEDIUM_SIZE
                monkeypatch.setattr(sd, "_device_size", lambda fd, path: actual)
            monkeypatch.setattr(sd.os, "fsync", self._fsync)

    def _make_medium(self):
        if not self.file.exists():
            self.original = self.original.ljust(MEDIUM_SIZE, b"\xcc")
            self.file.write_bytes(self.original)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
        for stream in (self.stream, self.reader):
            if stream is not None and not stream.closed:
                stream.close()

    @property
    def holds(self) -> str:
        if not self.sent:
            return "nothing"
        return "all" if self.written == len(self.data) + len(self.padding) else "part"

    def check_contents(self, job, ending):
        assert self.fd is None, "Drive descriptor left open"
        assert self.stream is None or self.stream.closed, "Write handle left open"
        assert self.reader is None or self.reader.closed, "Read handle left open"
        assert not self.volumes, f"Volume handles left open: {self.volumes}"
        if self.system == "Linux" and self.reader is not None:
            assert self.dropped, "Read-back did not request cache eviction"
        expected = HOLDS[job][ending]
        data = CHANGED if self.fails in ("file-changed", "image-changed-later") else self.data
        if expected == "nothing":
            length = 0
        elif expected == "all":
            data += self.padding
            length = len(data)
        elif ending == "later-write-fails":
            length = WRITE_SIZE
        elif ending == "later-write-short":
            length = WRITE_SIZE + (len(data) - WRITE_SIZE) // 2
        else:
            length = WRITE_SIZE // 2
        want = data[:length] + self.original[length:]
        if self.stream is not None or self.file.exists():
            _check_bytes(f"{job}/{ending}", want, self.file.read_bytes())
        else:
            assert expected == "nothing", f"{job}/{ending}: drive was never opened"
        assert self.holds == expected, f"{job}/{ending}: expected {expected}, got {self.holds}"
        if expected == "all" or self.fails == "empty-image":
            assert self.flushed, f"{job}/{ending}: missing drive flush"

    def _write(self, handle, data):
        if self.system in ("Windows", "Darwin") and (len(data) % 512 or handle.tell() % 512):
            pytest.fail("Raw write must start and end on a sector boundary")
        self.sent += len(data)
        limit = len(self.data) + len(self.padding)
        if self.sent > limit:
            pytest.fail(f"Sent {self.sent} bytes with a limit of {limit}")
        self.flushed = False
        later = handle.tell() > 0
        if self.fails == "short-write" or (later and self.fails == "later-write-short"):
            data = data[:len(data) // 2]
        size = handle.write(data)
        self.written += size
        return size

    def _run(self, command, **kwargs):
        mounts = ["lsblk", "-J", "-o", "NAME,MOUNTPOINT", self.device]
        if self.system == "Linux" and command == mounts:
            if self.fails == "mounts-not-listed":
                raise OSError(5, "Cannot list mounts")
            children = [{"name": part, "mountpoint": mount} for mount, part in self.mounted.items()]
            nodes = [{"name": "drive-of-a-test", "children": children}]
            output = "?" if self.fails == "mounts-not-read" else json.dumps({"blockdevices": nodes})
            return SimpleNamespace(returncode=int(self.fails == "mounts-refused"),
                                   stdout=output, stderr="Listing refused")
        linux = self.system == "Linux" and command in [["umount", m] for m in self.mounted]
        mac = self.system == "Darwin" and command == ["diskutil", "unmountDisk", self.device]
        if linux or mac:
            if self.fails == "unmount-timed-out":
                raise sd.TimeoutExpired(command, 10)
            if self.fails == "unmount-not-started":
                raise OSError(5, "Cannot start unmount")
            if self.fails != "unmount-refused":
                if mac:
                    self.mounted.clear()
                elif self.fails != "still-mounted" or command[1] != "MOUNT":
                    del self.mounted[command[1]]
            return SimpleNamespace(returncode=int(self.fails == "unmount-refused"),
                                   stdout="", stderr="Unmount refused")
        pytest.fail(f"Unexpected command: {command}")

    def _popen(self, command, **kwargs):
        if self.system != "Linux" or command != [
                "sudo", "dd", f"if={self.raw}", f"bs={sd._CHUNK}", "count=5", "iflag=direct"]:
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
        required = os.O_RDWR | getattr(os, "O_BINARY", 0)
        if self.system == "Linux":
            required |= os.O_EXCL
        if flags != required:
            pytest.fail(f"Drive open flags: expected {required}, got {flags}")
        if self.mounted:
            pytest.fail(f"Opened with mounted partitions: {self.mounted}")
        if self.fails == "drive-held":
            raise OSError(errno.EBUSY, "Drive held")
        if self.fails == "not-opened":
            raise OSError(5, "Open failed")
        self._make_medium()
        self.fd = os.open(self.file, os.O_RDWR | getattr(os, "O_BINARY", 0))
        return self.fd

    def _fdopen(self, fd, *args, **kwargs):
        if fd != self.fd:
            return os.fdopen(fd, *args, **kwargs)
        return self._writer(fd, *args, **kwargs)

    @contextmanager
    def _writer(self, fd, *args, **kwargs):
        with os.fdopen(fd, *args, **kwargs) as stream:
            self.fd = None
            self.stream = stream
            self.buffer_flushed = False

            def flush():
                stream.flush()
                self.buffer_flushed = True

            def write(data):
                if self.fails == "first-write-fails":
                    raise OSError(5, "Write failed")
                self.buffer_flushed = False
                return self._write(stream, data)

            yield SimpleNamespace(fileno=stream.fileno, read=stream.read, seek=stream.seek,
                                  write=write, flush=flush)

    def _fsync(self, fd):
        if self.stream is None or fd != self.stream.fileno():
            return os.fsync(fd)
        if not self.buffer_flushed:
            pytest.fail("Drive buffer was not flushed before fsync")
        self.flushed = True
        if self.fails == "flush-fails":
            raise OSError(5, "Flush failed")

    def _advise(self, fd, offset, length, advice):
        if (fd, offset, length, advice) != (self.reader.fileno(), 0, len(self.data), 4):
            pytest.fail("Expected cache eviction for the whole read-back")
        self.dropped = True

    @contextmanager
    def _short_source(self):
        with self.image.open("rb") as source:
            def read(size):
                return source.read(min(size, 512) if source.tell() == 0 else size)

            yield SimpleNamespace(read=read)

    def _read(self, path, *args, **kwargs):
        if (self.fails in ("short-read", "short-read-not-read-back")
                and path == str(self.image) and self.stream is not None and not self.stream.closed):
            return self._short_source()
        if not self._is_device(path):
            return open(path, *args, **kwargs)
        if self.fails in ("read-back-denied", "read-back-refused", "read-back-not-started"):
            raise PermissionError(13, "Read-back denied")
        if self.fails == "read-back-raises":
            raise OSError(5, "Read-back failed")
        self.reader = stream = self.file.open("rb")
        if self.fails == "read-back-differs":
            stream.seek(512)
        return stream

    def _windows(self, monkeypatch):
        invalid = ctypes.c_void_p(-1).value

        def require_locks():
            for volume in VOLUMES:
                if self.volumes.get(volume) != "dismounted":
                    pytest.fail(f"{volume} must be locked and dismounted during the write")

        def create(path, access, *_):
            if path in VOLUMES:
                if access != 0xC0000000 or path in self.volumes:
                    pytest.fail(f"Invalid volume open: {path}, access {access:#x}")
                if self.fails == "volume-not-opened":
                    return invalid
                self.volumes[path] = "open"
                return path
            if path != self.device:
                pytest.fail(f"Unexpected device: {path}")
            if self.stream is not None:
                if not self.stream.closed or self.volumes:
                    pytest.fail("Drive or volume left open before read-back")
                if access != 0x80000000:
                    pytest.fail(f"Expected read access for read-back, got {access:#x}")
                if self.fails == "read-back-not-opened":
                    return invalid
                self.reader = self.file.open("rb")
                return self.reader
            if access != 0xC0000000:
                pytest.fail(f"Expected read and write access to the drive, got {access:#x}")
            require_locks()
            if self.fails == "not-opened":
                return invalid
            self._make_medium()
            self.stream = self.file.open("r+b")
            return self.stream

        def control(volume, code, *_):
            if self.fails == "volume-not-locked":
                return False
            state = self.volumes.get(volume)
            if code == 0x00090018 and state == "open":
                self.volumes[volume] = "locked"
            elif code == 0x00090020 and state == "locked":
                self.volumes[volume] = "dismounted"
            else:
                pytest.fail(f"Unexpected volume control {code:#x} on {volume} ({state})")
            return True

        def read(handle, buf, length, count, _):
            if not handle.readable() or length % 512:
                pytest.fail("Expected a readable handle and whole sectors")
            if handle.writable() and self.fails == "id-not-read":
                return False
            if not handle.writable() and self.fails == "read-back-cut":
                if handle.tell():
                    return False
                length = min(length, len(self.data) * 2 // 3 // 512 * 512)
            data = handle.read(length)
            if (handle is self.reader and self.fails == "read-back-differs"
                    and handle.tell() == len(self.data)):
                data = data[:-1] + bytes([data[-1] ^ 1])
            ctypes.memmove(buf, data, len(data))
            ctypes.cast(count, ctypes.POINTER(ctypes.c_ulong)).contents.value = len(data)
            return True

        def rewind(handle, offset, *_):
            if self.fails == "not-rewound":
                return False
            handle.seek(offset)
            return True

        def write(handle, buf, length, count, _):
            require_locks()
            if handle is not self.stream or not handle.writable():
                pytest.fail("Write requires the writable drive handle")
            if self.fails == "first-write-fails" or (
                    self.fails == "later-write-fails" and handle.tell()):
                return False
            size = self._write(handle, buf[:length])
            ctypes.cast(count, ctypes.POINTER(ctypes.c_ulong)).contents.value = size
            return True

        def flush(handle):
            require_locks()
            if handle is not self.stream or handle.closed:
                pytest.fail("Flush requires the open drive handle")
            self.flushed = True
            return self.fails != "flush-fails"

        def close(handle):
            if handle in VOLUMES:
                if self.stream is not None and not self.stream.closed:
                    pytest.fail("Released volume before closing the drive")
                del self.volumes[handle]
            else:
                handle.close()
            return True

        kernel = SimpleNamespace(
            CreateFileW=create, DeviceIoControl=control,
            ReadFile=read, SetFilePointerEx=rewind, WriteFile=write,
            FlushFileBuffers=flush, CloseHandle=close)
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
            drive.image.write_bytes(drive.data)
        return str(drive.image)

    monkeypatch.setattr(sd, "sd_cache_dir", lambda on_line: str(folder))
    monkeypatch.setattr(sd, "download_image", download)
    monkeypatch.setattr(sd, "decompress", decompress)
    asset = {"name": "archive.gz", "url": "https://example.invalid/archive.gz"}
    with engine._port_guard(device) if ending == "drive-busy" else nullcontext():
        ok = engine.flash_sd_image("pi", asset, device, during_write,
                                   confirmed=ending != "not-confirmed",
                                   verify=not ending.endswith("not-read-back"),
                                   expected_target=drive.target)
    if ending == "cannot-stop":
        assert stop_checked
    return ok


def _drive_image(job: str, ending: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Ended:
    system = {"pi-image-macos": "Darwin", "pi-image-windows": "Windows"}.get(job, "Linux")
    if ending.startswith("windows-") or ending in ("write-failed-before-open", "write-failed"):
        system = "Windows"
    if ending == "unsupported-system":
        system = "Unsupported"
    fails = {"write-failed-before-open": "not-opened", "write-refused": "not-removable",
             "write-failed": "short-write", "raises-after-open": "short-write"}.get(
                 ending, ending.removeprefix("windows-"))
    drive = FakeDrive(monkeypatch, tmp_path, system, fails)
    try:
        return _record_image(job, ending, monkeypatch, drive)
    finally:
        drive.close()


def _record_image(job, ending, monkeypatch, drive):
    image = str(drive.image)
    device = "OTHER-DRIVE" if ending == "other-drive" else drive.device
    said = []
    opened = False

    def short(message):
        return (message.replace(image, "IMAGE").replace("/dev/partition-of-a-test", "PARTITION")
                .replace(drive.device, "DRIVE").replace(drive.raw, "RAW-DRIVE"))

    def check_error(expected):
        error = sys.exception()
        if (expected is None or type(error) is not type(expected)
                or short(str(error)) != str(expected)):
            pytest.fail(f"{job}/{ending}: expected {expected!r}, got {error!r}")

    def logged(*args, **kwargs):
        check_error(LOGGED.get(job, {}).get(ending))

    monkeypatch.setattr(flash_engine.log, "exception", logged)

    def progress(percent, message):
        if message.startswith("[sd] wrote ") and not drive.flushed:
            pytest.fail(f"{job}/{ending}: announced byte count before flush")
        said.append((percent, short(message)))

    def on_open():
        nonlocal opened
        opened = True

    pi = job.startswith("pi-image")
    if pi:
        call = partial(_pi_image, drive, device, ending, monkeypatch, progress)
    else:
        line = partial(progress, -1)
        drive.image.write_bytes(CHANGED if ending == "image-changed" else drive.data)
        digest = hashlib.sha256(drive.data).hexdigest()
        if job == "os-image":
            entry = os_catalog.OSImage.from_dict(dict(id="test", name="Test OS", resolver="arch"))
            resolved = os_catalog.Resolved(entry.id, "1", "", entry.image_type, entry.verify_model)
            if ending not in ("not-confirmed", "empty-image"):
                size = len(drive.data) + (1 if ending == "size-changed" else 0)
                prepared = os_catalog.PreparedImage(entry, resolved, image, digest, size, "checked")
                call = partial(os_catalog.write_prepared_image, prepared, device, line,
                               expected_target=drive.target, on_open=on_open)
            else:
                call = partial(os_catalog.flash_os_image, entry, resolved, image, drive.target,
                               line, confirmed=ending == "empty-image")
        else:
            monkeypatch.setattr(tails, "verify_gpg", lambda *args: False)
            call = partial(tails.flash_local_image, image, drive.target, line,
                           confirmed=ending != "not-confirmed",
                           expected_sha256=None if ending == "no-digest" else digest,
                           sig_path=image + ".sig" if ending == "signature-refused" else None)

    try:
        answer = call()
    except (OSError, ValueError) as exc:
        check_error(RAISED.get(job, {}).get(ending))
        gave = {"raised": type(exc).__name__, "message": short(str(exc))}
    else:
        gave = {"ok" if pi else "code": answer}
    if job == "os-image":
        gave["opened"] = opened
    drive.check_contents(job, ending)
    return Ended(gave, said[-1] if said else None, tuple(said))


CASES: dict[str, dict[str, Case]] = {
    job: {ending: Case(None, partial(_in_folder, job, ending)) for ending in endings}
    for job, endings in {"uf2": UF2, **HOLDS}.items()
}
