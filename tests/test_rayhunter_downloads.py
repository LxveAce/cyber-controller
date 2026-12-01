"""What RayHunter's install fetches, and how: its release asked for as a flash asks for a
firmware's, its archive kept in the app's store of downloads as it arrives and held to the
release's digest and to its checksum, and the archive held while it is unpacked.

GitHub is stood in for (``tests/github_stand_in.py``), for the core's requests and for the
backend's own, and so is the clock of the release lookup. The archive is a zip the test builds
and the installer is stood in for. No device, no network, no tool.
"""
from __future__ import annotations

import datetime
import hashlib
import http.client
import io
import json
import os
import shutil
import threading
import types
import urllib.error
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, releases
from src.core.backends import adb_backend
from tests.github_stand_in import ITS_OWN, Answer, GitHub, asset, refusal_sent_at

REPO = "EFForg/rayhunter"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
TAG = "v0.13.0"
ARCHIVE = f"rayhunter-{TAG}-windows-x86_64.zip"
SHA256_FILE = ARCHIVE + ".sha256"
NOW = 1_794_969_000.0


def address_of(name: str) -> str:
    return f"https://github.com/{REPO}/releases/download/{TAG}/{name}"


def an_archive() -> bytes:
    """A release archive with an installer in it, as RayHunter's zips hold one."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr(f"rayhunter-{TAG}-windows-x86_64/installer.exe", b"MZ an installer")
    return held.getvalue()


def sha256_file_of(body: bytes) -> bytes:
    """A ``.sha256`` file as ``sha256sum`` writes one, and as the release serves it."""
    return f"{hashlib.sha256(body).hexdigest()}  {ARCHIVE}\n".encode()


def release(body: bytes, *, sha256_file: bool = True, **listed) -> bytes:
    """GitHub's answer for the latest release: the Windows archive of *body*, as GitHub lists
    it with its size and digest unless *listed* says another, and its ``.sha256`` file."""
    assets = [asset(ARCHIVE, body, repo=REPO, tag=TAG, **listed)]
    if sha256_file:
        assets.append(asset(SHA256_FILE, sha256_file_of(body), repo=REPO, tag=TAG))
    return json.dumps({"tag_name": TAG, "assets": assets}).encode()


def clock_at(when: float) -> str:
    return datetime.datetime.fromtimestamp(when).strftime("%H:%M")


@pytest.fixture(autouse=True)
def empty_stores_and_no_limit(monkeypatch):
    for store in (downloads.folder(), releases._STORE.folder()):
        folder = Path(store).resolve()
        assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
        shutil.rmtree(folder)
    monkeypatch.setattr(releases, "_held_until", 0.0)
    monkeypatch.setattr(releases, "_held_named", None)
    monkeypatch.setattr(releases, "time", types.SimpleNamespace(time=lambda: NOW))
    monkeypatch.delenv("CC_RAYHUNTER_SHA256", raising=False)


@pytest.fixture(autouse=True)
def every_hold_let_go(monkeypatch):
    """No hold of a download is known at a test's start, and every hold the test took is let go
    at its end: an install that kept one would make the next download of the archive wait for
    good."""
    monkeypatch.setattr(flash_core, "_cache_path_locks", {})
    yield
    held = [path for path, hold in flash_core._cache_path_locks.items()
            if not hold.acquire(blocking=False)]
    for path, hold in flash_core._cache_path_locks.items():
        if path not in held:
            hold.release()
    assert held == [], "a hold is still taken"
    assert not adb_backend._INSTALL_HOLD.locked(), "the hold of an install is still taken"


class NoWaiting:
    """The hold of a download, as ``flash_core._path_lock`` gives it, except that a wait for it
    while another has it fails the test at once, where the install would wait for good."""

    def __init__(self, hold):
        self.hold = hold

    def acquire(self, blocking=True, timeout=-1):
        if blocking and self.hold.locked():
            pytest.fail("an install waited for a hold that another has")
        return self.hold.acquire(blocking, timeout)

    def release(self):
        self.hold.release()

    def locked(self):
        return self.hold.locked()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_failure):
        self.release()


@pytest.fixture(autouse=True)
def no_wait_for_a_hold(monkeypatch):
    path_lock = flash_core._path_lock
    monkeypatch.setattr(flash_core, "_path_lock", lambda path: NoWaiting(path_lock(path)))
    monkeypatch.setattr(adb_backend, "_INSTALL_HOLD", NoWaiting(adb_backend._INSTALL_HOLD))


class Orbic:
    """The Orbic card's install on a Windows computer, into a tools folder of the test's own,
    with GitHub and the installer stood in for."""

    def __init__(self, monkeypatch, tmp_path, files):
        self.github = GitHub(files)
        monkeypatch.setattr(flash_core, "_OPENER", self.github)
        monkeypatch.setattr(adb_backend, "_OPENER", self.github)
        monkeypatch.setattr(adb_backend.platform, "system", lambda: "Windows")
        monkeypatch.setattr(adb_backend.platform, "machine", lambda: "AMD64")
        monkeypatch.setenv("CC_TOOLS_DIR", str(tmp_path / "tools"))
        self.tools = tmp_path / "tools" / "rayhunter"
        self.said: list[str] = []
        self.ran: list[list[str]] = []

    def run(self, argv, on_line) -> int:
        self.ran.append(list(argv))
        return 0

    def install(self) -> int:
        return adb_backend.install_orbic_network("a password", self.said.append, runner=self.run)


# -- the release ---------------------------------------------------------------------------------

def test_rayhunter_s_release_is_asked_for_as_a_flash_asks_and_its_answer_is_kept(
        monkeypatch, tmp_path):
    body = release(an_archive())
    orbic = Orbic(monkeypatch, tmp_path, {API: body})

    tag, assets = adb_backend._github_latest(REPO)

    assert (tag, assets) == (TAG, json.loads(body)["assets"])
    assert orbic.github.asked == [API]
    assert releases._kept(API, NOW) == releases.Answer(API, TAG, assets, NOW)


#: Each way GitHub gives no release, and what the Orbic card is told of it.
NO_RELEASE = {
    "a limit": (refusal_sent_at(NOW, 429, Retry_After=600),
                f"GitHub takes no more requests from this computer until {clock_at(NOW + 600)}. "
                "Without a GitHub token it allows 60 an hour."),
    "no network": (urllib.error.URLError("no route to the host"),
                   "GitHub could not be reached. The system said: no route to the host. Check "
                   "the connection and flash again."),
    "a server error": (urllib.error.HTTPError(API, 503, "unavailable", None, None),
                       "GitHub could not answer just now (HTTP 503). Try again later."),
    "no release": (urllib.error.HTTPError(API, 404, "Not Found", None, None),
                   "GitHub has no release of RayHunter at its address. The repository may be "
                   "private, or the release gone."),
    "an answer over the limit": (
        release(an_archive()) + b" " * (downloads.MOST_JSON_BYTES + 1 - len(release(an_archive()))),
        "GitHub's answer is 5 MB, and the app takes a download of 4 MB at most."),
}


@pytest.mark.parametrize("why", sorted(NO_RELEASE))
def test_why_github_gave_no_release_reaches_the_orbic_card_and_nothing_is_fetched(
        monkeypatch, tmp_path, why):
    failure, words = NO_RELEASE[why]
    orbic = Orbic(monkeypatch, tmp_path, {API: release(an_archive())})
    adb_backend._github_latest(REPO)
    orbic.github.files[API] = failure

    assert orbic.install() == 1

    assert orbic.said[-1] == f"[error] could not get the rayhunter installer: {words}"
    assert orbic.github.asked == [API, API], "the answer kept before stands in for nothing"
    assert orbic.ran == [] and os.listdir(orbic.tools) == []
    assert os.listdir(downloads.folder()) == []


# -- the archive ---------------------------------------------------------------------------------

#: Where the older folder of RayHunter's downloads would be, in the suite's throwaway home.
OLD_FOLDER = os.path.join(os.path.expanduser("~"), ".cyber-controller", "rayhunter-downloads")


@pytest.fixture(autouse=True)
def no_old_folder():
    assert Path(conftest.TEST_HOME).resolve() in Path(OLD_FOLDER).resolve().parents
    shutil.rmtree(OLD_FOLDER, ignore_errors=True)


class AsItArrives(Answer):
    """An answer that is read in pieces only: a read of all there is fails the test."""

    def read(self, most: int = -1) -> bytes:
        if most is None or most < 0:
            pytest.fail("a file of the release was read whole")
        return super().read(most)


class Endless(Answer):
    """An answer that declares no length and never ends."""

    def __init__(self):
        super().__init__(b"", declares=None)

    def read(self, most: int = -1) -> bytes:
        if most is None or most < 0:
            pytest.fail("an endless answer was read whole")
        self.given += most
        return b"\0" * most


def a_release_of(body: bytes, *, sha256_file: bytes | None = None, archive=None, **listed):
    """What GitHub serves for a release of the archive *body*: the list, the archive (*archive*
    where a test gives another answer), and its ``.sha256`` file (*sha256_file* where a test
    gives another, and none where it gives ``b""``)."""
    files = {API: release(body, sha256_file=sha256_file != b"", **listed),
             address_of(ARCHIVE): AsItArrives(body) if archive is None else archive}
    if sha256_file != b"":
        files[address_of(SHA256_FILE)] = AsItArrives(sha256_file or sha256_file_of(body))
    return files


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


def test_the_archive_arrives_into_the_store_of_downloads_with_its_record(monkeypatch, tmp_path):
    body = an_archive()
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(body))

    assert orbic.install() == 0

    assert in_the_store() == [ARCHIVE, ARCHIVE + ".meta"]
    record = downloads.record_of(os.path.join(downloads.folder(), ARCHIVE))
    listed = json.loads(release(body))["assets"][0]
    assert record._replace(fetched="") == downloads.Record(
        address_of(ARCHIVE), hashlib.sha256(body).hexdigest(), len(body), "",
        digest=listed["digest"], updated_at=listed["updated_at"], release=TAG)
    assert [name for name, _record in downloads.kept()] == [ARCHIVE]
    assert not os.path.exists(OLD_FOLDER)
    installer = orbic.tools / TAG / f"rayhunter-{TAG}-windows-x86_64" / "installer.exe"
    assert orbic.ran == [[str(installer), "orbic", "--admin-ip", "192.168.1.1",
                          "--admin-username", "admin", "--admin-password", "a password"]]
    assert orbic.github.asked == [API, address_of(SHA256_FILE), address_of(ARCHIVE)]


def test_the_update_check_says_the_archive_is_kept_and_of_no_firmware_it_knows(
        monkeypatch, tmp_path, capsys):
    from src.core import firmware_vault

    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive()))
    assert orbic.install() == 0
    capsys.readouterr()

    assert firmware_vault.check_updates_cli() == 0

    assert capsys.readouterr().out.splitlines() == [
        f"[firmware] {ARCHIVE} is kept, and the firmware it is of is not known."]


def test_the_older_install_keeps_the_archive_in_the_store_and_unpacks_it_where_it_did(
        monkeypatch, tmp_path):
    body = an_archive()
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(body))
    started = []
    monkeypatch.setattr(adb_backend, "_run_adb",
                        lambda argv, on_line, timeout=120: started.append(argv) or (0, ""))

    assert adb_backend.install_rayhunter(orbic.said.append) == 0

    assert in_the_store() == [ARCHIVE, ARCHIVE + ".meta"]
    assert os.listdir(OLD_FOLDER) == [f"rayhunter-{TAG}"]
    assert started == [[os.path.join(OLD_FOLDER, f"rayhunter-{TAG}",
                                     f"rayhunter-{TAG}-windows-x86_64", "installer.exe"),
                        "orbic"]]


@pytest.mark.parametrize("install", ["the network install", "the older install"])
def test_the_archive_is_held_to_its_checksum_once_as_it_arrives(monkeypatch, tmp_path, install):
    body = an_archive()
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(body))
    monkeypatch.setattr(adb_backend, "_run_adb", lambda argv, on_line, timeout=120: (0, ""))
    kept, opened, open_ = os.path.join(downloads.folder(), ARCHIVE), [], io.open

    def noting(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.path.abspath(file) == kept:
            opened.append(mode)
        return open_(file, mode, *args, **kwargs)

    monkeypatch.setattr(io, "open", noting)
    monkeypatch.setattr("builtins.open", noting)

    if install == "the network install":
        assert orbic.install() == 0
        held = "[rayhunter] SHA-256 verified"
    else:
        assert adb_backend.install_rayhunter(orbic.said.append) == 0
        held = "[rayhunter] sha256 OK"

    assert opened == ["rb"], "the kept archive is opened once, to be unpacked, and not read back"
    at = orbic.said.index(f"[download] {ARCHIVE}")
    assert orbic.said[at:at + 4] == [f"[download] {ARCHIVE}",
                                     f"[download] {len(body)} bytes -> {ARCHIVE}", held,
                                     f"[extract] {ARCHIVE}"]


class Noting(GitHub):
    """GitHub, noting how each request was made: its address, its user agent and how long it
    may wait."""

    def __init__(self, files):
        super().__init__(files)
        self.made: list = []

    def open(self, request, timeout=None):
        self.made.append((request.full_url, request.get_header("User-agent"), timeout))
        return super().open(request, timeout)


def test_the_backend_asks_for_the_files_of_the_release_as_it_did(monkeypatch, tmp_path):
    files = a_release_of(an_archive())
    orbic = Orbic(monkeypatch, tmp_path, files)
    noting = Noting(files)
    monkeypatch.setattr(adb_backend, "_OPENER", noting)

    assert orbic.install() == 0

    assert noting.made == [(address_of(SHA256_FILE), "universal-flasher", 60),
                           (address_of(ARCHIVE), "universal-flasher", 60)]


def test_the_lines_name_the_archive_as_a_download_does_and_the_bytes_that_came(
        monkeypatch, tmp_path):
    body, name = an_archive(), f"rayhunter-{TAG}-100%-windows-x86_64.zip"
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", hashlib.sha256(body).hexdigest())
    listed = json.dumps({"tag_name": TAG, "assets": [
        asset(name, body, repo=REPO, tag=TAG, size=None)]}).encode()
    orbic = Orbic(monkeypatch, tmp_path, {API: listed, address_of(name): body})

    assert orbic.install() == 0

    shown = f"rayhunter-{TAG}-100％-windows-x86_64.zip"
    at = orbic.said.index(f"[download] {shown}")
    assert orbic.said[at:at + 2] == [f"[download] {shown}",
                                     f"[download] {len(body)} bytes -> {shown}"]


def test_the_card_s_log_says_how_much_of_the_archive_has_come_while_it_comes(
        monkeypatch, tmp_path):
    monkeypatch.setattr(downloads, "_SAY_EVERY_SECONDS", 0)
    body = an_archive()
    files = a_release_of(body)
    files[address_of(ARCHIVE)] = AsItArrives(body, piece=50)
    orbic = Orbic(monkeypatch, tmp_path, files)

    assert orbic.install() == 0

    at = orbic.said.index(f"[download] {ARCHIVE}") + 1
    pieces = -(-len(body) // 50)
    assert orbic.said[at:at + pieces + 1] == [f"[arriving] {ARCHIVE}: 0 MB of 1 MB"] * pieces + [
        f"[download] {len(body)} bytes -> {ARCHIVE}"]


def refused(words: str) -> str:
    return f"[error] could not get the rayhunter installer: Nothing was written. {words}"


NOT_THE_FILE = refused(f"The download of {ARCHIVE} is not the file the release lists. Its "
                       "SHA-256 differs. Try again.")


def nothing_was_installed(orbic) -> None:
    assert in_the_store() == []
    assert orbic.ran == [] and os.listdir(orbic.tools) == []
    assert not os.path.exists(OLD_FOLDER)


@pytest.mark.parametrize("which", ["the release's digest", "the .sha256 file", "the pin"])
def test_an_archive_that_does_not_match_is_refused_as_it_arrives_and_nothing_is_kept(
        monkeypatch, tmp_path, which):
    body, another = an_archive(), b"another archive"
    if which == "the release's digest":
        files = a_release_of(body, digest="sha256:" + hashlib.sha256(another).hexdigest())
    elif which == "the .sha256 file":
        files = a_release_of(body, sha256_file=sha256_file_of(another))
    else:
        files = a_release_of(body, sha256_file=b"")
        monkeypatch.setenv("CC_RAYHUNTER_SHA256", hashlib.sha256(another).hexdigest())
    orbic = Orbic(monkeypatch, tmp_path, files)

    assert orbic.install() == 1

    assert orbic.said[-1] == NOT_THE_FILE
    nothing_was_installed(orbic)


def test_an_endless_archive_is_refused_at_the_limit_and_nothing_is_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(downloads, "MOST_ARCHIVE_BYTES", downloads.MIB)
    endless = Endless()
    orbic = Orbic(monkeypatch, tmp_path,
                  a_release_of(an_archive(), archive=endless, size=None, digest=None))

    assert orbic.install() == 1

    assert orbic.said[-1] == refused(f"{ARCHIVE} is larger than 1 MB, and the app takes a "
                                     "download of 1 MB at most.")
    assert endless.given <= downloads.MIB + 1
    nothing_was_installed(orbic)


def test_an_archive_listed_over_the_limit_is_refused_before_it_is_asked_for(
        monkeypatch, tmp_path):
    orbic = Orbic(monkeypatch, tmp_path,
                  a_release_of(an_archive(), size=downloads.MOST_ARCHIVE_BYTES + 1))

    assert orbic.install() == 1

    assert orbic.said[-1] == refused(f"{ARCHIVE} is 257 MB, and the app takes a download of "
                                     "256 MB at most.")
    assert address_of(ARCHIVE) not in orbic.github.asked
    nothing_was_installed(orbic)


@pytest.mark.parametrize("name", [
    f"../{ARCHIVE}", f"..\\{ARCHIVE}", f"C:{ARCHIVE}", f"a/{ARCHIVE}"],
    ids=["a folder up", "a folder up on windows", "a drive", "a folder"])
def test_an_archive_whose_name_is_no_plain_file_name_is_refused_and_not_asked_for(
        monkeypatch, tmp_path, name):
    body = an_archive()
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", hashlib.sha256(body).hexdigest())
    listed = json.dumps({"tag_name": TAG, "assets": [
        asset(name, body, repo=REPO, tag=TAG)]}).encode()
    orbic = Orbic(monkeypatch, tmp_path, {API: listed})

    assert orbic.install() == 1
    assert orbic.said[-1] == refused(f"{name!r} is not a name the app keeps a file under.")
    assert adb_backend.install_rayhunter(orbic.said.append) == 1
    assert orbic.said[-1] == (f"[error] download failed: Nothing was written. {name!r} is not "
                              "a name the app keeps a file under.")

    assert orbic.github.asked == [API, API]
    assert in_the_store() == [] and os.listdir(OLD_FOLDER) == []
    assert orbic.ran == [] and os.listdir(orbic.tools) == []


# -- an archive that cannot be used --------------------------------------------------------------

def a_zip_of(**members: bytes) -> bytes:
    """A zip that holds *members*, each under the name it is given in the archive."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return held.getvalue()


def a_zip_with(name: str) -> bytes:
    return a_zip_of(**{name: b"MZ an installer"})


#: Archives that match the release and cannot be used, and why the unpack refuses each: none
#: where it unpacks and holds no installer.
UNUSABLE = {
    "no zip": (b"PK not an archive", "File is not a zip file"),
    "a member a folder up": (a_zip_with("../installer.exe"),
                             "refusing zip entry with path traversal: '../installer.exe'"),
    "a member deeper and then up": (
        a_zip_with("a/../../installer.exe"),
        "refusing zip entry with path traversal: 'a/../../installer.exe'"),
    "a member at an absolute path": (
        a_zip_with("/installer.exe"),
        "refusing zip entry with path traversal: '/installer.exe'"),
    "a member on a drive": (a_zip_with("C:/installer.exe"),
                            "refusing zip entry that escapes dest: 'C:/installer.exe'"),
    "a member that is a device": (
        a_zip_with("NUL.txt"),
        "refusing zip entry that Windows takes for a device: 'NUL.txt'"),
    "a member in a folder that is a device": (
        a_zip_with("rayhunter/NUL/installer.exe"),
        "refusing zip entry that Windows takes for a device: 'rayhunter/NUL/installer.exe'"),
    "no installer": (a_zip_of(**{"rayhunter/README.md": b"no installer here"}), None),
}
ONLY_ON_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="a drive is a folder elsewhere")
UNUSABLE_CASES = [pytest.param(why, marks=ONLY_ON_WINDOWS) if "drive" in why else why
                  for why in sorted(UNUSABLE)]
#: The member of each of those archives that Windows takes for a device.
DEVICE_MEMBERS = {"a member that is a device": ("NUL.txt",),
                  "a member in a folder that is a device": ("rayhunter/NUL/installer.exe",)}


def keep_the_system_from(monkeypatch, *members: str) -> None:
    """Stand in for the two calls of the unpack that are handed a member's name, so that a
    member named for a device never reaches the system, also where the product's check of
    device names is gone: ``os.path.realpath`` of the member's path, which opens it on
    Windows, and the unpack itself. A call with such a name fails the test. Names that are no
    device go through to the real ``realpath``."""
    if not members:
        return
    real_path_of = os.path.realpath

    def looked_at(path, **how):
        if any(member in os.fspath(path) for member in members):
            pytest.fail(f"the name of a device was handed to the system: {path!r}")
        return real_path_of(path, **how)

    monkeypatch.setattr(os.path, "realpath", looked_at)
    monkeypatch.setattr(zipfile.ZipFile, "extractall", lambda *_: pytest.fail("it was unpacked"))


@pytest.mark.parametrize("name", [
    "NUL", "com1.txt", "sub/COM3.bin", "Aux /x", "lpt9.a.b/x", "x/CON", "NUL.", "COM1 ."])
def test_a_member_that_windows_takes_for_a_device_is_refused_before_anything_is_written(
        monkeypatch, tmp_path, name):
    keep_the_system_from(monkeypatch, name)
    archive = tmp_path / "release.zip"
    archive.write_bytes(a_zip_of(**{"installer.exe": b"MZ an installer", name: b"to a device"}))
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()

    with pytest.raises(ValueError) as refusal:
        adb_backend._extract_zip(str(archive), str(unpacked), lambda line: None)

    assert str(refusal.value) == f"refusing zip entry that Windows takes for a device: {name!r}"
    assert os.listdir(unpacked) == []


def test_the_stand_in_takes_the_name_of_a_device_and_lets_another_name_through(
        monkeypatch, tmp_path):
    keep_the_system_from(monkeypatch, "COM3.bin")

    assert os.path.realpath(str(tmp_path / "installer.exe")) == str(
        (tmp_path / "installer.exe").resolve())
    with pytest.raises(pytest.fail.Exception, match="the name of a device was handed"):
        os.path.realpath(str(tmp_path / "sub" / "COM3.bin"))
    with pytest.raises(pytest.fail.Exception, match="it was unpacked"):
        zipfile.ZipFile.extractall(None, str(tmp_path))


@pytest.mark.parametrize("name", ["COM", "COM10", "console.exe", "nulls", "a.com3", "x/auxiliary"])
def test_a_member_that_only_looks_like_a_device_is_unpacked(tmp_path, name):
    archive = tmp_path / "release.zip"
    archive.write_bytes(a_zip_of(**{name: b"a file"}))
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()

    adb_backend._extract_zip(str(archive), str(unpacked), lambda line: None)

    assert (unpacked / name).read_bytes() == b"a file"


@pytest.mark.skipif(os.name != "nt", reason="only Windows reads a backslash as a folder's end")
def test_a_device_after_a_folder_and_a_backslash_is_refused_and_nothing_is_written(
        monkeypatch, tmp_path):
    member = zipfile.ZipInfo("placeholder")
    member.filename = "rayhunter\\COM3.txt"
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as written:
        written.writestr(member, b"to a device")
    assert b"rayhunter\\COM3.txt" in held.getvalue()
    archive = tmp_path / "release.zip"
    archive.write_bytes(held.getvalue())
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    keep_the_system_from(monkeypatch, "COM3")

    with pytest.raises(ValueError) as refusal:
        adb_backend._extract_zip(str(archive), str(unpacked), lambda line: None)

    # The reader gives the member's name with a slash, so the check sees the device's part.
    assert str(refusal.value) == (
        "refusing zip entry that Windows takes for a device: 'rayhunter/COM3.txt'")
    assert os.listdir(unpacked) == []


@pytest.mark.parametrize("why", UNUSABLE_CASES)
def test_the_older_install_ends_on_an_archive_it_cannot_use_and_runs_nothing(
        monkeypatch, tmp_path, why):
    keep_the_system_from(monkeypatch, *DEVICE_MEMBERS.get(why, ()))
    body, refusal = UNUSABLE[why]
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(body))
    started = []
    monkeypatch.setattr(adb_backend, "_run_adb",
                        lambda argv, on_line, timeout=120: started.append(argv) or (0, ""))

    assert adb_backend.install_rayhunter(orbic.said.append) == 1

    assert orbic.said[-1] == (f"[error] extraction failed: {refusal}" if refusal else
                              "[error] installer binary not found in release archive")
    assert started == []
    assert os.listdir(OLD_FOLDER) == [f"rayhunter-{TAG}"], "nothing is written beside it"
    assert refusal is None or os.listdir(os.path.join(OLD_FOLDER, f"rayhunter-{TAG}")) == []


@pytest.mark.parametrize("why", UNUSABLE_CASES)
def test_the_network_install_ends_on_an_archive_it_cannot_use_and_runs_nothing(
        monkeypatch, tmp_path, why):
    keep_the_system_from(monkeypatch, *DEVICE_MEMBERS.get(why, ()))
    body, refusal = UNUSABLE[why]
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(body))

    assert orbic.install() == 1

    assert orbic.said[-1] == "[error] could not get the rayhunter installer: " + (
        refusal or "installer binary not found after extract (release layout changed?)")
    assert orbic.ran == [] and os.listdir(orbic.tools) == []


@pytest.mark.parametrize("why", UNUSABLE_CASES)
def test_an_archive_that_cannot_be_used_leaves_the_installer_there_was(
        monkeypatch, tmp_path, why):
    keep_the_system_from(monkeypatch, *DEVICE_MEMBERS.get(why, ()))
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(UNUSABLE[why][0]))
    before = orbic.tools / "v0.12.0" / "installer.exe"
    before.parent.mkdir(parents=True)
    before.write_bytes(b"MZ the installer there was")
    (orbic.tools / "ACTIVE").write_text("v0.12.0", encoding="utf-8")

    with pytest.raises(Exception):
        adb_backend.provision_installer(orbic.said.append)

    assert sorted(os.listdir(orbic.tools)) == ["ACTIVE", "v0.12.0"]
    assert adb_backend.find_installer() == str(before)


def test_the_older_install_clears_what_an_earlier_download_left_before_it_unpacks(
        monkeypatch, tmp_path):
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive()))
    left = Path(OLD_FOLDER) / f"rayhunter-{TAG}" / "installer.exe"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"MZ an installer an earlier download left")
    started = []
    monkeypatch.setattr(adb_backend, "_run_adb",
                        lambda argv, on_line, timeout=120: started.append(argv) or (0, ""))

    assert adb_backend.install_rayhunter(orbic.said.append) == 0

    assert not left.exists()
    assert started == [[os.path.join(OLD_FOLDER, f"rayhunter-{TAG}",
                                     f"rayhunter-{TAG}-windows-x86_64", "installer.exe"),
                        "orbic"]]


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to delete a file that is open")
def test_the_older_install_runs_nothing_when_what_an_earlier_download_left_cannot_go(
        monkeypatch, tmp_path):
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive()))
    left = Path(OLD_FOLDER) / f"rayhunter-{TAG}" / "installer.exe"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"MZ an installer an earlier download left")
    started = []
    monkeypatch.setattr(adb_backend, "_run_adb",
                        lambda argv, on_line, timeout=120: started.append(argv) or (0, ""))

    with open(left, "rb"):  # as another program holds it
        assert adb_backend.install_rayhunter(orbic.said.append) == 1

    assert started == []
    assert orbic.said[-1].startswith(
        f"[error] {left.parent} could not be emptied or made for the release, so no installer "
        "is run. The system said: ")
    assert f"[extract] {ARCHIVE}" not in orbic.said


def test_the_older_install_runs_nothing_when_the_folder_for_the_release_cannot_be_made(
        monkeypatch, tmp_path):
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive()))
    in_the_way = Path(OLD_FOLDER) / f"rayhunter-{TAG}"
    in_the_way.parent.mkdir(parents=True)
    in_the_way.write_bytes(b"a file where the folder would be")
    started = []
    monkeypatch.setattr(adb_backend, "_run_adb",
                        lambda argv, on_line, timeout=120: started.append(argv) or (0, ""))

    assert adb_backend.install_rayhunter(orbic.said.append) == 1

    assert started == []
    assert orbic.said[-1].startswith(
        f"[error] {in_the_way} could not be emptied or made for the release, so no installer "
        "is run. The system said: ")
    assert in_the_way.read_bytes() == b"a file where the folder would be"


# -- the hold while it is unpacked ---------------------------------------------------------------

class Page:
    """The app's routes as the page asks them, signed in, with the request token."""

    def __init__(self, monkeypatch, tmp_path):
        pytest.importorskip("flask")
        from src.core.cross_comm import EventBus, TargetPool
        from src.core.device_manager import DeviceManager
        from src.core.flash_engine import FlashEngine
        from src.ui.web.app import create_app

        monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
        monkeypatch.setenv("CC_WEB_USER", "admin")
        monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
        app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"

    def delete(self, name: str):
        return self.client.delete(f"/api/downloads/{name}", headers={"X-CSRF-Token": "tok"})


IN_USE = (f"{ARCHIVE} is in use by a flash, so it was not deleted. It can be deleted when the "
          "flash is done.")


@pytest.mark.parametrize("install", ["the network install", "the older install"])
def test_a_delete_of_the_archive_while_it_is_unpacked_is_refused_and_the_install_goes_on(
        monkeypatch, tmp_path, install):
    page = Page(monkeypatch, tmp_path)
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive()))
    monkeypatch.setattr(adb_backend, "_run_adb", lambda argv, on_line, timeout=120: (0, ""))
    answers = []

    def on_line(line: str) -> None:
        orbic.said.append(line)
        if line == f"[extract] {ARCHIVE}":
            asking = threading.Thread(target=lambda: answers.append(page.delete(ARCHIVE)))
            asking.start()
            asking.join(60)
            assert not asking.is_alive(), "the delete waited for the install"

    if install == "the network install":
        assert adb_backend.install_orbic_network("a password", on_line, runner=orbic.run) == 0
    else:
        assert adb_backend.install_rayhunter(on_line) == 0

    assert [(answer.status_code, answer.get_json()) for answer in answers] == [
        (409, {"error": IN_USE})]
    assert in_the_store() == [ARCHIVE, ARCHIVE + ".meta"]
    deleted = page.delete(ARCHIVE)
    assert (deleted.status_code, in_the_store()) == (200, []), "once it is unpacked, it can go"


class Trickling(AsItArrives):
    """The archive, arriving: its first piece comes, and the rest only once the test lets it.
    It is the answer to one install: a read by another fails the test."""

    def __init__(self, body: bytes):
        super().__init__(body)
        self.arriving, self.go = threading.Event(), threading.Event()
        self.reader = None

    def read(self, most: int = -1) -> bytes:
        self.reader = self.reader or threading.current_thread()
        if self.reader is not threading.current_thread():
            pytest.fail("a second install asked for the archive while the first fetched it")
        if self.given:
            self.arriving.set()
            self.go.wait()
        return super().read(most)


UNDER_WAY = "[error] An install of RayHunter is already under way. Try again when it has ended."


@pytest.mark.parametrize("second", ["the network install", "the older install"])
def test_a_second_install_while_the_first_fetches_the_archive_ends_at_once(
        monkeypatch, tmp_path, second):
    body = an_archive()
    files = a_release_of(body)
    trickling = files[address_of(ARCHIVE)] = Trickling(body)
    files[address_of(SHA256_FILE)] = sha256_file_of(body)  # a fresh answer for each install
    orbic = Orbic(monkeypatch, tmp_path, files)
    monkeypatch.setattr(adb_backend, "_run_adb", lambda argv, on_line, timeout=120: (0, ""))
    first: dict = {}

    def the_first_install() -> None:
        try:
            first["ended"] = orbic.install()
        finally:
            trickling.arriving.set()

    fetching = threading.Thread(target=the_first_install)
    fetching.start()
    said: list = []
    try:
        trickling.arriving.wait()
        assert first == {}, "the first install is still fetching"
        asked = list(orbic.github.asked)
        if second == "the network install":
            ended = adb_backend.install_orbic_network("a password", said.append, runner=orbic.run)
        else:
            ended = adb_backend.install_rayhunter(said.append)
    finally:
        trickling.go.set()
        fetching.join()

    assert ended == 1
    assert said == [UNDER_WAY]
    assert orbic.github.asked == asked, "the second install asked for nothing"
    assert first == {"ended": 0} and len(orbic.ran) == 1
    assert in_the_store() == [ARCHIVE, ARCHIVE + ".meta"]


class Installer:
    """The installer, as the runner of installs: the first start ends only once the test lets it,
    a later one at once, so that an install that starts a second does not wait for good. Every
    start is noted."""

    def __init__(self):
        self.started, self.go = threading.Event(), threading.Event()
        self.argvs: list = []

    def __call__(self, argv, on_line, timeout=120) -> int:
        self.argvs.append(list(argv))
        if len(self.argvs) == 1:
            self.started.set()
            self.go.wait()
        return 0

    def run_adb(self, argv, on_line, timeout=120):
        return self(argv, on_line, timeout), ""


def installs(installer):
    """The two installs, each as a function of the line-taker and the runner it is given."""
    return {
        "the network install": lambda on_line: adb_backend.install_orbic_network(
            "a password", on_line, runner=installer),
        "the older install": lambda on_line: adb_backend.install_rayhunter(on_line),
    }


@pytest.mark.parametrize("second", ["the network install", "the older install"])
@pytest.mark.parametrize("first", ["the network install", "the older install"])
def test_a_second_install_while_the_installer_of_the_first_runs_ends_at_once_and_runs_none(
        monkeypatch, tmp_path, first, second):
    body = an_archive()
    files = a_release_of(body, archive=body)  # an answer is made new for each install
    files[address_of(SHA256_FILE)] = sha256_file_of(body)
    orbic = Orbic(monkeypatch, tmp_path, files)
    installer = Installer()
    monkeypatch.setattr(adb_backend, "_run_adb", installer.run_adb)
    install = installs(installer)
    ended: dict = {}

    def the_first_install() -> None:
        try:
            ended["first"] = install[first](orbic.said.append)
        finally:
            installer.started.set()

    running = threading.Thread(target=the_first_install)
    running.start()
    said: list = []
    try:
        installer.started.wait()
        assert ended == {}, "the first install is still running its installer"
        asked = list(orbic.github.asked)
        ended["second"] = install[second](said.append)
    finally:
        installer.go.set()
        running.join()

    assert ended == {"second": 1, "first": 0}
    assert said == [UNDER_WAY]
    assert len(installer.argvs) == 1, "one installer was started"
    assert orbic.github.asked == asked, "the second install asked for nothing"
    assert install[second](said.append) == 0, "once the first has ended, one can be started"
    assert len(installer.argvs) == 2


@pytest.mark.parametrize("install", ["the network install", "the older install"])
def test_an_install_whose_installer_fails_to_start_lets_the_hold_go(
        monkeypatch, tmp_path, install):
    body = an_archive()
    files = a_release_of(body, archive=body)
    files[address_of(SHA256_FILE)] = sha256_file_of(body)
    orbic = Orbic(monkeypatch, tmp_path, files)
    installer = Installer()

    def does_not_start(argv, on_line, timeout=120):
        raise OSError("the installer could not be started")

    monkeypatch.setattr(adb_backend, "_run_adb", does_not_start)
    with pytest.raises(OSError):
        installs(does_not_start)[install](orbic.said.append)

    installer.go.set()
    monkeypatch.setattr(adb_backend, "_run_adb", installer.run_adb)
    assert installs(installer)[install](orbic.said.append) == 0


def test_the_words_of_an_install_under_way_name_the_archive_as_a_download_does(
        monkeypatch, tmp_path):
    body, name = an_archive(), f"rayhunter-{TAG}-100%-windows-x86_64.zip"
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", hashlib.sha256(body).hexdigest())
    listed = json.dumps({"tag_name": TAG, "assets": [
        asset(name, body, repo=REPO, tag=TAG)]}).encode()
    orbic = Orbic(monkeypatch, tmp_path, {API: listed, address_of(name): body})
    another_install = flash_core._path_lock(os.path.join(downloads.folder(), name))
    another_install.acquire()
    try:
        assert orbic.install() == 1
    finally:
        another_install.release()

    shown = f"rayhunter-{TAG}-100％-windows-x86_64.zip"
    assert orbic.said[-1] == (
        f"[error] could not get the rayhunter installer: An install of RayHunter {TAG} is "
        f"already fetching or unpacking {shown}. Try again when it has ended.")
    assert orbic.github.asked == [API]


# -- the .sha256 file ----------------------------------------------------------------------------

#: The most the app takes of a ``.sha256`` file. Those of v0.13.0 have 98 to 103 bytes.
LONGEST = 4096


def a_sha256_file_of(size: int, declares=ITS_OWN) -> AsItArrives:
    """The archive's ``.sha256`` file, with blanks after it up to *size* bytes."""
    return AsItArrives(sha256_file_of(an_archive()).ljust(size, b" "), declares=declares)


@pytest.mark.parametrize("declares", [ITS_OWN, None], ids=["its length", "no length"])
@pytest.mark.parametrize("size", [LONGEST + 1, 5 * 1024], ids=["a byte too long", "5 KB"])
def test_a_sha256_file_longer_than_the_most_is_refused_and_the_archive_not_asked_for(
        monkeypatch, tmp_path, size, declares):
    files = a_release_of(an_archive())
    served = files[address_of(SHA256_FILE)] = a_sha256_file_of(size, declares)
    orbic = Orbic(monkeypatch, tmp_path, files)

    assert orbic.install() == 1

    assert orbic.said[-1] == (
        f"[error] could not get the rayhunter installer: the release's {SHA256_FILE} could not "
        f"be read whole within {LONGEST} bytes, the most the app takes of a .sha256 file")
    assert served.given <= LONGEST + 1
    assert address_of(ARCHIVE) not in orbic.github.asked
    nothing_was_installed(orbic)


class Dropped(AsItArrives):
    """An answer whose connection drops after its first piece."""

    def read(self, most: int = -1) -> bytes:
        if self.given:
            raise ConnectionResetError(10054, "An existing connection was forcibly closed")
        return super().read(most)


def overrunning(body: bytes) -> AsItArrives:
    """An answer that gives more than the length it declares."""
    served = AsItArrives(body)
    served.headers.replace_header("Content-Length", str(len(body) - 10))
    return served


#: A .sha256 file that does not come whole, how, and what the Orbic card is told of it.
NOT_WHOLE = {
    "it ended early": (
        lambda body: AsItArrives(body, declares=len(body) + 50),
        f"Nothing was written. The download of the release's {SHA256_FILE} ended early. Try "
        "again."),
    "it ran past its length": (
        overrunning,
        f"Nothing was written. The answer with the release's {SHA256_FILE} was longer than it "
        "said. Try again."),
    "its connection dropped": (
        lambda body: Dropped(body, piece=50),
        f"the release's {SHA256_FILE} could not be fetched: [Errno 10054] An existing "
        "connection was forcibly closed"),
}


@pytest.mark.parametrize("how", sorted(NOT_WHOLE))
def test_a_sha256_file_that_does_not_come_whole_is_said_as_it_happened(
        monkeypatch, tmp_path, how):
    serve, words = NOT_WHOLE[how]
    files = a_release_of(an_archive())
    files[address_of(SHA256_FILE)] = serve(sha256_file_of(an_archive()))
    orbic = Orbic(monkeypatch, tmp_path, files)

    assert orbic.install() == 1
    assert orbic.said[-1] == f"[error] could not get the rayhunter installer: {words}"
    orbic.github.files[address_of(SHA256_FILE)] = serve(sha256_file_of(an_archive()))
    assert adb_backend.install_rayhunter(orbic.said.append) == 1
    assert orbic.said[-2] == f"[error] sha256 verification could not complete: {words}"

    assert address_of(ARCHIVE) not in orbic.github.asked
    nothing_was_installed(orbic)


@pytest.mark.parametrize("declares", [ITS_OWN, None], ids=["its length", "no length"])
def test_a_sha256_file_of_the_most_gives_its_digest(monkeypatch, tmp_path, declares):
    files = a_release_of(an_archive())
    files[address_of(SHA256_FILE)] = a_sha256_file_of(LONGEST, declares)
    orbic = Orbic(monkeypatch, tmp_path, files)

    assert orbic.install() == 0 and len(orbic.ran) == 1


@pytest.mark.parametrize("address", [
    "https://evil.example/x.zip", "https://evilgithub.com/x.zip",
    "https://github.com@evil.example/x.zip", f"http://github.com/{REPO}/x.zip",
    "ftp://github.com/x.zip", None],
    ids=["another host", "a host that ends like github", "a host behind a user name",
         "not https", "ftp", "none"])
def test_an_archive_at_an_address_no_download_may_use_is_refused_before_any_request(
        monkeypatch, tmp_path, address):
    body = an_archive()
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", hashlib.sha256(body).hexdigest())
    listed = json.dumps({"tag_name": TAG, "assets": [
        asset(ARCHIVE, body, repo=REPO, tag=TAG, browser_download_url=address)]}).encode()
    orbic = Orbic(monkeypatch, tmp_path, {API: listed})

    assert orbic.install() == 1

    assert orbic.said[-1].startswith("[error] could not get the rayhunter installer: refusing ")
    assert orbic.github.asked == [API]
    nothing_was_installed(orbic)


# -- where an answer sends the request -----------------------------------------------------------

def an_answer(status: str, body: bytes = b"", **headers: str) -> bytes:
    """What a host sends back, as bytes on the wire."""
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}",
             *(f"{name}: {value}" for name, value in headers.items())]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


class Wire:
    """The hosts of the internet, stood in for under the app's own openers: ``http.client``'s
    connections give the bytes a test has for an address, and note each address asked. The
    openers, their handlers and what follows a redirect are the app's, as they are built. An
    address the test has nothing for answers 404."""

    def __init__(self, monkeypatch, answers: dict):
        self.asked: list = []
        wire = self

        class Socket:
            def __init__(self, raw: bytes):
                self.raw = raw

            def makefile(self, *_how, **_more):
                return io.BytesIO(self.raw)

        def connection(scheme: str):
            class Connection:
                sock, debuglevel, _http_vsn = None, 0, 11

                def __init__(self, host, timeout=None, **_how):
                    self.host, self.address = host, ""

                def set_debuglevel(self, level):
                    pass

                def request(self, method, selector, body=None, headers=None, *,
                            encode_chunked=False):
                    self.address = f"{scheme}://{self.host}{selector}"
                    wire.asked.append(self.address)

                def getresponse(self):
                    raw = answers.get(self.address, an_answer("404 Not Found"))
                    response = http.client.HTTPResponse(Socket(raw))
                    response.begin()
                    return response

                def close(self):
                    pass

            return Connection

        monkeypatch.setattr(http.client, "HTTPSConnection", connection("https"))
        monkeypatch.setattr(http.client, "HTTPConnection", connection("http"))


#: The openers as the app builds them, before any test stands in for one.
THE_APPS_OPENERS = {flash_core: flash_core._OPENER, adb_backend: adb_backend._OPENER}


def on_the_wire(monkeypatch, tmp_path, answers: dict):
    """The Orbic card's install, with the app's own openers and the wire under them."""
    orbic = Orbic(monkeypatch, tmp_path, {})
    for module, opener in THE_APPS_OPENERS.items():
        monkeypatch.setattr(module, "_OPENER", opener)
    return orbic, Wire(monkeypatch, answers)


def a_release_on_the_wire(body: bytes, moved: str, to: str) -> dict:
    """The answers of GitHub's hosts for a release of the archive *body*, where the address of
    the file *moved* sends the request on to *to*, and *to* serves that file."""
    served = {ARCHIVE: body, SHA256_FILE: sha256_file_of(body)}
    answers = {API: an_answer("200 OK", release(body)),
               to: an_answer("200 OK", served[moved])}
    for name, content in served.items():
        answers[address_of(name)] = (an_answer("302 Found", Location=to) if name == moved
                                     else an_answer("200 OK", content))
    return answers


ELSEWHERE = {"another host": "https://evil.example/x.zip",
             "a host that ends like github": "https://evilgithub.com/x.zip",
             "plain http to github": f"http://github.com/{REPO}/x.zip",
             "plain http to github's file host": "http://objects.githubusercontent.com/x.zip"}


@pytest.mark.parametrize("moved", [ARCHIVE, SHA256_FILE], ids=["the archive", "the .sha256 file"])
@pytest.mark.parametrize("where", sorted(ELSEWHERE))
def test_a_redirect_away_from_github_is_refused_and_not_followed(
        monkeypatch, tmp_path, where, moved):
    to = ELSEWHERE[where]
    orbic, wire = on_the_wire(monkeypatch, tmp_path,
                              a_release_on_the_wire(an_archive(), moved, to))

    assert orbic.install() == 1

    assert orbic.said[-1] == ("[error] could not get the rayhunter installer: "
                              + (f"the release's {SHA256_FILE} could not be fetched: "
                                 if moved == SHA256_FILE else "")
                              + f"HTTP Error 302: refusing redirect to non-allowlisted "
                              f"location: {to!r}")
    assert wire.asked[-1] == address_of(moved) and to not in wire.asked
    nothing_was_installed(orbic)


def test_a_redirect_to_github_s_host_for_release_files_goes_through(monkeypatch, tmp_path):
    body, to = an_archive(), "https://release-assets.githubusercontent.com/the-archive"
    orbic, wire = on_the_wire(monkeypatch, tmp_path, a_release_on_the_wire(body, ARCHIVE, to))

    assert orbic.install() == 0

    assert wire.asked == [API, address_of(SHA256_FILE), address_of(ARCHIVE), to]
    assert in_the_store() == [ARCHIVE, ARCHIVE + ".meta"] and len(orbic.ran) == 1


# -- the pin -------------------------------------------------------------------------------------

NO_PIN = ("CC_RAYHUNTER_SHA256 is not a SHA-256 digest (64 hex digits), so nothing was "
          "downloaded.")
#: Pins that are no SHA-256 digest, as the person may have set them.
NOT_A_DIGEST = {
    "a short one": "deadbeef", "63 digits": "0" * 63, "65 digits": "0" * 65,
    "letters that are not hex": "g" * 64, "a sha256: prefix": "sha256:" + "0" * 64,
    "a word after it": "0" * 64 + " x", "a digest and its file's name": "0" * 64 + "  x.zip",
}


@pytest.mark.parametrize("pin", sorted(NOT_A_DIGEST))
def test_a_pin_that_is_no_digest_is_refused_before_anything_is_downloaded(
        monkeypatch, tmp_path, pin):
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", NOT_A_DIGEST[pin])
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive(), sha256_file=b""))

    assert orbic.install() == 1
    assert orbic.said[-1] == f"[error] could not get the rayhunter installer: {NO_PIN}"
    assert adb_backend.install_rayhunter(orbic.said.append) == 1
    assert orbic.said[-2:] == [f"[error] sha256 verification could not complete: {NO_PIN}",
                               "[error] refusing to install unverified firmware"]

    assert orbic.github.asked == [API, API]
    assert not any("pinned digest" in line for line in orbic.said), "the pin is not used"
    nothing_was_installed(orbic)


def test_a_pin_in_capitals_and_blanks_is_a_digest(monkeypatch, tmp_path):
    body = an_archive()
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", f"  {hashlib.sha256(body).hexdigest().upper()} ")
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(body, sha256_file=b""))

    assert orbic.install() == 0 and len(orbic.ran) == 1


def test_where_a_sha256_file_is_listed_a_pin_of_another_form_is_not_asked(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", "deadbeef")
    orbic = Orbic(monkeypatch, tmp_path, a_release_of(an_archive()))

    assert orbic.install() == 0 and len(orbic.ran) == 1
    assert not any("CC_RAYHUNTER_SHA256" in line for line in orbic.said)


# -- the release's tag, which names a folder -----------------------------------------------------

def tagged(tag: str, files: dict) -> dict:
    """*files*, with the release's list naming the release *tag*."""
    listed = json.loads(files[API])
    return {**files, API: json.dumps({**listed, "tag_name": tag}).encode()}


#: Tags that are no plain name of a folder, as a release could carry them.
NOT_A_FOLDER = {
    "two folders up": "../../x", "a folder and then up": "a/../../..", "a slash": "v1/x",
    "a backslash": "..\\x", "a dot first": ".v1", "one dot": ".", "a blank": "v1 x",
    "a colon": "v1:x", "a line end": "v1\n", "a device": "COM3", "65 signs": "v" * 65,
}


@pytest.mark.parametrize("tag", sorted(NOT_A_FOLDER))
def test_a_tag_that_is_no_plain_name_is_refused_before_anything_is_fetched(
        monkeypatch, tmp_path, tag):
    tag = NOT_A_FOLDER[tag]
    orbic = Orbic(monkeypatch, tmp_path, tagged(tag, a_release_of(an_archive())))
    started = []
    monkeypatch.setattr(adb_backend, "_run_adb",
                        lambda argv, on_line, timeout=120: started.append(argv) or (0, ""))
    words = (f"The release's name {tag!r} cannot be used as the name of a folder, so nothing "
             "was downloaded.")

    assert orbic.install() == 1
    assert orbic.said[-1] == f"[error] could not get the rayhunter installer: {words}"
    assert adb_backend.install_rayhunter(orbic.said.append) == 1
    assert orbic.said[-1] == f"[error] failed to fetch release info: {words}"

    assert orbic.github.asked == [API, API]
    assert started == [] and not os.path.exists(OLD_FOLDER)
    assert sorted(os.listdir(tmp_path)) == ["tools"]
    nothing_was_installed(orbic)


@pytest.mark.parametrize("tag", ["v0.13.0", "release_2-rc.1", "v" * 64])
def test_a_tag_of_letters_digits_dots_dashes_and_underscores_names_the_folder(
        monkeypatch, tmp_path, tag):
    orbic = Orbic(monkeypatch, tmp_path, tagged(tag, a_release_of(an_archive())))

    assert orbic.install() == 0

    assert sorted(os.listdir(orbic.tools)) == ["ACTIVE", tag] and len(orbic.ran) == 1


def test_the_older_install_says_why_github_gave_no_release(monkeypatch, tmp_path):
    orbic = Orbic(monkeypatch, tmp_path, {API: urllib.error.HTTPError(API, 503, "", None, None)})

    assert adb_backend.install_rayhunter(orbic.said.append) == 1

    assert orbic.said[-1] == ("[error] failed to fetch release info: GitHub could not answer just "
                              "now (HTTP 503). Try again later.")
