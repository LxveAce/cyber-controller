"""The test executable is inert and confined to a temporary folder. Guards fail the test on any
real download, helper launch, update, exit or replacement outside that folder."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config import settings
from src.core import flash_core, updater
from src.core import self_update as su
from src.core import update_checker as uc
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import web_auth
from src.ui.web import app as webapp
from src.ui.web.update_runtime import UpdateAvailability

TAG = "v9.9.9"
PAGE = updater.RELEASES_PAGE + "/tag/" + TAG
STAMP = datetime(2026, 9, 6, 19, tzinfo=timezone.utc)
PATH = "/api/updates/install"


def refuse(what):
    def stand_in(*args, **kwargs):
        pytest.fail(f"{what} was reached")
    return stand_in


def release(tag):
    return {"tag_name": tag, "draft": False, "prerelease": False,
            "html_url": updater.RELEASES_PAGE + "/tag/" + tag}


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A frozen Windows single-file build in a folder of the test's own, and the guards that
    fail the test before anything reaches the network or a program."""
    monkeypatch.setattr(settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web_auth, "_WEB_AUTH_FILE", tmp_path / "web_auth.json")
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", tmp_path / "web_secret.key")
    monkeypatch.setenv("CC_WEB_USER", "fixture")
    monkeypatch.setenv("CC_WEB_PASS", "inert-install-password")
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    program = tmp_path / "program"
    program.mkdir()
    exe = program / "CyberController.exe"
    exe.write_bytes(b"the running build, a stand-in that is never run")
    monkeypatch.setattr(su, "is_frozen", lambda: True)
    monkeypatch.setattr(su, "installed_kind", lambda: "onefile")
    monkeypatch.setattr(su, "current_exe", lambda: str(exe))
    monkeypatch.setattr(su, "platform_key", lambda *a, **k: "windows-x64")
    monkeypatch.setattr(updater, "latest_releases", refuse("the release list"))
    monkeypatch.setattr(su, "_open", refuse("a download"))
    monkeypatch.setattr(flash_core, "_OPENER", SimpleNamespace(open=refuse("the network")))
    monkeypatch.setattr(su, "subprocess", SimpleNamespace(Popen=refuse("the swap helper")))
    monkeypatch.setattr(su, "apply", refuse("apply"))
    monkeypatch.setattr(os, "_exit", refuse("os._exit"))
    monkeypatch.setattr(os, "execv", refuse("os.execv"))
    real_replace, own = os.replace, os.path.realpath(tmp_path)

    def replace(src, dst, *args, **kwargs):
        if os.path.commonpath([own, os.path.realpath(dst)]) != own:
            pytest.fail(f"os.replace outside the test's folder: {dst}")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    return SimpleNamespace(root=tmp_path, program=program, exe=exe,
                           notice=Path(str(exe) + ".update-failed"))


class Trail:
    def __init__(self):
        self.entries = []

    def record(self, action, details):
        self.entries.append((action, details))

    def record_repeat(self, action, details, source=None):
        self.entries.append((action, details))


class Rig:
    """The app as the desktop window builds it, with a checker whose release list is the test's."""

    def __init__(self, *, desktop=True, local=True, proxies=None):
        self.rows, self.error, self.fetches = [], None, 0
        self.checker = uc.UpdateChecker("2.0.1", enabled=False, manual_cooldown_seconds=0,
                                        fetch=self._fetch, wall_clock=lambda: STAMP)
        self.trail = Trail()
        self.app, _ = webapp.create_app(
            DeviceManager(), FlashEngine(), EventBus(), TargetPool(), audit=self.trail,
            availability=UpdateAvailability(self.checker),
            desktop_token="synthetic-bootstrap" if desktop else None,
            host_shell_loopback=local, trusted_proxies=proxies)

    def _fetch(self):
        self.fetches += 1
        if self.error is not None:
            raise self.error
        return self.rows

    def check(self, *tags, error=None):
        """One check that completes in this run, offering the newest of *tags* or offline."""
        self.rows, self.error = [release(tag) for tag in tags], error
        self.checker.start()
        view = self.checker.request_operation().view
        done = self.checker.wait_operation(view.runtime_id, view.operation_id, 10)
        assert done.phase == "completed"
        return done.result

    def client(self, csrf=True, signed_in=True):
        client = self.app.test_client()
        if signed_in:
            with client.session_transaction() as session:
                session.update(authenticated=True, csrf="fixture",
                               cred_gen=self.app.extensions["cc_web_credentials"].generation)
        return client

    def read(self):
        answer = self.client().get(PATH)
        assert answer.status_code == 200, answer.get_data(as_text=True)
        return answer.get_json()

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()
        assert self.checker.stop(5)


@pytest.fixture
def make(home):
    made = []

    def build(**options):
        made.append(Rig(**options))
        return made[-1]

    yield build
    for rig in made:
        rig.close()


@pytest.fixture
def rig(make):
    return make()


def test_an_eligible_build_is_offered_an_install_with_its_label(rig):
    answer = rig.read()
    assert answer["build"] == "onefile"
    assert answer["in_place"] is True and answer["not_in_place"] is None
    assert answer["phase"] == "idle" and answer["tag"] is None
    assert answer["progress"] is None and answer["said"] is None
    assert answer["last_update_not_applied"] is None
    assert answer["replaces"] == (
        "Installing an update replaces the program on this computer. The app keeps no copy of "
        "the program it replaces: if the new version does not start, download a build from the "
        "release page.")


def test_the_notice_is_shown_and_reading_it_twice_leaves_it(home, rig):
    home.notice.write_bytes(b'update did not apply - could not replace the running binary. '
                            b'staged update left at "C:\\x\\a.new"\r\n')
    before = home.notice.read_bytes()
    first, second = rig.read(), rig.read()
    assert first["last_update_not_applied"] == second["last_update_not_applied"] == (
        'update did not apply - could not replace the running binary. '
        'staged update left at "C:\\x\\a.new"')
    assert home.notice.read_bytes() == before


def test_a_source_copy_shows_no_notice_and_is_not_offered_an_install(home, make, monkeypatch):
    home.notice.write_bytes(b"a notice a source copy does not own")
    monkeypatch.setattr(su, "is_frozen", lambda: False)
    monkeypatch.setattr(su, "installed_kind", lambda: "source")
    answer = make().read()
    assert answer["last_update_not_applied"] is None
    assert answer["build"] == "source" and answer["in_place"] is False
    assert home.notice.exists()


@pytest.mark.parametrize("kind, words", [
    ("source", "This copy runs from source. Update it from its source, or download a build "
               "from the release page."),
    ("onedir", "This copy was installed by the installer. Download the new installer from the "
               "release page."),
    ("unknown", "The app could not tell how this copy was built, so it does not replace "
                "itself. Download the new build from the release page."),
])
def test_a_build_that_is_not_one_file_is_sent_to_the_release_page(make, monkeypatch, kind, words):
    monkeypatch.setattr(su, "installed_kind", lambda: kind)
    answer = make().read()
    assert answer["build"] == kind
    assert (answer["in_place"], answer["not_in_place"]) == (False, words)
    assert answer["release_page"] == updater.RELEASES_PAGE


def test_a_single_file_build_on_linux_is_not_offered_an_install(make, monkeypatch):
    monkeypatch.setattr(su, "platform_key", lambda *a, **k: "linux-x64")
    answer = make().read()
    assert (answer["in_place"], answer["not_in_place"]) == (
        False, "On this system the app does not replace itself yet. Download the new build "
               "from the release page.")


def test_a_machine_with_no_published_build_is_told_why(make, monkeypatch):
    def no_build(*args, **kwargs):
        raise su.SelfUpdateError("no published build for this machine (Windows/ARM64); "
                                 "download the right build from the release page")

    monkeypatch.setattr(su, "platform_key", no_build)
    answer = make().read()
    assert (answer["in_place"], answer["not_in_place"]) == (
        False, "no published build for this machine (Windows/ARM64); download the right build "
               "from the release page")


def test_a_browser_is_not_offered_an_install(make):
    answer = make(desktop=False).read()
    assert (answer["in_place"], answer["not_in_place"]) == (
        False, "An update is installed from the app's own window. In a browser, download it "
               "from the release page.")


def test_the_release_page_is_the_one_the_last_check_offered(rig):
    assert rig.read()["release_page"] == updater.RELEASES_PAGE
    rig.check(TAG)
    assert rig.read()["release_page"] == PAGE
    rig.check(error=OSError("offline, a stand-in"))
    assert rig.read()["release_page"] == updater.RELEASES_PAGE


def test_the_read_needs_a_sign_in_and_starts_no_check(rig):
    assert rig.client(signed_in=False).get(PATH).status_code == 401
    rig.read()
    assert rig.fetches == 0 and rig.checker.latest_completed() is None
