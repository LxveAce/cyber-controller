"""OS workspace writes use stand-ins for enumeration, network, raw open, and read-back."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
from io import BytesIO
from types import SimpleNamespace

import pytest

from src.core import os_catalog as catalog
from src.core.backends import sd_backend as sd

_DETECT_WINDOWS = sd._detect_sd_windows
_DETECT_LINUX = sd._detect_sd_linux
_DETECT_MACOS = sd._detect_sd_macos
_RAW_WINDOWS = sd._write_windows


def _image_response(body=b"image bytes", length=None):
    response = catalog.requests.Response()
    response.status_code = 200
    response.raw = BytesIO(body)
    if length is not None:
        response.headers["Content-Length"] = length
    return response


@pytest.mark.parametrize("image_id", ["tails", "kali", "arch", "parrot"])
def test_prepared_catalog_image_checks_bytes_before_a_write(
        image_id, tmp_path, monkeypatch, data_root):
    image = tmp_path / f"{image_id}.iso"
    digest = hashlib.sha256(b"image bytes").hexdigest()
    entry = catalog.get_image(image_id)
    resolved = catalog.Resolved(image_id, "v", f"https://archlinux.org/{image.name}", "iso",
                                "image_sig", sha256=digest, source="pinned")
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: resolved)
    monkeypatch.setattr(catalog.requests, "get", lambda *_a, **_k: _image_response())
    monkeypatch.setattr(catalog.sd, "write_image", lambda *_a, **_k: pytest.fail("raw write"))

    prepared = catalog.prepare_os_image(entry, str(tmp_path), lambda _line: None, online=False)

    assert prepared.image_path == str(image)
    assert prepared.verification == "sha256"
    assert prepared.digest == digest
    assert prepared.resolved.version == "v"


def test_unchecked_preparation_never_starts_a_write(tmp_path, monkeypatch, data_root):
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://archlinux.org/image.iso", "iso",
                                "image_sig")
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: resolved)
    monkeypatch.setattr(catalog.requests, "get", lambda *_a, **_k: _image_response())
    monkeypatch.setattr(catalog.sd, "write_image", lambda *_a, **_k: pytest.fail("raw write"))

    prepared = catalog.prepare_os_image(entry, str(tmp_path), lambda _line: None)
    assert prepared.verification == "unverified"


def test_prepared_image_reports_a_pinned_key_signature(tmp_path, monkeypatch, data_root):
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://archlinux.org/arch.iso", "iso",
                                "image_sig")
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: resolved)
    monkeypatch.setattr(catalog.requests, "get", lambda *_a, **_k: _image_response())
    monkeypatch.setattr(catalog, "verify_gpg_detached", lambda *_a, **_k: True)
    prepared = catalog.prepare_os_image(entry, str(tmp_path), lambda _line: None,
                                        sig_path="fake-signature")
    assert prepared.verification == "signature"


def test_checked_bytes_and_target_facts_reach_the_writer(tmp_path, monkeypatch):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://example.invalid/arch.iso", "iso",
                                "image_sig")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    prepared = catalog.PreparedImage(entry, resolved, str(image), digest, image.stat().st_size,
                                     "unverified")
    target = {"device": "fake-disk", "identity": "unique"}
    calls = []
    monkeypatch.setattr(catalog.sd, "write_image",
                        lambda _image, drive, *_a, **_k: calls.append(drive) or 0)
    monkeypatch.setattr(catalog.sd, "verify_write", lambda *_a, **_k: True)
    assert catalog.write_prepared_image(prepared, "fake-disk", lambda _line: None,
                                        expected_target=target) == 0
    assert calls[0] == sd.DriveTarget.from_card(target)
    with pytest.raises(ValueError, match="chosen drive"):
        catalog.write_prepared_image(prepared, "another-disk", lambda _line: None,
                                     expected_target=target)
    image.write_bytes(b"changed!!!x")
    with pytest.raises(ValueError, match="image changed"):
        catalog.write_prepared_image(prepared, "fake-disk", lambda _line: None,
                                     expected_target=target)
    assert len(calls) == 1


def test_cli_uses_the_preparation_flow(tmp_path, monkeypatch):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://example.invalid/image.iso", "iso",
                                "image_sig")
    prepared = catalog.PreparedImage(entry, resolved, str(image), "digest", 11, "unverified")
    calls = []
    monkeypatch.setattr(catalog, "prepare_os_image",
                        lambda *args, **kwargs: calls.append((args, kwargs)) or prepared)
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: pytest.fail("separate resolve"))
    monkeypatch.setattr(catalog.sd, "detect_sd_cards", lambda _line: [
        {"device": "fake-disk", "name": "Fake", "size": 100, "bus": "USB",
         "identity": "fake-medium", "removable": True, "fixed": False,
         "system": False, "boot": False,
         "labels": [], "labels_known": True}])
    writes = []
    monkeypatch.setattr(catalog, "write_prepared_image",
                        lambda *_a, **kwargs: writes.append(kwargs) or 0, raising=False)

    assert catalog.run_os_flash_cli("arch", target="fake-disk", image=str(image),
                                    assume_yes=True, offline=True) == 0
    assert calls[0][1]["local_image"] == str(image)
    assert writes[0].get("expected_target") is not None
    assert writes[0]["expected_target"].identity == "fake-medium"


def test_cli_erase_question_names_fixed_disk_and_volumes(tmp_path, monkeypatch, capsys):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://example.invalid/arch.iso", "iso",
                                "image_sig")
    prepared = catalog.PreparedImage(entry, resolved, str(image), "digest", 11, "unverified")
    card = {"device": "fake-disk", "name": "External SSD", "size": 4096, "bus": "USB",
            "removable": True, "identity": "unique", "fixed": True,
            "labels": ["DATA", "BACKUP"], "labels_known": True}
    monkeypatch.setattr(catalog, "prepare_os_image", lambda *_a, **_k: prepared)
    monkeypatch.setattr(catalog.sd, "detect_sd_cards", lambda _line: [card])
    monkeypatch.setattr(catalog, "write_prepared_image", lambda *_a, **_k: 0)
    monkeypatch.setattr("builtins.input", lambda _prompt: "fake-disk")

    assert catalog.run_os_flash_cli("arch", target="fake-disk", image=str(image)) == 0
    question = capsys.readouterr().out
    assert all(word in question for word in ("ERASE", "External SSD", "4096", "DATA",
                                            "BACKUP", "fixed"))


def test_cli_refuses_a_drive_replaced_after_the_erase_question(tmp_path, monkeypatch):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://example.invalid/arch.iso", "iso",
                                "image_sig")
    prepared = catalog.PreparedImage(entry, resolved, str(image),
                                     hashlib.sha256(b"image bytes").hexdigest(), 11, "sha256")
    first = {"device": "fake-disk", "name": "Stick A", "size": 4096, "bus": "USB",
             "removable": True, "identity": "card-A", "system": False, "boot": False,
             "fixed": False, "labels": ["BOOT"], "labels_known": True}
    second = dict(first, name="Backup B", identity="card-B", labels=["PHOTOS"])
    scans = []

    def detect(_line):
        scans.append(1)
        return [first if len(scans) <= 2 else second]

    monkeypatch.setattr(catalog, "prepare_os_image", lambda *_a, **_k: prepared)
    monkeypatch.setattr(sd, "detect_sd_cards", detect)
    monkeypatch.setattr(sd.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sd, "_write_windows", lambda *_a, **_k: pytest.fail("raw write"))
    monkeypatch.setattr(sd, "verify_write", lambda *_a, **_k: pytest.fail("read-back"))
    monkeypatch.setattr("builtins.input", lambda _prompt: "fake-disk")

    assert catalog.run_os_flash_cli("arch", target="fake-disk", image=str(image)) == 1
    assert len(scans) >= 3


def test_windows_selection_carries_identity_and_volume_labels(monkeypatch):
    row = {"Number": 9, "FriendlyName": "External SSD", "Size": 8_000_000,
           "BusType": "USB", "IsSystem": False, "IsBoot": False,
           "MediaType": "Fixed hard disk media", "Capabilities": [3, 4],
           "UniqueId": "disk-serial", "VolumeLabels": ["DATA", "BACKUP"],
           "LabelsKnown": True}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))

    lines = []
    cards = _DETECT_WINDOWS(lines.append)
    assert cards, lines
    card, = cards

    assert card["identity"] == "disk-serial"
    assert card["fixed"] is True
    assert card["labels"] == ["DATA", "BACKUP"]
    assert card["labels_known"] is True
    assert card["system"] is False and card["boot"] is False


def test_windows_single_volume_label_is_not_split_into_letters(monkeypatch):
    row = {"Number": 9, "FriendlyName": "External", "Size": 4096, "BusType": "USB",
           "IsSystem": False, "IsBoot": False, "MediaType": "Removable Media",
           "Capabilities": [7], "UniqueId": "unique",
           "VolumeLabels": "DATA", "LabelsKnown": True}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))
    card, = _DETECT_WINDOWS(lambda _line: None)
    assert card["labels"] == ["DATA"]


def test_windows_removability_uses_a_field_that_get_disk_can_supply(monkeypatch):
    row = {"Number": 3, "FriendlyName": "USB stick", "Size": 4096,
           "BusType": "USB", "IsSystem": False, "IsBoot": False,
           "MediaType": "Removable Media", "Capabilities": [7],
           "UniqueId": "reader", "VolumeLabels": ["DATA"], "LabelsKnown": True}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))

    card, = _DETECT_WINDOWS(lambda _line: None)
    assert card["fixed"] is False


def test_windows_unknown_removability_is_not_called_fixed(monkeypatch):
    row = {"Number": 3, "FriendlyName": "Unknown USB", "Size": 4096,
           "BusType": "USB", "IsSystem": False, "IsBoot": False,
           "MediaType": "", "Capabilities": [], "UniqueId": "reader",
           "VolumeLabels": [], "LabelsKnown": True}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))

    card, = _DETECT_WINDOWS(lambda _line: None)
    assert card["fixed"] is None


def test_windows_raw_disk_has_known_empty_volume_list(monkeypatch):
    row = {"Number": 3, "FriendlyName": "Blank stick", "Size": 4096,
           "BusType": "USB", "IsSystem": False, "IsBoot": False,
           "PartitionStyle": "RAW", "MediaType": "Removable Media",
           "Capabilities": [7], "UniqueId": "reader", "VolumeLabels": [],
           "LabelsKnown": False}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))

    card, = _DETECT_WINDOWS(lambda _line: None)
    assert card["labels"] == []
    assert card["labels_known"] is True


def test_linux_external_disk_carries_nested_volume_and_boot_facts(monkeypatch):
    row = {"blockdevices": [{"name": "fake", "type": "disk", "size": 4096,
                              "rm": False, "tran": "usb", "model": "External SSD",
                              "serial": "serial", "mountpoints": [None], "children": [
                                  {"type": "part", "label": "DATA", "fstype": "vfat",
                                   "mountpoints": ["/mnt/data"]},
                                  {"type": "part", "label": None, "fstype": "ext4",
                                   "mountpoints": ["/"]}]}]}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))
    card, = _DETECT_LINUX(lambda _line: None)
    assert card["identity"] == "serial"
    assert card["fixed"] is True
    assert card["labels"] == ["DATA", "(unlabeled)"]
    assert card["boot"] is True and card["system"] is True


def test_card_swap_in_one_reader_changes_the_medium_identity(monkeypatch):
    def scan(volume_uuid):
        row = {"blockdevices": [{"name": "fake", "type": "disk", "size": 4096,
                                  "rm": True, "tran": "usb", "model": "Card Reader",
                                  "serial": "same-reader", "ptuuid": "same-table",
                                  "mountpoints": [None], "children": [{
                                      "type": "part", "label": "CAMERA", "fstype": "exfat",
                                      "uuid": volume_uuid, "partuuid": "same-partition",
                                      "mountpoints": ["/media/CAMERA"]}]}]}
        monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
            returncode=0, stdout=json.dumps(row), stderr=""))
        card, = _DETECT_LINUX(lambda _line: None)
        return card

    first = scan("AAAA-1111")
    second = scan("BBBB-2222")
    assert first["identity"] == second["identity"]
    assert first["name"] == second["name"] and first["labels"] == second["labels"]
    assert first["medium_id"] != second["medium_id"]


def _raw_disk(tmp_path, monkeypatch, disk_id_hex: str):
    """A file standing in for the raw device; only its open and its size call are fakes."""
    header = bytearray(2048)
    header[440:444] = bytes.fromhex(disk_id_hex)
    header[510:512] = b"\x55\xaa"
    disk = tmp_path / "fake-disk"
    disk.write_bytes(bytes(header))
    monkeypatch.setattr(sd, "_open_device", lambda path: os.open(
        str(disk), os.O_RDWR | getattr(os, "O_BINARY", 0)))
    monkeypatch.setattr(sd, "_device_size", lambda fd, path: 2048)
    return disk, bytes(header)


def _at_first_write(opened):
    """Note in *opened* that the first write to the drive is next."""
    return lambda step: step == sd.Reached.WRITING and opened.append(True)


def _listed(disk_id: str) -> "sd.DriveTarget":
    return sd.DriveTarget.from_card({"device": "fake-disk", "size": 2048, "disk_id": disk_id})


def test_raw_handle_disk_signature_refuses_a_swapped_medium(tmp_path, monkeypatch):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    disk, header = _raw_disk(tmp_path, monkeypatch, "78563412")
    opened = []
    with pytest.raises(ValueError, match="medium"):
        sd._write_direct(str(image), "fake-disk", lambda _line: None,
                         target=_listed("aabbccdd"),
                         reached=_at_first_write(opened))
    assert disk.read_bytes() == header
    assert opened == []


def test_raw_handle_writes_only_after_its_medium_signature_matches(tmp_path, monkeypatch):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    disk, _header = _raw_disk(tmp_path, monkeypatch, "78563412")
    opened = []
    assert sd._write_direct(str(image), "fake-disk", lambda _line: None,
                            target=_listed("12345678"),
                            reached=_at_first_write(opened)) == 0
    assert opened == [True]
    assert disk.read_bytes().startswith(b"image bytes")


def test_macos_external_disk_carries_volume_labels(monkeypatch):
    listing = {"WholeDisks": ["disk9"], "AllDisksAndPartitions": [
        {"DeviceIdentifier": "disk9", "Partitions": [
            {"VolumeName": "DATA", "MountPoint": "/Volumes/DATA"}]}]}
    info = {"TotalSize": 4096, "Removable": False, "Internal": False,
            "MediaName": "External SSD", "BusProtocol": "USB", "SerialNumber": "serial"}
    replies = iter([listing, info])
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=plistlib.dumps(next(replies)).decode(), stderr=""))
    card, = _DETECT_MACOS(lambda _line: None)
    assert card["identity"] == "serial"
    assert card["fixed"] is True and card["labels_known"] is True
    assert card["labels"] == ["DATA"]


def test_macos_apfs_disk_is_not_offered_without_all_its_volumes(monkeypatch):
    from src.core.os_work import OSWorkService

    listing = {"WholeDisks": ["disk4"], "AllDisksAndPartitions": [
        {"DeviceIdentifier": "disk4", "Partitions": [
            {"DeviceIdentifier": "disk4s1", "VolumeName": "EFI"},
            {"DeviceIdentifier": "disk4s2", "Content": "Apple_APFS"}]},
        {"DeviceIdentifier": "disk5", "APFSPhysicalStores": [
            {"DeviceIdentifier": "disk4s2"}], "APFSVolumes": [
                {"VolumeName": "Backup", "MountPoint": "/Volumes/Backup"},
                {"VolumeName": "Macintosh HD", "MountPoint": "/"}]}]}
    info = {"TotalSize": 4096, "Removable": False, "Internal": False,
            "MediaName": "External", "BusProtocol": "USB", "SerialNumber": "reader"}
    replies = iter([listing, info])
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=plistlib.dumps(next(replies)).decode(), stderr=""))

    card, = _DETECT_MACOS(lambda _line: None)
    assert card["system"] is True
    assert card["labels_known"] is False
    assert "APFS" in card["unavailable_reason"]
    assert not OSWorkService._valid_disk(card)
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [card])
    choices = OSWorkService(lambda _event: None).choices("owner")
    assert choices == [{"device": "/dev/disk4", "name": "External",
                        "selection": None, "unavailable_reason": card["unavailable_reason"]}]


def test_writer_refuses_a_reused_disk_path_before_raw_open(tmp_path, monkeypatch):
    image = tmp_path / "image.iso"
    image.write_bytes(b"image bytes")
    selected = {"device": "fake-disk", "name": "External", "size": 100, "bus": "USB",
                "removable": True, "identity": "original", "system": False, "boot": False,
                "fixed": True, "labels": ["DATA"], "labels_known": True}
    swapped = dict(selected, identity="replacement")
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [swapped])
    monkeypatch.setattr(sd.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sd, "_write_windows", lambda *_a, **_k: pytest.fail("raw open"))

    with pytest.raises(ValueError, match="identity"):
        sd.write_image(str(image), sd.DriveTarget.from_card(selected), lambda _line: None,
                       confirmed=True)


def test_writer_refuses_same_reader_with_changed_medium_before_raw_open(tmp_path, monkeypatch):
    image = tmp_path / "image.iso"
    image.write_bytes(b"image bytes")
    selected = {"device": "fake-disk", "name": "Reader", "size": 100, "bus": "USB",
                "removable": True, "identity": "reader-serial", "medium_id": "card-a",
                "disk_id": "", "system": False, "boot": False, "fixed": False,
                "labels": ["BOOT"], "labels_known": True}
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [dict(selected, medium_id="card-b")])
    monkeypatch.setattr(sd.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sd, "_write_windows", lambda *_a, **_k: pytest.fail("raw open"))

    with pytest.raises(ValueError, match="medium_id"):
        sd.write_image(str(image), sd.DriveTarget.from_card(selected), lambda _line: None,
                       confirmed=True)


def test_windows_locks_volume_before_opening_its_disk(tmp_path, monkeypatch):
    image = tmp_path / "image.iso"
    image.write_bytes(b"image bytes")
    volume = "\\\\.\\X:"
    opened = []

    class Kernel:
        def CreateFileW(self, path, *_args):
            opened.append(path)
            assert path != "fake-disk", "physical disk opened before its volume was locked"
            return 7

        def DeviceIoControl(self, *_args):
            return False

        def CloseHandle(self, _handle):
            return True

    monkeypatch.setattr(sd.ctypes, "windll", SimpleNamespace(kernel32=Kernel()), raising=False)
    monkeypatch.setattr(sd, "_configure_kernel32", lambda _kernel: None)
    assert _RAW_WINDOWS(str(image), "fake-disk", lambda _line: None,
                        volume_paths=[volume], expected_disk_id="",
                        reached=lambda _step: None) == 1
    assert opened == [volume]


def test_windows_writer_receives_detected_volume_paths(tmp_path, monkeypatch):
    image = tmp_path / "image.iso"
    image.write_bytes(b"image bytes")
    disk = {"device": "fake-disk", "name": "External", "size": 4096, "bus": "USB",
            "removable": True, "identity": "reader", "system": False, "boot": False,
            "fixed": False, "labels": ["DATA"], "labels_known": True,
            "volume_paths": ["\\\\.\\X:"]}
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [disk])
    monkeypatch.setattr(sd.platform, "system", lambda: "Windows")
    seen = []
    monkeypatch.setattr(sd, "_write_windows",
                        lambda *_a, **kwargs: seen.append(kwargs["volume_paths"]) or 0)
    monkeypatch.setattr(sd, "raw_write_permission_reason", lambda: None)
    assert sd.write_image(str(image), sd.DriveTarget.from_card(disk), lambda _line: None,
                          confirmed=True) == 0
    assert seen == [["\\\\.\\X:"]]


def test_windows_write_handle_checks_medium_before_first_byte(tmp_path, monkeypatch):
    import ctypes
    from unittest.mock import Mock

    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    header = bytearray(1024)
    header[440:444] = bytes.fromhex("78563412")
    header[510:512] = b"\x55\xaa"
    handles = []

    def read_file(_handle, buffer, _size, read_pointer, _overlap):
        ctypes.memmove(buffer, bytes(header), len(header))
        ctypes.cast(read_pointer, ctypes.POINTER(ctypes.c_ulong)).contents.value = len(header)
        return True

    kernel = SimpleNamespace(
        CreateFileW=lambda path, *_a: handles.append(path) or 7,
        ReadFile=read_file,
        SetFilePointerEx=Mock(return_value=True),
        CloseHandle=lambda _handle: True)
    monkeypatch.setattr(sd.ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(sd, "_configure_kernel32", lambda _kernel: None)
    opened = []
    with pytest.raises(ValueError, match="medium"):
        _RAW_WINDOWS(str(image), "fake-disk", lambda _line: None,
                     expected_disk_id="aabbccdd",
                     reached=_at_first_write(opened))
    assert handles == ["fake-disk"]
    assert opened == []


@pytest.mark.parametrize("length", [None, "16"])
def test_workspace_refuses_an_incomplete_download(tmp_path, monkeypatch, length, data_root):
    monkeypatch.setattr(catalog.requests, "get",
                        lambda *_a, **_k: _image_response(b"short", length))
    with pytest.raises(ValueError, match="length|ended early"):
        catalog.prepare_os_image(catalog.get_image("kali"), str(tmp_path), lambda _line: None,
                                 online=False, require_complete=True)


def test_cancelled_download_stops_before_its_next_chunk(tmp_path, monkeypatch, data_root):
    stop = [False]
    response = _image_response(b"ab", "2")

    def read(count):
        assert not stop[0]
        stop[0] = True
        return b"a"

    response.raw.read = read
    monkeypatch.setattr(catalog.requests, "get", lambda *_a, **_k: response)
    with pytest.raises(RuntimeError, match="cancelled"):
        catalog.prepare_os_image(catalog.get_image("kali"), str(tmp_path), lambda _line: None,
                                 online=False, cancelled=lambda: stop[0])


def test_device_named_image_never_reaches_network_or_filesystem(tmp_path, monkeypatch):
    import builtins

    real_open = builtins.open

    def guarded_open(path, *args, **kwargs):
        if os.path.basename(str(path)).upper().startswith("NUL"):
            pytest.fail("device name reached filesystem")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(catalog.requests, "get", lambda *_a, **_k: pytest.fail("network"))
    entry = catalog.get_image("kali")
    entry.pinned["image_url"] = "https://cdimage.kali.org/NUL.iso"
    monkeypatch.setattr(sd, "private_cache_dir", lambda *_: pytest.fail("cache lookup"))
    with pytest.raises(ValueError, match="device name"):
        catalog.prepare_os_image(entry, str(tmp_path), lambda _line: None, online=False,
                                 require_complete=True)
