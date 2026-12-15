"""The test executable is inert and confined to a temporary folder. Guards fail the test on any
real download, helper launch, update, exit or replacement outside that folder."""
from __future__ import annotations

import hashlib
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config import settings
from src.core import flash_core, relaunch_args, update_select, updater
from src.core import install as installed
from src.core import self_update as su
from src.core import update_checker as uc
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import web_auth
from src.ui.web import app as webapp
from src.ui.web import update_install_api
from src.ui.web.server_lifecycle import CloseWork, DesktopCloseHold
from src.ui.web.update_runtime import UpdateAvailability
from tests import exe_images as img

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
    """The app as the desktop window builds it, with a checker whose release list is the test's.
    With *window* false the app has its token and no window has given the close hold its close
    yet, as in a browser launch or before a desktop window is made."""

    def __init__(self, *, desktop=True, window=True, local=True, proxies=None, checked=True,
                 version="2.0.1"):
        self.rows, self.error, self.fetches = [], None, 0
        self.checker = uc.UpdateChecker(version, enabled=False, manual_cooldown_seconds=0,
                                        fetch=self._fetch, wall_clock=lambda: STAMP)
        self.trail = Trail()
        self.app, _ = webapp.create_app(
            DeviceManager(), FlashEngine(), EventBus(), TargetPool(), audit=self.trail,
            availability=UpdateAvailability(self.checker) if checked else None,
            desktop_token="synthetic-bootstrap" if desktop else None,
            host_shell_loopback=local, trusted_proxies=proxies)
        if desktop and window:
            self.app.extensions["cc_close_hold"].on_safe(lambda: None)

    def _fetch(self):
        self.fetches += 1
        if self.error is not None:
            raise self.error
        return self.rows

    def check(self, *tags, error=None):
        """One check that completes in this run, offering the newest of *tags* or offline. A tag
        may be a whole release row."""
        self.rows = [tag if isinstance(tag, dict) else release(tag) for tag in tags]
        self.error = error
        self.checker.start()
        view = self.checker.request_operation().view
        done = self.checker.wait_operation(view.runtime_id, view.operation_id, 10)
        assert done.phase == "completed"
        return done.result

    def client(self, signed_in=True):
        client = self.app.test_client()
        if signed_in:
            with client.session_transaction() as session:
                session.update(authenticated=True, csrf="fixture",
                               cred_gen=self.app.extensions["cc_web_credentials"].generation)
        return client

    def post(self, path, body, *, csrf=True, signed_in=True, headers=(), addr="127.0.0.1"):
        sent = dict(headers)
        if csrf:
            sent["X-CSRF-Token"] = "fixture"
        return self.client(signed_in).post(path, json=body, headers=sent,
                                           environ_base={"REMOTE_ADDR": addr})

    def start(self, tag=TAG, **options):
        return self.post(PATH, {"confirm": "install-update", "tag": tag}, **options)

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
        "Installing an update replaces the program on this computer. The program it replaces "
        "is kept beside the new one as CyberController.previous.exe, in the place of the copy "
        "kept by the update before. If the new version does not start, "
        "CyberController.previous.exe is the version from before, and the release page has "
        "every build.")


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


NOT_IN_WINDOW = ("An update is installed from the app's own window. In a browser, download it "
                 "from the release page.")


def test_a_token_with_no_window_is_not_offered_an_install_until_a_window_gives_its_close(make):
    rig = make(window=False)
    answer = rig.read()
    assert (answer["in_place"], answer["not_in_place"], answer["release_page"]) == (
        False, NOT_IN_WINDOW, updater.RELEASES_PAGE)
    rig.check(TAG)
    assert rig.read()["release_page"] == PAGE
    rig.app.extensions["cc_close_hold"].on_safe(lambda: None)
    answer = rig.read()
    assert (answer["in_place"], answer["not_in_place"]) == (True, None)


def test_the_release_page_is_the_one_the_last_check_offered(rig):
    assert rig.read()["release_page"] == updater.RELEASES_PAGE
    rig.check(TAG)
    assert rig.read()["release_page"] == PAGE
    rig.check(error=OSError("offline, a stand-in"))
    assert rig.read()["release_page"] == updater.RELEASES_PAGE
    rig.check("v2.0.1")
    assert rig.checker.latest_completed().result.latest_url == updater.RELEASES_PAGE + "/tag/v2.0.1"
    assert rig.read()["release_page"] == updater.RELEASES_PAGE


def test_the_read_needs_a_sign_in_and_starts_no_check(rig):
    assert rig.client(signed_in=False).get(PATH).status_code == 401
    rig.read()
    assert rig.fetches == 0 and rig.checker.latest_completed() is None


NAME = "cyber-controller-v9.9.9-windows-x64.exe"
GOOD = b"the published build, a stand-in that is never run"
CHECKED = b"the checked update, a stand-in that is never run"
INSTALL = {"confirm": "install-update", "tag": TAG}


class Download:
    """Stands in for self_update.stage: records each call, stages a few bytes beside the
    stand-in program and gives the SHA-256 they were checked against."""

    def __init__(self, home):
        self.home, self.calls, self.during = home, [], None

    def __call__(self, result, releases=None, timeout=None, progress=None):
        self.calls.append(SimpleNamespace(result=result, releases=releases))
        if self.during is not None:
            self.during(progress)
        staged = self.home.program / f"cyber-controller-{result.latest_tag}-windows-x64.exe.new"
        staged.write_bytes(CHECKED)
        return str(staged), hashlib.sha256(CHECKED).hexdigest()


@pytest.fixture
def download(home, monkeypatch):
    stand_in = Download(home)
    monkeypatch.setattr(su, "stage", stand_in)
    return stand_in


@pytest.fixture
def kept(monkeypatch):
    """The download's work, kept and not run until the test runs it."""
    works = []
    monkeypatch.setattr(update_install_api, "_start", works.append)
    return works


def refusal(answer):
    return answer.status_code, answer.get_json()


def started(rig):
    return [entry for entry in rig.trail.entries if entry[0].startswith("update_")]


def test_two_requests_make_one_download_of_the_checked_tag(rig, kept, download):
    rig.check(TAG)
    first = rig.start()
    assert first.status_code == 202
    assert (first.get_json()["phase"], first.get_json()["tag"]) == ("downloading", TAG)
    assert first.get_json()["said"] == "Downloading v9.9.9 and checking it."
    assert refusal(rig.start()) == (409, {"error": "busy",
                                          "message": "Downloading v9.9.9 and checking it."})
    assert len(kept) == 1 and download.calls == []
    kept[0]()
    (call,) = download.calls
    assert (call.result.status, call.result.latest_tag, call.result.latest_url) == (
        updater.NEWER, TAG, PAGE)
    assert call.releases is None
    answer = rig.read()
    assert (answer["phase"], answer["tag"]) == ("staged", TAG)
    assert answer["said"] == "v9.9.9 is downloaded and checked. It is not installed yet."
    assert started(rig) == [("update_install_started", {"ip": "127.0.0.1", "tag": TAG})]


def test_two_requests_at_once_make_one_download(rig, kept, download):
    rig.check(TAG)
    clients = [rig.client(), rig.client()]
    barrier, answers = threading.Barrier(2), []

    def ask(client):
        barrier.wait(30)
        answers.append(client.post(PATH, json=INSTALL, headers={"X-CSRF-Token": "fixture"})
                       .status_code)

    threads = [threading.Thread(target=ask, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(answers) == [202, 409] and len(kept) == 1


def test_the_read_shows_how_much_is_downloaded(rig, kept, download):
    seen = []
    download.during = lambda progress: (progress(3, 10), seen.append(rig.read()))
    rig.check(TAG)
    rig.start()
    kept[0]()
    assert (seen[0]["phase"], seen[0]["progress"]) == ("downloading", {"done": 3, "total": 10})


def test_a_tag_the_check_did_not_offer_is_refused(rig, kept, download):
    rig.check(TAG)
    assert refusal(rig.start("v9.9.8")) == (409, {
        "error": "check_again",
        "message": "Check for updates again. The last check did not offer v9.9.8."})
    assert kept == [] and started(rig) == []


@pytest.mark.parametrize("checks", [
    [((TAG,), None), ((), OSError("offline, a stand-in"))],
    [],
    [(("v2.0.1",), None)],
], ids=["an offer before a failed check", "no check", "up to date"])
def test_only_an_offer_of_the_last_completed_check_starts_a_download(rig, kept, download, checks):
    for tags, error in checks:
        rig.check(*tags, error=error)
    for tag in (TAG, "v2.0.1"):
        assert refusal(rig.start(tag)) == (409, {
            "error": "check_again",
            "message": f"Check for updates again. The last check did not offer {tag}."})
    assert kept == []


def test_with_no_update_check_the_read_names_the_release_page(make):
    answer = make(checked=False).read()
    assert (answer["in_place"], answer["release_page"]) == (True, updater.RELEASES_PAGE)


def test_a_new_download_starts_with_no_progress(rig, kept, download):
    download.during = lambda progress: progress(3, 10)
    rig.check(TAG)
    rig.start()
    kept[0]()
    assert rig.read()["progress"] == {"done": 3, "total": 10}
    assert rig.start().status_code == 202
    assert rig.read()["progress"] is None


def test_with_no_update_check_nothing_is_started(make, kept, download):
    answer = make(checked=False).start()
    assert refusal(answer) == (503, {
        "error": "no_check",
        "message": "This run of the app has no update check, so it offers no update. "
                   "Nothing was downloaded."})
    assert kept == []


NOT_HERE = ("An update is installed only at this computer, in the app's own window. Nothing "
            "was downloaded.")


@pytest.mark.parametrize("options, ask", [
    ({}, {"headers": {"X-Forwarded-For": "203.0.113.9"}}),
    ({}, {"addr": "192.0.2.7"}),
    ({"local": False}, {}),
    ({"proxies": ["127.0.0.1"]}, {}),
], ids=["forwarded", "another address", "open to the network", "behind a proxy"])
def test_a_start_not_asked_at_this_computer_is_refused(make, kept, download, options, ask):
    rig = make(**options)
    rig.check(TAG)
    assert refusal(rig.start(**ask)) == (403, {"error": "not_here", "message": NOT_HERE})
    assert kept == []


def test_a_browser_cannot_start_an_install(make, kept, download):
    rig = make(desktop=False)
    rig.check(TAG)
    assert refusal(rig.start()) == (403, {
        "error": "not_in_window",
        "message": "An update is installed from the app's own window. In a browser, download "
                   "it from the release page."})
    assert kept == []


def test_a_start_with_no_window_starts_nothing(make, kept, download):
    rig = make(window=False)
    rig.check(TAG)
    assert refusal(rig.start()) == (403, {"error": "not_in_window", "message": NOT_IN_WINDOW})
    assert kept == [] and download.calls == [] and started(rig) == []
    answer = rig.read()
    assert (answer["phase"], answer["tag"]) == ("idle", None)
    rig.app.extensions["cc_close_hold"].on_safe(lambda: None)
    assert rig.start().status_code == 202
    assert len(kept) == 1
    assert started(rig) == [("update_install_started", {"ip": "127.0.0.1", "tag": TAG})]


@pytest.mark.parametrize("kind, platform, words", [
    ("source", "windows-x64", "This copy runs from source."),
    ("onedir", "windows-x64", "This copy was installed by the installer."),
    ("unknown", "windows-x64", "The app could not tell how this copy was built"),
    ("onefile", "linux-x64", "On this system the app does not replace itself yet."),
])
def test_a_copy_that_does_not_replace_itself_gets_the_release_page(rig, kept, download,
                                                                   monkeypatch, kind, platform,
                                                                   words):
    monkeypatch.setattr(su, "installed_kind", lambda: kind)
    monkeypatch.setattr(su, "platform_key", lambda *a, **k: platform)
    rig.check(TAG)
    status, body = refusal(rig.start())
    assert (status, body["error"], body["release_page"]) == (409, "not_in_place", PAGE)
    assert body["message"].startswith(words)
    assert kept == []


@pytest.mark.parametrize("body", [
    {}, {"tag": TAG}, {"confirm": "yes", "tag": TAG}, {"confirm": "install-update"},
    {"confirm": "install-update", "tag": 9}, {"confirm": ["install-update"], "tag": TAG},
    {**INSTALL, "release": "v1.0.0"}, {**INSTALL, "asset": NAME},
    {**INSTALL, "url": "https://example.invalid/" + NAME},
    {**INSTALL, "address": "https://example.invalid/"}, ["install-update", TAG], "install-update",
    ["confirm", "tag"],
])
def test_a_start_names_only_the_tag_and_its_yes(rig, kept, download, body):
    rig.check(TAG)
    assert refusal(rig.post(PATH, body)) == (400, {
        "error": "invalid",
        "message": 'Send {"confirm": "install-update", "tag": the tag the last check offered}, '
                   'and nothing else.'})
    assert kept == []


@pytest.fixture
def published(home, monkeypatch):
    """One published release of the stand-in build. The download writes bytes into the test's
    folder, the checksum and the header check are stand-ins, and the work runs at once."""
    asset = {"name": NAME, "browser_download_url": "https://example.invalid/" + NAME,
             "size": len(GOOD)}
    sums = {"name": "SHA256SUMS.txt", "browser_download_url": "https://example.invalid/sums"}
    listed = SimpleNamespace(rows=[{**release(TAG), "assets": [asset, sums]}], error=None,
                             digest={NAME: hashlib.sha256(GOOD).hexdigest()})

    def releases(timeout=0):
        if listed.error is not None:
            raise listed.error
        return listed.rows

    def fetch(url, dest, timeout=0, progress=None, *, expected_size):
        with open(dest, "xb") as fh:
            fh.write(GOOD)
        return dest

    monkeypatch.setattr(updater, "latest_releases", releases)
    monkeypatch.setattr(su, "fetch_sums", lambda assets, timeout=0: listed.digest)
    monkeypatch.setattr(su, "download_asset", fetch)
    monkeypatch.setattr(su, "validate_staged_executable", lambda path, key: None)
    monkeypatch.setattr(update_install_api, "_start", lambda work: work())
    return listed


def beside(home):
    return sorted(path.name for path in home.program.iterdir())


def test_a_checked_download_is_staged_beside_the_program(home, rig, published):
    rig.check(TAG)
    assert rig.start().status_code == 202
    assert rig.read()["phase"] == "staged"
    assert (home.program / (NAME + ".new")).read_bytes() == GOOD
    assert beside(home) == ["CyberController.exe", NAME + ".new"]


@pytest.mark.parametrize("bytes_now, answer", [(GOOD, 200), (GOOD[:-1] + b"!", 409)],
                         ids=["as checked", "one byte changed"])
def test_a_checked_download_is_handed_over_only_as_it_was_checked(home, rig, published, applied,
                                                                  bytes_now, answer):
    hold = Hold(rig.app)
    rig.check(TAG)
    assert rig.start().status_code == 202
    staged = home.program / (NAME + ".new")
    staged.write_bytes(bytes_now)
    assert rig.post(RESTART_PATH, RESTART).status_code == answer
    assert applied == ([((str(home.exe), str(staged), "windows-x64"), {})] if answer == 200
                       else [])
    hold.free.set()


def header_refused(path, key):
    raise su.SelfUpdateError(f"{os.path.basename(path)} is not a {key} executable: a stand-in")


@pytest.mark.parametrize("break_it, error", [
    (lambda listed, mp: listed.digest.update({NAME: hashlib.sha256(b"other").hexdigest()}),
     "checksum mismatch for " + NAME + ": got "),
    (lambda listed, mp: mp.setattr(su, "validate_staged_executable", header_refused),
     NAME + ".part is not a windows-x64 executable: a stand-in"),
    (lambda listed, mp: setattr(listed, "error", updater.UpdaterOffline("offline, a stand-in")),
     "offline, a stand-in"),
], ids=["checksum", "header", "offline"])
def test_a_download_that_fails_its_checks_is_not_staged(home, rig, published, monkeypatch,
                                                       break_it, error):
    break_it(published, monkeypatch)
    rig.check(TAG)
    assert rig.start().status_code == 202
    answer = rig.read()
    assert answer["phase"] == "failed"
    assert answer["said"].startswith("v9.9.9 was not installed: " + error)
    assert answer["said"].endswith(". The program you are running was not changed.")
    assert beside(home) == ["CyberController.exe"]
    assert home.exe.read_bytes() == b"the running build, a stand-in that is never run"


def test_a_failed_download_can_be_started_again(home, rig, published):
    published.error = updater.UpdaterOffline("offline, a stand-in")
    rig.check(TAG)
    rig.start()
    assert rig.read()["phase"] == "failed"
    published.error = None
    assert rig.start().status_code == 202
    assert rig.read()["phase"] == "staged"
    assert rig.start().status_code == 202, "a staged update may be downloaded again"
    assert len(started(rig)) == 3


def not_stable(tag):
    return (f"{tag} is not marked as a stable release, and the app puts only a stable release in "
            "place itself. Download it from the release page.")


def without(row, key):
    return {name: value for name, value in row.items() if name != key}


BETA = "v2.0.1-beta.2"


@pytest.mark.parametrize("version, row", [
    ("2.0.1-beta.1", {**release(BETA), "prerelease": True}),
    ("2.0.1-beta.1", {**release(BETA), "prerelease": "true"}),
    ("2.0.1-beta.1", {**release(BETA), "prerelease": 1}),
    ("2.0.1", without(release(TAG), "prerelease")),
    ("2.0.1", {**release(TAG), "prerelease": None}),
    ("2.0.1", {**release(TAG), "prerelease": 0}),
    ("2.0.1", {**release(TAG), "prerelease": ""}),
], ids=["a beta marked so", "marked by a word", "marked by a number", "not marked",
        "marked none", "marked zero", "marked empty"])
def test_an_offer_the_download_would_refuse_as_not_stable_is_not_offered(home, make, kept,
                                                                         download, monkeypatch,
                                                                         version, row):
    tag = row["tag_name"]
    with pytest.raises(update_select.ReleaseSelectionError, match="not explicitly stable"):
        update_select.select_published_release([row], tag)
    rig = make(version=version)
    assert rig.check(row).latest_tag == tag
    page = updater.RELEASES_PAGE + "/tag/" + tag
    answer = rig.read()
    assert (answer["in_place"], answer["not_in_place"], answer["release_page"]) == (
        False, not_stable(tag), page)
    assert refusal(rig.start(tag)) == (409, {"error": "not_in_place", "message": not_stable(tag),
                                            "release_page": page})
    assert kept == [] and download.calls == [] and started(rig) == []
    assert beside(home) == ["CyberController.exe"]


def not_published(tag, done=""):
    return (f"{tag} is not marked as a published release, and the app puts only a published "
            f"release in place itself.{done} Download it from the release page.")


@pytest.mark.parametrize("row", [
    without(release(TAG), "draft"),
    {**release(TAG), "draft": None},
    {**release(TAG), "draft": 0},
    {**release(TAG), "draft": ""},
    {**release(TAG), "draft": []},
    without(without(release(TAG), "draft"), "prerelease"),
    {**release(TAG), "draft": None, "prerelease": None},
    {**release(TAG), "draft": 0, "prerelease": ""},
], ids=["not marked", "marked none", "marked zero", "marked empty", "marked an empty list",
        "neither marked", "both marked none", "both marked nothing"])
def test_an_offer_the_download_would_refuse_as_not_published_is_not_offered(home, rig, kept,
                                                                           download, row):
    with pytest.raises(update_select.ReleaseSelectionError, match="not explicitly published"):
        update_select.select_published_release([row], TAG)
    assert rig.check(row).latest_tag == TAG
    answer = rig.read()
    assert (answer["in_place"], answer["not_in_place"], answer["release_page"]) == (
        False, not_published(TAG), PAGE)
    assert refusal(rig.start()) == (409, {"error": "not_in_place", "message": not_published(TAG),
                                          "release_page": PAGE})
    assert kept == [] and download.calls == [] and started(rig) == []
    assert rig.read()["phase"] == "idle" and beside(home) == ["CyberController.exe"]


def test_a_release_marked_a_draft_is_not_offered_at_all(rig, kept):
    for flag in (True, "true", 1):
        assert rig.check({**release(TAG), "draft": flag}).state == uc.UP_TO_DATE
        assert refusal(rig.start())[1]["error"] == "check_again"
    assert kept == []


def stable_release(tag):
    """A release of *tag* marked stable, with the stand-in build and its checksum."""
    name = f"cyber-controller-{tag}-windows-x64.exe"
    asset = {"name": name, "browser_download_url": "https://example.invalid/" + name,
             "size": len(GOOD)}
    sums = {"name": "SHA256SUMS.txt", "browser_download_url": "https://example.invalid/sums"}
    return {**release(tag), "assets": [asset, sums]}, {name: hashlib.sha256(GOOD).hexdigest()}


@pytest.mark.parametrize("version, tag", [
    ("2.0.1-beta.1", "v2.0.1"), ("2.0.1-beta.1", BETA), ("2.0.1", TAG),
], ids=["a stable release to a beta", "a beta marked stable to a beta", "a stable release"])
def test_an_offer_marked_stable_is_offered_and_staged(home, make, published, version, tag):
    row, digest = stable_release(tag)
    published.rows, published.digest = [row], digest
    rig = make(version=version)
    rig.check(row)
    answer = rig.read()
    assert (answer["in_place"], answer["not_in_place"]) == (True, None)
    assert rig.start(tag).status_code == 202
    assert (rig.read()["phase"], rig.read()["tag"]) == ("staged", tag)
    assert beside(home) == ["CyberController.exe", f"cyber-controller-{tag}-windows-x64.exe.new"]


def test_a_beta_the_check_offers_to_a_beta_is_refused_before_anything_is_downloaded(
        home, make, published):
    row = {**stable_release(BETA)[0], "prerelease": True}
    published.rows = [row]
    rig = make(version="2.0.1-beta.1")
    assert rig.check(row).state == uc.AVAILABLE
    assert rig.read()["in_place"] is False
    assert refusal(rig.start(BETA))[0] == 409
    assert rig.read()["phase"] == "idle" and beside(home) == ["CyberController.exe"]


START_ORDER = ("sign-in", "csrf", "here", "window", "body", "eligible", "tag", "busy")
START_REFUSED = {"sign-in": (401, None), "csrf": (403, None), "here": (403, "not_here"),
                 "window": (403, "not_in_window"), "body": (400, "invalid"),
                 "eligible": (409, "not_in_place"), "tag": (409, "check_again"),
                 "busy": (409, "busy")}


@pytest.mark.parametrize("level", START_ORDER)
def test_each_refusal_of_a_start_answers_before_anything_after_it_is_asked(make, monkeypatch,
                                                                         level):
    """Several checks fail at once. A later check raises if the route reaches it before
    refusing the request."""
    def upto(name):
        return START_ORDER.index(level) <= START_ORDER.index(name)

    rig = make(desktop=not upto("window"))
    works = []
    monkeypatch.setattr(su, "stage", refuse("the download"))
    monkeypatch.setattr(update_install_api, "_start",
                        works.append if level == "busy" else refuse("the download"))
    if level == "busy":
        rig.check(TAG)
        assert rig.start().status_code == 202
    if level == "tag":
        rig.check("v9.9.8")
    if upto("csrf"):
        monkeypatch.setattr(update_install_api.gate_api, "made_here", refuse("made_here"))
    if level == "eligible":
        # The refusal names the release page of the check, so the check offers the tag asked
        # for: had the tag been asked first, the download would have started.
        rig.check(TAG)
        monkeypatch.setattr(su, "installed_kind", lambda: "onedir")
    elif upto("body"):
        for name in ("can_self_update_in_place", "installed_kind", "platform_key"):
            monkeypatch.setattr(su, name, refuse(name))
        monkeypatch.setattr(rig.checker, "latest_completed", refuse("the check"))
    body = {**INSTALL, "url": "https://example.invalid/" + NAME} if upto("body") else INSTALL
    answer = rig.post(PATH, body, csrf=not upto("csrf"), signed_in=level != "sign-in",
                      addr="192.0.2.7" if upto("here") else "127.0.0.1")
    status, error = START_REFUSED[level]
    assert answer.status_code == status
    if error is not None:
        assert answer.get_json()["error"] == error
    assert len(works) == (1 if level == "busy" else 0)


RESTART_PATH = PATH + "/restart"
RESTART = {"confirm": "restart-to-install"}
HANDED_OVER = ("v9.9.9 is put in place when Cyber Controller closes, and the app starts again. "
               "Whether it was put in place is known only at the next start.")
WRITING = CloseWork("flash", "PORT-A", "writing", "The board may be left without working firmware.",
                    False)


class Hold:
    """A real close hold whose work is a flash writing to PORT-A until the test frees it."""

    def __init__(self, app):
        self.free, self.safe = threading.Event(), threading.Event()
        self.begun, self.asked, self.safe_calls = 0, 0, 0
        self.hold = DesktopCloseHold(self.active, self.begin, wait=self.wait)
        self.hold.on_safe(self.on_safe)
        asked_of = self.hold.close_when_safe

        def close_when_safe():
            self.asked += 1
            return asked_of()

        self.hold.close_when_safe = close_when_safe
        app.extensions["cc_close_hold"] = self.hold

    def active(self):
        return () if self.free.is_set() else (WRITING,)

    def begin(self):
        self.begun += 1

    def wait(self):
        assert self.free.wait(60)

    def on_safe(self):
        self.safe_calls += 1
        self.safe.set()


@pytest.fixture
def hold(rig):
    return Hold(rig.app)


@pytest.fixture
def applied(monkeypatch):
    calls = []
    monkeypatch.setattr(su, "apply", lambda *args, **kwargs: calls.append((args, kwargs)))
    return calls


def stage(rig, kept):
    rig.check(TAG)
    assert rig.start().status_code == 202
    kept[-1]()
    assert rig.read()["phase"] == "staged"


def test_a_restart_hands_the_update_over_once_and_the_close_hold_decides(home, rig, kept,
                                                                        download, applied,
                                                                        hold):
    stage(rig, kept)
    answer = rig.post(RESTART_PATH, RESTART)
    assert answer.status_code == 200
    assert applied == [((str(home.exe), str(home.program / (NAME + ".new")), "windows-x64"), {})]
    body = answer.get_json()
    assert (body["phase"], body["said"]) == ("handed_over", HANDED_OVER)
    assert body["close"] == {"may_close": False, "error": "", "requested": True,
                             "waiting": True, "work": [{
                                 "kind": "flash", "target": "PORT-A", "phase": "writing",
                                 "consequence": "The board may be left without working firmware.",
                                 "stoppable": False, "relation": "on"}]}
    assert (hold.begun, hold.safe_calls) == (1, 0)
    assert started(rig)[-1] == ("update_handed_over", {"ip": "127.0.0.1", "tag": TAG})
    hold.free.set()
    assert hold.safe.wait(60)
    assert hold.safe_calls == 1


def test_a_second_restart_asks_only_the_close_again(rig, kept, download, applied, hold):
    stage(rig, kept)
    rig.post(RESTART_PATH, RESTART)
    again = rig.post(RESTART_PATH, RESTART)
    assert again.status_code == 200 and again.get_json()["phase"] == "handed_over"
    assert len(applied) == 1 and hold.asked == 2
    assert [entry[0] for entry in started(rig)].count("update_handed_over") == 1
    assert again.get_json()["close"]["work"][0]["target"] == "PORT-A"
    assert refusal(rig.start())[1]["error"] == "busy"
    hold.free.set()


def test_two_restarts_at_once_hand_the_update_over_once(rig, kept, download, applied, hold):
    stage(rig, kept)
    clients = [rig.client(), rig.client()]
    barrier, answers = threading.Barrier(2), []

    def ask(client):
        barrier.wait(30)
        answers.append(client.post(RESTART_PATH, json=RESTART,
                                   headers={"X-CSRF-Token": "fixture"}).status_code)

    threads = [threading.Thread(target=ask, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert answers == [200, 200]
    assert len(applied) == 1 and hold.asked == 2
    hold.free.set()


def test_a_failed_hand_over_keeps_the_update_staged_and_the_app_open(home, rig, kept, download,
                                                                    monkeypatch, hold):
    stage(rig, kept)
    staged = home.program / (NAME + ".new")

    def fails(*args, **kwargs):
        raise su.SelfUpdateError("could not launch the self-update swap helper: a stand-in; "
                                 "update staged but not applied")

    monkeypatch.setattr(su, "apply", fails)
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "not_handed_over",
        "message": "The update could not be handed over: could not launch the self-update swap "
                   "helper: a stand-in; update staged but not applied. v9.9.9 stays downloaded "
                   "and checked, and the program you are running was not changed. You can try "
                   "again."})
    assert rig.read()["phase"] == "staged"
    assert (hold.begun, hold.asked) == (0, 0)
    assert staged.read_bytes() == CHECKED
    assert not [entry for entry in started(rig) if entry[0] == "update_handed_over"]
    calls = []
    monkeypatch.setattr(su, "apply", lambda *args, **kwargs: calls.append(args))
    assert rig.post(RESTART_PATH, RESTART).status_code == 200
    assert calls == [(str(home.exe), str(staged), "windows-x64")]
    assert len(download.calls) == 1, "no second download"
    hold.free.set()


STAGED = "v9.9.9 is downloaded and checked. It is not installed yet."
NOTHING_DONE = " Nothing was put in place, and the program you are running was not changed."
OTHER_OFFER = ("The last check offers v9.10.0, not the downloaded v9.9.9.{done} Download v9.10.0 "
               "to install it.")
NO_OFFER = ("The last check offers no update, not the downloaded v9.9.9.{done} Check for updates "
            "again, and download what it offers.")


def no_longer_taken(tag, done=""):
    """What is said of the staged *tag* when the last check marks it as a release the download
    would refuse as not stable."""
    return (f"{tag} is not marked as a stable release, and the app puts only a stable release in "
            f"place itself.{done} Download it from the release page.")


def changed(message):
    return {"error": "offer_changed", "message": message}


def not_taken(message):
    return {"error": "not_in_place", "message": message}


UNMARKED = without(release(TAG), "prerelease")


@pytest.mark.parametrize("checks, said, refused, applies", [
    ([(TAG,)], STAGED, None, 1),
    ([("v9.10.0",)], OTHER_OFFER.format(done=""), changed(OTHER_OFFER.format(done=NOTHING_DONE)),
     0),
    ([()], NO_OFFER.format(done=""), changed(NO_OFFER.format(done=NOTHING_DONE)), 0),
    ([("v2.0.1",)], NO_OFFER.format(done=""), changed(NO_OFFER.format(done=NOTHING_DONE)), 0),
    ([("v9.10.0",), ()], NO_OFFER.format(done=""), changed(NO_OFFER.format(done=NOTHING_DONE)), 0),
    ([(OSError("offline, a stand-in"),)], STAGED, None, 1),
    ([("not-a-version",)], STAGED, None, 1),
    ([("v9.10.0",), (OSError("offline, a stand-in"),)], OTHER_OFFER.format(done=""),
     changed(OTHER_OFFER.format(done=NOTHING_DONE)), 0),
    ([({**release(TAG), "prerelease": True},)], NO_OFFER.format(done=""),
     changed(NO_OFFER.format(done=NOTHING_DONE)), 0),
    ([(UNMARKED,)], no_longer_taken(TAG), not_taken(no_longer_taken(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "prerelease": None},)], no_longer_taken(TAG),
     not_taken(no_longer_taken(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "prerelease": 0},)], no_longer_taken(TAG),
     not_taken(no_longer_taken(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "prerelease": ""},)], no_longer_taken(TAG),
     not_taken(no_longer_taken(TAG, NOTHING_DONE)), 0),
    ([(UNMARKED,), (OSError("offline, a stand-in"),)], no_longer_taken(TAG),
     not_taken(no_longer_taken(TAG, NOTHING_DONE)), 0),
    ([(UNMARKED,), (TAG,)], STAGED, None, 1),
    ([(without(release(TAG), "draft"),)], not_published(TAG),
     not_taken(not_published(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "draft": None},)], not_published(TAG),
     not_taken(not_published(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "draft": []},)], not_published(TAG),
     not_taken(not_published(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "draft": None, "prerelease": None},)], not_published(TAG),
     not_taken(not_published(TAG, NOTHING_DONE)), 0),
    ([({**release(TAG), "draft": True},)], NO_OFFER.format(done=""),
     changed(NO_OFFER.format(done=NOTHING_DONE)), 0),
], ids=["offered again", "another offered", "none offered", "up to date at its own tag",
        "another, then none",
        "offline", "the list not read", "another, then offline",
        "marked a pre-release", "no longer marked stable", "marked none", "marked zero",
        "marked empty", "not marked, then offline", "not marked, then marked stable",
        "no longer marked published", "marked published none", "marked published empty",
        "neither marked", "marked a draft"])
def test_a_restart_hands_over_only_what_the_last_check_offers(home, rig, kept, download, applied,
                                                              hold, checks, said, refused,
                                                              applies):
    stage(rig, kept)
    for check in checks:
        if check and isinstance(check[0], OSError):
            rig.check(error=check[0])
        else:
            rig.check(*check)
    read = rig.read()
    assert (read["phase"], read["tag"], read["said"]) == ("staged", TAG, said)
    answer = rig.post(RESTART_PATH, RESTART)
    assert len(applied) == applies
    if refused is None:
        assert answer.status_code == 200 and answer.get_json()["phase"] == "handed_over"
        assert applied == [((str(home.exe), str(home.program / (NAME + ".new")), "windows-x64"),
                            {})]
    else:
        assert refusal(answer) == (409, refused)
        assert (rig.read()["phase"], hold.asked) == ("staged", 0)
        assert not [entry for entry in started(rig) if entry[0] == "update_handed_over"]
    hold.free.set()


@pytest.mark.parametrize("flag", [True, "true", 1], ids=["marked so", "by a word", "by a number"])
def test_a_beta_marked_a_pre_release_after_it_was_staged_is_not_handed_over(make, kept, download,
                                                                           applied, flag):
    rig = make(version="2.0.1-beta.1")
    hold = Hold(rig.app)
    rig.check(release(BETA))
    assert rig.start(BETA).status_code == 202
    kept[-1]()
    assert rig.check({**release(BETA), "prerelease": flag}).latest_tag == BETA
    assert rig.read()["said"] == no_longer_taken(BETA)
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (
        409, not_taken(no_longer_taken(BETA, NOTHING_DONE)))
    assert applied == [] and (rig.read()["phase"], hold.asked) == ("staged", 0)
    rig.check(release(BETA))
    assert rig.post(RESTART_PATH, RESTART).status_code == 200 and len(applied) == 1
    hold.free.set()


def test_after_the_offer_moved_on_the_new_offer_is_staged_and_handed_over(home, rig, kept,
                                                                          download, applied,
                                                                          hold):
    stage(rig, kept)
    rig.check("v9.10.0")
    assert rig.post(RESTART_PATH, RESTART).status_code == 409
    assert rig.start("v9.10.0").status_code == 202
    kept[-1]()
    answer = rig.post(RESTART_PATH, RESTART)
    assert (answer.status_code, answer.get_json()["tag"]) == (200, "v9.10.0")
    assert applied == [((str(home.exe),
                         str(home.program / "cyber-controller-v9.10.0-windows-x64.exe.new"),
                         "windows-x64"), {})]
    hold.free.set()


def test_after_a_hand_over_a_new_offer_changes_nothing_that_is_said(rig, kept, download, applied,
                                                                    hold):
    stage(rig, kept)
    assert rig.post(RESTART_PATH, RESTART).status_code == 200
    rig.check("v9.10.0")
    again = rig.post(RESTART_PATH, RESTART)
    assert again.status_code == 200
    assert (again.get_json()["phase"], again.get_json()["said"]) == ("handed_over", HANDED_OVER)
    assert len(applied) == 1
    hold.free.set()


def test_two_restarts_racing_a_new_offer_hand_over_only_what_was_offered_when_asked(
        rig, kept, download, monkeypatch, hold):
    stage(rig, kept)
    seen, seen_lock = [], threading.Lock()
    answered = rig.checker.latest_answered

    def asked():
        view = answered()
        with seen_lock:
            seen.append((threading.get_ident(), "offer", view.result.latest_tag))
        return view

    def apply(*args, **kwargs):
        with seen_lock:
            seen.append((threading.get_ident(), "apply", args[1]))

    monkeypatch.setattr(rig.checker, "latest_answered", asked)
    monkeypatch.setattr(su, "apply", apply)
    barrier, answers, broken = threading.Barrier(3), [], []

    def restart(client):
        barrier.wait(30)
        answers.append(client.post(RESTART_PATH, json=RESTART,
                                   headers={"X-CSRF-Token": "fixture"}).status_code)

    def check():
        barrier.wait(30)
        try:
            rig.check("v9.10.0")
        except BaseException as failed:  # noqa: BLE001 - reported below, on the test's thread
            broken.append(failed)

    threads = [threading.Thread(target=restart, args=(rig.client(),)) for _ in range(2)]
    threads.append(threading.Thread(target=check))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert broken == [] and len(answers) == 2
    applies = [index for index, entry in enumerate(seen) if entry[1] == "apply"]
    assert len(applies) <= 1
    for index in applies:
        thread = seen[index][0]
        before = [entry for entry in seen[:index] if entry[0] == thread and entry[1] == "offer"]
        assert before and before[-1][2] == TAG, seen
    assert rig.read()["phase"] == ("handed_over" if applies else "staged")
    hold.free.set()


GONE = ("v9.9.9 was not installed: {error}the downloaded update is no longer beside the program, "
        "so download it again. The program you are running was not changed.")


@pytest.mark.parametrize("folder", [False, True], ids=["removed", "a folder in its place"])
def test_a_staged_file_that_is_gone_is_not_handed_over(home, rig, kept, download, applied, hold,
                                                       folder):
    stage(rig, kept)
    (home.program / (NAME + ".new")).unlink()
    if folder:
        (home.program / (NAME + ".new")).mkdir()
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "staged_gone", "message": GONE.format(error="")})
    assert applied == [] and (hold.begun, hold.asked) == (0, 0)
    answer = rig.read()
    assert (answer["phase"], answer["said"]) == ("failed", GONE.format(error=""))
    assert refusal(rig.post(RESTART_PATH, RESTART))[1]["error"] == "nothing_staged"
    assert rig.start().status_code == 202


def test_a_staged_file_gone_after_a_refused_hand_over_is_not_tried_again(home, rig, kept,
                                                                         download, monkeypatch,
                                                                         hold):
    stage(rig, kept)
    calls = []

    def refuses(*args, **kwargs):
        calls.append(args)
        raise su.SelfUpdateError("could not launch the self-update swap helper: a stand-in; "
                                 "update staged but not applied")

    monkeypatch.setattr(su, "apply", refuses)
    first = rig.post(RESTART_PATH, RESTART).get_json()
    assert first["error"] == "not_handed_over" and "v9.9.9 stays downloaded" in first["message"]
    (home.program / (NAME + ".new")).unlink()
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "staged_gone", "message": GONE.format(error="")})
    assert len(calls) == 1 and rig.read()["phase"] == "failed"


def test_a_staged_file_gone_when_apply_refused_is_not_said_to_stay(home, rig, kept, download,
                                                                  monkeypatch, hold):
    stage(rig, kept)
    staged = home.program / (NAME + ".new")

    def removed_and_refused(cur_exe, path, key):
        os.remove(path)
        raise su.SelfUpdateError(f"could not inspect {os.path.basename(path)}, a stand-in")

    monkeypatch.setattr(su, "apply", removed_and_refused)
    said = GONE.format(error=f"could not inspect {NAME}.new, a stand-in, and ")
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "staged_gone", "message": said})
    assert not staged.exists()
    assert (rig.read()["phase"], rig.read()["said"]) == ("failed", said)
    assert (hold.begun, hold.asked) == (0, 0)


CHANGED = ("v9.9.9 was not installed: the downloaded update changed after it was checked, so "
           "download it again. The program you are running was not changed.")


def test_a_staged_file_written_again_with_the_checked_bytes_is_handed_over(home, rig, kept,
                                                                           download, applied,
                                                                           hold):
    stage(rig, kept)
    staged = home.program / (NAME + ".new")
    staged.write_bytes(CHECKED)
    assert rig.post(RESTART_PATH, RESTART).status_code == 200
    assert applied == [((str(home.exe), str(staged), "windows-x64"), {})]
    hold.free.set()


@pytest.mark.parametrize("bytes_now", [
    CHECKED[:5] + bytes([CHECKED[5] ^ 1]) + CHECKED[6:],
    CHECKED[:-1],
    bytes(reversed(CHECKED)),
], ids=["one byte changed", "cut short", "replaced by a file of the same size"])
def test_a_staged_file_that_changed_after_it_was_checked_is_not_handed_over(home, rig, kept,
                                                                           download, applied,
                                                                           hold, bytes_now):
    stage(rig, kept)
    staged = home.program / (NAME + ".new")
    staged.write_bytes(bytes_now)
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {"error": "staged_changed",
                                                              "message": CHANGED})
    assert applied == [] and (hold.begun, hold.asked) == (0, 0)
    assert staged.read_bytes() == bytes_now, "nothing is removed on its own"
    answer = rig.read()
    assert (answer["phase"], answer["said"]) == ("failed", CHANGED)
    assert not [entry for entry in started(rig) if entry[0] == "update_handed_over"]
    assert refusal(rig.post(RESTART_PATH, RESTART))[1]["error"] == "nothing_staged"
    assert rig.start().status_code == 202
    kept[-1]()
    assert rig.post(RESTART_PATH, RESTART).status_code == 200 and len(applied) == 1
    hold.free.set()


def test_a_staged_file_replaced_between_two_restarts_is_not_handed_over(home, rig, kept,
                                                                       download, monkeypatch,
                                                                       hold):
    stage(rig, kept)
    calls = []

    def refuses(*args, **kwargs):
        calls.append(args)
        raise su.SelfUpdateError("could not launch the self-update swap helper: a stand-in; "
                                 "update staged but not applied")

    monkeypatch.setattr(su, "apply", refuses)
    assert rig.post(RESTART_PATH, RESTART).get_json()["error"] == "not_handed_over"
    (home.program / (NAME + ".new")).write_bytes(b"another program, a stand-in")
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {"error": "staged_changed",
                                                              "message": CHANGED})
    assert len(calls) == 1 and rig.read()["phase"] == "failed"


def test_a_staged_file_that_cannot_be_read_again_is_not_handed_over(home, rig, kept, download,
                                                                   applied, monkeypatch, hold):
    stage(rig, kept)

    def unreadable(path, *args):
        raise PermissionError(13, "a stand-in")

    monkeypatch.setattr(su, "sha256_file", unreadable)
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "not_handed_over",
        "message": "The update could not be handed over: it could not be read again ([Errno 13] "
                   "a stand-in). v9.9.9 stays downloaded, and the program you are running was "
                   "not changed. You can try again."})
    assert applied == [] and (hold.begun, hold.asked) == (0, 0)
    assert rig.read()["phase"] == "staged"


@pytest.mark.parametrize("phase", ["idle", "downloading", "failed"])
def test_nothing_is_handed_over_before_a_checked_update_is_staged(rig, kept, download, hold,
                                                                  phase):
    if phase != "idle":
        rig.check(TAG)
        rig.start()
    if phase == "failed":
        def fails(progress):
            raise su.SelfUpdateError("a stand-in")

        download.during = fails
        kept[0]()
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "nothing_staged", "message": "Nothing is downloaded yet."})
    assert (hold.begun, hold.asked) == (0, 0)


@pytest.mark.parametrize("options, ask, error", [
    ({}, {"addr": "192.0.2.7"}, "not_here"),
    ({}, {"headers": {"X-Forwarded-For": "203.0.113.9"}}, "not_here"),
    ({"local": False}, {}, "not_here"),
    ({"desktop": False}, {}, "not_in_window"),
])
def test_a_restart_not_asked_in_the_window_at_this_computer_is_refused(make, options, ask, error):
    rig = make(**options)
    Hold(rig.app).hold.close_when_safe = refuse("the close")
    answer = rig.post(RESTART_PATH, RESTART, **ask)
    assert (answer.status_code, answer.get_json()["error"]) == (403, error)
    if error == "not_here":
        assert answer.get_json()["message"] == (
            "An update is installed only at this computer, in the app's own window. Nothing "
            "was handed over.")


def test_a_restart_asked_of_a_hold_with_no_window_hands_nothing_over(home, rig, kept, download,
                                                                     applied):
    stage(rig, kept)
    bare = DesktopCloseHold(lambda: (), refuse("the begin of a close"))
    bare.close_when_safe = refuse("the close")
    rig.app.extensions["cc_close_hold"] = bare
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (403, {"error": "not_in_window",
                                                              "message": NOT_IN_WINDOW})
    assert applied == [] and rig.read()["phase"] == "staged"
    assert not [entry for entry in started(rig) if entry[0] == "update_handed_over"]
    assert (home.program / (NAME + ".new")).read_bytes() == CHECKED
    hold = Hold(rig.app)
    hold.free.set()
    answer = rig.post(RESTART_PATH, RESTART)
    assert (answer.status_code, answer.get_json()["phase"]) == (200, "handed_over")
    assert len(applied) == 1 and hold.asked == 1
    assert hold.safe.wait(60)


@pytest.mark.parametrize("body", [{}, {"confirm": "yes"}, {**RESTART, "path": "C:/x.exe"},
                                  ["restart-to-install"]])
def test_a_restart_names_only_its_yes(rig, body):
    Hold(rig.app).hold.close_when_safe = refuse("the close")
    assert refusal(rig.post(RESTART_PATH, body)) == (400, {
        "error": "invalid", "message": 'Send {"confirm": "restart-to-install"}, and nothing else.'})


RESTART_ORDER = ("sign-in", "csrf", "here", "window", "body", "phase")
RESTART_REFUSED = {"sign-in": (401, None), "csrf": (403, None), "here": (403, "not_here"),
                   "window": (403, "not_in_window"), "body": (400, "invalid"),
                   "phase": (409, "nothing_staged")}


@pytest.mark.parametrize("level", RESTART_ORDER)
def test_each_refusal_of_a_restart_answers_before_anything_after_it_is_asked(make, monkeypatch,
                                                                           level):
    def upto(name):
        return RESTART_ORDER.index(level) <= RESTART_ORDER.index(name)

    rig = make(desktop=not upto("window"))
    Hold(rig.app).hold.close_when_safe = refuse("the close")
    if upto("csrf"):
        monkeypatch.setattr(update_install_api.gate_api, "made_here", refuse("made_here"))
    for name in ("current_exe", "platform_key"):
        monkeypatch.setattr(su, name, refuse(name))
    body = {**RESTART, "tag": TAG} if upto("body") else RESTART
    answer = rig.post(RESTART_PATH, body, csrf=not upto("csrf"), signed_in=level != "sign-in",
                      addr="192.0.2.7" if upto("here") else "127.0.0.1")
    status, error = RESTART_REFUSED[level]
    assert answer.status_code == status
    if error is not None:
        assert answer.get_json()["error"] == error


def test_no_answer_promises_a_way_back_where_no_copy_is_kept():
    said = [value for name, value in vars(update_install_api).items()
            if not name.startswith("__") and name != "KEPT_COPY"]
    words = [value for value in said if isinstance(value, str)]
    words += [text for value in said if isinstance(value, dict) for text in value.values()]
    assert any("keeps no copy" in text for text in words), "the words were not read"
    promise = re.compile(r"\b(back|restor\w*|undo\w*|roll\w*|revert\w*|previous|old version)\b",
                         re.IGNORECASE)
    for text in words:
        assert not promise.search(text), text


NOTICE_PATH = PATH + "/notice"


@pytest.fixture
def leftovers(home):
    """A notice, a staged update, a part file and launch settings beside the stand-in program."""
    home.notice.write_bytes(b"update did not apply - a stand-in")
    files = {home.program / (NAME + ".new"): CHECKED,
             home.program / (NAME + ".part"): b"part of a download, a stand-in",
             Path(relaunch_args.sidecar_path(str(home.exe), "a" * 32)): b"[]"}
    for path, data in files.items():
        path.write_bytes(data)
    return files


@pytest.mark.parametrize("desktop", [True, False], ids=["window", "browser at this computer"])
def test_a_dismiss_removes_the_notice_and_nothing_else(home, make, leftovers, desktop):
    rig = make(desktop=desktop)
    assert rig.read()["last_update_not_applied"] == "update did not apply - a stand-in"
    answer = rig.post(NOTICE_PATH, {})
    assert answer.status_code == 200
    assert answer.get_json()["last_update_not_applied"] is None
    assert not home.notice.exists()
    for path, data in leftovers.items():
        assert path.read_bytes() == data
    assert home.exe.read_bytes() == b"the running build, a stand-in that is never run"


@pytest.mark.parametrize("options, ask", [
    ({}, {"addr": "192.0.2.7"}),
    ({}, {"headers": {"X-Forwarded-For": "203.0.113.9"}}),
    ({"local": False}, {}),
])
def test_a_dismiss_not_asked_at_this_computer_leaves_the_notice(home, make, leftovers,
                                                              monkeypatch, options, ask):
    monkeypatch.setattr(su, "clear_failed_update", refuse("the dismiss"))
    assert refusal(make(**options).post(NOTICE_PATH, {}, **ask)) == (403, {
        "error": "not_here",
        "message": "The notice of an update that was not put in place is dismissed only at this "
                   "computer. It was not dismissed."})
    assert home.notice.exists()


def test_a_source_copy_has_no_notice_to_dismiss(home, rig, leftovers, monkeypatch):
    monkeypatch.setattr(su, "is_frozen", lambda: False)
    monkeypatch.setattr(su, "clear_failed_update", refuse("the dismiss"))
    assert refusal(rig.post(NOTICE_PATH, {})) == (409, {
        "error": "not_built",
        "message": "This copy runs from source, and only a built copy has this notice. Nothing "
                   "was removed."})
    assert home.notice.exists()


@pytest.mark.parametrize("body", [{"notice": "all"}, {"path": str(Path("C:/x.new"))}, [], None])
def test_a_dismiss_names_nothing(home, rig, leftovers, body):
    assert refusal(rig.post(NOTICE_PATH, body)) == (400, {
        "error": "invalid", "message": "Send {}, and nothing else."})
    assert home.notice.exists()


NOTICE_ORDER = ("sign-in", "csrf", "here", "body", "frozen")
NOTICE_REFUSED = {"sign-in": (401, None), "csrf": (403, None), "here": (403, "not_here"),
                  "body": (400, "invalid"), "frozen": (409, "not_built")}


@pytest.mark.parametrize("level", NOTICE_ORDER)
def test_each_refusal_of_a_dismiss_answers_before_anything_after_it_is_asked(home, make,
                                                                           leftovers,
                                                                           monkeypatch, level):
    def upto(name):
        return NOTICE_ORDER.index(level) <= NOTICE_ORDER.index(name)

    rig = make()
    monkeypatch.setattr(su, "clear_failed_update", refuse("the dismiss"))
    if upto("csrf"):
        monkeypatch.setattr(update_install_api.gate_api, "made_here", refuse("made_here"))
    monkeypatch.setattr(su, "is_frozen", (lambda: False) if level == "frozen"
                        else refuse("is_frozen"))
    answer = rig.post(NOTICE_PATH, {"notice": "all"} if upto("body") else {},
                      csrf=not upto("csrf"), signed_in=level != "sign-in",
                      addr="192.0.2.7" if upto("here") else "127.0.0.1")
    status, error = NOTICE_REFUSED[level]
    assert answer.status_code == status
    if error is not None:
        assert answer.get_json()["error"] == error
    assert home.notice.exists()


BACK_PATH = PATH + "/go-back"
RUNNING = "2.1.0"
KEPT_NAME = "CyberController.previous.exe"
BEFORE = b"the program from before, a stand-in that is never run"
BACK = {"confirm": "go-back", "from": RUNNING, "to": "2.0.1"}
KEEPS = ("Installing an update replaces the program on this computer. The program it replaces is "
         "kept beside the new one as CyberController.previous.exe, in the place of the copy kept "
         "by the update before. If the new version does not start, CyberController.previous.exe "
         "is the version from before, and the release page has every build.")
KEPT_AS = "Version 2.0.1 of the program is kept beside it as CyberController.previous.exe."
UNNAMED = ("A copy of the program is kept beside it as CyberController.previous.exe: the copy "
           "kept from before the last update. The app has no record of which version it is, so "
           "it does not put it back itself.")
GOING_BACK = ("Version 2.0.1, the kept copy, is put in place when Cyber Controller closes, and "
              "the app starts again. Whether it was put in place is known only at the next start.")
NOT_PUT = ("The last update was not put in place: the program could not be replaced. The program "
           "in place is the one from before the update.")
NOT_GONE_BACK = ("Going back to the kept version was not done: the program could not be replaced. "
                 "The program in place is the one from before.")
NO_COPY = {
    "source": "This copy runs from source. The app replaces no program here, and keeps no copy "
              "of one.",
    "onedir": "The app keeps no copy of the program a new installer replaces.",
    "unknown": "This copy does not replace itself, and it keeps no copy of a program.",
    "system": "On this system the app keeps no copy of a program an update replaces.",
}
#: A word that says a copy is kept, or that the program from before can be had again.
PROMISE = re.compile(r"\b(back|restor\w*|undo\w*|roll\w*|revert\w*|previous|old version|kept)\b",
                     re.IGNORECASE)


@pytest.fixture
def records(home, monkeypatch):
    """The app's own folder inside the test's folder, and this build as version 2.1.0."""
    monkeypatch.setattr(installed, "_CONFIG_DIR", home.root / "app-home")
    monkeypatch.setattr(update_install_api, "__version__", RUNNING)
    return home.root / "app-home"


def keep(home, data=BEFORE, version="2.0.1"):
    """A kept copy beside the stand-in program, recorded as *version* when one is given."""
    path = home.program / KEPT_NAME
    path.write_bytes(data)
    if version is not None:
        installed.record_kept_copy(hashlib.sha256(data).hexdigest(), version)
    return path


@pytest.fixture
def gone_back(monkeypatch):
    calls = []
    monkeypatch.setattr(su, "go_back", lambda *args, **kwargs: calls.append((args, kwargs)))
    return calls


def test_with_no_kept_copy_the_read_names_none_and_offers_no_way_to_one(records, rig):
    answer = rig.read()
    assert answer["replaces"] == KEEPS
    assert answer["kept"] is None and answer["go_back"] is None
    assert answer["not_applied"] is None


def test_a_kept_copy_is_named_with_the_version_the_app_recorded_for_its_bytes(home, records, rig):
    keep(home)
    answer = rig.read()
    assert answer["kept"] == {"name": KEPT_NAME, "version": "2.0.1", "said": KEPT_AS}
    assert answer["go_back"] == {"from": "2.1.0", "to": "2.0.1"}


@pytest.mark.parametrize("recorded", [False, True], ids=["no record", "a record of other bytes"])
def test_a_kept_copy_with_no_record_is_the_copy_from_before_the_last_update_and_no_number(
        home, records, rig, recorded):
    keep(home, version=None)
    if recorded:
        installed.record_kept_copy(hashlib.sha256(b"other bytes").hexdigest(), "2.0.1")
    answer = rig.read()
    assert answer["kept"] == {"name": KEPT_NAME, "version": None, "said": UNNAMED}
    assert not re.search(r"\d", answer["kept"]["said"])
    assert answer["go_back"] is None


def test_a_folder_with_the_kept_copys_name_is_no_kept_copy(home, records, rig):
    (home.program / KEPT_NAME).mkdir()
    answer = rig.read()
    assert answer["kept"] is None and answer["go_back"] is None


def test_the_kept_copy_is_read_whole_once_and_again_when_it_has_changed(home, records, rig,
                                                                       monkeypatch):
    path, reads, read_whole = keep(home), [], su.sha256_file

    def counted(name, *args):
        reads.append(name)
        return read_whole(name, *args)

    monkeypatch.setattr(su, "sha256_file", counted)
    assert [rig.read()["kept"]["version"] for _ in range(3)] == ["2.0.1"] * 3
    assert reads == [str(path)]
    path.write_bytes(BEFORE + b", and changed since")
    assert rig.read()["kept"] == {"name": KEPT_NAME, "version": None, "said": UNNAMED}
    assert reads == [str(path)] * 2


def no_build(*args, **kwargs):
    raise su.SelfUpdateError("no published build for this machine (Windows/ARM64); download "
                             "the right build from the release page")


@pytest.mark.parametrize("kind, platform, words", [
    ("source", "windows-x64", NO_COPY["source"]),
    ("onedir", "windows-x64", NO_COPY["onedir"]),
    ("unknown", "windows-x64", NO_COPY["unknown"]),
    ("onefile", "linux-x64", NO_COPY["system"]),
    ("onefile", "macos-arm64", NO_COPY["system"]),
    ("onefile", None, NO_COPY["system"]),
], ids=["source", "installed", "unknown", "linux", "macos", "no published build"])
def test_a_copy_that_keeps_none_says_only_that_and_offers_no_way_to_one(
        home, records, make, monkeypatch, gone_back, kind, platform, words):
    """Even with a file of the kept copy's name beside it, and a record of that file."""
    keep(home)
    home.notice.write_bytes(b"update did not apply - a stand-in")
    monkeypatch.setattr(su, "is_frozen", lambda: kind != "source")
    monkeypatch.setattr(su, "installed_kind", lambda: kind)
    monkeypatch.setattr(su, "platform_key", (lambda *a, **k: platform) if platform else no_build)
    rig = make()
    answer = rig.read()
    assert answer["replaces"] == words
    assert answer["in_place"] is False and answer["kept"] is None and answer["go_back"] is None
    asked = refusal(rig.post(BACK_PATH, BACK))
    assert asked == (409, {"error": "no_copy_kept", "message": words + " Nothing was changed."})
    said = [text for text in [*answer.values(), asked[1]["message"]] if isinstance(text, str)]
    assert len(said) >= 5 and not [text for text in said if PROMISE.search(text)]
    assert gone_back == []


def test_a_browser_is_shown_the_kept_copy_and_is_offered_no_way_to_it(home, records, make,
                                                                     gone_back):
    keep(home)
    rig = make(desktop=False)
    answer = rig.read()
    assert answer["replaces"] == KEEPS and answer["kept"]["said"] == KEPT_AS
    assert answer["go_back"] is None
    assert refusal(rig.post(BACK_PATH, BACK)) == (403, {
        "error": "not_in_window",
        "message": "The program is changed only from the app's own window. Nothing was changed."})
    assert gone_back == []


@pytest.mark.parametrize("left, words", [
    (b'update did not apply - could not replace the running binary. staged update left at '
     b'"C:\\x\\a.new"\r\n', NOT_PUT),
    (b'going back did not apply - could not replace the running binary. kept copy left at '
     b'"C:\\x\\a.previous.exe"\r\n', NOT_GONE_BACK),
    (b"update relaunch could not restore your launch settings (io). Start the app again with "
     b"your usual options.",
     "After the program was last changed, the app could not start again with the options it "
     "was started with. The version shown above is the program in place."),
    (b"words the app did not write",
     "The last change of the program left a notice the app cannot read. The version shown "
     "above is the program in place."),
], ids=["an update", "a going back", "a relaunch", "another"])
def test_a_notice_is_said_in_plain_words_and_stays(home, records, rig, left, words):
    home.notice.write_bytes(left)
    assert rig.read()["not_applied"] == rig.read()["not_applied"] == words
    assert home.notice.read_bytes() == left


@pytest.mark.parametrize("going_back, words", [(False, NOT_PUT), (True, NOT_GONE_BACK)],
                         ids=["an update", "a going back"])
def test_the_notice_the_helper_writes_is_one_the_read_knows(home, records, rig, going_back,
                                                           words):
    script = su.win_swap_script(1, str(home.exe) + ".new", str(home.exe), going_back=going_back)
    (note,) = [line.partition('" echo ')[2] for line in script.split("\r\n")
               if line.startswith('>"')]
    home.notice.write_text(note + "\n", encoding="ascii")
    assert rig.read()["not_applied"] == words


def test_a_restart_sets_the_running_program_aside_before_it_hands_the_update_over(
        home, records, rig, kept, download, monkeypatch, hold):
    stage(rig, kept)
    before, aside, seen = keep(home).read_bytes(), home.program / (KEPT_NAME + ".new"), []
    monkeypatch.setattr(su, "apply", lambda *args, **kwargs: seen.append(aside.read_bytes()))
    assert rig.post(RESTART_PATH, RESTART).status_code == 200
    assert seen == [home.exe.read_bytes()], "set aside whole before the hand-over"
    assert installed.kept_copies() == {
        hashlib.sha256(home.exe.read_bytes()).hexdigest(): su.__version__,
        hashlib.sha256(before).hexdigest(): "2.0.1"}
    assert (home.program / KEPT_NAME).read_bytes() == before, "the helper replaces it, not this"
    hold.free.set()


def test_a_hand_over_that_fails_drops_what_it_set_aside_and_leaves_the_kept_copy(
        home, records, rig, kept, download, monkeypatch, hold):
    stage(rig, kept)
    before = keep(home).read_bytes()

    def fails(*args, **kwargs):
        raise su.SelfUpdateError("could not launch the self-update swap helper: a stand-in")

    monkeypatch.setattr(su, "apply", fails)
    assert rig.post(RESTART_PATH, RESTART).status_code == 409
    assert beside(home) == sorted(["CyberController.exe", KEPT_NAME, NAME + ".new"])
    assert (home.program / KEPT_NAME).read_bytes() == before
    assert rig.read()["kept"]["version"] == "2.0.1"


def test_an_update_is_not_handed_over_when_the_running_program_cannot_be_kept(
        home, records, rig, kept, download, applied, monkeypatch, hold):
    stage(rig, kept)

    def full(*args, **kwargs):
        raise su.SelfUpdateError("could not keep a copy of the running program: a stand-in")

    monkeypatch.setattr(su, "keep_running_program", full)
    assert refusal(rig.post(RESTART_PATH, RESTART)) == (409, {
        "error": "not_handed_over",
        "message": "The update could not be handed over: could not keep a copy of the running "
                   "program: a stand-in. v9.9.9 stays downloaded and checked, and the program "
                   "you are running was not changed. You can try again."})
    assert applied == [] and rig.read()["phase"] == "staged"
    assert (hold.begun, hold.asked) == (0, 0)


def test_going_back_hands_the_kept_copy_over_once_and_the_close_hold_decides(
        home, records, rig, gone_back, hold):
    keep(home)
    rig.check(TAG)
    answer = rig.post(BACK_PATH, BACK)
    assert answer.status_code == 200
    assert gone_back == [((str(home.exe), "windows-x64"), {})]
    body = answer.get_json()
    assert (body["phase"], body["tag"], body["said"]) == ("going_back", "2.0.1", GOING_BACK)
    assert body["go_back"] is None and body["kept"]["version"] == "2.0.1"
    assert body["close"]["requested"] is True and body["close"]["waiting"] is True
    assert (hold.begun, hold.asked, hold.safe_calls) == (1, 1, 0)
    assert started(rig) == [("update_go_back_handed_over",
                             {"ip": "127.0.0.1", "running": "2.1.0", "kept": "2.0.1"})]

    again = rig.post(BACK_PATH, BACK)
    assert again.status_code == 200 and again.get_json()["phase"] == "going_back"
    assert len(gone_back) == 1 and hold.asked == 2 and len(started(rig)) == 1
    assert refusal(rig.start()) == (409, {"error": "busy", "message": GOING_BACK})
    assert refusal(rig.post(RESTART_PATH, RESTART))[1]["error"] == "nothing_staged"
    hold.free.set()
    assert hold.safe.wait(60)
    assert hold.safe_calls == 1


def test_going_back_while_an_update_is_staged_leaves_the_update_staged(home, records, rig, kept,
                                                                      download, applied,
                                                                      gone_back, hold):
    stage(rig, kept)
    keep(home)
    assert rig.read()["go_back"] == {"from": "2.1.0", "to": "2.0.1"}
    assert rig.post(BACK_PATH, BACK).status_code == 200
    assert len(gone_back) == 1 and applied == []
    assert (home.program / (NAME + ".new")).read_bytes() == CHECKED
    hold.free.set()


@pytest.mark.parametrize("options, ask, error", [
    ({}, {"addr": "192.0.2.7"}, "not_here"),
    ({}, {"headers": {"X-Forwarded-For": "203.0.113.9"}}, "not_here"),
    ({"local": False}, {}, "not_here"),
    ({"desktop": False}, {}, "not_in_window"),
    ({"window": False}, {}, "not_in_window"),
])
def test_a_going_back_not_asked_in_the_window_at_this_computer_is_refused(
        home, records, make, gone_back, options, ask, error):
    keep(home)
    rig = make(**options)
    if options != {"window": False}:
        Hold(rig.app).hold.close_when_safe = refuse("the close")
    answer = rig.post(BACK_PATH, BACK, **ask)
    assert (answer.status_code, answer.get_json()["error"]) == (403, error)
    if error == "not_here":
        assert answer.get_json()["message"] == (
            "The program is changed only at this computer, in the app's own window. Nothing "
            "was changed.")
    assert gone_back == []


@pytest.mark.parametrize("body", [
    {}, {"confirm": "go-back"}, {**BACK, "path": "C:/x.exe"}, {**BACK, "confirm": "yes"},
    {**BACK, "to": 7}, {**BACK, "from": None}, {"confirm": "go-back", "to": "2.0.1"},
    ["go-back"], None])
def test_a_going_back_names_only_its_yes_and_the_two_versions(home, records, rig, gone_back,
                                                             body):
    keep(home)
    assert refusal(rig.post(BACK_PATH, body)) == (400, {
        "error": "invalid",
        "message": 'Send {"confirm": "go-back", "from": the version running, "to": the version '
                   'kept}, and nothing else.'})
    assert gone_back == []


@pytest.mark.parametrize("body, words", [
    ({**BACK, "to": "2.0.0"}, "2.1.0 and the kept copy is 2.0.1"),
    ({**BACK, "from": "2.0.9"}, "2.1.0 and the kept copy is 2.0.1"),
], ids=["another kept version", "another running version"])
def test_a_going_back_confirmed_for_other_versions_is_refused(home, records, rig, gone_back,
                                                             hold, body, words):
    keep(home)
    status, answer = refusal(rig.post(BACK_PATH, body))
    assert (status, answer["error"]) == (409, "moved_on")
    assert answer["message"] == (
        f"The program running is version {words}, not what was confirmed. Nothing was "
        "changed. Read the card again.")
    assert gone_back == [] and (hold.begun, hold.asked) == (0, 0)


@pytest.mark.parametrize("now, error", [
    (None, "nothing_kept"), (BEFORE[:-1] + b"!", "not_recorded"), (b"", "not_recorded")],
    ids=["gone", "one byte changed", "emptied"])
def test_a_kept_copy_that_is_not_the_bytes_the_app_recorded_is_not_handed_over(
        home, records, rig, gone_back, hold, now, error):
    path = keep(home)
    assert rig.read()["go_back"] == {"from": "2.1.0", "to": "2.0.1"}
    if now is None:
        path.unlink()
    else:
        path.write_bytes(now)
    status, answer = refusal(rig.post(BACK_PATH, BACK))
    assert (status, answer["error"]) == (409, error)
    assert answer["message"].endswith(" Nothing was changed.")
    assert gone_back == [] and (hold.begun, hold.asked) == (0, 0)
    assert rig.read()["phase"] == "idle"


def test_a_kept_copy_that_cannot_be_read_again_is_not_handed_over(home, records, rig, gone_back,
                                                                 hold, monkeypatch):
    keep(home)
    assert rig.read()["go_back"] == {"from": "2.1.0", "to": "2.0.1"}

    def unread(path, *args):
        raise PermissionError(13, "a stand-in: held by another program")

    monkeypatch.setattr(su, "sha256_file", unread)
    assert refusal(rig.post(BACK_PATH, BACK)) == (409, {
        "error": "not_read",
        "message": "The kept copy could not be read ([Errno 13] a stand-in: held by another "
                   "program). Nothing was changed."})
    assert gone_back == [] and (hold.begun, hold.asked) == (0, 0)


def test_a_going_back_the_helper_refuses_changes_nothing_and_can_be_asked_again(
        home, records, rig, monkeypatch, hold):
    keep(home)

    def fails(*args, **kwargs):
        raise su.SelfUpdateError("could not launch the self-update swap helper: a stand-in; "
                                 "the kept copy was not put in place")

    monkeypatch.setattr(su, "go_back", fails)
    assert refusal(rig.post(BACK_PATH, BACK)) == (409, {
        "error": "not_handed_over",
        "message": "The kept version could not be handed over: could not launch the "
                   "self-update swap helper: a stand-in; the kept copy was not put in place. "
                   "The program you are running was not changed. You can try again."})
    assert rig.read()["phase"] == "idle" and (hold.begun, hold.asked) == (0, 0)
    assert rig.read()["go_back"] == {"from": "2.1.0", "to": "2.0.1"}
    assert started(rig) == []
    calls = []
    monkeypatch.setattr(su, "go_back", lambda *args: calls.append(args))
    assert rig.post(BACK_PATH, BACK).status_code == 200 and len(calls) == 1
    hold.free.set()


BACK_ORDER = ("sign-in", "csrf", "here", "window", "kind", "body", "busy", "kept", "record",
              "versions", "helper")
BACK_REFUSED = {"sign-in": (401, None), "csrf": (403, None), "here": (403, "not_here"),
                "window": (403, "not_in_window"), "kind": (409, "no_copy_kept"),
                "body": (400, "invalid"), "busy": (409, "busy"), "kept": (409, "nothing_kept"),
                "record": (409, "not_recorded"), "versions": (409, "moved_on"),
                "helper": (409, "not_handed_over")}


@pytest.mark.parametrize("level", BACK_ORDER)
def test_each_refusal_of_a_going_back_answers_before_anything_after_it_is_asked(
        home, records, make, monkeypatch, level):
    """Several checks fail at once. A later check raises if the route reaches it before
    refusing the request."""
    def upto(name):
        return BACK_ORDER.index(level) <= BACK_ORDER.index(name)

    def helper(*args, **kwargs):
        raise su.SelfUpdateError("a stand-in")

    rig = make(desktop=not upto("window"))
    Hold(rig.app).hold.close_when_safe = refuse("the close")
    monkeypatch.setattr(su, "go_back", helper if level == "helper" else refuse("the helper"))
    monkeypatch.setattr(su, "keep_running_program", refuse("setting the program aside"))
    if not upto("kept"):
        keep(home, version=None if level == "record" else "2.0.1")
    if level == "busy":
        monkeypatch.setattr(su, "stage", refuse("the download"))
        monkeypatch.setattr(update_install_api, "_start", lambda work: None)
        rig.check(TAG)
        assert rig.start().status_code == 202
    if upto("csrf"):
        monkeypatch.setattr(update_install_api.gate_api, "made_here", refuse("made_here"))
    if level == "kind":
        monkeypatch.setattr(su, "installed_kind", lambda: "onedir")
    elif upto("window"):
        for name in ("installed_kind", "platform_key"):
            monkeypatch.setattr(su, name, refuse(name))
    if upto("busy"):
        for name in ("current_exe", "kept_copy_path", "sha256_file"):
            monkeypatch.setattr(su, name, refuse(name))
    if upto("kept"):
        monkeypatch.setattr(installed, "kept_copy_version", refuse("the record"))
    body = {**BACK, "to": "2.0.0"} if level == "versions" else BACK
    body = {**body, "path": "C:/x.exe"} if upto("body") else body
    answer = rig.post(BACK_PATH, body, csrf=not upto("csrf"), signed_in=level != "sign-in",
                      addr="192.0.2.7" if upto("here") else "127.0.0.1")
    status, error = BACK_REFUSED[level]
    assert answer.status_code == status
    if error is not None:
        assert answer.get_json()["error"] == error
    assert not [entry for entry in started(rig) if entry[0] == "update_go_back_handed_over"]


def test_going_back_through_the_real_hand_over_gives_the_helper_the_kept_copy(
        home, records, rig, monkeypatch, hold):
    """The route down to the start of the helper, which is a recorder: the script it is given
    moves the kept copy over the program and the set-aside program into the kept copy's place."""
    before = img.image_for("windows-x64")
    path, scripts = keep(home, before), []

    def helper(argv, **kwargs):
        with open(argv[-1], "rb") as fh:
            scripts.append(fh.read().decode(su._oem_encoding()))
        os.remove(argv[-1])
        return object()

    monkeypatch.setattr(su, "subprocess", SimpleNamespace(Popen=helper))
    running = home.exe.read_bytes()
    assert rig.post(BACK_PATH, BACK).status_code == 200
    assert scripts == [su.win_swap_script(os.getpid(), str(path), str(home.exe), going_back=True)]
    assert f'move /Y "{path}" "{home.exe}" >nul' in scripts[0]
    assert f'move /Y "{path}.new" "{path}" >nul' in scripts[0]
    assert (home.program / (KEPT_NAME + ".new")).read_bytes() == running
    assert home.exe.read_bytes() == running and path.read_bytes() == before
    assert installed.kept_copies() == {hashlib.sha256(running).hexdigest(): su.__version__,
                                       hashlib.sha256(before).hexdigest(): "2.0.1"}
    hold.free.set()
