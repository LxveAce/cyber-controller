"""A download is written as it arrives, and what is taken has limits.

``src/core/downloads.py`` and the three functions of the flash core that fetch through it.
GitHub is stood in for (``tests/github_stand_in.py``): nothing is fetched, no tool is started
and no board is asked. The folder is the store of the suite's throwaway home, looked at before
it is emptied.
"""
from __future__ import annotations

import errno
import io
import os
import re
import shutil
import time
import urllib.error
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine
from src.core.downloads import MIB, Refused
from src.security import win_acl
from tests.github_stand_in import Answer, serve

FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
ARCHIVE = "https://github.com/someone/firmware/releases/download/v1/board.zip"
API = "https://api.github.com/repos/someone/firmware/releases/latest"


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


def kept(name: str, content: bytes = b"x", age: float = 0.0) -> str:
    path = os.path.join(downloads.folder(), name)
    Path(path).write_bytes(content)
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def download(address: str = FILE, name: str = "fw.bin", lines=None) -> str:
    said = [] if lines is None else lines
    return flash_core.download_to(address, flash_core.cache_dir(), name, said.append)


def build(address: str = FILE, name: str = "fw.bin", **says) -> dict:
    return {"name": name, "url": address, "chip": "esp32", "label": "A board", **says}


def of_build(a_build: dict, lines=None) -> str:
    said = [] if lines is None else lines
    return flash_core.download_variant_image(a_build, flash_core.cache_dir(), said.append)


def archive_of(members: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in members.items():
            z.writestr(name, content)
    return buffer.getvalue()


def member_of(address: str = ARCHIVE, member: str = "app.bin", lines=None) -> str:
    said = [] if lines is None else lines
    return flash_core.download_and_extract(address, flash_core.cache_dir(), "board.zip", member,
                                           said.append)


class Watched(Answer):
    """An answer that notes what a test wants to know each time a piece is asked for."""

    def __init__(self, body: bytes, look, **how):
        super().__init__(body, **how)
        self.look, self.seen = look, []

    def read(self, most: int = -1) -> bytes:
        self.seen.append(self.look())
        return super().read(most)


# -- as it arrives --------------------------------------------------------------------------------

def test_a_file_is_asked_for_in_pieces_and_never_whole(monkeypatch):
    body = bytes(range(256)) * 1200
    answer = Answer(body, piece=100_000)
    serve(monkeypatch, {FILE: answer})

    path = download()

    assert Path(path).read_bytes() == body and path == os.path.join(downloads.folder(), "fw.bin")
    assert answer.asked_for and all(0 < asked <= 64 * 1024 for asked in answer.asked_for), (
        "no read asks for the whole body")
    assert answer.closed


def test_a_file_has_its_name_only_when_it_is_whole(monkeypatch):
    answer = Watched(b"x" * 10_000, in_the_store)
    serve(monkeypatch, {FILE: answer})

    download()

    (arriving,) = {name for listing in answer.seen for name in listing}
    assert re.fullmatch(r"[0-9a-f]{16}\.part", arriving), "while it arrives it has another name"
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


def test_a_file_is_kept_to_the_account_from_its_first_byte(monkeypatch):
    secured: list = []
    monkeypatch.setattr(win_acl, "restrict_to_current_user",
                        lambda path, **_how: secured.append(os.path.basename(str(path))) or True)
    answer = Watched(b"x" * 100, lambda: list(secured))
    serve(monkeypatch, {FILE: answer})

    download()

    (arriving,) = [name for name in answer.seen[0] if name != "downloads"]
    assert arriving.endswith(".part")


def test_a_file_takes_the_place_of_the_one_that_had_its_name(monkeypatch):
    kept("fw.bin", b"OLDER")
    serve(monkeypatch, {FILE: b"NEWER"})

    path = download()

    assert Path(path).read_bytes() == b"NEWER"
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


def test_what_is_said_of_a_download_names_the_file_and_not_its_path(monkeypatch):
    lines: list = []
    serve(monkeypatch, {FILE: b"x" * 300, ARCHIVE: archive_of({"app.bin": b"APP"})})

    download(lines=lines)
    member_of(lines=lines)

    assert lines == ["[download] fw.bin", "[download] 300 bytes -> fw.bin",
                     "[download] board.zip", f"[download] {len(archive_of({'app.bin': b'APP'}))}"
                     " bytes -> board.zip", "[extract] app.bin (3 bytes) -> board_app.bin"]


def test_an_address_that_is_not_githubs_is_asked_nothing(monkeypatch):
    github = serve(monkeypatch, {})

    with pytest.raises(ValueError, match="non-allowlisted host"):
        download("https://example.com/fw.bin")

    assert github.asked == [] and in_the_store() == []


# -- the limits -----------------------------------------------------------------------------------

def test_the_limits():
    assert (downloads.MOST_FILE_BYTES, downloads.MOST_ARCHIVE_BYTES, downloads.MOST_MEMBER_BYTES,
            downloads.MOST_JSON_BYTES, downloads.MOST_KEPT_BYTES) == (
        64 * 2 ** 20, 256 * 2 ** 20, 64 * 2 ** 20, 4 * 2 ** 20, 2 * 2 ** 30)


def test_a_build_that_is_listed_as_too_large_is_refused_before_anything_is_asked(monkeypatch):
    github = serve(monkeypatch, {FILE: b"never asked for"})

    with pytest.raises(Refused) as refused:
        of_build(build(size=170_272_165))

    assert str(refused.value) == ("Nothing was written. fw.bin is 163 MB, and the app takes a "
                                  "download of 64 MB at most.")
    assert github.asked == [] and in_the_store() == []


@pytest.mark.parametrize("size, taken", [(64 * MIB, True), (64 * MIB + 1, False)])
def test_a_file_is_listed_with_64_mb_at_most(monkeypatch, size, taken):
    github = serve(monkeypatch, {FILE: b"shorter than it is listed"})

    with pytest.raises(Refused) as refused:
        of_build(build(size=size))

    assert (github.asked == [FILE]) is taken, "one that is within the limit is asked for"
    assert ("ended early" in str(refused.value)) is taken
    assert ("is 65 MB, and the app takes a download of 64 MB at most" in str(refused.value)) is (
        not taken)


@pytest.mark.parametrize("size, taken", [(256 * MIB, True), (256 * MIB + 1, False)])
def test_an_archive_is_listed_with_256_mb_at_most(monkeypatch, size, taken):
    github = serve(monkeypatch, {ARCHIVE: b"shorter than it is listed"})

    with pytest.raises(Refused) as refused:
        of_build(build(ARCHIVE, "board.zip", zip_member="app.bin", size=size))

    assert (github.asked == [ARCHIVE]) is taken
    assert ("board.zip is 257 MB, and the app takes a download of 256 MB at most"
            in str(refused.value)) is not taken


def test_an_answer_that_declares_too_much_is_refused_before_its_body_is_read(monkeypatch):
    answer = Answer(b"", declares=170_272_165)
    serve(monkeypatch, {FILE: answer})

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == ("Nothing was written. fw.bin is 163 MB, and the app takes a "
                                  "download of 64 MB at most.")
    assert answer.asked_for == [] and answer.closed and in_the_store() == []


@pytest.mark.parametrize("length, taken", [(MIB, True), (MIB + 1, False)])
def test_a_body_is_counted_as_it_comes_whatever_was_said_of_it(monkeypatch, length, taken):
    monkeypatch.setattr(downloads, "MOST_FILE_BYTES", MIB)
    answer = Answer(bytes(length), declares=None, piece=64 * 1024)
    serve(monkeypatch, {FILE: answer})

    if taken:
        assert os.path.getsize(download()) == MIB
    else:
        with pytest.raises(Refused) as refused:
            download()
        assert str(refused.value) == ("Nothing was written. fw.bin is larger than 1 MB, and the "
                                      "app takes a download of 1 MB at most.")
        assert in_the_store() == []
    assert answer.given <= MIB + 1, "no more than one byte over the limit is read"


@pytest.mark.parametrize("length, taken", [(1000, True), (1001, False)])
def test_an_answer_declares_no_more_than_the_limit(monkeypatch, length, taken):
    monkeypatch.setattr(downloads, "MOST_FILE_BYTES", 1000)
    answer = Answer(bytes(length))
    serve(monkeypatch, {FILE: answer})

    if taken:
        assert os.path.getsize(download()) == 1000
    else:
        with pytest.raises(Refused):
            download()
        assert answer.asked_for == [] and in_the_store() == []


def test_a_body_shorter_than_the_release_lists_is_refused(monkeypatch):
    serve(monkeypatch, {FILE: bytes(999)})

    with pytest.raises(Refused) as refused:
        of_build(build(size=1000))

    assert str(refused.value) == ("Nothing was written. The download of fw.bin ended early. "
                                  "Try again.")
    assert in_the_store() == []


def test_a_body_longer_than_the_release_lists_is_refused(monkeypatch):
    answer = Answer(bytes(5000), declares=None)
    serve(monkeypatch, {FILE: answer})

    with pytest.raises(Refused) as refused:
        of_build(build(size=1000))

    assert str(refused.value) == ("Nothing was written. The download of fw.bin is not the file "
                                  "the release lists. It is longer than the release says. Try "
                                  "again.")
    assert answer.given == 1001, "one byte over what is listed is read, and no more"
    assert in_the_store() == []


def test_a_body_as_long_as_the_release_lists_is_kept(monkeypatch):
    serve(monkeypatch, {FILE: bytes(1000)})

    assert os.path.getsize(of_build(build(size=1000))) == 1000


def test_a_body_that_ends_before_its_declared_end_is_refused(monkeypatch):
    serve(monkeypatch, {FILE: Answer(bytes(600), declares=1000)})

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == ("Nothing was written. The download of fw.bin ended early. "
                                  "Try again.")
    assert in_the_store() == []


def test_a_refused_download_leaves_the_file_that_has_its_name_as_it_was(monkeypatch):
    kept("fw.bin", b"OLDER")
    serve(monkeypatch, {FILE: bytes(999)})

    with pytest.raises(Refused):
        of_build(build(size=1000))

    assert in_the_store() == ["fw.bin"] and Path(downloads.folder(), "fw.bin").read_bytes() == (
        b"OLDER")


# -- an archive and its member --------------------------------------------------------------------

def test_an_archive_has_a_limit_of_its_own(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_FILE_BYTES", 100)
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": os.urandom(4000)})})

    assert os.path.getsize(member_of()) == 4000


def test_a_member_is_taken_out_in_pieces(monkeypatch):
    content, asked = os.urandom(300_000), []
    serve(monkeypatch, {ARCHIVE: archive_of({"deep/in/app.bin": content})})
    real_open = zipfile.ZipFile.open

    class Counted:
        def __init__(self, member):
            self.member = member

        def read(self, most=-1):
            asked.append(most)
            return self.member.read(most)

        def __enter__(self):
            return self

        def __exit__(self, *failure):
            self.member.close()

    monkeypatch.setattr(zipfile.ZipFile, "open",
                        lambda self, *how, **more: Counted(real_open(self, *how, **more)))

    path = member_of()

    assert Path(path).read_bytes() == content
    assert os.path.basename(path) == "board_app.bin"
    assert asked and all(0 < most <= 64 * 1024 for most in asked)


@pytest.mark.parametrize("length, taken", [(1000, True), (1001, False)])
def test_a_member_declares_no_more_than_its_limit(monkeypatch, length, taken):
    monkeypatch.setattr(downloads, "MOST_MEMBER_BYTES", 1000)
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": bytes(length)})})

    if taken:
        assert os.path.getsize(member_of()) == 1000
    else:
        with pytest.raises(Refused):
            member_of()
        assert in_the_store() == ["board.zip", "board.zip.meta"], (
            "nothing of the member is left")


def test_a_member_that_declares_too_much_is_refused_with_its_size(monkeypatch):
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": bytes(64 * MIB + 1)})})
    opened = []
    real_open = zipfile.ZipFile.open
    monkeypatch.setattr(zipfile.ZipFile, "open",
                        lambda self, *how, **more: opened.append(how) or real_open(
                            self, *how, **more))

    with pytest.raises(Refused) as refused:
        member_of()

    assert str(refused.value) == ("Nothing was written. board_app.bin is 65 MB, and the app "
                                  "takes a download of 64 MB at most.")
    assert opened == [], "not a byte of it is taken out"


# -- a release's list -----------------------------------------------------------------------------

@pytest.mark.parametrize("declares", [True, False])
@pytest.mark.parametrize("length, taken", [(1000, True), (1001, False)])
def test_a_releases_list_is_read_whole_up_to_its_limit(monkeypatch, declares, length, taken):
    monkeypatch.setattr(downloads, "MOST_JSON_BYTES", 1000)
    body = os.urandom(length)
    answer = Answer(body, piece=300) if declares else Answer(body, declares=None, piece=300)
    serve(monkeypatch, {API: answer})

    if taken:
        assert flash_core._http_get(API) == body
    else:
        with pytest.raises(Refused):
            flash_core._http_get(API)
        assert answer.given <= (0 if declares else 1001)
    assert answer.closed


def test_a_releases_list_that_is_too_large_is_refused_in_words(monkeypatch):
    serve(monkeypatch, {API: Answer(b"", declares=4 * MIB + 1)})

    with pytest.raises(Refused) as refused:
        flash_core._http_get(API)

    assert str(refused.value) == ("Nothing was written. GitHub's answer is 5 MB, and the app "
                                  "takes a download of 4 MB at most.")


def test_a_releases_list_of_4_mb_is_read(monkeypatch):
    body = bytes(4 * MIB)
    serve(monkeypatch, {API: Answer(body, piece=MIB)})

    assert flash_core._http_get(API) == body


# -- all that is kept -----------------------------------------------------------------------------

@pytest.mark.parametrize("length, taken", [(2000, True), (2001, False)])
@pytest.mark.parametrize("listed", [True, False])
def test_a_folder_keeps_no_more_than_its_limit(monkeypatch, length, taken, listed):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("another.bin", bytes(2500))
    kept("0123456789abcdef.part", bytes(500))
    answer = Answer(bytes(length), declares=None)
    github = serve(monkeypatch, {FILE: answer})
    a_build = build(size=length) if listed else build()

    if taken:
        assert os.path.getsize(of_build(a_build)) == 2000
    else:
        with pytest.raises(Refused, match="would go over it"):
            of_build(a_build)
        assert github.asked == ([] if listed else [FILE]) and answer.given <= 2001
        assert in_the_store() == ["0123456789abcdef.part", "another.bin"]


def test_the_file_whose_place_a_download_takes_is_not_counted(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("another.bin", bytes(3000))
    kept("fw.bin", bytes(2000))
    serve(monkeypatch, {FILE: b"N" * 2000})

    assert Path(of_build(build(size=2000))).read_bytes() == b"N" * 2000


@pytest.mark.parametrize("length, taken", [(10, True), (11, False)])
def test_a_download_that_would_go_over_2_gb_is_refused_in_words(monkeypatch, length, taken):
    monkeypatch.setattr(downloads, "_kept_bytes",
                        lambda folder, but: downloads.MOST_KEPT_BYTES - 10)
    serve(monkeypatch, {FILE: bytes(length)})

    if taken:
        assert os.path.getsize(download()) == 10
    else:
        with pytest.raises(Refused) as refused:
            download()
        assert str(refused.value) == (
            "Nothing was written. The app keeps 2 GB of downloads at most, and fw.bin would go "
            "over it. Delete kept downloads to make room.")


@pytest.mark.parametrize("over", [0, 1, 100])
def test_a_folder_that_is_full_takes_no_byte_of_a_body_nothing_was_said_of(monkeypatch, over):
    monkeypatch.setattr(downloads, "_kept_bytes",
                        lambda folder, but: downloads.MOST_KEPT_BYTES + over)
    answer = Answer(bytes(5000), declares=None)
    serve(monkeypatch, {FILE: answer})

    with pytest.raises(Refused, match="would go over it"):
        download()

    assert answer.asked_for == [1], "one byte is asked for, to see that there is a body"
    assert in_the_store() == []


def test_a_folder_that_is_full_still_takes_a_download_of_nothing(monkeypatch):
    monkeypatch.setattr(downloads, "_kept_bytes",
                        lambda folder, but: downloads.MOST_KEPT_BYTES + 100)
    serve(monkeypatch, {FILE: Answer(b"", declares=None)})

    assert os.path.getsize(download()) == 0


# -- what an interrupted download left ------------------------------------------------------------

def test_the_next_download_removes_what_an_interrupted_one_left_an_hour_ago(monkeypatch):
    kept("00112233445566aa.part", age=3700)
    kept("00112233445566bb.part", age=3500)
    kept("notes.part", age=9000)
    kept("00112233445566CC.part", age=9000)
    kept("older.bin", age=9000)
    serve(monkeypatch, {FILE: b"x"})

    download()

    assert in_the_store() == ["00112233445566CC.part", "00112233445566bb.part", "fw.bin",
                              "fw.bin.meta", "notes.part", "older.bin"]


# -- how much has come ----------------------------------------------------------------------------

def a_clock_that_goes_a_second_each_time_it_is_read(monkeypatch):
    seconds = iter(range(10_000))
    monkeypatch.setattr(downloads.time, "monotonic", lambda: float(next(seconds)))


@pytest.mark.parametrize("declares, of", [(True, "of 3 MB"), (False, "so far")])
def test_a_download_says_every_few_seconds_how_much_has_come(monkeypatch, declares, of):
    body = bytes(3 * MIB)
    answer = Answer(body, piece=64 * 1024) if declares else Answer(body, declares=None,
                                                                   piece=64 * 1024)
    serve(monkeypatch, {FILE: answer})
    a_clock_that_goes_a_second_each_time_it_is_read(monkeypatch)
    lines: list = []

    download(lines=lines)

    arriving = [line for line in lines if line.startswith("[arriving]")]
    assert len(arriving) == 16, "48 pieces, a second each, and a line every three seconds"
    assert arriving[0] == f"[arriving] fw.bin: 0 MB {of}"
    assert arriving[-1] == f"[arriving] fw.bin: 3 MB {of}"
    assert f"[arriving] fw.bin: 2 MB {of}" in arriving


def test_what_a_download_says_does_not_move_the_percent_of_the_flash(monkeypatch):
    serve(monkeypatch, {FILE: Answer(bytes(3 * MIB), piece=64 * 1024)})
    a_clock_that_goes_a_second_each_time_it_is_read(monkeypatch)
    progress: list = []

    flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin",
                           flash_engine._percent_adapter(lambda *said: progress.append(said)))

    assert len(progress) == 18 and {percent for percent, _line in progress} == {0}


def test_a_download_that_is_soon_there_says_nothing_in_between(monkeypatch):
    serve(monkeypatch, {FILE: bytes(200_000)})
    lines: list = []

    download(lines=lines)

    assert lines == ["[download] fw.bin", "[download] 200000 bytes -> fw.bin"]


# -- what fails on the way ------------------------------------------------------------------------

class NoRoom:
    """A file that the disk takes *room* bytes of."""

    def __init__(self, real, room: int):
        self.real, self.room = real, room

    def write(self, piece: bytes) -> int:
        if len(piece) > self.room:
            raise OSError(errno.ENOSPC, "No space left on device")
        self.room -= len(piece)
        return self.real.write(piece)

    def flush(self) -> None:
        self.real.flush()

    def close(self) -> None:
        # As a buffered file's close does: what it still holds is written first.
        try:
            self.flush()
        finally:
            self.real.close()

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        self.close()


NOT_KEPT = ("Nothing was written. fw.bin could not be kept on this computer. The system said: "
            "No space left on device.")


def test_a_disk_that_is_full_is_said_with_the_systems_reason_and_no_path(monkeypatch):
    serve(monkeypatch, {FILE: Answer(bytes(10_000), piece=1000)})
    monkeypatch.setattr(downloads, "open", lambda path, how: NoRoom(open(path, how), 2500),
                        raising=False)

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == NOT_KEPT
    assert in_the_store() == []


def test_a_file_that_cannot_be_made_is_said_the_same_way(monkeypatch):
    serve(monkeypatch, {FILE: b"x"})

    def no_file(path, how):
        raise OSError(errno.ENOSPC, "No space left on device", path)

    monkeypatch.setattr(downloads, "open", no_file, raising=False)

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == NOT_KEPT
    assert in_the_store() == []


def test_a_file_that_cannot_be_given_its_name_is_said_the_same_way(monkeypatch):
    serve(monkeypatch, {FILE: b"x"})

    def no_name(arriving, path):
        raise OSError(errno.ENOSPC, "No space left on device", arriving, None, path)

    monkeypatch.setattr(downloads.os, "replace", no_name)

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == NOT_KEPT
    assert in_the_store() == []


def test_a_connection_that_breaks_goes_on_as_what_it_is_and_leaves_nothing(monkeypatch):
    class Breaks(Answer):
        def read(self, most: int = -1) -> bytes:
            if self.given:
                raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")
            return super().read(most)

    serve(monkeypatch, {FILE: Breaks(bytes(10_000), piece=1000)})

    with pytest.raises(ConnectionResetError) as broke:
        download()

    assert not isinstance(broke.value, Refused) and in_the_store() == []


def test_an_address_that_has_no_file_goes_on_as_what_it_is(monkeypatch):
    serve(monkeypatch, {})

    with pytest.raises(urllib.error.HTTPError):
        download()

    assert in_the_store() == []


# -- what a build says goes along with its address ------------------------------------------------

def test_of_a_plain_address_nothing_is_said():
    assert downloads.said_at(FILE) == downloads.Said()
    assert downloads.Said().size is None


def test_an_address_of_a_build_is_the_address_and_says_what_the_build_says():
    address = downloads.Address.of(build(size=1234))

    assert address == FILE and isinstance(address, str)
    assert downloads.said_at(address).size == 1234
    assert downloads.said_at(downloads.Address.of(build())).size is None


# -- what an interrupted download left, and what a folder has --------------------------------------

def test_a_name_that_only_holds_the_name_of_an_arriving_download_is_no_leftover(monkeypatch):
    names = ["00112233445566aa.bin", "00112233445566aa.part.old", "x00112233445566aa.part",
             "00112233445566aa.meta", "00112233445566aa"]
    for name in names:
        kept(name, age=9000)
    serve(monkeypatch, {FILE: b"x"})

    download()

    assert in_the_store() == sorted([*names, "fw.bin", "fw.bin.meta"])


@pytest.mark.parametrize("age, removed", [(3599.5, False), (3600.5, True)])
def test_what_an_interrupted_download_left_is_kept_for_an_hour(monkeypatch, age, removed):
    kept("00112233445566aa.part", age=age)
    serve(monkeypatch, {FILE: b"x"})

    download()

    assert ("00112233445566aa.part" not in in_the_store()) is removed


def test_what_is_an_hour_old_to_the_second_is_not_yet_removed(monkeypatch):
    now = float(int(time.time()))
    path = kept("00112233445566aa.part")
    os.utime(path, (now - 3600, now - 3600))
    clock = type("Clock", (), {"time": staticmethod(lambda: now),
                               "monotonic": staticmethod(time.monotonic),
                               "strftime": staticmethod(time.strftime)})
    monkeypatch.setattr(downloads, "time", clock)
    serve(monkeypatch, {FILE: b"x"})

    download()

    assert "00112233445566aa.part" in in_the_store()


def test_a_leftover_that_cannot_be_removed_does_not_end_the_next_download(monkeypatch):
    kept("00112233445566aa.part", age=9000)
    remove = os.remove

    def held(path):
        if os.path.basename(path) == "00112233445566aa.part":
            raise PermissionError(errno.EACCES, "Access is denied")
        remove(path)

    monkeypatch.setattr(downloads.os, "remove", held)
    serve(monkeypatch, {FILE: b"x"})

    download()

    assert in_the_store() == ["00112233445566aa.part", "fw.bin", "fw.bin.meta"]


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_a_folder_has_the_files_under_it_and_nothing_that_cannot_be_read(
        monkeypatch, tmp_path, error):
    for name, size in [("a.bin", 100), ("gone.bin", 7), ("fw.bin", 50),
                       ("a folder/b.bin", 200), ("a folder/fw.bin", 400)]:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(bytes(size))
    getsize = os.path.getsize

    def unreadable(path):
        if os.path.basename(path) == "gone.bin":
            raise error(errno.ENOENT, "it went away")
        return getsize(path)

    monkeypatch.setattr(downloads.os.path, "getsize", unreadable)

    assert downloads._kept_bytes(str(tmp_path), (str(tmp_path / "fw.bin"),)) == 700
    assert downloads._kept_bytes(str(tmp_path), (str(tmp_path / "fw.bin"),
                                                 str(tmp_path / "a folder" / "b.bin"))) == 500


def test_what_the_store_holds_is_its_files_and_not_its_folders(tmp_path):
    """A folder has a size of its own where the system gives one: on Linux always, on NTFS once
    its index has grown. It is no download, and is not counted."""
    bundle = tmp_path / "rtl8720_bundle"
    bundle.mkdir()
    for number in range(400):
        (bundle / (f"{number:03d}-" + "a-long-name-of-a-file-" * 3 + ".bin")).write_bytes(
            bytes(number % 7))
    (tmp_path / "fw.bin").write_bytes(bytes(1000))
    files = sum(path.stat().st_size for path in tmp_path.rglob("*") if path.is_file())

    assert downloads._kept_bytes(str(tmp_path), ()) == files


# -- how a body is held to a length ---------------------------------------------------------------

@pytest.mark.parametrize("length", ["²", "٣"])
def test_a_length_that_is_not_in_the_digits_of_ascii_declares_none(monkeypatch, length):
    answer = Answer(bytes(5000), declares=None)
    answer.headers["Content-Length"] = length
    serve(monkeypatch, {FILE: answer})

    assert os.path.getsize(download()) == 5000


def test_a_body_that_is_over_the_limit_of_a_download_and_of_its_folder_is_too_large(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_FILE_BYTES", 1000)
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 1000)
    serve(monkeypatch, {FILE: Answer(bytes(1001), declares=None)})

    with pytest.raises(Refused) as refused:
        download()

    assert "is larger than" in str(refused.value)
    assert "would go over it" not in str(refused.value)


def test_a_download_says_how_much_is_to_come_in_megabytes_rounded_up(monkeypatch):
    serve(monkeypatch, {FILE: Answer(bytes(3 * MIB + 1), piece=64 * 1024)})
    a_clock_that_goes_a_second_each_time_it_is_read(monkeypatch)
    lines: list = []

    download(lines=lines)

    arriving = [line for line in lines if line.startswith("[arriving]")]
    assert arriving and all(line.endswith("of 4 MB") for line in arriving)


def test_a_member_that_is_taken_out_says_how_much_has_come(monkeypatch):
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": bytes(3 * MIB)})})
    a_clock_that_goes_a_second_each_time_it_is_read(monkeypatch)
    lines: list = []

    member_of(lines=lines)

    arriving = [line for line in lines if line.startswith("[arriving] board_app.bin")]
    assert len(arriving) == 16 and arriving[-1] == "[arriving] board_app.bin: 3 MB of 3 MB"


# -- the names a download arrives under, and what a stop leaves -----------------------------------

def test_downloads_that_arrive_together_arrive_under_names_of_their_own(monkeypatch):
    import threading

    other = FILE.replace("fw.bin", "other.bin")
    halfway, go = threading.Event(), threading.Event()

    class Waits(Answer):
        def read(self, most: int = -1) -> bytes:
            piece = super().read(most)
            if piece and self.given == len(piece):
                halfway.set()
                go.wait(10)
            return piece

    serve(monkeypatch, {FILE: Waits(b"A" * 20_000, piece=1000), other: b"B" * 5000})
    made: dict = {}
    first = threading.Thread(target=lambda: made.update(first=download()))
    first.start()
    try:
        assert halfway.wait(10)
        second = download(other, "other.bin")
    finally:
        go.set()
        first.join(10)

    assert Path(made["first"]).read_bytes() == b"A" * 20_000
    assert Path(second).read_bytes() == b"B" * 5000


def test_nothing_is_made_before_an_answer_comes(monkeypatch):
    github = serve(monkeypatch, {FILE: b"x"})
    seen: list = []
    opens = github.open

    def looks(request, timeout=None):
        seen.append(in_the_store())
        return opens(request, timeout)

    monkeypatch.setattr(github, "open", looks)

    download()

    assert seen == [[]]


def test_a_download_that_is_stopped_leaves_nothing(monkeypatch):
    class Stopped(Answer):
        def read(self, most: int = -1) -> bytes:
            if self.given:
                raise KeyboardInterrupt
            return super().read(most)

    serve(monkeypatch, {FILE: Stopped(bytes(10_000), piece=1000)})

    with pytest.raises(KeyboardInterrupt):
        download()

    assert in_the_store() == []


def test_a_body_that_ends_in_an_error_of_no_system_leaves_nothing(monkeypatch):
    import http.client

    class Cut(Answer):
        def read(self, most: int = -1) -> bytes:
            if self.given:
                raise http.client.IncompleteRead(b"x")
            return super().read(most)

    serve(monkeypatch, {FILE: Cut(bytes(10_000), piece=1000)})

    with pytest.raises(http.client.IncompleteRead):
        download()

    assert in_the_store() == []


# -- what a build says goes along with its address, and the name of its archive -------------------

def test_a_build_that_has_no_address_is_an_address_of_nothing():
    assert downloads.Address.of({"name": "fw.bin", "url": None}) == ""


def test_an_archive_is_kept_under_the_name_of_the_archive_and_not_of_the_build(monkeypatch):
    serve(monkeypatch, {ARCHIVE: archive_of({"app.bin": b"APP"})})

    of_build(build(ARCHIVE, "esp32-board.bin", zip_name="board.zip", zip_member="app.bin"))

    assert in_the_store() == ["board.zip", "board.zip.meta", "board_app.bin", "board_app.bin.meta"]


def test_a_disk_that_fails_when_the_last_of_a_file_is_written_is_said_the_same_way(monkeypatch):
    class FailsToFlush(NoRoom):
        def flush(self) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

    serve(monkeypatch, {FILE: Answer(bytes(10_000), piece=1000)})
    monkeypatch.setattr(downloads, "open", lambda path, how: FailsToFlush(open(path, how), 10 ** 9),
                        raising=False)

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == NOT_KEPT
    assert in_the_store() == []


# -- a disk that is full when the file is closed ---------------------------------------------------

class FullWhenClosed:
    """A file on a disk that fills up. Its close writes what it still holds, as a buffered file
    does, and is refused. Its writes are refused too when *writes* is False."""

    def __init__(self, real, writes: bool):
        self.real, self.writes = real, writes

    def write(self, piece: bytes) -> int:
        if not self.writes:
            raise OSError(errno.ENOSPC, "No space left on device")
        return self.real.write(piece)

    def flush(self) -> None:
        self.real.flush()

    def close(self) -> None:
        self.real.close()
        raise OSError(errno.ENOSPC, "No space left on device")

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        self.close()


@pytest.mark.parametrize("writes, listed, words", [
    (False, None, NOT_KEPT),
    (True, None, NOT_KEPT),
    (True, 20_000, "Nothing was written. The download of fw.bin ended early. Try again."),
])
def test_a_refusal_is_not_replaced_by_what_the_close_of_the_file_raises(
        monkeypatch, writes, listed, words):
    serve(monkeypatch, {FILE: Answer(bytes(10_000), piece=1000)})
    monkeypatch.setattr(downloads, "open",
                        lambda path, how: FullWhenClosed(open(path, how), writes), raising=False)

    with pytest.raises(Refused) as refused:
        of_build(build(size=listed))

    assert str(refused.value) == words
    assert in_the_store() == [], "the half file is removed"


# -- what an interrupted download left takes no room ----------------------------------------------

@pytest.mark.parametrize("listed", [True, False])
def test_what_an_interrupted_download_left_is_removed_before_the_room_is_counted(
        monkeypatch, listed):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("00112233445566aa.part", bytes(4000), age=7200)
    github = serve(monkeypatch, {FILE: Answer(bytes(3000), declares=None)})

    path = of_build(build(size=3000) if listed else build())

    assert os.path.getsize(path) == 3000 and github.asked == [FILE]
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


# -- a download of nothing ------------------------------------------------------------------------

@pytest.mark.parametrize("over", [0, 1, 100])
@pytest.mark.parametrize("listed", [True, False])
def test_a_folder_that_is_full_takes_a_download_of_nothing_whatever_is_said_of_it(
        monkeypatch, over, listed):
    monkeypatch.setattr(downloads, "_kept_bytes",
                        lambda folder, but: downloads.MOST_KEPT_BYTES + over)
    serve(monkeypatch, {FILE: Answer(b"", declares=None)})

    path = of_build(build(size=0) if listed else build())

    assert os.path.getsize(path) == 0 and downloads.record_of(path).size == 0


# -- the room, held again when a file is placed ---------------------------------------------------

class KeptMeanwhile(Answer):
    """An answer during which another download is kept in the same folder: *meanwhile* bytes
    under *name*, put there while the first piece is read."""

    def __init__(self, body: bytes, name: str, meanwhile: int, **how):
        super().__init__(body, **how)
        self.name, self.meanwhile = name, meanwhile

    def read(self, most: int = -1) -> bytes:
        if not self.given:
            kept(self.name, bytes(self.meanwhile))
        return super().read(most)


@pytest.mark.parametrize("meanwhile, taken", [(2000, True), (2001, False)])
@pytest.mark.parametrize("listed", [True, False])
def test_the_room_is_held_again_just_before_a_file_gets_its_name(
        monkeypatch, meanwhile, taken, listed):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    serve(monkeypatch, {FILE: KeptMeanwhile(bytes(3000), "other.bin", meanwhile, piece=1000)})
    a_build = build(size=3000) if listed else build()

    if taken:
        assert os.path.getsize(of_build(a_build)) == 3000
    else:
        with pytest.raises(Refused, match="and fw.bin would go over it. Delete kept downloads"):
            of_build(a_build)
        assert in_the_store() == ["other.bin"], "nothing of the download is left"


def test_a_download_still_arriving_beside_one_is_counted_when_it_is_placed(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    serve(monkeypatch, {FILE: KeptMeanwhile(bytes(3000), "fedcba9876543210.part", 2500)})

    with pytest.raises(Refused, match="would go over it"):
        download()

    assert in_the_store() == ["fedcba9876543210.part"]


def test_the_file_whose_place_a_download_takes_is_not_counted_when_it_is_placed(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("fw.bin", bytes(4000))
    serve(monkeypatch, {FILE: KeptMeanwhile(bytes(3000), "other.bin", 2000)})

    assert Path(download()).read_bytes() == bytes(3000)


# -- whatever a file is called --------------------------------------------------------------------

def test_no_line_of_a_download_moves_the_percent_of_the_flash_whatever_the_file_is_called(
        monkeypatch):
    named = FILE.replace("fw.bin", "fw-50%.bin")
    archive = ARCHIVE.replace("board.zip", "board 7 %.zip")
    serve(monkeypatch, {named: Answer(bytes(3 * MIB), piece=64 * 1024),
                        archive: archive_of({"app-90.5%.bin": bytes(3 * MIB)})})
    a_clock_that_goes_a_second_each_time_it_is_read(monkeypatch)
    progress: list = []
    on_line = flash_engine._percent_adapter(lambda *said: progress.append(said))

    for _twice in range(2):
        flash_core.download_to(named, flash_core.cache_dir(), "fw-50%.bin", on_line)
        flash_core.download_and_extract(archive, flash_core.cache_dir(), "board 7 %.zip",
                                        "app-90.5%.bin", on_line)

    lines = [line for _percent, line in progress]
    assert any(line.startswith("[arriving] fw-50") for line in lines)
    assert any(line.startswith("[cache] reusing board 7") for line in lines)
    assert {percent for percent, _line in progress} == {0}, lines


# -- all that is kept, in every folder of the store -----------------------------------------------

def in_a_bundle(name: str, content: bytes = b"x", age: float = 0.0) -> str:
    bundle = os.path.join(downloads.folder(), "rtl8720_bundle")
    os.makedirs(bundle, exist_ok=True)
    path = os.path.join(bundle, name)
    Path(path).write_bytes(content)
    then = time.time() - age
    os.utime(path, (then, then))
    return path


@pytest.mark.parametrize("bundled, taken", [(2000, True), (2001, False)])
def test_the_limit_for_all_that_is_kept_counts_the_folders_of_the_store(
        monkeypatch, bundled, taken):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    in_a_bundle("km0_boot_all.bin", bytes(bundled))
    serve(monkeypatch, {FILE: bytes(3000)})

    if taken:
        assert os.path.getsize(download()) == 3000
    else:
        with pytest.raises(Refused, match="would go over it"):
            download()
        assert in_the_store() == ["rtl8720_bundle"]


def test_a_download_into_a_folder_of_the_store_counts_all_the_store_keeps(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("another.bin", bytes(3000))
    bundle = os.path.dirname(in_a_bundle("other.bin", bytes(10)))
    serve(monkeypatch, {FILE: bytes(2000)})

    with pytest.raises(Refused, match="would go over it"):
        flash_core.download_to(FILE, bundle, "km0_boot_all.bin", lambda line: None)

    assert sorted(os.listdir(bundle)) == ["other.bin"]


def test_what_an_interrupted_download_left_in_a_folder_of_the_store_takes_no_room(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    left = in_a_bundle("00112233445566aa.part", bytes(4000), age=7200)
    serve(monkeypatch, {FILE: bytes(3000)})

    assert os.path.getsize(download()) == 3000 and not os.path.exists(left)


def test_the_file_whose_place_a_download_takes_is_left_out_by_its_folder(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    in_a_bundle("fw.bin", bytes(3001))
    kept("fw.bin", bytes(3000))
    serve(monkeypatch, {FILE: bytes(2000)})

    with pytest.raises(Refused, match="would go over it"):
        download()


@pytest.mark.skipif(os.name != "nt", reason="a path is written in other ways on Windows")
def test_the_file_whose_place_a_download_takes_is_left_out_however_its_folder_is_written(
        monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("fw.bin", bytes(4000))
    serve(monkeypatch, {FILE: bytes(3000)})
    written_otherwise = downloads.folder().replace(os.sep, "/").upper()

    path = flash_core.download_to(FILE, written_otherwise, "fw.bin", lambda line: None)

    assert os.path.getsize(path) == 3000


def test_an_answer_that_declares_more_than_the_room_left_is_refused_before_its_body_is_read(
        monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    kept("another.bin", bytes(3000))
    answer = Answer(bytes(2001))
    serve(monkeypatch, {FILE: answer})

    with pytest.raises(Refused, match="would go over it"):
        download()

    assert answer.asked_for == [] and in_the_store() == ["another.bin"]


def test_a_download_into_a_folder_of_the_store_removes_what_was_left_in_the_store(monkeypatch):
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 5000)
    left = kept("00112233445566aa.part", bytes(4000), age=7200)
    bundle = os.path.dirname(in_a_bundle("other.bin", bytes(10)))
    serve(monkeypatch, {FILE: bytes(2000)})

    flash_core.download_to(FILE, bundle, "km0_boot_all.bin", lambda line: None)

    assert not os.path.exists(left)


def test_a_percent_sign_in_the_name_of_a_download_is_said_as_the_wide_one(monkeypatch):
    named = FILE.replace("fw.bin", "fw-50%.bin")
    serve(monkeypatch, {named: b"x"})
    lines: list = []

    flash_core.download_to(named, flash_core.cache_dir(), "fw-50%.bin", lines.append)

    assert lines == ["[download] fw-50％.bin", "[download] 1 bytes -> fw-50％.bin"]
