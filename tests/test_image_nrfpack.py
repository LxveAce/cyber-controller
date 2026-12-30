import hashlib
import json
import stat
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from src.core import firmware_file as ff
from src.core import firmware_files, kept_files
from src.core.firmware import fetch, images
from src.core.firmware.backends.nrfutil import BACKEND
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect
from src.core.firmware.schema import Sha256
from tests.tool_file_vectors import nrf_package, uf2_file

APP = {"bin_file": "app.bin", "dat_file": "app.dat"}
BOOT = {"bin_file": "boot.bin", "dat_file": "boot.dat"}
FILES = ("app.bin", "app.dat")
BOTH = (*FILES, "boot.bin", "boot.dat")
PLAN = Expect(ff.NRF_DFU_PACKAGE)


def manifest(**images):
    return json.dumps({"manifest": images}).encode()


ONE = manifest(application=APP)
TWO = manifest(application=APP, bootloader=BOOT, softdevice=None, metadata=7)


def package(document=ONE, names=FILES, compression=zipfile.ZIP_STORED, *, buffer=None):
    if buffer is None:
        buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        if document is not None:
            archive.writestr("manifest.json", document)
        for name in names:
            archive.writestr(name, b"payload")
    return buffer.getvalue()


@pytest.fixture
def check(data_root, monkeypatch):
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)

    def inspect(data, expect=PLAN, takes=BACKEND.takes):
        name = "pack.bin"
        (Path(firmware_files.folder()) / name).write_bytes(data)
        digest = Sha256(hashlib.sha256(data).hexdigest())
        file = fetch.staged(name, digest, store="firmware-files", role="chosen")
        assert isinstance(file, fetch.KeptFile)
        return images.check(file, expect, takes=takes)

    return inspect


def refused(result, why, offset=None):
    assert isinstance(result, Refused)
    assert result.why == why
    assert result.ask is None and result.opened is False
    assert "pack.bin" in result.reason and result.reason.endswith(".")
    if offset is None:
        assert " at 0x" not in result.reason
    else:
        assert f" at {offset:#x} " in result.reason
    return result.reason


def test_complete_pair(check):
    result = check(package())
    assert isinstance(result, images.Checked)
    assert result.kind == ff.NRF_DFU_PACKAGE
    assert result.proved == {"structure"} and not result.notes


def test_pinned_multiple_images(check):
    data = package(TWO, (*BOTH, "extra.txt"), zipfile.ZIP_DEFLATED)
    plan = Expect(ff.NRF_DFU_PACKAGE, sha256=Sha256(hashlib.sha256(data).hexdigest()))
    result = check(data, plan)
    assert isinstance(result, images.Checked)
    assert result.kind == ff.NRF_DFU_PACKAGE
    assert result.proved == {"structure", "pin"} and not result.notes


@pytest.mark.parametrize("data", [package()[:-10], b"PK\x03\x04", bytes(257) + b"ustar", b"?"],
                         ids=["truncated", "broken", "tar", "unknown"])
def test_bad_archive(check, data):
    refused(check(data), "archive")


def test_truncated_zip_comment(check):
    data = package()[:-2] + b"\x04\x00note"
    assert check(data).proved == {"structure"}
    refused(check(data[:-1]), "archive")


@pytest.mark.parametrize("document", [
    None, b"\xff", b"{", b"[]", b'{"manifest":[]}', manifest(), manifest(application=None),
    manifest(application=APP, value=float("nan")),
    manifest(unrelated=APP), manifest(application=False), manifest(application=APP, bootloader={}),
    manifest(softdevice={"bin_file": "app.bin"}), manifest(softdevice_bootloader={"dat_file": "a"}),
])
def test_invalid_manifest(check, document):
    refused(check(package(document)), "manifest")


def test_root_manifest_required(check, tmp_path):
    refused(check(nrf_package(tmp_path / "empty.zip").read_bytes()), "manifest")
    refused(check(package(None, ("sub/manifest.json",))), "manifest")
    with pytest.warns(UserWarning, match="Duplicate"):
        data = package(names=(*FILES, "manifest.json"))
    refused(check(data), "manifest")


@pytest.mark.parametrize("missing", BOTH)
def test_every_reference_required(check, missing):
    data = package(TWO, [name for name in BOTH if name != missing])
    assert missing in refused(check(data), "member")


@pytest.mark.parametrize("other", ["app.bin/", "APP.bin", "sub/app.bin"])
def test_exact_regular_file_required(check, other):
    assert "app.bin" in refused(check(package(names=(other, "app.dat"))), "member")


def test_duplicate_reference_target(check):
    with pytest.warns(UserWarning, match="Duplicate"):
        data = package(names=(*FILES, "app.bin"))
    assert "app.bin" in refused(check(data), "member")


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFDIR])
def test_non_file(check, mode):
    entry = zipfile.ZipInfo("app.bin")
    entry.create_system = 3
    entry.external_attr = mode << 16
    refused(check(package(names=(entry, "app.dat"))), "member")


@pytest.mark.parametrize("name", ["", None, 7, [], "../app.bin", "sub/../app.bin",
                                  "/app.bin", "C:app.bin", r"\app.bin", r"sub\app.bin"])
def test_invalid_reference(check, name):
    doc = manifest(application={**APP, "bin_file": name})
    # ZipInfo normalizes backslashes on Windows.
    target = name.replace("\\", "!") if isinstance(name, str) and name else "app.bin"
    data = package(doc, (target, "app.dat")).replace(b"!app.bin", b"\\app.bin")
    refused(check(data), "member")


def test_nested_names_and_repeated_keys(check):
    doc = b'{"manifest":{"softdevice":null,"softdevice":{"bin_file":"sub/app.bin",' \
          b'"dat_file":"app.dat"}}}'
    result = check(package(doc, ("sub/app.bin", "app.dat")))
    assert isinstance(result, images.Checked)
    assert result.proved == {"structure"}


def test_control_characters_in_missing_name(check):
    doc = manifest(application={**APP, "dat_file": "bad\nname.dat"})
    reason = refused(check(package(doc)), "member")
    assert "name.dat" in reason and "\n" not in reason


@pytest.mark.parametrize("name", ["manifest.json", *FILES])
def test_bad_crc(check, name):
    data = bytearray(package())
    with zipfile.ZipFile(BytesIO(data)) as archive:
        offset = archive.getinfo(name).header_offset
    data[offset + 30 + len(name)] ^= 1
    refused(check(data), "checksum", offset)


@pytest.mark.parametrize("field", [0, 4, 6, 8, 10, 12, 14, 18, 22, 30])
def test_member_header_disagrees(check, field):
    data = bytearray(package())
    with zipfile.ZipFile(BytesIO(data)) as archive:
        offset = archive.getinfo("app.dat").header_offset
    data[offset + field] ^= 1
    refused(check(data), "archive", offset)


def test_backend_excludes_proved_kind(check):
    reason = refused(check(package(), takes=frozenset({ff.ARCHIVE})), "kind")
    assert ff.NRF_DFU_PACKAGE in reason


def test_pin_and_other_known_kinds_still_checked(check):
    refused(check(package(), Expect(ff.NRF_DFU_PACKAGE, sha256=Sha256("0" * 64))), "pin")
    refused(check(uf2_file()), "kind")


@pytest.mark.parametrize("kind", ["raw", ""])
def test_no_package_expectation(check, kind):
    result = check(package(b"{}"), Expect(kind), frozenset())
    assert isinstance(result, images.Checked)
    assert result.kind == ff.ARCHIVE and "structure" not in result.proved


def unchecked(result, word):
    assert isinstance(result, images.Checked)
    assert result.kind == ff.ARCHIVE and "structure" not in result.proved
    assert len(result.notes) == 1 and word in result.notes[0].lower()


def test_input_limit(check, monkeypatch):
    data = package()
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", len(data) - 1)
    unchecked(check(data), "size limit")


def test_manifest_and_total_limits(check, monkeypatch):
    from src.core.firmware.readers import nrfpack

    data = package(compression=zipfile.ZIP_DEFLATED)
    monkeypatch.setattr(nrfpack, "MAX_MANIFEST_BYTES", len(ONE) - 1)
    unchecked(check(data), "manifest")
    monkeypatch.setattr(nrfpack, "MAX_MANIFEST_BYTES", len(ONE))
    total = len(ONE) + 2 * len(b"payload")
    monkeypatch.setattr(nrfpack, "MAX_EXPANDED_BYTES", total - 1)
    unchecked(check(data), "expanded")
    monkeypatch.setattr(nrfpack, "MAX_EXPANDED_BYTES", total)
    assert check(data).proved == {"structure"}


def test_missing_softdevice_bootloader_files(check):
    document = manifest(application=APP, softdevice_bootloader=BOOT)
    assert "boot.bin" in refused(check(package(document)), "member")


def test_streamed_zip(check):
    class Stream(BytesIO):
        def seek(self, *args):
            raise OSError("not seekable")

    data = package(buffer=Stream())
    assert data[6] & 8
    assert data[14:26] == bytes(12)
    assert check(data).proved == {"structure"}


@pytest.mark.parametrize("name,flag,word", [
    pytest.param("manifest.json", 1, "encrypted", id="encrypted"),
    pytest.param("manifest.json", 0x20, "unsupported", id="patched-data"),
    pytest.param("app.bin", 1, "encrypted", id="encrypted-payload"),
])
def test_unsupported_member_flags(check, name, flag, word):
    data = bytearray(package())
    with zipfile.ZipFile(BytesIO(data)) as archive:
        local = archive.getinfo(name).header_offset
        filename = data.index(name.encode(), archive.start_dir)
        directory = data.rindex(b"PK\x01\x02", archive.start_dir, filename)
    data[local + 6] |= flag
    data[directory + 8] |= flag
    unchecked(check(data), word)


def test_unsupported_compression(check):
    unchecked(check(package(compression=zipfile.ZIP_BZIP2)), "compression")


def test_missing_last_file_before_damaged_payload(check):
    data = package(TWO, BOTH[:-1]).replace(b"payload", b"damaged", 1)
    assert "boot.dat" in refused(check(data), "member")


def test_last_chunk_of_deflated_member(check):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", ONE)
        archive.writestr("app.bin", bytes(150_000))
        archive.writestr("app.dat", b"data")
    assert check(buffer.getvalue()).proved == {"structure"}
