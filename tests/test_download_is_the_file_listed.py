"""A digest that a release gives for a file is held against what arrived.

The flash core's download functions on ``src/core/downloads.py``. GitHub is stood in for
(``tests/github_stand_in.py``): nothing is fetched. The folder is the store of the suite's
throwaway home, looked at before it is emptied.
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core
from src.core.downloads import Refused
from tests.github_stand_in import serve

FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
ARCHIVE = "https://github.com/someone/firmware/releases/download/v1/board.zip"
LISTED = b"THE FILE THE RELEASE LISTS"
SERVED = b"what the address gave today"


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


def digest_of(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def build(address: str = FILE, name: str = "fw.bin", **says) -> dict:
    return {"name": name, "url": address, "chip": "esp32", "label": "A board", **says}


def of_build(a_build: dict) -> str:
    return flash_core.download_variant_image(a_build, flash_core.cache_dir(), lambda line: None)


def not_the_file(name: str) -> str:
    return (f"Nothing was written. The download of {name} is not the file the release lists. "
            "Its SHA-256 differs. Try again.")


def test_a_file_that_has_not_the_digest_its_release_gives_is_refused(monkeypatch):
    serve(monkeypatch, {FILE: SERVED})

    with pytest.raises(Refused) as refused:
        of_build(build(digest=digest_of(LISTED)))

    assert str(refused.value) == not_the_file("fw.bin")
    assert in_the_store() == [], "neither the file nor a record of it is left"


def test_a_file_as_long_as_listed_is_still_held_against_the_digest(monkeypatch):
    serve(monkeypatch, {FILE: SERVED})

    with pytest.raises(Refused) as refused:
        of_build(build(digest=digest_of(LISTED), size=len(SERVED)))

    assert str(refused.value) == not_the_file("fw.bin")


def test_a_file_that_has_the_digest_its_release_gives_is_kept(monkeypatch):
    serve(monkeypatch, {FILE: LISTED})

    path = of_build(build(digest=digest_of(LISTED)))

    assert Path(path).read_bytes() == LISTED
    assert downloads.record_of(path).digest == digest_of(LISTED)


def test_a_file_whose_release_gives_no_digest_is_held_against_none(monkeypatch):
    serve(monkeypatch, {FILE: SERVED})

    assert Path(of_build(build())).read_bytes() == SERVED


def test_a_refused_file_leaves_the_one_that_was_kept_before_as_it_was(monkeypatch):
    serve(monkeypatch, {FILE: LISTED})
    path = of_build(build(digest=digest_of(LISTED)))
    record = Path(path + ".meta").read_bytes()
    serve(monkeypatch, {FILE: SERVED})

    with pytest.raises(Refused):
        of_build(build(digest=digest_of(b"THE FILE OF THE NEXT RELEASE")))

    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert Path(path).read_bytes() == LISTED and Path(path + ".meta").read_bytes() == record


def test_an_archive_that_has_not_its_digest_is_refused_before_a_file_is_taken_out(monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("app.bin", b"AN APP NOBODY LISTED")
    serve(monkeypatch, {ARCHIVE: buffer.getvalue()})

    with pytest.raises(Refused) as refused:
        of_build(build(ARCHIVE, "board.zip", zip_member="app.bin", digest=digest_of(LISTED)))

    assert str(refused.value) == not_the_file("board.zip")
    assert in_the_store() == []


def test_a_file_out_of_an_archive_is_not_held_against_the_archives_digest(monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("app.bin", b"THE APP")
    serve(monkeypatch, {ARCHIVE: buffer.getvalue()})

    path = of_build(build(ARCHIVE, "board.zip", zip_member="app.bin",
                          digest=digest_of(buffer.getvalue())))

    assert Path(path).read_bytes() == b"THE APP"


def test_a_file_whose_digest_differs_in_its_last_sign_only_is_refused(monkeypatch):
    listed = digest_of(LISTED)
    other = listed[:-1] + ("0" if listed[-1] != "0" else "1")
    serve(monkeypatch, {FILE: LISTED})

    with pytest.raises(Refused) as refused:
        of_build(build(digest=other))

    assert str(refused.value) == not_the_file("fw.bin")
    assert in_the_store() == []


# -- a pinned build -------------------------------------------------------------------------------

def test_a_pinned_build_that_arrives_with_other_bytes_takes_no_files_place(monkeypatch):
    serve(monkeypatch, {FILE: LISTED})
    path = flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda line: None)
    record = Path(path + ".meta").read_bytes()
    github = serve(monkeypatch, {FILE: SERVED})
    pin = hashlib.sha256(b"THE FILE THE PROFILE PINS").hexdigest()

    with pytest.raises(Refused) as refused:
        of_build(build(sha256=pin.upper()))

    assert github.asked == [FILE]
    assert str(refused.value) == not_the_file("fw.bin")
    assert in_the_store() == ["fw.bin", "fw.bin.meta"], "nothing of what arrived is left"
    assert Path(path).read_bytes() == LISTED and Path(path + ".meta").read_bytes() == record


def test_a_pinned_build_that_arrives_with_its_pins_bytes_is_kept(monkeypatch):
    serve(monkeypatch, {FILE: LISTED})

    path = of_build(build(sha256=hashlib.sha256(LISTED).hexdigest()))

    assert Path(path).read_bytes() == LISTED and in_the_store() == ["fw.bin", "fw.bin.meta"]
