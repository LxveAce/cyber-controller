"""The SHA-256 RayHunter's archive has to have before its installer runs, and the older install
that refuses without one.

The release is RayHunter v0.13.0's listing as GitHub gave it: a zip and a ``.sha256`` file for each
of six platforms. Nothing is fetched: the listing, the download and the installer are stood in for,
and a stand-in that may not be reached fails the test. No device, no network.
"""
from __future__ import annotations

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
