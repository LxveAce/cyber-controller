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
import io
import json
import os
import shutil
import types
import urllib.error
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, releases
from src.core.backends import adb_backend
from tests.github_stand_in import GitHub, asset, refusal_sent_at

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


def test_the_older_install_says_why_github_gave_no_release(monkeypatch, tmp_path):
    orbic = Orbic(monkeypatch, tmp_path, {API: urllib.error.HTTPError(API, 503, "", None, None)})

    assert adb_backend.install_rayhunter(orbic.said.append) == 1

    assert orbic.said[-1] == ("[error] failed to fetch release info: GitHub could not answer just "
                              "now (HTTP 503). Try again later.")
