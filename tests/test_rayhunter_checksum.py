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


#: The Windows archive's ``.sha256`` file of v0.13.0, byte for byte as the release serves it.
AS_SERVED = (b"70bf4b8543fb72f56cc3a2097a5c80b6fbb16a9a93da6929a60e450249bcc526  "
             b"rayhunter-v0.13.0-windows-x86_64.zip\n")


@pytest.mark.parametrize("body", [
    AS_SERVED, AS_SERVED.upper(), f"{LISTED} *{ARCHIVE}\n".encode(), LISTED.encode(),
    f"{LISTED}  {ARCHIVE}\r\n".encode(), f"\n  {LISTED}\t{ARCHIVE}".encode()],
    ids=["as served", "in capitals", "binary mode", "the digest alone", "crlf",
         "blanks first"])
def test_a_sha256_file_of_each_form_sha256sum_writes_gives_its_digest(monkeypatch, body):
    monkeypatch.setattr(adb_backend, "_http_get", lambda url: body)

    assert adb_backend._checksum_for(listing(), ARCHIVE, lambda _line: None) == LISTED


SHA256_FILE = f"the release's {ARCHIVE}.sha256"
NO_DIGEST = f"{SHA256_FILE} holds no SHA-256 digest"


def reset(url):
    raise OSError("the connection was reset")


def without_an_address(assets: list[dict]) -> list[dict]:
    del next(a for a in assets if a["name"] == ARCHIVE + ".sha256")["browser_download_url"]
    return assets


#: Each way a listed ``.sha256`` file can fail to give a digest: what the release lists, what a
#: fetch of the file gives, and the words of the refusal.
UNUSABLE = {
    "empty": (listing, b"", NO_DIGEST),
    "blank": (listing, b" \r\n\t", NO_DIGEST),
    "not text": (listing, AS_SERVED.decode().encode("utf-16"), f"{SHA256_FILE} is not text"),
    "a byte that is no text": (listing, b"\xff" + AS_SERVED, f"{SHA256_FILE} is not text"),
    "63 digits": (listing, LISTED[:63].encode() + b"  x.zip\n", NO_DIGEST),
    "65 digits": (listing, LISTED.encode() + b"0  x.zip\n", NO_DIGEST),
    "64 letters that are not hex": (listing, b"g" * 64 + b"  x.zip\n", NO_DIGEST),
    "a word stuck to the digest": (listing, LISTED.encode() + b"x  x.zip\n", NO_DIGEST),
    "a sha256: prefix": (listing, b"sha256:" + LISTED.encode(), NO_DIGEST),
    "the BSD form": (listing, f"SHA256 ({ARCHIVE}) = {LISTED}\n".encode(), NO_DIGEST),
    "a page": (listing, b"<!DOCTYPE html><html>" + LISTED.encode(), NO_DIGEST),
    "a byte order mark": (listing, "﻿".encode() + AS_SERVED, NO_DIGEST),
    "no address": (lambda: without_an_address(listing()), fails("_http_get"),
                   f"{SHA256_FILE} has no address"),
    "an address that is empty": (
        lambda: [dict(a, browser_download_url="") if a["name"] == ARCHIVE + ".sha256" else a
                 for a in listing()], fails("_http_get"), f"{SHA256_FILE} has no address"),
    "a fetch that fails": (listing, reset,
                           f"{SHA256_FILE} could not be fetched: the connection was reset"),
}


def fetch_giving(body):
    """A stand-in for ``_http_get`` that gives *body*, or is *body* where that is a function."""
    return body if callable(body) else (lambda url: body)


@pytest.mark.parametrize("form", sorted(UNUSABLE))
def test_a_listed_sha256_file_that_gives_no_digest_is_refused_in_words_and_never_the_pin(
        monkeypatch, form):
    assets, body, words = UNUSABLE[form]
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", LISTED)
    monkeypatch.setattr(adb_backend, "_http_get", fetch_giving(body))
    said: list[str] = []

    with pytest.raises(ValueError) as refused:
        adb_backend._checksum_for(assets(), ARCHIVE, said.append)

    assert str(refused.value) == words and said == []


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


@pytest.mark.parametrize("pin", ["unset", "the archive's"])
@pytest.mark.parametrize("form", sorted(UNUSABLE))
def test_a_listed_sha256_file_that_gives_no_digest_refuses_before_the_download(
        monkeypatch, tmp_path, form, pin):
    assets, body, words = UNUSABLE[form]
    older = OlderInstall(monkeypatch, tmp_path, assets())
    if pin != "unset":
        monkeypatch.setenv("CC_RAYHUNTER_SHA256", older.digest)
    monkeypatch.setattr(adb_backend, "_http_get", fetch_giving(body))
    older.forbid("cache_dir", "_download_to", "_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-2:] == [f"[error] sha256 verification could not complete: {words}",
                               UNVERIFIED]
    assert not older.cache.exists()


def test_an_install_that_is_held_says_it_verifies_then_that_it_matched_then_unpacks(
        monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing())
    older.sidecar = sidecar_of(older.digest)

    assert older.install() == 0
    at = older.said.index("[rayhunter] verifying sha256...")
    assert older.said[at:at + 3] == ["[rayhunter] verifying sha256...", "[rayhunter] sha256 OK",
                                     f"[extract] {ARCHIVE}"]


def test_an_install_that_does_not_match_says_it_verified_and_what_was_expected_and_got(
        monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(), sidecar=sidecar_of("6" * 64))

    assert older.install() == 1
    assert older.said[-2:] == ["[rayhunter] verifying sha256...",
                               f"[error] sha256 mismatch: expected {'6' * 64}, got {older.digest}"]


def another_archive() -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr("installer-of-another.exe", b"MZ another installer")
    return held.getvalue()


def downloaded_elsewhere(install, monkeypatch):
    """The download puts the archive in a folder of its own and gives that path, and another
    archive lies where the archive's name in the download folder would be."""
    def download(url, folder, name, on_line):
        os.makedirs(os.path.join(folder, "elsewhere"), exist_ok=True)
        with open(os.path.join(folder, name), "wb") as file:
            file.write(another_archive())
        path = os.path.join(folder, "elsewhere", name)
        with open(path, "wb") as file:
            file.write(install.archive)
        return path

    monkeypatch.setattr(adb_backend, "_download_to", download)


def test_the_older_install_hashes_and_unpacks_the_very_file_the_download_gave(
        monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing())
    older.sidecar = sidecar_of(older.digest)
    downloaded_elsewhere(older, monkeypatch)

    assert older.install() == 0 and older.ran_the_installer()


# -- the network install -------------------------------------------------------------------------

def a_provision(monkeypatch, assets, body):
    """``provision_installer`` on a Windows computer, before anything may be downloaded."""
    monkeypatch.setattr(adb_backend.platform, "system", lambda: "Windows")
    monkeypatch.setattr(adb_backend.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(adb_backend, "_github_latest", lambda repo: (TAG, assets))
    monkeypatch.setattr(adb_backend, "_http_get", fetch_giving(body))
    for name in ("cache_dir", "_download_to", "_extract_zip"):
        monkeypatch.setattr(adb_backend, name, fails(name))


@pytest.mark.parametrize("form", sorted(UNUSABLE))
def test_the_network_install_refuses_a_sha256_file_that_gives_no_digest_before_the_download(
        monkeypatch, tmp_path, form):
    assets, body, words = UNUSABLE[form]
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", LISTED)
    a_provision(monkeypatch, assets(), body)
    tools = tmp_path / "tools"

    with pytest.raises(ValueError) as refused:
        adb_backend.provision_installer(lambda _line: None, directory=str(tools))

    assert str(refused.value) == words and os.listdir(tools) == []


def test_the_network_install_with_no_checksum_refuses_before_the_download(monkeypatch, tmp_path):
    a_provision(monkeypatch, listing(sidecars=False), fails("_http_get"))

    with pytest.raises(RuntimeError, match="no .sha256 sidecar and no CC_RAYHUNTER_SHA256 pin"):
        adb_backend.provision_installer(lambda _line: None, directory=str(tmp_path / "tools"))


def test_the_orbic_card_hears_why_a_sha256_file_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_TOOLS_DIR", str(tmp_path / "tools"))
    a_provision(monkeypatch, listing(), b"")
    said: list[str] = []

    rc = adb_backend.install_orbic_network("a password", said.append,
                                           runner=fails("the installer"))

    assert rc == 1 and said[-1] == f"[error] could not get the rayhunter installer: {NO_DIGEST}"


PIN_SAID = "[rayhunter] no .sha256 sidecar — using the CC_RAYHUNTER_SHA256 pinned digest"


class NetworkProvision(OlderInstall):
    """``provision_installer`` on a Windows computer, into a tools folder of the test's own,
    with the release and the download stood in for. The archive is unpacked for real."""

    def __init__(self, monkeypatch, tmp_path, assets, sidecar=b""):
        super().__init__(monkeypatch, tmp_path, assets, sidecar)
        self.tools = tmp_path / "tools"

    def provision(self) -> str:
        return adb_backend.provision_installer(self.said.append, directory=str(self.tools))

    def versions(self) -> list[str]:
        return sorted(entry.name for entry in self.tools.iterdir()
                      if entry.is_dir() and not entry.name.startswith("."))


def test_the_network_install_with_a_pin_that_matches_unpacks_the_installer_and_says_so(
        monkeypatch, tmp_path):
    provision = NetworkProvision(monkeypatch, tmp_path, listing(sidecars=False))
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", provision.digest)
    provision.forbid("_http_get")

    installer = provision.provision()

    assert installer == str(provision.tools / TAG / f"rayhunter-{TAG}-windows-x86_64"
                            / "installer.exe")
    assert PIN_SAID in provision.said and "[rayhunter] SHA-256 verified" in provision.said
    assert provision.said.index(PIN_SAID) < provision.said.index("[rayhunter] SHA-256 verified")


def test_the_network_install_with_a_pin_that_does_not_match_unpacks_nothing(
        monkeypatch, tmp_path):
    provision = NetworkProvision(monkeypatch, tmp_path, listing(sidecars=False))
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", "4" * 64)
    provision.forbid("_http_get", "_extract_zip")

    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        provision.provision()

    assert PIN_SAID in provision.said and provision.versions() == []


def test_the_network_install_hashes_and_unpacks_the_very_file_the_download_gave(
        monkeypatch, tmp_path):
    provision = NetworkProvision(monkeypatch, tmp_path, listing())
    provision.sidecar = sidecar_of(provision.digest)
    downloaded_elsewhere(provision, monkeypatch)

    assert os.path.basename(provision.provision()) == "installer.exe"


@pytest.mark.parametrize("held", ["sha256 file", "pin"])
def test_the_network_install_holds_the_sha256_file_over_a_pin(monkeypatch, tmp_path, held):
    provision = NetworkProvision(monkeypatch, tmp_path, listing())
    right, wrong = provision.digest, "5" * 64
    provision.sidecar = sidecar_of(right if held == "sha256 file" else wrong)
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", wrong if held == "sha256 file" else right)

    if held == "sha256 file":
        assert provision.provision().endswith("installer.exe") and provision.versions() == [TAG]
    else:
        with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
            provision.provision()
        assert provision.versions() == []
    assert PIN_SAID not in provision.said


# -- the whole older install ---------------------------------------------------------------------

def test_the_whole_older_install_with_no_checksum_ends_before_the_forward_and_the_check(
        monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(sidecars=False))
    older.forbid("cache_dir", "_download_to", "_http_get", "_extract_zip", "_run_adb",
                 "setup_forward", "check_status")

    assert adb_backend.full_install(older.said.append) == 1
    assert older.said[-1] == NO_CHECKSUM


def test_the_whole_older_install_with_a_checksum_installs_then_forwards_and_checks(
        monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing())
    older.sidecar = sidecar_of(older.digest)
    after: list[str] = []
    monkeypatch.setattr(adb_backend, "setup_forward",
                        lambda on_line, serial=None: after.append("forward") or 0)
    monkeypatch.setattr(adb_backend, "check_status",
                        lambda on_line: after.append("check") or {"running": True})

    assert adb_backend.full_install(older.said.append) == 0
    assert older.ran_the_installer() and after == ["forward", "check"]


# -- the address of a .sha256 file ---------------------------------------------------------------

#: The module's own fetch, kept before any test stands in for it.
REAL_HTTP_GET = adb_backend._http_get


class Opener:
    """Where every request of the real ``_http_get`` goes: it notes the address and gives the
    ``.sha256`` file as the release serves it."""

    def __init__(self):
        self.asked: list[str] = []

    def open(self, request, timeout=None):
        self.asked.append(request.full_url)
        return io.BytesIO(AS_SERVED)


def listing_with_sha256_at(address: str) -> list[dict]:
    return [dict(a, browser_download_url=address) if a["name"] == ARCHIVE + ".sha256" else a
            for a in listing()]


def through(path, monkeypatch, tmp_path, assets):
    """Ask for the archive's checksum through *path*, with the real ``_http_get``. Gives the
    words of the refusal, or the digest where there is none."""
    if path == "the rule":
        try:
            return adb_backend._checksum_for(assets, ARCHIVE, lambda _line: None)
        except ValueError as exc:
            return str(exc)
    if path == "the older install":
        older = OlderInstall(monkeypatch, tmp_path, assets)
        monkeypatch.setattr(adb_backend, "_http_get", REAL_HTTP_GET)
        older.forbid("cache_dir", "_download_to", "_extract_zip", "_run_adb")
        assert older.install() == 1 and older.said[-1] == UNVERIFIED
        return older.said[-2].removeprefix("[error] sha256 verification could not complete: ")
    a_provision(monkeypatch, assets, REAL_HTTP_GET)
    try:
        adb_backend.provision_installer(lambda _line: None, directory=str(tmp_path / "tools"))
    except ValueError as exc:
        return str(exc)
    raise AssertionError("the network install went on")


PATHS = ["the rule", "the older install", "the network install"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("address", [
    "https://evil.example/x.sha256", "https://evilgithub.com/x.sha256",
    "https://github.com@evil.example/x.sha256", "http://github.com/EFForg/rayhunter/x.sha256",
    "ftp://github.com/x.sha256"],
    ids=["another host", "a host that ends like github", "a host behind a user name",
         "not https", "ftp"])
def test_a_sha256_file_at_an_address_no_download_may_use_is_refused_before_any_request(
        monkeypatch, tmp_path, path, address):
    monkeypatch.setenv("CC_RAYHUNTER_SHA256", LISTED)
    opener = Opener()
    monkeypatch.setattr(adb_backend, "_OPENER", opener)

    words = through(path, monkeypatch, tmp_path, listing_with_sha256_at(address))

    assert words.startswith(f"{SHA256_FILE} could not be fetched: refusing ")
    assert address in words and opener.asked == []


def test_a_sha256_file_on_the_release_s_own_host_is_fetched(monkeypatch):
    opener = Opener()
    monkeypatch.setattr(adb_backend, "_OPENER", opener)
    monkeypatch.setattr(adb_backend, "_http_get", REAL_HTTP_GET)

    assert adb_backend._checksum_for(listing(), ARCHIVE, lambda _line: None) == LISTED
    assert opener.asked == [url_of(ARCHIVE + ".sha256")]


def test_an_archive_that_cannot_be_read_back_refuses(monkeypatch, tmp_path):
    older = OlderInstall(monkeypatch, tmp_path, listing(), sidecar=sidecar_of("3" * 64))
    monkeypatch.setattr(adb_backend, "_download_to",
                        lambda url, folder, name, on_line: os.path.join(folder, "gone.zip"))
    older.forbid("_extract_zip", "_run_adb")

    assert older.install() == 1
    assert older.said[-2].startswith("[error] sha256 verification could not complete: ")
    assert older.said[-1] == UNVERIFIED
