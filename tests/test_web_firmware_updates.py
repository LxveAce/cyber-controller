"""The update route reads temporary stores and a fake GitHub service. Nothing is fetched."""
from __future__ import annotations

import json
import shutil
import urllib.error
from pathlib import Path

import conftest
import pytest

pytest.importorskip("flask")

from src.core import downloads, flash_core, releases  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.github_stand_in import asset, serve  # noqa: E402

CHECK = "/api/firmware-updates"
TOKEN = {"X-CSRF-Token": "tok"}
RNODE_API = "https://api.github.com/repos/markqvist/RNode_Firmware/releases/latest"
MARAUDER_API = "https://api.github.com/repos/justcallmekoko/ESP32Marauder/releases/latest"
WARDRIVER = "esp32_wardriver"


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def empty_stores(monkeypatch):
    for folder in (downloads.folder(), releases._STORE.folder()):
        assert Path(conftest.TEST_HOME).resolve() in Path(folder).resolve().parents, folder
        shutil.rmtree(folder)
    monkeypatch.setattr(releases, "_held_until", 0.0)


def client(signed_in=True, token=True):
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    made = app.test_client()
    if signed_in:
        with made.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            if token:
                sess["csrf"] = "tok"
    return made


def kept(name: str, firmware: str = "", release: str = "",
         address: str = "https://github.com/x/y/releases/download/v/a-build") -> None:
    """A download as the store keeps it: the file, and its record beside it."""
    path = Path(downloads.folder(), name)
    path.write_bytes(b"a build")
    noted = [f"address={address}", "sha256=0", "size=7", "fetched=20261120_140300"]
    if firmware:
        noted += [f"firmware={firmware}", f"release={release}", f"build={name}"]
    Path(f"{path}.meta").write_text("".join(f"{line}\n" for line in noted))


def listed(tag: str, assets=()) -> bytes:
    return json.dumps({"tag_name": tag, "assets": list(assets)}).encode()


def test_a_press_says_which_kept_firmware_is_at_githubs_latest_release(monkeypatch):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    kept("esp32_marauder_v1_13_0_old_hardware.bin", "marauder", "v1.13.0")
    github = serve(monkeypatch, {RNODE_API: listed("1.87"), MARAUDER_API: listed("v1.13.0")})

    answer = client().post(CHECK, headers=TOKEN)

    assert answer.status_code == 200
    marauder, rnode = answer.get_json()["firmwares"]
    assert (marauder["firmware"], marauder["kept"], marauder["current"]) == (
        "marauder", ["v1.13.0"], True)
    assert marauder["said"].startswith("That is GitHub's latest release, asked at ")
    assert (rnode["firmware"], rnode["kept"], rnode["current"]) == ("rnode", ["1.86"], False)
    assert rnode["said"].startswith("GitHub's latest release is 1.87, asked at ")
    assert answer.get_json()["unknown"] == []
    assert sorted(github.asked) == sorted([RNODE_API, MARAUDER_API])


def test_github_is_asked_nothing_until_the_check_is_pressed(monkeypatch):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    github = serve(monkeypatch, {RNODE_API: listed("1.87")})

    page = client()
    assert page.get("/api/downloads").status_code == 200
    assert page.get(CHECK).status_code == 405

    assert github.asked == []


@pytest.mark.parametrize("signed_in,token,status", [(False, False, 401), (True, False, 403)])
def test_a_check_needs_a_session_and_the_pages_token(monkeypatch, signed_in, token, status):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    github = serve(monkeypatch, {RNODE_API: listed("1.87")})

    assert client(signed_in, token).post(CHECK).status_code == status
    assert github.asked == []


@pytest.mark.parametrize("failure", [
    urllib.error.URLError(TimeoutError("timed out")), TimeoutError("timed out")])
def test_a_github_that_does_not_answer_is_said_in_words_and_nothing_is_called_current(
        monkeypatch, failure):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    serve(monkeypatch, {RNODE_API: failure})

    answer = client().post(CHECK, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json()["firmwares"] == [{
        "firmware": "rnode", "kept": ["1.86"], "current": False,
        "said": "GitHub could not be reached. The system said: timed out. Check the connection "
                "and flash again."}]


def test_only_the_address_the_apps_profile_names_is_asked(monkeypatch):
    """Not the address a kept record names, and none that GitHub's answer names."""
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86",
         address="https://elsewhere.example/releases/latest")
    github = serve(monkeypatch, {RNODE_API: listed("1.87", [
        asset("rnode_firmware_t3s3.zip", browser_download_url="https://elsewhere.example/fw")])})

    assert client().post(CHECK, headers=TOKEN).status_code == 200
    assert github.asked == [RNODE_API]


def test_a_second_press_within_ten_minutes_sends_nothing_more(monkeypatch):
    kept("rnode_firmware_t3s3.zip", "rnode", "1.86")
    github = serve(monkeypatch, {RNODE_API: listed("1.87")})
    page = client()

    first = page.post(CHECK, headers=TOKEN).get_json()
    again = page.post(CHECK, headers=TOKEN).get_json()

    assert again == first
    assert github.asked == [RNODE_API]


def test_what_github_is_not_asked_for_is_said_and_never_called_current(monkeypatch):
    tag = flash_core.get_profile(WARDRIVER).cfg["resolver_params"]["tag"]
    kept("esp32_wardriver.bin", WARDRIVER, tag)
    kept("x.bin", "no-such-firmware", "1")
    kept("fw.bin")
    github = serve(monkeypatch, {})

    answer = client().post(CHECK, headers=TOKEN).get_json()

    assert answer == {"unknown": ["fw.bin"], "firmwares": [
        {"firmware": WARDRIVER, "kept": [tag], "current": False,
         "said": f"The app pins its release ({tag}), so GitHub was not asked."},
        {"firmware": "no-such-firmware", "kept": ["1"], "current": False,
         "said": "The app has no profile of it any more."}]}
    assert github.asked == []
