"""A card or disk write refuses the disk the computer runs from and never goes on after a
failed step.

Disk listing, unmounting and the raw device are fakes: the device layer records what would
be written, and no real disk is listed, opened or written.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import plistlib
import stat
import threading
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from src.core import os_catalog, tails
from src.core.backends import sd_backend as sd
from src.core.firmware.request import DriveImage, OnDrive, ask

# The suite's guard replaces the platform detectors with ones that list nothing; these tests
# put the real ones back so the record shapes come from the detectors themselves.
DETECTORS = {name: getattr(sd, name)
             for name in ("_detect_sd_windows", "_detect_sd_linux", "_detect_sd_macos")}

LSBLK_SYSTEM_USB = {"blockdevices": [{
    "name": "sdb", "size": "32000000000", "rm": False, "type": "disk", "tran": "usb",
    "model": "External SSD", "serial": "SERIAL-1", "wwn": None, "ptuuid": "1a2b3c4d",
    "mountpoints": [None],
    "children": [{"name": "sdb1", "size": "32000000000", "rm": False, "type": "part",
                  "partuuid": "1a2b3c4d-01", "uuid": "UUID-1", "label": "root",
                  "fstype": "ext4", "mountpoints": ["/"]}],
}]}

LSBLK_CARD = {"blockdevices": [{
    "name": "sdc", "size": "16000000000", "rm": True, "type": "disk", "tran": "usb",
    "model": "Card Reader", "serial": "SERIAL-2", "wwn": None, "ptuuid": "5e6f7a8b",
    "mountpoints": [None],
    "children": [{"name": "sdc1", "size": "16000000000", "rm": True, "type": "part",
                  "partuuid": "5e6f7a8b-01", "uuid": "UUID-2", "label": "DATA",
                  "fstype": "vfat", "mountpoints": ["/media/user/DATA"]}],
}]}

DISKUTIL_LIST_SYSTEM = {
    "WholeDisks": ["disk4"],
    "AllDisksAndPartitions": [{"DeviceIdentifier": "disk4", "Partitions": [
        {"DeviceIdentifier": "disk4s1", "Content": "Apple_HFS", "MountPoint": "/",
         "VolumeName": "External Mac", "VolumeUUID": "VOLUME-1"}]}],
}
DISKUTIL_INFO_SYSTEM = {"TotalSize": 64_000_000_000, "Removable": False, "Internal": False,
                        "MediaName": "External Mac", "BusProtocol": "USB",
                        "SerialNumber": "SERIAL-3", "DiskUUID": "DISK-UUID-3",
                        "MediaUUID": "MEDIA-3"}

DISKUTIL_LIST_CARD = {
    "WholeDisks": ["disk5"],
    "AllDisksAndPartitions": [{"DeviceIdentifier": "disk5", "Partitions": [
        {"DeviceIdentifier": "disk5s1", "Content": "DOS_FAT_32", "MountPoint": "/Volumes/DATA",
         "VolumeName": "DATA", "VolumeUUID": "VOLUME-2"}]}],
}
DISKUTIL_INFO_CARD = {"TotalSize": 16_000_000_000, "Removable": True, "Internal": False,
                      "MediaName": "Card", "BusProtocol": "USB", "SerialNumber": "SERIAL-4",
                      "DiskUUID": "DISK-UUID-4", "MediaUUID": "MEDIA-4"}

GET_DISK_CARD = {"Number": 3, "FriendlyName": "Card Reader", "Size": 16_000_000_000,
                 "BusType": "USB", "PartitionStyle": "MBR", "IsSystem": False, "IsBoot": False,
                 "MediaType": "Removable Media", "Capabilities": [3, 4, 7],
                 "UniqueId": "SERIAL-5", "DiskGuid": None, "DiskSignature": 1519025035,
                 "VolumeIds": [None, "VOLUME-3"], "VolumePaths": ["VOLUME-PATH-3"],
                 "VolumeLabels": ["DATA", "(unlabeled)"], "LabelsKnown": True}
# PowerShell writes a list of one as its one text.
GET_DISK_ONE_LABEL = {**GET_DISK_CARD, "MediaType": "Fixed hard disk media",
                      "Capabilities": [3, 4], "VolumeLabels": "DATA"}
GET_DISK_BLANK = {**GET_DISK_CARD, "PartitionStyle": "RAW", "MediaType": None,
                  "Capabilities": None, "DiskSignature": None, "VolumeIds": None,
                  "VolumePaths": None, "VolumeLabels": None, "LabelsKnown": False}


class Device:
    """Stands in for every program the backend starts and for the raw device. ``written``
    records each raw write that would have reached a disk."""

    def __init__(self, monkeypatch, system: str, *, lsblk=None, diskutil=None, get_disk=None,
                 unmount_fails: str = "", mounted_again: bool = False, raw: bool = False):
        self.system = system
        self.lsblk = lsblk
        self.diskutil = diskutil or (None, None)
        self.get_disk = get_disk
        self.unmount_fails = unmount_fails
        self.mounted_again = mounted_again
        self.unmounted: set[str] = set()
        self.started: list[list[str]] = []
        self.written: list[str] = []
        monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: system))
        for name, detector in DETECTORS.items():
            monkeypatch.setattr(sd, name, detector)
        monkeypatch.setattr(sd, "subprocess", SimpleNamespace(
            run=self.run, Popen=self.popen, PIPE=-1, STDOUT=-2, DEVNULL=-3))
        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
        if not raw:
            monkeypatch.setattr(sd, "_write_direct", self.raw_write)
        monkeypatch.setattr(sd, "_write_windows", self.raw_write)
        monkeypatch.setattr(sd, "verify_write", lambda *_a, **_k: True)

    def raw_write(self, _image, device, *_a, **_k):
        self.written.append(device)
        return 0

    def popen(self, argv, *_a, **_k):
        self.started.append(list(argv))
        self.written.append(argv[-4] if "dd" in argv else " ".join(argv))
        return SimpleNamespace(stdout=iter(()), wait=lambda *a, **k: 0, returncode=0,
                               kill=lambda: None)

    def run(self, argv, *_a, **kwargs):
        self.started.append(list(argv))
        text = kwargs.get("text")
        out, err, code = "", "", 0
        if argv[0] == "powershell":
            out = json.dumps(self.get_disk)
        elif argv[0] == "lsblk" and "-b" in argv:
            out = json.dumps(self.lsblk)
        elif argv[0] == "lsblk":
            disk = self.lsblk["blockdevices"][0]
            if "-J" in argv:
                out = json.dumps({"blockdevices": [{
                    "name": disk["name"], "mountpoint": None,
                    "children": [{"name": c["name"],
                                  "mountpoint": (None if c["mountpoints"][0] in self.unmounted
                                                 else c["mountpoints"][0])}
                                 for c in disk["children"]]}]})
            else:
                out = "\n".join(c["mountpoints"][0] for c in disk["children"]) + "\n"
        elif argv[0] == "umount" and self.unmount_fails:
            err, code = self.unmount_fails, 32
        elif argv[0] == "umount" and not self.mounted_again:
            self.unmounted.add(argv[1])
        elif argv[:2] == ["diskutil", "list"]:
            out = plistlib.dumps(self.diskutil[0]).decode()
        elif argv[:2] == ["diskutil", "info"]:
            out = plistlib.dumps(self.diskutil[1]).decode()
        elif argv[:2] == ["diskutil", "unmountDisk"] and self.unmount_fails:
            out, code = self.unmount_fails, 1
        if not text:
            out, err = out.encode(), err.encode()
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


def the_picked_drive(system: str) -> sd.DriveTarget:
    """The record the drive picker returns, built by the platform's own detector."""
    card, = sd.detect_sd_cards(lambda _line: None)
    return sd.DriveTarget.from_card(card)


@pytest.mark.parametrize("system, listing, fixed", [
    pytest.param("Windows", {"get_disk": GET_DISK_CARD}, False, id="windows"),
    pytest.param("Windows", {"get_disk": GET_DISK_ONE_LABEL}, True, id="windows, one label"),
    pytest.param("Windows", {"get_disk": GET_DISK_BLANK}, None, id="windows, blank"),
    pytest.param("Linux", {"lsblk": LSBLK_CARD}, False, id="linux"),
    pytest.param("Linux", {"lsblk": LSBLK_SYSTEM_USB}, True, id="linux, fixed"),
    pytest.param("Darwin", {"diskutil": (DISKUTIL_LIST_CARD, DISKUTIL_INFO_CARD)}, False,
                 id="macos"),
    pytest.param("Darwin", {"diskutil": (DISKUTIL_LIST_SYSTEM, DISKUTIL_INFO_SYSTEM)}, True,
                 id="macos, fixed"),
])
def test_each_drive_that_is_listed_can_be_chosen_and_asked_for(monkeypatch, system, listing,
                                                               fixed):
    Device(monkeypatch, system, **listing)
    card, = sd.detect_sd_cards(lambda _line: None)
    target = sd.DriveTarget.from_card(card)

    held = asdict(target)
    assert held == {**{name: card[name] for name in held}, "labels": tuple(card["labels"])}
    assert target.fixed is fixed
    # The web keeps the list in its session, which goes through JSON.
    assert sd.DriveTarget.from_card(json.loads(json.dumps(card))) == target
    made = ask(DriveImage("os", of="arch"), OnDrive(target), work_id="4f1c22aa")
    assert made.target.drive is target


def an_image(tmp_path):
    image = tmp_path / "an-image.img"
    image.write_bytes(b"\x5a" * 4096)
    return image


SYSTEM_DISKS = [
    pytest.param("Linux", {"lsblk": LSBLK_SYSTEM_USB}, id="linux"),
    pytest.param("Darwin", {"diskutil": (DISKUTIL_LIST_SYSTEM, DISKUTIL_INFO_SYSTEM)},
                 id="macos"),
]


def write_through_os_catalog(image, target):
    entry = os_catalog.get_image("arch")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    resolved = os_catalog.Resolved("arch", "v", "https://example.invalid/arch.iso", "iso",
                                   "image_sig", sha256=digest, source="pinned")
    return os_catalog.flash_os_image(entry, resolved, str(image), target, lambda _l: None,
                                     confirmed=True)


def write_through_tails(image, target):
    return tails.flash_local_image(str(image), target, lambda _l: None,
                                   expected_sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
                                   confirmed=True)


def write_through_pi_image(image, target, monkeypatch):
    monkeypatch.setattr(sd, "sd_cache_dir", lambda *_a: str(image.parent))
    monkeypatch.setattr(sd, "download_image", lambda *_a, **_k: str(image))
    monkeypatch.setattr(sd, "decompress", lambda *_a, **_k: str(image))
    asset = {"name": image.name, "url": "https://example.invalid/an-image.img"}
    return sd.flash_sd("pwnagotchi", asset, target, lambda _l: None, confirmed=True)


@pytest.mark.parametrize("system, listing", SYSTEM_DISKS)
@pytest.mark.parametrize("caller", ["os_catalog", "tails", "pi image"])
def test_the_disk_the_computer_runs_from_is_refused_through_every_caller(
        monkeypatch, tmp_path, system, listing, caller):
    device = Device(monkeypatch, system, **listing)
    target = the_picked_drive(system)
    assert target.system is True
    image = an_image(tmp_path)

    with pytest.raises(ValueError, match="system or boot"):
        if caller == "os_catalog":
            write_through_os_catalog(image, target)
        elif caller == "tails":
            write_through_tails(image, target)
        else:
            write_through_pi_image(image, target, monkeypatch)

    assert device.written == []


@pytest.mark.parametrize("system, listing", SYSTEM_DISKS)
def test_the_engine_refuses_the_disk_the_computer_runs_from(monkeypatch, tmp_path, system,
                                                             listing):
    from src.core.flash_engine import FlashEngine

    device = Device(monkeypatch, system, **listing)
    target = the_picked_drive(system)
    image = an_image(tmp_path)
    monkeypatch.setattr(sd, "download_image", lambda *_a, **_k: str(image))
    monkeypatch.setattr(sd, "decompress", lambda *_a, **_k: str(image))
    monkeypatch.setattr(sd, "sd_cache_dir", lambda *_a: str(tmp_path))
    said = []

    ok = FlashEngine().flash_sd_image(
        "pwnagotchi", {"name": image.name, "url": "https://example.invalid/an-image.img"},
        target.device, lambda _pct, line: said.append(line), confirmed=True,
        expected_target=target)

    assert ok is False
    assert any("system or boot" in line for line in said)
    assert device.written == []


def test_a_write_needs_the_record_the_picker_returned(monkeypatch, tmp_path):
    device = Device(monkeypatch, "Linux", lsblk=LSBLK_CARD)
    with pytest.raises(TypeError, match="DriveTarget"):
        sd.write_image(str(an_image(tmp_path)), "/dev/sdc", lambda _l: None, confirmed=True)
    assert device.written == []


def test_a_card_the_picker_returned_is_written(monkeypatch, tmp_path):
    device = Device(monkeypatch, "Linux", lsblk=LSBLK_CARD)
    target = the_picked_drive("Linux")

    assert sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True) == 0
    assert device.written == ["/dev/sdc"]


@pytest.mark.parametrize("system, listing, held", [
    pytest.param("Linux", {"lsblk": LSBLK_CARD},
                 "umount: /media/user/DATA: target is busy.", id="linux"),
    pytest.param("Darwin", {"diskutil": (DISKUTIL_LIST_CARD, DISKUTIL_INFO_CARD)},
                 "Unmount of disk5 failed: at least one volume could not be unmounted\n"
                 "Unmount was dissented by PID 412 (/usr/bin/indexer)", id="macos"),
])
def test_a_write_after_a_failed_unmount_is_refused(monkeypatch, tmp_path, system, listing,
                                                    held):
    device = Device(monkeypatch, system, unmount_fails=held, **listing)
    target = the_picked_drive(system)

    with pytest.raises(ValueError, match="could not unmount") as refused:
        sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True)

    said = str(refused.value)
    assert ("/dev/sdc1" if system == "Linux" else "/dev/disk5") in said
    assert held.splitlines()[-1] in said
    assert device.written == []


def test_a_failed_mount_listing_is_refused(monkeypatch, tmp_path):
    device = Device(monkeypatch, "Linux", lsblk=LSBLK_CARD)
    target = the_picked_drive("Linux")
    run = device.run

    def listing_fails(argv, *a, **k):
        if argv[0] == "lsblk" and "-b" not in argv:
            return SimpleNamespace(returncode=1, stdout="", stderr="lsblk: not a block device")
        return run(argv, *a, **k)

    monkeypatch.setattr(sd.subprocess, "run", listing_fails)
    with pytest.raises(ValueError, match="not a block device"):
        sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True)
    assert device.written == []


IMAGE_BYTES = bytes(range(256)) * 2048


class Paused:
    """gzip.open whose reader stops after its first chunk until released, so one job's
    decompression can be caught half done while another job reads the result."""

    def __init__(self):
        self.midway = threading.Event()
        self.go = threading.Event()
        self.pause_next = False

    def open(self, path, mode="rb"):
        reader = gzip.open(path, mode)
        if not self.pause_next:
            return reader
        self.pause_next = False
        paused = self
        first = [True]

        class Reader:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                reader.close()

            def read(self, size=-1):
                if not first[0]:
                    paused.midway.set()
                    paused.go.wait(10)
                first[0] = False
                return reader.read(size)

        return Reader()


@pytest.fixture()
def an_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "_CHUNK", 4096)
    archive = tmp_path / "image.img.gz"
    archive.write_bytes(gzip.compress(IMAGE_BYTES))
    return archive


def test_a_second_decompression_never_truncates_the_image_a_first_job_reads(
        tmp_path, monkeypatch, an_archive):
    paused = Paused()
    monkeypatch.setattr(sd, "gzip", SimpleNamespace(open=paused.open))
    cache = tmp_path / "cache"
    first = sd.decompress(str(an_archive), str(cache), lambda _l: None)
    second = {}

    paused.pause_next = True
    job = threading.Thread(target=lambda: second.update(
        path=sd.decompress(str(an_archive), str(cache), lambda _l: None)))
    job.start()
    paused.midway.wait(2)
    with open(first, "rb") as fh:
        read_by_the_first_job = fh.read()
    paused.go.set()
    job.join(10)

    assert read_by_the_first_job == IMAGE_BYTES
    with open(second["path"], "rb") as fh:
        assert fh.read() == IMAGE_BYTES


def test_two_concurrent_decompressions_of_one_image_both_end_complete(
        tmp_path, monkeypatch, an_archive):
    paused = Paused()
    monkeypatch.setattr(sd, "gzip", SimpleNamespace(open=paused.open))
    cache = tmp_path / "cache"
    results = {}

    def job(name):
        results[name] = sd.decompress(str(an_archive), str(cache), lambda _l: None)

    paused.pause_next = True
    first = threading.Thread(target=job, args=("first",))
    first.start()
    paused.midway.wait(2)
    second = threading.Thread(target=job, args=("second",))
    second.start()
    second.join(0.5)
    paused.go.set()
    first.join(10)
    second.join(10)

    for name in ("first", "second"):
        with open(results[name], "rb") as fh:
            assert fh.read() == IMAGE_BYTES, name
    assert [p.name for p in cache.iterdir() if p.suffix == ".part"] == []


def test_a_changed_archive_is_decompressed_again(tmp_path, monkeypatch, an_archive):
    cache = tmp_path / "cache"
    sd.decompress(str(an_archive), str(cache), lambda _l: None)
    an_archive.write_bytes(gzip.compress(b"new" * 1000))
    out = sd.decompress(str(an_archive), str(cache), lambda _l: None)
    with open(out, "rb") as fh:
        assert fh.read() == b"new" * 1000


def _response(chunks, declared):
    return SimpleNamespace(
        is_redirect=False, is_permanent_redirect=False,
        headers={"content-length": str(declared)}, raise_for_status=lambda: None,
        iter_content=lambda chunk_size=1: iter(chunks), close=lambda: None)


def test_a_short_tails_download_fails_with_both_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(tails.requests, "get", lambda *_a, **_k: _response([b"abc"], 6))
    with pytest.raises(ValueError, match="got 3 of 6 bytes"):
        tails.download_image("https://download.tails.net/tails/tails-amd64-6.0.img",
                             str(tmp_path), lambda _l: None)
    assert list(tmp_path.iterdir()) == []


def test_a_complete_tails_download_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(tails.requests, "get",
                        lambda *_a, **_k: _response([b"abc", b"def"], 6))
    out = tails.download_image("https://download.tails.net/tails/tails-amd64-6.0.img",
                               str(tmp_path), lambda _l: None)
    with open(out, "rb") as fh:
        assert fh.read() == b"abcdef"


def test_a_partition_mounted_again_after_its_unmount_is_refused(monkeypatch, tmp_path):
    device = Device(monkeypatch, "Linux", lsblk=LSBLK_CARD, mounted_again=True)
    target = the_picked_drive("Linux")

    with pytest.raises(ValueError, match="still mounted") as refused:
        sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True)

    assert "/dev/sdc1 at /media/user/DATA" in str(refused.value)
    assert device.written == []


CARD_SIZE = 16_000_000_000


def a_disk(tmp_path, disk_id_hex: str):
    """A file standing in for the card: an MBR whose disk id is *disk_id_hex*."""
    header = bytearray(4096)
    header[440:444] = bytes.fromhex(disk_id_hex)[::-1]
    header[510:512] = b"\x55\xaa"
    disk = tmp_path / "the-card"
    disk.write_bytes(bytes(header))
    return disk


@pytest.fixture()
def opened_as_listed(monkeypatch, tmp_path):
    """The raw open and the size call are fakes; everything else of _write_direct is real.
    Returns the disk file and the size the open device answers with, to be set by the test."""
    answers = {"size": CARD_SIZE}
    disk_file = {}

    def open_device(path):
        assert path == "/dev/sdc"
        return os.open(disk_file["path"], os.O_RDWR | getattr(os, "O_BINARY", 0))

    monkeypatch.setattr(sd, "_open_device", open_device)
    monkeypatch.setattr(sd, "_device_size", lambda fd, path: answers["size"])
    return disk_file, answers


def test_the_opened_card_is_written_when_it_is_the_one_listed(monkeypatch, tmp_path,
                                                               opened_as_listed):
    disk_file, _answers = opened_as_listed
    disk = a_disk(tmp_path, "5e6f7a8b")
    disk_file["path"] = str(disk)
    Device(monkeypatch, "Linux", lsblk=LSBLK_CARD, raw=True)
    target = the_picked_drive("Linux")

    assert sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True) == 0
    assert disk.read_bytes().startswith(b"\x5a" * 4096)


def test_a_card_of_another_size_at_open_is_refused(monkeypatch, tmp_path, opened_as_listed):
    disk_file, answers = opened_as_listed
    disk = a_disk(tmp_path, "5e6f7a8b")
    before = disk.read_bytes()
    disk_file["path"] = str(disk)
    answers["size"] = 8_000_000_000
    Device(monkeypatch, "Linux", lsblk=LSBLK_CARD, raw=True)
    target = the_picked_drive("Linux")

    with pytest.raises(ValueError, match="8000000000 bytes as opened"):
        sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True)
    assert disk.read_bytes() == before


def test_a_card_with_another_disk_id_at_open_is_refused(monkeypatch, tmp_path,
                                                         opened_as_listed):
    disk_file, _answers = opened_as_listed
    disk = a_disk(tmp_path, "deadbeef")
    before = disk.read_bytes()
    disk_file["path"] = str(disk)
    Device(monkeypatch, "Linux", lsblk=LSBLK_CARD, raw=True)
    target = the_picked_drive("Linux")

    with pytest.raises(ValueError, match="different identity"):
        sd.write_image(str(an_image(tmp_path)), target, lambda _l: None, confirmed=True)
    assert disk.read_bytes() == before


def test_a_regular_file_is_not_taken_for_a_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: "Linux"))
    plain = tmp_path / "plain"
    plain.write_bytes(b"x" * 512)
    fd = os.open(str(plain), os.O_RDONLY)
    try:
        with pytest.raises(ValueError, match="not a block device"):
            sd._device_size(fd, str(plain))
    finally:
        os.close(fd)


def test_linux_opens_the_disk_exclusively(monkeypatch):
    monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: "Linux"))
    flags = []
    with monkeypatch.context() as m:
        m.setattr(sd.os, "open", lambda path, how: flags.append(how) or 7)
        assert sd._open_device("/dev/sdc") == 7
    assert flags[0] & os.O_EXCL


@pytest.mark.parametrize("mode, uid, problem", [
    (stat.S_IFDIR | 0o700, 1000, ""),
    (stat.S_IFLNK | 0o777, 1000, "is a link"),
    (stat.S_IFREG | 0o600, 1000, "is not a folder"),
    (stat.S_IFDIR | 0o700, 0, "belongs to user 0, not 1000"),
    (stat.S_IFDIR | 0o777, 1000, "can be written by others (mode 777)"),
    (stat.S_IFDIR | 0o720, 1000, "can be written by its group (mode 720)"),
])
def test_the_image_folder_must_be_private(mode, uid, problem):
    assert sd._private_dir_problem(mode, uid, 1000) == problem


def test_a_cached_image_that_changed_is_unpacked_again(tmp_path, monkeypatch, an_archive):
    cache = tmp_path / "cache"
    said = []
    out = sd.decompress(str(an_archive), str(cache), said.append)
    changed = bytearray(IMAGE_BYTES)
    changed[100] ^= 0xFF
    with open(out, "wb") as fh:
        fh.write(changed)

    again = sd.decompress(str(an_archive), str(cache), said.append)

    with open(again, "rb") as fh:
        assert fh.read() == IMAGE_BYTES
    assert any("changed since it was unpacked" in line for line in said)


def test_an_unchanged_cached_image_is_reused(tmp_path, monkeypatch, an_archive):
    cache = tmp_path / "cache"
    said = []
    sd.decompress(str(an_archive), str(cache), said.append)
    sd.decompress(str(an_archive), str(cache), said.append)
    assert any("already unpacked" in line for line in said)


@pytest.fixture()
def homes(monkeypatch, tmp_path):
    """A person's home (uid 501) that $HOME names, and root's home as the password database
    gives it. Platform, effective user, password database and lstat are fakes; lstat answers
    for an existing path from the owner given in ``owners`` or the home it lies in, and the
    test can set a mode for a path. mkdir is recorded, chmod is refused."""
    person, root_home = tmp_path / "person", tmp_path / "root-home"
    person.mkdir()
    root_home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(person))
    modes, made = {}, []
    euid = {"uid": 0}
    real_lstat, real_mkdir = os.lstat, os.mkdir

    def lstat(path, *a, **k):
        found = real_lstat(path, *a, **k)
        path = os.path.normpath(str(path))
        uid = 501 if path.startswith(str(person)) else 0
        return SimpleNamespace(st_mode=modes.get(path, stat.S_IFDIR | 0o700), st_uid=uid,
                               real=found)

    def mkdir(path, mode=0o777):
        made.append(os.path.normpath(str(path)))
        real_mkdir(path, mode)

    monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: "Darwin"))
    monkeypatch.setattr(os, "geteuid", lambda: euid["uid"], raising=False)
    monkeypatch.setattr(sd, "_own_home", lambda uid: str(root_home) if uid == 0 else "/nowhere")
    monkeypatch.setattr(sd.os, "lstat", lstat)
    monkeypatch.setattr(sd.os, "mkdir", mkdir)
    monkeypatch.setattr(sd.os, "chmod", lambda *_a, **_k: pytest.fail("chmod"))
    monkeypatch.setattr(sd, "_CACHES_ANNOUNCED", set())
    monkeypatch.setattr(sd, "kept_files", SimpleNamespace(
        Kept=lambda *_a: pytest.fail("Kept.folder creates before the checks")))
    return SimpleNamespace(person=person, root_home=root_home, modes=modes, made=made,
                           euid=euid)


def test_root_uses_its_own_home_whatever_is_in_the_home_that_HOME_names(homes):
    # Root made this folder in the person's home on an earlier run with HOME kept.
    (homes.person / ".cyber-controller" / "sd_images").mkdir(parents=True)
    said = []

    folder = sd.private_cache_dir("sd_images", said.append)

    assert folder == os.path.join(os.path.realpath(homes.root_home), ".cyber-controller",
                                  "sd_images")
    assert os.path.isdir(folder)
    assert said == [f"[cache] images are kept in {folder} until removed; they used to sit in "
                    "the system's temp folder"]


def test_a_user_with_a_healthy_home_uses_the_usual_folder(homes):
    homes.euid["uid"] = 501

    folder = sd.private_cache_dir("sd_images", lambda _l: None)

    assert folder == os.path.join(os.path.realpath(homes.person), ".cyber-controller",
                                  "sd_images")
    assert os.path.isdir(folder)


def test_a_home_others_can_write_in_is_refused(homes):
    homes.euid["uid"] = 501
    homes.modes[os.path.normpath(os.path.realpath(homes.person))] = stat.S_IFDIR | 0o757

    with pytest.raises(ValueError, match="can be written by others"):
        sd.private_cache_dir("sd_images", lambda _l: None)
    assert homes.made == []


def test_an_app_folder_that_is_a_link_is_refused_before_anything_is_made(homes):
    homes.euid["uid"] = 501
    app = homes.person / ".cyber-controller"
    app.mkdir()
    homes.modes[os.path.normpath(os.path.realpath(app))] = stat.S_IFLNK | 0o777
    homes.made.clear()

    with pytest.raises(ValueError, match="is a link"):
        sd.private_cache_dir("sd_images", lambda _l: None)
    assert homes.made == []


def test_a_root_cache_folder_its_group_can_write_in_is_refused(homes):
    folder = os.path.realpath(homes.root_home) + "/.cyber-controller/sd_images"
    os.makedirs(folder)
    homes.modes[os.path.normpath(folder)] = stat.S_IFDIR | 0o770
    homes.made.clear()

    with pytest.raises(ValueError, match="can be written by its group"):
        sd.private_cache_dir("sd_images", lambda _l: None)
    assert homes.made == []


def test_a_home_its_group_can_write_in_is_refused(homes):
    homes.euid["uid"] = 501
    homes.modes[os.path.normpath(os.path.realpath(homes.person))] = stat.S_IFDIR | 0o775

    with pytest.raises(ValueError, match="can be written by its group") as refused:
        sd.private_cache_dir("sd_images", lambda _l: None)
    assert "chmod g-w" in str(refused.value)
    assert homes.made == []
