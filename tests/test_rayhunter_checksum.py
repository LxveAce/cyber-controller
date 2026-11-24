"""The SHA-256 RayHunter's archive has to have before its installer runs, and the older install
that refuses without one.

The release is RayHunter v0.13.0's listing as GitHub gave it: a zip and a ``.sha256`` file for each
of six platforms. Nothing is fetched: the listing, the download and the installer are stood in for,
and a stand-in that may not be reached fails the test. No device, no network.
"""
from __future__ import annotations

import hashlib
import io
import os
import zipfile

import pytest

from src.core.backends import adb_backend

TAG = "v0.13.0"
PLATFORMS = ("linux-aarch64", "linux-armv7", "linux-x64", "macos-arm", "macos-intel",
             "windows-x86_64")
ARCHIVE = f"rayhunter-{TAG}-windows-x86_64.zip"
#: The digest the release's listing gives the Windows archive.
LISTED = "70bf4b8543fb72f56cc3a2097a5c80b6fbb16a9a93da6929a60e450249bcc526"


def url_of(name: str) -> str:
    return f"https://github.com/EFForg/rayhunter/releases/download/{TAG}/{name}"


def listing(sidecars: bool = True) -> list[dict]:
    """The assets of the release, with or without the ``.sha256`` files."""
    assets = []
    for platform in PLATFORMS:
        name = f"rayhunter-{TAG}-{platform}.zip"
        assets.append({"name": name, "browser_download_url": url_of(name)})
        if sidecars:
            assets.append({"name": name + ".sha256",
                           "browser_download_url": url_of(name + ".sha256")})
    return assets


def sidecar_of(digest: str, name: str = ARCHIVE) -> bytes:
    """A ``.sha256`` file as ``sha256sum`` writes one."""
    return f"{digest}  {name}\n".encode()


def fails(what: str):
    return lambda *_a, **_k: pytest.fail(f"{what} was called")


@pytest.fixture(autouse=True)
def no_pin(monkeypatch):
    monkeypatch.delenv("CC_RAYHUNTER_SHA256", raising=False)


# -- the one rule --------------------------------------------------------------------------------

def test_the_release_s_sha256_file_gives_the_digest(monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(adb_backend, "_http_get",
                        lambda url: asked.append(url) or sidecar_of(LISTED.upper()))
    said: list[str] = []

    assert adb_backend._checksum_for(listing(), ARCHIVE, said.append) == LISTED
    assert asked == [url_of(ARCHIVE + ".sha256")] and said == []


def test_the_release_s_sha256_file_is_held_over_the_pin(monkeypatch):
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", "0" * 64)
    monkeypatch.setattr(adb_backend, "_http_get", lambda url: sidecar_of(LISTED))

    assert adb_backend._checksum_for(listing(), ARCHIVE, lambda _line: None) == LISTED


def test_with_no_sha256_file_the_pin_gives_the_digest_and_says_so(monkeypatch):
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", f"  {LISTED.upper()}  ")
    monkeypatch.setattr(adb_backend, "_http_get", fails("_http_get"))
    said: list[str] = []

    assert adb_backend._checksum_for(listing(sidecars=False), ARCHIVE, said.append) == LISTED
    assert said == ["[rayhunter] no .sha256 sidecar — using the CC_RAYHUNTER_SHA256 pinned digest"]


@pytest.mark.parametrize("pin", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_with_no_sha256_file_and_no_pin_there_is_no_digest(monkeypatch, pin):
    if pin is not None:
        monkeypatch.setenv("CC_RAYHUNTER_SHA256", pin)
    monkeypatch.setattr(adb_backend, "_http_get", fails("_http_get"))
    said: list[str] = []

    assert adb_backend._checksum_for(listing(sidecars=False), ARCHIVE, said.append) is None
    assert said == []


def test_the_sha256_file_of_another_archive_is_not_this_one_s(monkeypatch):
    monkeypatch.setattr(adb_backend, "_http_get", fails("_http_get"))
    others = [asset for asset in listing() if asset["name"] != ARCHIVE + ".sha256"]

    assert adb_backend._checksum_for(others, ARCHIVE, lambda _line: None) is None


# -- the older install ---------------------------------------------------------------------------

def an_archive() -> bytes:
    """A release archive with an installer in it, as RayHunter's zips hold one."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr(f"rayhunter-{TAG}-windows-x86_64/installer.exe", b"MZ an installer")
    return held.getvalue()


class OlderInstall:
    """``install_rayhunter`` on a Windows computer, with the release, the download and the
    installer stood in for. What may not be reached is told by ``forbid``."""

    def __init__(self, monkeypatch, tmp_path, assets, sidecar=b""):
        self.archive = an_archive()
        self.digest = hashlib.sha256(self.archive).hexdigest()
        self.downloaded: list[str] = []
        self.fetched: list[str] = []
        self.started: list[list[str]] = []
        self.extracted = False
        self.said: list[str] = []
        self.sidecar = sidecar
        self.cache = tmp_path / "rayhunter-downloads"
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(adb_backend.platform, "system", lambda: "Windows")
        monkeypatch.setattr(adb_backend.platform, "machine", lambda: "AMD64")
        monkeypatch.setattr(adb_backend, "_github_latest", lambda repo: (TAG, assets))
        monkeypatch.setattr(adb_backend, "cache_dir", self.cache_dir)
        monkeypatch.setattr(adb_backend, "_download_to", self.download)
        monkeypatch.setattr(adb_backend, "_http_get", self.fetch)
        monkeypatch.setattr(adb_backend, "_run_adb", self.run)
        real_extract = adb_backend._extract_zip

        def extract(*args):
            self.extracted = True
            return real_extract(*args)

        monkeypatch.setattr(adb_backend, "_extract_zip", extract)

    def cache_dir(self) -> str:
        self.cache.mkdir(exist_ok=True)
        return str(self.cache)

    def download(self, url, folder, name, on_line):
        self.downloaded.append(url)
        path = os.path.join(folder, name)
        with open(path, "wb") as file:
            file.write(self.archive)
        return path

    def fetch(self, url):
        self.fetched.append(url)
        return self.sidecar

    def run(self, argv, on_line, timeout=120):
        self.started.append(list(argv))
        return 0, ""

    def forbid(self, *names):
        for name in names:
            self.monkeypatch.setattr(adb_backend, name, fails(name))

    def install(self) -> int:
        return adb_backend.install_rayhunter(self.said.append)

    def ran_the_installer(self) -> bool:
        return [os.path.basename(argv[0]) for argv in self.started] == ["installer.exe"]


NO_CHECKSUM = (f"[error] The release has no .sha256 file for {ARCHIVE} and no "
               "CC_RAYHUNTER_SHA256 pin is set, so the installer is not run.")


def test_with_no_sha256_file_and_no_pin_the_older_install_refuses_before_any_download(
        monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(sidecars=False))
    older.forbid("cache_dir", "_download_to", "_http_get", "_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-1] == NO_CHECKSUM
    assert not older.cache.exists()


def test_with_no_sha256_file_a_pin_that_matches_lets_the_installer_run(monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(sidecars=False))
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", older.digest)
    older.forbid("_http_get")

    assert older.install() == 0
    assert older.ran_the_installer() and older.started[0][1:] == ["orbic"]
    assert older.downloaded == [url_of(ARCHIVE)]
    assert "[rayhunter] sha256 OK" in older.said


def test_with_no_sha256_file_a_pin_that_does_not_match_refuses(monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(sidecars=False))
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", "0" * 64)
    older.forbid("_http_get", "_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-1] == f"[error] sha256 mismatch: expected {'0' * 64}, got {older.digest}"


def test_a_sha256_file_that_matches_lets_the_installer_run(monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing())
    older.sidecar = sidecar_of(older.digest)

    assert older.install() == 0
    assert older.ran_the_installer() and older.extracted
    assert older.fetched == [url_of(ARCHIVE + ".sha256")]


def test_a_sha256_file_that_does_not_match_refuses(monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(), sidecar=sidecar_of("1" * 64))
    older.forbid("_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-1] == f"[error] sha256 mismatch: expected {'1' * 64}, got {older.digest}"


@pytest.mark.parametrize("held", ["sha256 file", "pin"])
def test_the_sha256_file_is_held_over_a_pin(monkeypatch, tmp_path, held):
    older = OlderInstall(monkeypatch, tmp_path, listing())
    right, wrong = older.digest, "2" * 64
    older.sidecar = sidecar_of(right if held == "sha256 file" else wrong)
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", wrong if held == "sha256 file" else right)

    assert older.install() == (0 if held == "sha256 file" else 1)
    assert older.ran_the_installer() is (held == "sha256 file")


UNVERIFIED = "[error] refusing to install unverified firmware"


@pytest.mark.parametrize("listed, why", [("with no address", "'browser_download_url'"),
                                         ("that cannot be read", "the connection was reset")])
def test_a_sha256_file_that_cannot_be_read_refuses_before_the_download(
        monkeypatch, tmp_path, listed, why):
    assets = listing()
    if listed == "with no address":
        del next(a for a in assets if a["name"] == ARCHIVE + ".sha256")["browser_download_url"]
    older = OlderInstall(monkeypatch, tmp_path, assets)

    def unreadable(url):
        raise OSError("the connection was reset")

    monkeypatch.setattr(adb_backend, "_http_get", unreadable)
    older.forbid("_download_to", "_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-2:] == [f"[error] sha256 verification could not complete: {why}",
                               UNVERIFIED]


def test_an_archive_that_cannot_be_read_back_refuses(monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(), sidecar=sidecar_of("3" * 64))
    monkeypatch.setattr(adb_backend, "_download_to",
                        lambda url, folder, name, on_line: os.path.join(folder, "gone.zip"))
    older.forbid("_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-2].startswith("[error] sha256 verification could not complete: ")
    assert older.said[-1] == UNVERIFIED
