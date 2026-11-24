"""A download lets go of the hold of its file on every way out.

``flash_core.download_to`` and ``download_and_extract`` hold the file they fetch, and the file a
member is taken out as, so that no other download and no delete takes it meanwhile
(``_path_lock``). However the download ends, the hold can be had again right after: else a file
a person kept reads as in use by a flash until the app is started again, and its delete is
refused. The hold is asked for without waiting, so a hold that is kept fails a test and does not
hang it. GitHub is stood in for (``tests/github_stand_in.py``). The store is the one of the
suite's throwaway home, looked at before it is emptied.
"""
from __future__ import annotations

import io
import os
import shutil
import urllib.error
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core
from tests.github_stand_in import Answer, serve

FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
ARCHIVE = "https://github.com/someone/firmware/releases/download/v1/fw.zip"
BODY = b"FIRMWARE" * 500
NO_ROUTE = urllib.error.URLError("no route to the host")


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


@pytest.fixture(autouse=True)
def holds_as_at_a_start(monkeypatch):
    """No hold is known yet, whatever the tests before have asked for."""
    monkeypatch.setattr(flash_core, "_cache_path_locks", {})


def can_be_had(name: str) -> bool:
    """Whether the hold of the file *name* in the store can be had now, without waiting."""
    hold = flash_core._path_lock(os.path.join(flash_core.cache_dir(), name))
    if not hold.acquire(blocking=False):
        return False
    hold.release()
    return True


def still_held() -> list:
    """The paths whose hold somebody has, of every hold this test asked for."""
    return [path for path, hold in flash_core._cache_path_locks.items() if hold.locked()]


def archive_of(members: dict) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        for name, content in members.items():
            z.writestr(name, content)
    return packed.getvalue()


def a_folder_that_is_not_there() -> str:
    return os.path.join(flash_core.cache_dir(), "no such folder")


# -- a file ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("served, name, ends_with", [
    ({FILE: BODY}, "fw.bin.", downloads.Refused),
    ({FILE: NO_ROUTE}, "fw.bin", urllib.error.URLError),
    ({}, "fw.bin", urllib.error.HTTPError),
    ({FILE: Answer(BODY[:100], declares=len(BODY))}, "fw.bin", downloads.Refused),
], ids=["the store refuses its name", "the network fails", "GitHub has no such file",
        "fewer bytes come than were declared"])
def test_a_download_that_fails_lets_go_of_its_file(monkeypatch, served, name, ends_with):
    serve(monkeypatch, served)

    with pytest.raises(ends_with):
        flash_core.download_to(FILE, flash_core.cache_dir(), name, lambda line: None)

    assert can_be_had(name)
    assert still_held() == []


def test_a_download_whose_copy_for_the_flash_cannot_be_made_lets_go_of_its_file(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    with flash_core.copies_into(a_folder_that_is_not_there()):
        with pytest.raises(downloads.Refused):
            flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)

    assert can_be_had("fw.bin")
    assert still_held() == []


def test_a_flash_that_finds_nothing_kept_lets_go_of_the_file_it_asked_for(monkeypatch):
    github = serve(monkeypatch, {FILE: BODY})

    with flash_core.only_what_is_kept():
        with pytest.raises(downloads.NotKept):
            flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)

    assert github.asked == []
    assert can_be_had("fw.bin")
    assert still_held() == []


def test_a_download_that_is_done_lets_go_of_its_file(monkeypatch):
    serve(monkeypatch, {FILE: BODY})

    path = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)

    assert Path(path).read_bytes() == BODY
    assert can_be_had("fw.bin")
    assert still_held() == []


# -- an archive and its member --------------------------------------------------------------------

@pytest.mark.parametrize("served, name, member, ends_with", [
    ({ARCHIVE: archive_of({"app.bin": BODY})}, "fw.zip.", "app.bin", downloads.Refused),
    ({ARCHIVE: NO_ROUTE}, "fw.zip", "app.bin", urllib.error.URLError),
    ({ARCHIVE: b"no archive at all"}, "fw.zip", "app.bin", zipfile.BadZipFile),
    ({ARCHIVE: archive_of({"other.bin": BODY})}, "fw.zip", "app.bin", flash_core.NotInTheArchive),
    ({ARCHIVE: archive_of({"app.bin.": BODY})}, "fw.zip", "app.bin.", downloads.Refused),
], ids=["the store refuses the archive's name", "the network fails", "the archive cannot be read",
        "the member is not there", "the store refuses the member's name"])
def test_an_archive_that_fails_lets_go_of_it_and_of_its_member(monkeypatch, served, name,
                                                                member, ends_with):
    serve(monkeypatch, served)

    with pytest.raises(ends_with):
        flash_core.download_and_extract(ARCHIVE, flash_core.cache_dir(), name, member,
                                        lambda line: None)

    assert can_be_had(name)
    assert can_be_had(flash_core.kept_name({"name": name, "zip_member": member}))
    assert still_held() == []


def test_a_member_whose_copy_for_the_flash_cannot_be_made_lets_go_of_both(monkeypatch):
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": BODY})})

    with flash_core.copies_into(a_folder_that_is_not_there()):
        with pytest.raises(downloads.Refused):
            flash_core.download_and_extract(ARCHIVE, flash_core.cache_dir(), "fw.zip", "app.bin",
                                            lambda line: None)

    assert can_be_had("fw.zip") and can_be_had("fw_app.bin")
    assert still_held() == []


def test_a_flash_that_finds_no_member_kept_lets_go_of_both(monkeypatch):
    github = serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": BODY})})

    with flash_core.only_what_is_kept():
        with pytest.raises(downloads.NotKept):
            flash_core.download_and_extract(ARCHIVE, flash_core.cache_dir(), "fw.zip", "app.bin",
                                            lambda line: None)

    assert github.asked == []
    assert can_be_had("fw.zip") and can_be_had("fw_app.bin")
    assert still_held() == []


def test_a_member_that_is_taken_out_lets_go_of_both(monkeypatch):
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": BODY})})

    path = flash_core.download_and_extract(ARCHIVE, flash_core.cache_dir(), "fw.zip", "app.bin",
                                           lambda line: None)

    assert Path(path).read_bytes() == BODY
    assert can_be_had("fw.zip") and can_be_had("fw_app.bin")
    assert still_held() == []
