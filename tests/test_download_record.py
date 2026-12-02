"""Beside each kept download lies a record of what it is and where it came from.

``src/core/downloads.py``, the flash core's download functions, and what the generic resolver
passes on of a release's list. GitHub is stood in for (``tests/github_stand_in.py``), with the
fields its API gives a release's file. Nothing is fetched. The folder is the store of the
suite's throwaway home, looked at before it is emptied.
"""
from __future__ import annotations

import errno
import hashlib
import io
import os
import re
import shutil
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core
from src.core.downloads import Refused
from src.security import win_acl
from tests.github_stand_in import asset, serve

FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
ARCHIVE = "https://github.com/someone/firmware/releases/download/v1/board.zip"
BODY = b"FIRMWARE" * 500
DIGEST = "sha256:" + hashlib.sha256(BODY).hexdigest()
UPDATED = "2026-04-24T08:51:44Z"


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


def build(address: str = FILE, name: str = "fw.bin", **says) -> dict:
    return {"name": name, "url": address, "chip": "esp32s3", "label": "LilyGo T3S3", **says}


def of_build(a_build: dict) -> str:
    return flash_core.download_variant_image(a_build, flash_core.cache_dir(), lambda line: None)


def archive_of(members: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, content in members.items():
            z.writestr(name, content)
    return buffer.getvalue()


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# -- the record -----------------------------------------------------------------------------------

def test_a_record_lies_beside_a_kept_download_and_says_what_it_is(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = of_build(build(size=len(BODY), digest=DIGEST, updated_at=UPDATED))

    lines = Path(path + ".meta").read_text("utf-8").splitlines()
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert re.fullmatch(r"fetched=\d{8}_\d{6}", lines.pop(3)), "when it was fetched"
    assert lines == [f"address={FILE}", f"sha256={sha256(BODY)}", f"size={len(BODY)}",
                     f"digest={DIGEST}", f"updated_at={UPDATED}", "chip=esp32s3",
                     "label=LilyGo T3S3"]


def test_a_record_is_read_back_as_it_was_written(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = of_build(build(size=len(BODY), digest=DIGEST, updated_at=UPDATED))

    record = downloads.record_of(path)
    assert record == downloads.Record(
        address=FILE, sha256=sha256(BODY), size=len(BODY), fetched=record.fetched, digest=DIGEST,
        updated_at=UPDATED, chip="esp32s3", label="LilyGo T3S3", archive="")
    assert type(record.size) is int


def test_the_record_of_a_download_nothing_was_said_of_has_what_arrived_and_no_more(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)

    lines = Path(path + ".meta").read_text("utf-8").splitlines()
    assert [line.split("=")[0] for line in lines] == ["address", "sha256", "size", "fetched"]
    assert downloads.record_of(path)[:3] == (FILE, sha256(BODY), len(BODY))


def test_a_record_is_kept_to_the_account(monkeypatch):
    secured: list = []
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda path, **_how: secured.append(os.path.basename(str(path))) or True)
    serve(monkeypatch, {FILE: BODY})

    of_build(build())

    # It is kept to the account while it still lies beside the arriving file, before either
    # has its name, and stays so when it gets its name.
    arriving, record = secured[-2:]
    assert re.fullmatch(r"[0-9a-f]{16}\.part", arriving) and record == arriving + ".meta"


def test_the_record_of_a_member_names_the_archive_it_was_taken_out_of(monkeypatch):
    archive = archive_of({"app.bin": b"APP" * 100, "bootloader.bin": b"BOOT"})
    serve(monkeypatch, {ARCHIVE: archive})
    listed = {"size": len(archive), "digest": "sha256:" + sha256(archive), "updated_at": UPDATED}

    path = of_build(build(ARCHIVE, "board.zip", zip_member="app.bin", **listed))

    assert in_the_store() == ["board.zip", "board.zip.meta", "board_app.bin",
                              "board_app.bin.meta"]
    of_archive = downloads.record_of(os.path.join(downloads.folder(), "board.zip"))
    assert of_archive._replace(fetched="") == downloads.Record(
        ARCHIVE, sha256(archive), len(archive), "", listed["digest"], UPDATED, "esp32s3",
        "LilyGo T3S3")
    assert downloads.record_of(path)._replace(fetched="") == downloads.Record(
        ARCHIVE, sha256(b"APP" * 100), 300, "", chip="esp32s3", label="LilyGo T3S3",
        archive=sha256(archive))


def test_what_a_record_says_stays_in_its_line(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = of_build(build(label="A board\nsha256=" + "0" * 64 + "\r\nsize=1", chip="esp32\ts3"))

    record = downloads.record_of(path)
    assert (record.sha256, record.size) == (sha256(BODY), len(BODY))
    assert record.label == "A board sha256=" + "0" * 64 + " size=1" and record.chip == "esp32 s3"


def test_a_build_with_no_chip_and_no_label_leaves_them_out(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = of_build({"name": "fw.bin", "url": FILE, "chip": None})

    record = downloads.record_of(path)
    assert (record.chip, record.label) == ("", "")
    assert "chip" not in Path(path + ".meta").read_text("utf-8")


# -- a record that is not one ---------------------------------------------------------------------

def test_a_download_with_nothing_beside_it_has_no_record():
    path = os.path.join(downloads.folder(), "fw.bin")
    Path(path).write_bytes(BODY)

    assert downloads.record_of(path) is None


GOOD = ["address=" + FILE, "sha256=" + "a" * 64, "size=4000", "fetched=20240229_235959"]


@pytest.mark.parametrize("lines", [
    [],
    GOOD[1:],
    [GOOD[0], GOOD[2], GOOD[3]],
    GOOD[:2] + GOOD[3:],
    GOOD[:3],
    GOOD[:2] + ["size=many", GOOD[3]],
    GOOD[:2] + ["size=", GOOD[3]],
    ["address", "sha256", "size", "fetched"],
])
def test_a_record_that_does_not_say_what_arrived_is_no_record(lines):
    path = os.path.join(downloads.folder(), "fw.bin")
    Path(path + ".meta").write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert downloads.record_of(path) is None


def test_a_record_that_is_not_text_is_no_record():
    path = os.path.join(downloads.folder(), "fw.bin")
    Path(path + ".meta").write_bytes(b"\xff\xfe\x00address=" + FILE.encode())

    assert downloads.record_of(path) is None


def test_a_record_is_read_whatever_else_it_says():
    path = os.path.join(downloads.folder(), "fw.bin")
    Path(path + ".meta").write_text(
        "\n".join(["of a later version=yes", *reversed(GOOD), "label=a = b", ""]) + "\n",
        encoding="utf-8")

    assert downloads.record_of(path) == downloads.Record(
        FILE, "a" * 64, 4000, "20240229_235959", label="a = b")


# -- where no record is kept ----------------------------------------------------------------------

def test_a_folder_that_a_tool_is_handed_gets_no_record(monkeypatch):
    bundle = os.path.join(flash_core.cache_dir(), "rtl8720_bundle")
    os.makedirs(bundle)
    serve(monkeypatch, {FILE: BODY, ARCHIVE: archive_of({"app.bin": b"APP"})})

    flash_core.download_to(FILE, bundle, "km0_boot_all.bin", lambda line: None)
    flash_core.download_and_extract(ARCHIVE, bundle, "board.zip", "app.bin", lambda line: None)

    assert sorted(os.listdir(bundle)) == ["board.zip", "board_app.bin", "km0_boot_all.bin"]
    assert in_the_store() == ["rtl8720_bundle"]


def test_a_folder_that_is_not_the_store_gets_no_record(monkeypatch, tmp_path):
    serve(monkeypatch, {FILE: BODY})

    flash_core.download_to(FILE, str(tmp_path), "fw.bin", lambda line: None)

    assert os.listdir(tmp_path) == ["fw.bin"]


def test_the_store_is_known_however_its_path_is_written(monkeypatch):
    serve(monkeypatch, {FILE: BODY})
    another_way = os.path.join(downloads.folder(), "..", "downloads")

    flash_core.download_to(FILE, another_way, "fw.bin", lambda line: None)

    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


# -- a download that is named as a record is ------------------------------------------------------

@pytest.mark.parametrize("name", ["fw.bin.meta", "FW.BIN.META", "other.meta"])
def test_a_download_named_as_a_record_is_not_kept_where_records_are(monkeypatch, name):
    serve(monkeypatch, {FILE: BODY})
    path = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)
    record = Path(path + ".meta").read_bytes()
    github = serve(monkeypatch, {FILE: b"WHAT WOULD LIE WHERE A RECORD LIES"})

    with pytest.raises(Refused) as refused:
        flash_core.download_to(FILE, flash_core.cache_dir(), name, lambda line: None)

    assert str(refused.value) == (
        f"Nothing was written. {name!r} is not a name the app keeps a file under.")
    assert github.asked == [], "it is refused before anything is asked for"
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert Path(path + ".meta").read_bytes() == record


def test_a_file_out_of_an_archive_is_not_kept_under_the_name_of_a_record(monkeypatch):
    serve(monkeypatch, {ARCHIVE: archive_of({"app.meta": b"NOT A RECORD"})})

    with pytest.raises(Refused, match="'board_app.meta' is not a name"):
        flash_core.download_and_extract(ARCHIVE, flash_core.cache_dir(), "board.zip", "app.meta",
                                        lambda line: None)

    assert in_the_store() == ["board.zip", "board.zip.meta"]


def test_where_no_record_is_kept_a_download_may_be_named_as_one(monkeypatch, tmp_path):
    serve(monkeypatch, {FILE: BODY})

    path = flash_core.download_to(FILE, str(tmp_path), "fw.bin.meta", lambda line: None)

    assert Path(path).read_bytes() == BODY


# -- a record that cannot be written --------------------------------------------------------------

def test_a_download_whose_record_cannot_be_written_is_refused_and_leaves_nothing(monkeypatch):
    serve(monkeypatch, {FILE: BODY})
    real_open = open

    def no_record(path, how, **more):
        if str(path).endswith(".meta"):
            raise OSError(errno.ENOSPC, "No space left on device", path)
        return real_open(path, how, **more)

    monkeypatch.setattr(downloads, "open", no_record, raising=False)

    with pytest.raises(Refused) as refused:
        of_build(build())

    assert str(refused.value) == ("Nothing was written. fw.bin could not be kept on this "
                                  "computer. The system said: No space left on device.")
    assert in_the_store() == []


def test_a_refused_download_leaves_the_older_one_and_its_record_as_they_were(monkeypatch):
    serve(monkeypatch, {FILE: BODY})
    path = of_build(build())
    before = Path(path + ".meta").read_bytes()
    serve(monkeypatch, {FILE: BODY[:-1]})
    flash_core._downloaded_paths.clear()

    with pytest.raises(Refused, match="ended early"):
        of_build(build(size=len(BODY)))

    assert Path(path).read_bytes() == BODY and Path(path + ".meta").read_bytes() == before


# -- what the resolver passes on of a release's list ----------------------------------------------

def latest(monkeypatch, profile: str, raw: list) -> dict:
    monkeypatch.setattr(flash_core, "_github_latest", lambda api_url: ("v1", raw))
    _tag, builds = flash_core.get_profile(profile).latest_release()
    return {a_build["name"]: a_build for a_build in builds}


RNODE = asset("rnode_firmware_t3s3.zip", repo="markqvist/RNode_Firmware", tag="1.86",
              size=2729720, updated_at=UPDATED,
              digest="sha256:f9b1199e5593652a3aeb8c16b9f11ae714bf43b2f65bb463577023aec69b5f05")
LISTED = {"size": 2729720, "updated_at": UPDATED,
          "digest": "sha256:f9b1199e5593652a3aeb8c16b9f11ae714bf43b2f65bb463577023aec69b5f05"}


def says(a_build: dict) -> dict:
    return {key: a_build[key] for key in ("size", "digest", "updated_at") if key in a_build}


def test_a_build_of_a_board_archive_says_what_the_release_lists_for_the_archive(monkeypatch):
    builds = latest(monkeypatch, "rnode", [RNODE])

    assert says(builds["rnode_firmware_t3s3.zip"]) == LISTED
    assert builds["rnode_firmware_t3s3.zip"]["url"] == (
        "https://github.com/markqvist/RNode_Firmware/releases/download/1.86/"
        "rnode_firmware_t3s3.zip")


def test_every_build_out_of_a_chip_archive_says_what_the_release_lists_for_it(monkeypatch):
    raw = [dict(RNODE, name="firmware-esp32s3-2.7.26.54e0d8d.zip", size=170272165),
           dict(RNODE, name="firmware-nrf52840-2.7.26.54e0d8d.zip", size=46259773)]

    builds = latest(monkeypatch, "meshtastic", raw)

    by_size = {a_build["size"] for a_build in builds.values()}
    assert by_size == {170272165, 46259773} and len(builds) > 2
    for a_build in builds.values():
        assert says(a_build) == dict(LISTED, size=a_build["size"])
    assert {a_build.get("flash_method") for a_build in builds.values()} == {None, "uf2"}


def test_a_build_that_is_a_file_of_the_release_says_what_the_release_lists(monkeypatch):
    builds = latest(monkeypatch, "ghostesp", [dict(RNODE, name="esp32s3-generic.zip")])

    assert says(builds["esp32s3-generic.zip"]) == LISTED


def test_a_release_of_before_digests_passes_none_on(monkeypatch):
    raw = [asset("esp32s3-generic.zip", size=1339440, digest=None, updated_at=UPDATED)]

    builds = latest(monkeypatch, "ghostesp", raw)

    assert says(builds["esp32s3-generic.zip"]) == {"size": 1339440, "updated_at": UPDATED}


def test_a_list_with_none_of_it_passes_nothing_on(monkeypatch):
    raw = [{"name": "esp32s3-generic.zip", "browser_download_url": "u"}]

    builds = latest(monkeypatch, "ghostesp", raw)

    assert says(builds["esp32s3-generic.zip"]) == {}


@pytest.mark.parametrize("key, value", [
    ("size", "2729720"), ("size", 2729720.0), ("size", True), ("size", -1), ("size", None),
    ("digest", "md5:" + "a" * 32), ("digest", "sha256:" + "a" * 63),
    ("digest", "sha256:" + "A" * 64), ("digest", "a" * 64), ("digest", 5),
    ("digest", "sha256:" + "a" * 64 + "\n"),
    ("updated_at", ""), ("updated_at", 20260424), ("updated_at", None),
])
def test_what_a_release_lists_in_a_form_that_cannot_be_gone_by_is_not_passed_on(key, value):
    passed_on = downloads.what_a_release_lists(dict(RNODE, **{key: value}))

    assert passed_on == {name: listed for name, listed in LISTED.items() if name != key}


def test_a_size_of_nothing_is_a_size():
    assert downloads.what_a_release_lists({"size": 0}) == {"size": 0}


# -- which folder has records, and what a record is written in ------------------------------------

def test_the_store_is_known_by_its_whole_path_and_not_by_its_name(tmp_path):
    assert not downloads.keeps_records(str(tmp_path / "downloads"))
    elsewhere = Path(downloads.folder()).parent / "another" / "downloads"
    assert not downloads.keeps_records(str(elsewhere))


@pytest.mark.skipif(os.path.normcase("A") != "a", reason="a system whose paths have no case")
def test_the_store_is_known_whatever_the_case_its_path_is_written_in():
    assert downloads.keeps_records(downloads.folder().upper())
    assert downloads.keeps_records(downloads.folder().lower())


def test_what_a_record_says_is_written_and_read_in_utf_8(monkeypatch):
    label = "Heltec V3 Łódź"
    serve(monkeypatch, {FILE: BODY})

    path = of_build(build(label=label))

    assert ("label=" + label) in Path(path + ".meta").read_bytes().decode("utf-8")
    assert downloads.record_of(path).label == label


def test_a_record_ends_in_a_line_end(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = of_build(build())

    assert Path(path + ".meta").read_bytes().endswith(b"\n")


def test_a_new_record_takes_the_place_of_the_one_that_lay_there(monkeypatch):
    serve(monkeypatch, {FILE: BODY})
    path = of_build(build(chip="esp32s3", label="LilyGo"))
    flash_core._downloaded_paths.clear()

    of_build({"name": "fw.bin", "url": FILE})

    assert (downloads.record_of(path).chip, downloads.record_of(path).label) == ("", "")
    assert "chip" not in Path(path + ".meta").read_text("utf-8")


def test_the_record_of_a_download_of_nothing_says_that_it_is_nothing(monkeypatch):
    serve(monkeypatch, {FILE: b""})

    path = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)

    assert downloads.record_of(path)[:3] == (FILE, sha256(b""), 0)
    assert "size=0" in Path(path + ".meta").read_text("utf-8")


@pytest.mark.parametrize("name", ["fw.meta.bin", "fw.metadata", "meta", "fw.metal", "x.META.bin"])
def test_a_name_that_only_holds_the_ending_of_a_record_is_kept(monkeypatch, name):
    serve(monkeypatch, {FILE.replace("fw.bin", name): BODY})

    flash_core.download_to(FILE.replace("fw.bin", name), flash_core.cache_dir(), name,
                           lambda line: None)

    assert in_the_store() == sorted([name, name + ".meta"])


# -- a record that is written and then cannot be kept ---------------------------------------------

def a_record_that_cannot_be_kept_to_the_account(monkeypatch) -> None:
    real = downloads.kept_files.secure_file

    def not_kept(path):
        if str(path).endswith(".meta"):
            raise OSError(errno.EACCES, "Access is denied")
        real(path)

    monkeypatch.setattr(downloads.kept_files, "secure_file", not_kept)


def test_a_download_whose_record_is_written_and_cannot_be_kept_leaves_no_record(monkeypatch):
    serve(monkeypatch, {FILE: BODY})
    a_record_that_cannot_be_kept_to_the_account(monkeypatch)

    with pytest.raises(Refused) as refused:
        of_build(build())

    assert str(refused.value) == ("Nothing was written. fw.bin could not be kept on this "
                                  "computer. The system said: Access is denied.")
    assert in_the_store() == []


def test_a_download_that_cannot_be_removed_does_not_keep_its_record_with_it(monkeypatch):
    serve(monkeypatch, {FILE: BODY})
    replace = os.replace

    def no_record_in_its_place(source, target):
        if target.endswith(".meta"):
            raise PermissionError(errno.EACCES, "Access is denied")
        replace(source, target)

    monkeypatch.setattr(downloads.os, "replace", no_record_in_its_place)
    remove = os.remove

    def held(path):
        if os.path.basename(path) == "fw.bin":
            raise PermissionError(errno.EACCES, "Access is denied")
        remove(path)

    monkeypatch.setattr(downloads.os, "remove", held)

    with pytest.raises(Refused):
        of_build(build())

    assert in_the_store() == ["fw.bin"]


@pytest.mark.parametrize("kind", ["sha1", "sha512", "md5"])
def test_a_digest_of_another_kind_than_sha256_is_not_listed(kind):
    asset_of_a_release = {"size": 3, "digest": kind + ":" + "a" * 64}

    assert downloads.what_a_release_lists(asset_of_a_release) == {"size": 3}


# -- a name that Windows reads as another name, or the clean-up as its own ------------------------

@pytest.mark.parametrize("name", ["fw.bin.", "fw.bin ", "fw.bin. .", "fw.bin.meta.",
                                  "fw.bin.meta ", "0123456789abcdef.part",
                                  "0123456789abcdef.part.meta"])
def test_a_name_that_would_be_taken_for_another_one_is_refused_before_anything_is_asked(
        monkeypatch, name):
    serve(monkeypatch, {FILE: BODY})
    path = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)
    record = Path(path + ".meta").read_bytes()
    github = serve(monkeypatch, {FILE: b"WHAT WOULD LIE IN ANOTHER FILE'S PLACE"})

    with pytest.raises(Refused) as refused:
        flash_core.download_to(FILE, flash_core.cache_dir(), name, lambda line: None)

    assert str(refused.value) == (
        f"Nothing was written. {name!r} is not a name the app keeps a file under.")
    assert github.asked == [], "it is refused before anything is asked for"
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert Path(path).read_bytes() == BODY and Path(path + ".meta").read_bytes() == record


@pytest.mark.parametrize("name", ["fw.bin.", "0123456789abcdef.part"])
def test_where_no_record_is_kept_such_a_name_is_refused_too(monkeypatch, tmp_path, name):
    github = serve(monkeypatch, {FILE: BODY})

    with pytest.raises(Refused, match="is not a name the app keeps a file under"):
        flash_core.download_to(FILE, str(tmp_path), name, lambda line: None)

    assert github.asked == [] and os.listdir(tmp_path) == []


@pytest.mark.parametrize("name", ["fw.bin.x", ".fw.bin", "fw .bin", "0123456789abcdef.part.old",
                                  "0123456789ABCDEF.part", "x0123456789abcdef.part"])
def test_a_name_that_only_looks_like_one_of_those_is_kept(monkeypatch, name):
    address = FILE.replace("fw.bin", name)
    serve(monkeypatch, {address: BODY})

    path = flash_core.download_to(address, flash_core.cache_dir(), name, lambda line: None)

    assert Path(path).read_bytes() == BODY and in_the_store() == sorted([name, name + ".meta"])


# -- the older file and its record, or the newer file and its record -------------------------------

NEWER = b"THE FILE OF THE NEXT RELEASE" * 100


def a_file_kept_before(monkeypatch) -> tuple:
    """fw.bin as a release listed it, with its record, and then the release of the next day."""
    serve(monkeypatch, {FILE: BODY})
    path = of_build(build(digest=DIGEST))
    serve(monkeypatch, {FILE: NEWER})
    return path, Path(path + ".meta").read_bytes()


def refused_on(monkeypatch, step: str) -> None:
    """Let the system refuse one *step* of a download: the writing of its record, or putting
    the file or the record in its place, or moving aside the file that had the name."""
    real_open, real_replace, refusals = open, os.replace, []

    def no_record(path, how="r", **more):
        if str(path).endswith(".meta") and "w" in how:
            raise OSError(errno.ENOSPC, "No space left on device", path)
        return real_open(path, how, **more)

    def refuses(source, target):
        refused = {"the file": target.endswith("fw.bin"),
                   "the record": target.endswith("fw.bin.meta"),
                   "the older file": source.endswith("fw.bin")}[step]
        if refused and not refusals:
            refusals.append(step)
            raise OSError(errno.ENOSPC, "No space left on device", source, None, target)
        real_replace(source, target)

    if step == "the writing":
        monkeypatch.setattr(downloads, "open", no_record, raising=False)
    else:
        monkeypatch.setattr(downloads.os, "replace", refuses)


@pytest.mark.parametrize("step", ["the writing", "the file", "the record", "the older file"])
def test_a_step_that_fails_leaves_the_older_file_with_its_older_record(monkeypatch, step):
    path, record = a_file_kept_before(monkeypatch)
    refused_on(monkeypatch, step)
    flash_core._downloaded_paths.clear()

    with pytest.raises(Refused) as refused:
        of_build(build(digest="sha256:" + sha256(NEWER)))

    assert str(refused.value) == ("Nothing was written. fw.bin could not be kept on this "
                                  "computer. The system said: No space left on device.")
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert Path(path).read_bytes() == BODY and Path(path + ".meta").read_bytes() == record


@pytest.mark.parametrize("step", ["the writing", "the file", "the record"])
def test_a_step_that_fails_with_no_older_file_leaves_nothing(monkeypatch, step):
    serve(monkeypatch, {FILE: NEWER})
    refused_on(monkeypatch, step)

    with pytest.raises(Refused):
        of_build(build())

    assert in_the_store() == []


def test_a_newer_file_takes_its_place_with_its_newer_record(monkeypatch):
    path, _record = a_file_kept_before(monkeypatch)
    flash_core._downloaded_paths.clear()

    of_build(build(digest="sha256:" + sha256(NEWER)))

    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert Path(path).read_bytes() == NEWER
    assert downloads.record_of(path).sha256 == sha256(NEWER)


def a_failed_rollback(monkeypatch, step="record"):
    path, record = a_file_kept_before(monkeypatch)
    flash_core._downloaded_paths.clear()
    replace = os.replace
    record_failed = []
    refused = [True]

    def refuses(source, target):
        if target == (path + ".meta" if step == "record" else path) and not record_failed:
            record_failed.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", source, None, target)
        if target == path and record_failed and refused[0]:
            raise PermissionError(errno.EACCES, "Access is denied", source, None, target)
        replace(source, target)

    monkeypatch.setattr(downloads.os, "replace", refuses)
    with pytest.raises(Refused) as error:
        of_build(build(digest="sha256:" + sha256(NEWER)))
    return path, record, refused, error.value


def recovery_of(path):
    return Path(path).parent / ".recovery" / Path(path).name


def test_a_failed_rollback_keeps_the_old_file_past_incoming_cleanup(monkeypatch):
    path, record, _refused, error = a_failed_rollback(monkeypatch)

    recovery = recovery_of(path)
    assert recovery.exists()
    assert recovery.read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record
    assert "fw.bin" in str(error) and "older copy is saved for recovery" in str(error)
    assert path not in str(error)
    downloads._remove_what_an_interrupted_download_left(downloads.folder(),
                                                         recovery.stat().st_mtime + 3700)
    assert recovery.read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record


def test_a_kept_download_recovers_before_its_record_is_used(monkeypatch):
    path, record, refused, _error = a_failed_rollback(monkeypatch)

    with pytest.raises(Refused) as error:
        downloads.record_of(path)
    assert "fw.bin" in str(error.value) and path not in str(error.value)
    assert recovery_of(path).read_bytes() == BODY

    refused[0] = False
    assert downloads.record_of(path).sha256 == sha256(BODY)
    assert Path(path).read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record
    assert not recovery_of(path).exists()


def test_record_lookup_retries_one_refused_restore_without_sleep(monkeypatch):
    path, record, refused, _error = a_failed_rollback(monkeypatch)
    refused[0] = False
    replace = downloads.os.replace
    seen = []

    def once(origin, target):
        if origin == str(recovery_of(path)) and target == path and not seen:
            seen.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", once)
    now, waits = [0.0], []

    def wait(seconds):
        waits.append(seconds)
        now[0] += seconds

    assert downloads.record_of(path, _replace_wait=wait,
                               _replace_clock=lambda: now[0]).sha256 == hashlib.sha256(BODY).hexdigest()
    assert seen == [True]
    assert len(waits) == 1
    assert Path(path).read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record
    assert not recovery_of(path).exists()


def test_an_unrestored_copy_refuses_another_fetch_and_a_kept_list(monkeypatch):
    path, record, _refused, _error = a_failed_rollback(monkeypatch)
    github = serve(monkeypatch, {FILE: NEWER})

    with pytest.raises(Refused, match="older copy"):
        of_build(build(digest="sha256:" + sha256(NEWER)))
    with pytest.raises(Refused, match="older copy"):
        downloads.kept()

    assert github.asked == []
    assert recovery_of(path).read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record


def test_a_missing_named_file_refuses_fetch_until_its_old_copy_is_restored(monkeypatch):
    path, record, refused, _error = a_failed_rollback(monkeypatch, step="file")
    assert not Path(path).exists()
    github = serve(monkeypatch, {FILE: NEWER})

    with pytest.raises(Refused, match="older copy"):
        of_build(build(digest="sha256:" + sha256(NEWER)))
    assert github.asked == []
    assert recovery_of(path).read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record

    refused[0] = False
    assert downloads.record_of(path).sha256 == sha256(BODY)
    assert Path(path).read_bytes() == BODY


def test_an_offline_flash_restores_a_missing_named_file_without_fetching(monkeypatch):
    path, record, refused, _error = a_failed_rollback(monkeypatch, step="file")
    refused[0] = False
    github = serve(monkeypatch, {FILE: NEWER})

    with flash_core.only_what_is_kept() as taken:
        handed = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin",
                                        lambda _line: None)

    assert handed == path
    assert Path(path).read_bytes() == BODY
    assert Path(path + ".meta").read_bytes() == record
    assert not recovery_of(path).exists()
    assert taken[0].sha256 == sha256(BODY)
    assert github.asked == []


def test_a_completed_replacement_clears_a_copy_left_by_a_failed_removal(monkeypatch):
    path, _record = a_file_kept_before(monkeypatch)
    flash_core._downloaded_paths.clear()
    remove = os.remove

    def cannot_remove_recovery(gone):
        if Path(gone).parent.name == ".recovery":
            raise PermissionError(errno.EACCES, "Access is denied", gone)
        remove(gone)

    monkeypatch.setattr(downloads.os, "remove", cannot_remove_recovery)
    of_build(build(digest="sha256:" + sha256(NEWER)))
    assert recovery_of(path).read_bytes() == BODY
    monkeypatch.setattr(downloads.os, "remove", remove)

    assert downloads.record_of(path).sha256 == sha256(NEWER)
    assert Path(path).read_bytes() == NEWER
    assert not recovery_of(path).exists()


def test_a_recovery_copy_that_differs_from_its_record_is_never_installed(monkeypatch):
    path, record, refused, _error = a_failed_rollback(monkeypatch)
    recovery = recovery_of(path)
    recovery.write_bytes(b"CHANGED")
    refused[0] = False

    with pytest.raises(Refused, match="does not match its record"):
        downloads.record_of(path)

    assert recovery.read_bytes() == b"CHANGED"
    assert Path(path + ".meta").read_bytes() == record
    assert Path(path).read_bytes() == NEWER


def test_an_existing_download_named_recovery_is_not_taken_as_a_saved_copy(monkeypatch):
    path, _record = a_file_kept_before(monkeypatch)
    named = path + ".recovery"
    content = b"A SEPARATE KEPT FILE"
    Path(named).write_bytes(content)
    downloads._write_record(named, downloads.Record(FILE, sha256(content), len(content),
                                                    "20261202_120000"))
    flash_core._downloaded_paths.clear()

    of_build(build(digest="sha256:" + sha256(NEWER)))

    assert Path(named).read_bytes() == content
    assert downloads.kept_as("fw.bin.recovery").sha256 == sha256(content)
    assert Path(path).read_bytes() == NEWER


@pytest.mark.parametrize("age, removed", [(3500, False), (3700, True)])
def test_the_record_an_interrupted_download_left_is_removed_with_it(monkeypatch, age, removed):
    left = Path(downloads.folder(), "00112233445566aa.part.meta")
    left.write_text("address=x\n", encoding="utf-8")
    os.utime(left, (left.stat().st_mtime - age, left.stat().st_mtime - age))
    serve(monkeypatch, {FILE: BODY})

    of_build(build())

    assert left.exists() is not removed


def test_cleanup_removes_an_abandoned_incoming_file():
    left = Path(downloads.folder(), "00112233445566aa.part")
    left.write_bytes(b"INCOMPLETE")

    downloads._remove_what_an_interrupted_download_left(downloads.folder(),
                                                         left.stat().st_mtime + 3700)

    assert not left.exists()


def test_a_file_kept_before_that_cannot_be_removed_does_not_end_the_download(monkeypatch):
    path, _record = a_file_kept_before(monkeypatch)
    flash_core._downloaded_paths.clear()
    remove = os.remove

    def read_only(gone):
        if re.fullmatch(r"[0-9a-f]{16}\.part", os.path.basename(gone)):
            raise PermissionError(errno.EACCES, "Access is denied")
        remove(gone)

    monkeypatch.setattr(downloads.os, "remove", read_only)

    of_build(build(digest="sha256:" + sha256(NEWER)))

    assert Path(path).read_bytes() == NEWER
    assert downloads.record_of(path).sha256 == sha256(NEWER)
