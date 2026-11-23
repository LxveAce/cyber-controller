"""A kept download is used again only by its record.

A flash gets the release of today, and not what an earlier day left under the same name. The
flash core's download functions on the store of ``src/core/downloads.py``. GitHub is stood in
for (``tests/github_stand_in.py``): nothing is fetched, no tool is started and no board is
asked. The folder is the store of the suite's throwaway home, looked at before it is emptied.

A run of the app ends where ``a_new_run`` is called: what the flash core noted of this run's
downloads is empty when the app starts.
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import threading
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine
from src.core.downloads import Record, Refused, Said
from tests.github_stand_in import asset, serve

FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
ARCHIVE = "https://github.com/someone/firmware/releases/download/v1/board.zip"
RNODE = "https://github.com/markqvist/RNode_Firmware/releases/download/{tag}/rnode_firmware_t3s3.zip"
UPDATED = "2026-04-24T08:51:44Z"


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    a_new_run()


def a_new_run() -> None:
    flash_core._downloaded_paths.clear()


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def lists(content: bytes, **other) -> dict:
    """What a release lists for a file with *content*."""
    return {"size": len(content), "digest": "sha256:" + sha256(content), "updated_at": UPDATED,
            **other}


def build(address: str = FILE, name: str = "fw.bin", **says) -> dict:
    return {"name": name, "url": address, "chip": "esp32", "label": "A board", **says}


def of_build(a_build: dict, lines=None) -> str:
    said = [] if lines is None else lines
    return flash_core.download_variant_image(a_build, flash_core.cache_dir(), said.append)


def plain(address: str = FILE, name: str = "fw.bin") -> str:
    return flash_core.download_to(address, flash_core.cache_dir(), name, lambda line: None)


def archive_of(members: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, content in members.items():
            z.writestr(name, content)
    return buffer.getvalue()


def record_of(name: str) -> Record:
    return downloads.record_of(os.path.join(downloads.folder(), name))


# -- the release of today, and not an archive an earlier day left ---------------------------------

def rnode_release(tag: str) -> tuple:
    """A release of RNode's with the archive of one board, and that archive."""
    archive = archive_of({
        "rnode_firmware_t3s3.bin": f"APP OF {tag}".encode(),
        "rnode_firmware_t3s3.bootloader": f"BOOTLOADER OF {tag}".encode(),
        "rnode_firmware_t3s3.partitions": f"PARTITIONS OF {tag}".encode(),
        "rnode_firmware_t3s3.boot_app0": f"BOOT_APP0 OF {tag}".encode(),
        "console_image.bin": f"CONSOLE OF {tag}".encode()})
    return [asset("rnode_firmware_t3s3.zip", archive, repo="markqvist/RNode_Firmware",
                  tag=tag)], archive


def rnode_build(monkeypatch, raw: list) -> dict:
    monkeypatch.setattr(flash_core, "_github_latest", lambda api_url: ("as listed", raw))
    _tag, builds = flash_core.get_profile("rnode").latest_release()
    (a_build,) = builds
    return a_build


def test_a_board_gets_the_release_of_today_and_not_the_archive_of_an_earlier_day(monkeypatch):
    raw_86, archive_86 = rnode_release("1.86")
    raw_87, archive_87 = rnode_release("1.87")
    github = serve(monkeypatch, {RNODE.format(tag="1.86"): archive_86,
                                 RNODE.format(tag="1.87"): archive_87})
    assert Path(of_build(rnode_build(monkeypatch, raw_86))).read_bytes() == b"APP OF 1.86"

    a_new_run()
    today = rnode_build(monkeypatch, raw_87)
    app = of_build(today)
    support = flash_engine._support_from_zip_members(today, flash_core.cache_dir(),
                                                     lambda line: None)

    assert Path(app).read_bytes() == b"APP OF 1.87"
    assert {at: Path(path).read_bytes() for at, path in support.items()} == {
        "0x0": b"BOOTLOADER OF 1.87", "0x8000": b"PARTITIONS OF 1.87",
        "0xe000": b"BOOT_APP0 OF 1.87", "0x210000": b"CONSOLE OF 1.87"}
    assert github.asked == [RNODE.format(tag="1.86"), RNODE.format(tag="1.87")], (
        "the archive of today is fetched once, for the app and for what goes with it")
    assert record_of("rnode_firmware_t3s3.zip").sha256 == sha256(archive_87)


def test_the_same_release_on_a_later_day_is_not_fetched_again(monkeypatch):
    raw, archive = rnode_release("1.86")
    github = serve(monkeypatch, {RNODE.format(tag="1.86"): archive})
    first = of_build(rnode_build(monkeypatch, raw))
    lines: list = []

    a_new_run()
    again = of_build(rnode_build(monkeypatch, raw), lines)

    assert again == first and Path(again).read_bytes() == b"APP OF 1.86"
    assert github.asked == [RNODE.format(tag="1.86")]
    assert lines == [f"[cache] reusing rnode_firmware_t3s3.zip ({len(archive)} bytes)",
                     "[cache] reusing rnode_firmware_t3s3_rnode_firmware_t3s3.bin (11 bytes)"]


# -- a build of a release -------------------------------------------------------------------------

def test_a_file_whose_digest_changed_under_one_address_is_fetched_again(monkeypatch):
    serve(monkeypatch, {FILE: b"THE BUILD OF MONDAY"})
    of_build(build(**lists(b"THE BUILD OF MONDAY")))
    github = serve(monkeypatch, {FILE: b"THE BUILD OF TUESDAY"})

    a_new_run()
    path = of_build(build(**lists(b"THE BUILD OF TUESDAY")))

    assert Path(path).read_bytes() == b"THE BUILD OF TUESDAY" and github.asked == [FILE]
    assert in_the_store() == ["fw.bin", "fw.bin.meta"], "it takes the older one's place"
    assert record_of("fw.bin").digest == "sha256:" + sha256(b"THE BUILD OF TUESDAY")


def test_a_digest_that_changed_counts_in_the_run_that_fetched_the_older_file_too(monkeypatch):
    serve(monkeypatch, {FILE: b"THE BUILD OF MONDAY"})
    of_build(build(**lists(b"THE BUILD OF MONDAY")))
    github = serve(monkeypatch, {FILE: b"THE BUILD OF TUESDAY"})

    path = of_build(build(**lists(b"THE BUILD OF TUESDAY")))

    assert Path(path).read_bytes() == b"THE BUILD OF TUESDAY" and github.asked == [FILE]


def test_a_file_from_another_address_is_fetched_again_whatever_its_digest(monkeypatch):
    other = "https://github.com/someone/firmware/releases/download/v2/fw.bin"
    serve(monkeypatch, {FILE: b"THE SAME BYTES"})
    of_build(build(**lists(b"THE SAME BYTES")))
    github = serve(monkeypatch, {other: b"THE SAME BYTES"})

    a_new_run()
    of_build(build(other, **lists(b"THE SAME BYTES")))

    assert github.asked == [other] and record_of("fw.bin").address == other


@pytest.mark.parametrize("then, now, fetched_again", [
    ({}, {}, False),
    ({}, {"size": 15}, True),
    ({}, {"updated_at": "2026-05-01T00:00:00Z"}, True),
    ({"size": 15}, {}, True),
])
def test_where_a_release_gives_no_digest_the_size_and_the_time_both_are_gone_by(
        monkeypatch, then, now, fetched_again):
    listed = {"size": 14, "updated_at": UPDATED}
    serve(monkeypatch, {FILE: b"x" * {**listed, **then}["size"]})
    of_build(build(**{**listed, **then}))
    github = serve(monkeypatch, {FILE: b"y" * {**listed, **now}["size"]})

    a_new_run()
    of_build(build(**{**listed, **now}))

    assert (github.asked == [FILE]) is fetched_again


def test_a_release_that_gives_a_digest_now_is_not_met_by_a_record_without_one(monkeypatch):
    serve(monkeypatch, {FILE: b"FOURTEEN BYTES"})
    of_build(build(size=14, updated_at=UPDATED))
    github = serve(monkeypatch, {FILE: b"FOURTEEN BYTES"})

    a_new_run()
    of_build(build(**lists(b"FOURTEEN BYTES")))

    assert github.asked == [FILE]


# -- never without a record, and never when the file is not its record's --------------------------

def test_a_file_with_no_record_is_never_used(monkeypatch):
    Path(downloads.folder(), "fw.bin").write_bytes(b"PUT THERE BY SOMETHING")
    github = serve(monkeypatch, {FILE: b"FROM THE RELEASE"})

    path = of_build(build(**lists(b"FROM THE RELEASE")))

    assert Path(path).read_bytes() == b"FROM THE RELEASE" and github.asked == [FILE]


def test_a_file_whose_record_is_gone_is_fetched_again(monkeypatch):
    github = serve(monkeypatch, {FILE: b"FROM THE RELEASE"})
    path = of_build(build(**lists(b"FROM THE RELEASE")))
    os.remove(path + ".meta")

    of_build(build(**lists(b"FROM THE RELEASE")))

    assert github.asked == [FILE, FILE] and in_the_store() == ["fw.bin", "fw.bin.meta"]


@pytest.mark.parametrize("same_run", [True, False])
def test_a_file_that_was_changed_after_it_was_kept_is_fetched_again(monkeypatch, same_run):
    github = serve(monkeypatch, {FILE: b"FROM THE RELEASE"})
    path = of_build(build(**lists(b"FROM THE RELEASE")))
    Path(path).write_bytes(b"from the release")

    if not same_run:
        a_new_run()
    of_build(build(**lists(b"FROM THE RELEASE")))

    assert Path(path).read_bytes() == b"FROM THE RELEASE" and github.asked == [FILE, FILE]


def test_a_file_that_is_gone_is_fetched_again_though_its_record_is_there(monkeypatch):
    github = serve(monkeypatch, {FILE: b"FROM THE RELEASE"})
    path = of_build(build(**lists(b"FROM THE RELEASE")))
    os.remove(path)

    of_build(build(**lists(b"FROM THE RELEASE")))

    assert github.asked == [FILE, FILE] and Path(path).read_bytes() == b"FROM THE RELEASE"


# -- a pinned build -------------------------------------------------------------------------------

@pytest.mark.parametrize("pin", [sha256(b"PINNED"), sha256(b"PINNED").upper()])
def test_a_pinned_build_is_used_again_when_the_kept_file_has_the_pins_sha256(monkeypatch, pin):
    github = serve(monkeypatch, {FILE: b"PINNED"})
    first = of_build(build(sha256=pin))

    a_new_run()
    again = of_build(build(sha256=pin))

    assert again == first and github.asked == [FILE]


def test_a_pinned_build_is_fetched_again_when_the_kept_file_has_not_the_pins(monkeypatch):
    serve(monkeypatch, {FILE: b"WHAT THE ADDRESS GAVE THEN"})
    plain(FILE)
    github = serve(monkeypatch, {FILE: b"PINNED"})

    path = of_build(build(sha256=sha256(b"PINNED")))

    assert Path(path).read_bytes() == b"PINNED" and github.asked == [FILE]


def test_a_pinned_build_is_known_by_its_pin_and_not_by_its_address(monkeypatch):
    moved = "https://github.com/someone/firmware/releases/download/v1-moved/fw.bin"
    github = serve(monkeypatch, {FILE: b"PINNED"})
    of_build(build(sha256=sha256(b"PINNED")))

    a_new_run()
    of_build(build(moved, sha256=sha256(b"PINNED")))

    assert github.asked == [FILE]


# -- a download no release speaks for -------------------------------------------------------------

@pytest.mark.parametrize("says", [{}, {"size": 9}, {"updated_at": UPDATED}])
def test_a_download_nothing_is_said_of_is_used_again_only_in_the_run_that_fetched_it(
        monkeypatch, says):
    github = serve(monkeypatch, {FILE: b"BOOT FILE"})

    first = of_build(build(**says))
    again = of_build(build(**says))
    assert again == first and github.asked == [FILE], "in the run that fetched it, once"

    a_new_run()
    of_build(build(**says))
    assert github.asked == [FILE, FILE], "and in a later run again"


def test_a_download_nothing_is_said_of_is_fetched_again_from_another_address(monkeypatch):
    other = "https://raw.githubusercontent.com/someone/firmware/main/boot/fw.bin"
    github = serve(monkeypatch, {FILE: b"OF THE RELEASE", other: b"OF THE BRANCH"})

    plain(FILE)
    path = plain(other)

    assert Path(path).read_bytes() == b"OF THE BRANCH" and github.asked == [FILE, other]
    assert record_of("fw.bin").address == other


def test_a_file_that_was_held_against_its_release_is_this_runs_for_what_follows(monkeypatch):
    archive = archive_of({"app.bin": b"APP", "boot.bin": b"BOOT"})
    github = serve(monkeypatch, {ARCHIVE: archive})
    of_build(build(ARCHIVE, "board.zip", zip_member="app.bin", **lists(archive)))

    a_new_run()
    of_build(build(ARCHIVE, "board.zip", zip_member="app.bin", **lists(archive)))
    boot = flash_core.download_and_extract(ARCHIVE, flash_core.cache_dir(), "board.zip",
                                           "boot.bin", lambda line: None)

    assert Path(boot).read_bytes() == b"BOOT" and github.asked == [ARCHIVE]


# -- a member -------------------------------------------------------------------------------------

def member(lines=None, **says) -> str:
    return of_build(build(ARCHIVE, "board.zip", zip_member="app.bin", **says), lines)


def test_a_member_of_an_archive_that_was_replaced_is_taken_out_again(monkeypatch):
    older, newer = archive_of({"app.bin": b"OLDER APP"}), archive_of({"app.bin": b"NEWER APP"})
    serve(monkeypatch, {ARCHIVE: older})
    member(**lists(older))
    serve(monkeypatch, {ARCHIVE: newer})

    a_new_run()
    path = member(**lists(newer))

    assert Path(path).read_bytes() == b"NEWER APP"
    assert record_of("board_app.bin").archive == sha256(newer)
    assert in_the_store() == ["board.zip", "board.zip.meta", "board_app.bin",
                              "board_app.bin.meta"]


def test_a_member_is_used_again_when_its_record_names_the_archive_that_fits(monkeypatch):
    archive = archive_of({"app.bin": b"THE APP"})
    github = serve(monkeypatch, {ARCHIVE: archive})
    first = member(**lists(archive))
    taken_out = os.path.getmtime(first), os.stat(first).st_ino
    lines: list = []

    a_new_run()
    again = member(lines, **lists(archive))

    assert again == first and github.asked == [ARCHIVE]
    assert (os.path.getmtime(again), os.stat(again).st_ino) == taken_out
    assert lines[-1] == "[cache] reusing board_app.bin (7 bytes)"


@pytest.mark.parametrize("what", ["changed", "no record", "another archive's"])
def test_a_member_that_is_not_its_records_is_taken_out_again(monkeypatch, what):
    archive = archive_of({"app.bin": b"THE APP"})
    github = serve(monkeypatch, {ARCHIVE: archive})
    path = member(**lists(archive))
    if what == "changed":
        Path(path).write_bytes(b"the app")
    elif what == "no record":
        os.remove(path + ".meta")
    else:
        lines = Path(path + ".meta").read_text("utf-8").replace(
            "archive=" + sha256(archive), "archive=" + "0" * 64)
        Path(path + ".meta").write_text(lines, encoding="utf-8")

    again = member(**lists(archive))

    assert Path(again).read_bytes() == b"THE APP" and github.asked == [ARCHIVE]
    assert record_of("board_app.bin").archive == sha256(archive)


# -- a file that is in use ------------------------------------------------------------------------

IN_USE = ("Nothing was written. fw.bin is in use. Try again when that is done. The system said: "
          "The process cannot access the file because it is being used by another process.")


def test_a_file_the_system_will_not_replace_is_said_to_be_in_use(monkeypatch):
    serve(monkeypatch, {FILE: b"THE BUILD OF MONDAY"})
    path = of_build(build(**lists(b"THE BUILD OF MONDAY")))
    record = Path(path + ".meta").read_bytes()
    serve(monkeypatch, {FILE: b"THE BUILD OF TUESDAY"})

    def held(kept, aside):
        raise PermissionError(13, "The process cannot access the file because it is being used "
                              "by another process", kept, 32, aside)

    monkeypatch.setattr(downloads.os, "replace", held)

    with pytest.raises(Refused) as refused:
        of_build(build(**lists(b"THE BUILD OF TUESDAY")))

    assert str(refused.value) == IN_USE
    assert in_the_store() == ["fw.bin", "fw.bin.meta"], "nothing of the newer one is left"
    assert Path(path).read_bytes() == b"THE BUILD OF MONDAY"
    assert Path(path + ".meta").read_bytes() == record


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace an open file")
def test_a_file_that_a_tool_has_open_is_not_replaced_under_it(monkeypatch):
    serve(monkeypatch, {FILE: b"THE BUILD OF MONDAY"})
    path = of_build(build(**lists(b"THE BUILD OF MONDAY")))
    serve(monkeypatch, {FILE: b"THE BUILD OF TUESDAY"})

    with open(path, "rb") as read_by_a_tool:
        with pytest.raises(Refused) as refused:
            of_build(build(**lists(b"THE BUILD OF TUESDAY")))
        assert read_by_a_tool.read() == b"THE BUILD OF MONDAY"

    assert str(refused.value) == IN_USE and in_the_store() == ["fw.bin", "fw.bin.meta"]


# -- several flashes at once ----------------------------------------------------------------------

def test_several_flashes_of_one_build_fetch_it_once(monkeypatch):
    body = b"ONE BUILD FOR FOUR BOARDS" * 4000
    github = serve(monkeypatch, {FILE: body})
    together, paths, failed = threading.Barrier(4), [], []

    def flash():
        try:
            together.wait()
            paths.append(of_build(build(**lists(body))))
        except BaseException as failure:
            failed.append(failure)

    flashes = [threading.Thread(target=flash) for _ in range(4)]
    for one in flashes:
        one.start()
    for one in flashes:
        one.join()

    assert failed == [] and len(set(paths)) == 1 and len(paths) == 4
    assert github.asked == [FILE] and Path(paths[0]).read_bytes() == body


# -- a folder a tool is handed --------------------------------------------------------------------

def test_a_bundle_is_fetched_once_in_each_run_and_has_no_record(monkeypatch):
    bundle = os.path.join(flash_core.cache_dir(), "rtl8720_bundle")
    os.makedirs(bundle)
    github = serve(monkeypatch, {FILE: b"KM0"})

    def fetch() -> str:
        return flash_core.download_to(FILE, bundle, "km0_boot_all.bin", lambda line: None)

    fetch()
    fetch()
    assert github.asked == [FILE]

    a_new_run()
    fetch()
    assert github.asked == [FILE, FILE] and os.listdir(bundle) == ["km0_boot_all.bin"]


# -- the rule -------------------------------------------------------------------------------------

KEPT = Record(address=FILE, sha256="a" * 64, size=14, fetched="20240229_235959",
              digest="sha256:" + "a" * 64, updated_at=UPDATED, archive="c" * 64)


@pytest.mark.parametrize("said, this_run, fits", [
    (Said(), True, True),
    (Said(), False, False),
    (Said(size=14), False, False),
    (Said(updated_at=UPDATED), False, False),
    (Said(digest="sha256:" + "a" * 64), False, True),
    (Said(digest="sha256:" + "b" * 64), True, False),
    (Said(digest="sha256:" + "a" * 64, size=15, updated_at="another"), False, True),
    (Said(size=14, updated_at=UPDATED), False, True),
    (Said(size=15, updated_at=UPDATED), True, False),
    (Said(size=14, updated_at="another"), True, False),
    (Said(pin="a" * 64), False, True),
    (Said(pin="b" * 64), True, False),
    (Said(pin="a" * 64, digest="sha256:" + "b" * 64), False, True),
    (Said(archive="c" * 64), False, True),
    (Said(archive="d" * 64), True, False),
    (Said(archive="c" * 64, pin="b" * 64, digest="sha256:" + "b" * 64), False, True),
])
def test_what_a_kept_download_is_used_again_by(said, this_run, fits):
    assert downloads.fits(KEPT, FILE, said, this_run) is fits


@pytest.mark.parametrize("said, fits", [
    (Said(), False),
    (Said(digest="sha256:" + "a" * 64), False),
    (Said(size=14, updated_at=UPDATED), False),
    (Said(pin="a" * 64), True),
    (Said(archive="c" * 64), True),
])
def test_a_record_of_another_address_fits_only_a_pin_and_an_archive(said, fits):
    other = "https://github.com/someone/firmware/releases/download/v2/fw.bin"

    assert downloads.fits(KEPT, other, said, True) is fits


def test_a_download_listed_as_nothing_is_met_by_a_record_of_nothing():
    record = Record(FILE, sha256(b""), 0, "20260101_000000", updated_at=UPDATED)

    assert downloads.fits(record, FILE, Said(size=0, updated_at=UPDATED), False) is True
    assert downloads.fits(record, FILE, Said(size=1, updated_at=UPDATED), True) is False


# -- "in use" only where the system says so -------------------------------------------------------

SHARING = "The process cannot access the file because it is being used by another process"


@pytest.mark.parametrize("refusal, words", [
    (PermissionError(13, SHARING, "fw.bin", 32, "aside.part"),
     f"Nothing was written. fw.bin is in use. Try again when that is done. The system said: "
     f"{SHARING}."),
    (PermissionError(13, "Access is denied", "fw.bin", 5, "aside.part"),
     "Nothing was written. fw.bin could not be kept on this computer. The system said: Access "
     "is denied."),
    (PermissionError(13, "Permission denied"),
     "Nothing was written. fw.bin could not be kept on this computer. The system said: "
     "Permission denied."),
])
def test_a_file_is_said_to_be_in_use_only_where_the_system_says_so(monkeypatch, refusal, words):
    serve(monkeypatch, {FILE: b"THE BUILD OF MONDAY"})
    path = of_build(build(**lists(b"THE BUILD OF MONDAY")))
    serve(monkeypatch, {FILE: b"THE BUILD OF TUESDAY"})
    replace = os.replace

    def refused(source, target):
        if source == path:
            raise refusal
        replace(source, target)

    monkeypatch.setattr(downloads.os, "replace", refused)

    with pytest.raises(Refused) as said:
        of_build(build(**lists(b"THE BUILD OF TUESDAY")))

    assert str(said.value) == words and path not in str(said.value)
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert Path(path).read_bytes() == b"THE BUILD OF MONDAY"
