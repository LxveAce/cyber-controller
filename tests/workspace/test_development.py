"""Which GUI opens after sign-in: the workspace when running the source and in a packaged
prerelease, the existing pages in a packaged final release, with the override, the switch and
the Appearance rollback each tried in a signed-in app."""

import json
import sys
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from src import version as app_version
from src.config import settings as app_settings
from src.ui.web import activity_words
from src.ui.web.workspace.kit import development, routes
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in

APPEARANCE = "/work/settings/appearance"
POLICY = "/api/work/development"
CHOOSE = "development.choose"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.delenv(development.SWITCH, raising=False)


def policy(build=None, environ=None, saved=None, **config):
    if build is not None:
        config[development.BUILD] = build
    return development.describe(config, environ or {}, lambda: saved)


def shown(policy):
    return policy.gui, policy.set_by, policy.served


@contextmanager
def signed_in(build=None, **config):
    with factory() as app:
        if build is not None:
            app.config[development.BUILD] = build
        app.config.update(config)
        field = app.extensions["cc_field"]
        field.audit = Mock()
        # The existing pages list live ports. Give them none and keep the factory's own check.
        refuse = field.device_manager.scan_ports
        field.device_manager.scan_ports = Mock(return_value=[])
        try:
            client, headers = sign_in(app)
            yield app, client, headers
        finally:
            field.device_manager.scan_ports = refuse


def workspace(response):
    return response.status_code == 200 and b'id="workspace-config"' in response.data


def existing(response):
    return (response.status_code == 200 and b"workspace-config" not in response.data
            and b"reform.js" in response.data)


def opened(client, path="/"):
    response = client.get(path, follow_redirects=True)
    assert workspace(response) or existing(response), path
    return "workspace" if workspace(response) else "existing"


def choose(client, headers, gui):
    _, boot, _ = bootstrap(client, APPEARANCE)
    body = dict(id=CHOOSE, request={"gui": gui}, documentId=boot["documentId"],
                revision=boot["revision"], registryRevision=client.get(COMMANDS).json["revision"])
    challenge = client.post(INVOKE, headers=headers, json=body)
    if challenge.status_code != 428:
        return challenge
    confirm = {"X-Workspace-Decision": challenge.json["decision"], "X-Workspace-Confirm": "true"}
    return client.post(INVOKE, headers=headers | confirm, json=body)


def kept():
    return json.loads(app_settings.SETTINGS_PATH.read_text("utf-8"))["interface"].get("gui")


def test_a_development_build_or_a_prerelease_opens_the_workspace_and_a_release_does_not():
    for build in ("development", "prerelease"):
        assert shown(policy(build)) == ("workspace", "build", True)
        assert development.served({development.BUILD: build}, {})
    for build in ("release", None, "nightly"):
        assert shown(policy(build)) == ("existing", "build", False)
        assert policy(build).build == "release"
    assert not development.served({}, {})


def test_the_override_and_the_switch_work_both_ways_in_every_build():
    for build in ("development", "prerelease", "release"):
        on, off = policy(build, WORKSPACE_ENABLED=True), policy(build, WORKSPACE_ENABLED=False)
        assert shown(on) == ("workspace", "config", True)
        assert shown(off) == ("existing", "config", False)
        assert shown(policy(build, {"CC_WORKSPACE": "1"})) == ("workspace", "environment", True)
        assert shown(policy(build, {"CC_WORKSPACE": "0"})) == ("existing", "environment", False)
        # The configuration is more specific than the environment.
        both = policy(build, {"CC_WORKSPACE": "0"}, WORKSPACE_ENABLED=True)
        assert shown(both) == ("workspace", "config", True)
        for value in ("yes", "", "true"):
            assert policy(build, {"CC_WORKSPACE": value}).set_by == "build"
        assert policy(build, WORKSPACE_ENABLED="1").set_by == "build"
        assert not on.changeable and not off.changeable


def test_choosing_the_existing_pages_rolls_back_a_development_build_or_a_prerelease_only():
    for build in ("development", "prerelease"):
        rolled = policy(build, saved="existing")
        assert shown(rolled) == ("existing", "setting", True) and rolled.changeable
        for saved in ("workspace", None, "other"):
            assert shown(policy(build, saved=saved)) == ("workspace", "build", True)
        switched = policy(build, {"CC_WORKSPACE": "1"}, saved="existing")
        assert shown(switched) == ("workspace", "environment", True) and not switched.changeable
    # A choice made while running the source never changes a release on the same computer.
    assert shown(policy("release", saved="workspace")) == ("existing", "build", False)


@pytest.mark.parametrize("version, packaged", [
    ("2.1.0", "release"), ("3.0.0", "release"), ("2.1.0-alpha.1", "prerelease"),
    ("2.1.0-beta.2", "prerelease"), ("2.1.0-rc.1", "prerelease"),
])
def test_a_source_run_is_development_and_a_packaged_copy_follows_its_version(
        version, packaged, tmp_path, monkeypatch):
    monkeypatch.setattr(app_version, "__version__", version)
    assert development.build() == "development", "these tests run from a checkout"
    monkeypatch.setattr(development, "_CHECKOUT", tmp_path)
    assert development.build() == packaged
    (tmp_path / ".git").write_text("gitdir: elsewhere", "utf-8")
    assert development.build() == "development"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert development.build() == packaged


@pytest.mark.parametrize("version, gui", [
    ("2.1.0", "existing"), ("2.1.0-beta.2", "workspace"), ("2.1.0-rc.1", "workspace"),
])
def test_a_packaged_copy_opens_the_workspace_only_for_a_prerelease(version, gui, monkeypatch):
    with monkeypatch.context() as packaged:
        packaged.setattr(app_version, "__version__", version)
        packaged.setattr(sys, "frozen", True, raising=False)
        build = development.build()
    with signed_in(build) as (_, client, _):
        assert opened(client) == opened(client, "/reform") == gui
        assert opened(client, development.EXISTING_PAGES) == "existing"
        assert (client.get(POLICY).status_code == 200) is (gui == "workspace")


@pytest.mark.parametrize("build", ["development", "prerelease"])
def test_the_workspace_opens_and_keeps_the_existing_pages_reachable(build):
    with signed_in(build) as (app, client, _):
        assert app.test_client().get("/").status_code == 401
        assert opened(client) == opened(client, "/reform") == "workspace"
        assert opened(client, HOME) == opened(client, APPEARANCE) == "workspace"
        assert opened(client, development.EXISTING_PAGES) == "existing"
        assert client.get("/nodes?workspace=legacy").status_code == 200
        assert client.get(POLICY).json == dict(
            gui="workspace", build=build, setBy="build", served=True, changeable=True,
            switch="CC_WORKSPACE", existing="/reform?workspace=legacy")


@pytest.mark.parametrize("build", ["release", None])
def test_release_keeps_the_existing_pages_and_hides_the_workspace(build):
    with signed_in(build) as (app, client, _):
        assert opened(client) == opened(client, "/reform") == "existing"
        for visitor in (app.test_client(), client):
            for path in (HOME, APPEARANCE, POLICY, COMMANDS):
                assert visitor.get(path).status_code == 404, path


@pytest.mark.parametrize("build", ["development", "prerelease", "release"])
def test_override_and_switch_choose_the_gui_in_a_running_app(build, monkeypatch):
    for value, gui in ((True, "workspace"), (False, "existing")):
        with signed_in(build, WORKSPACE_ENABLED=value) as (_, client, _):
            assert opened(client) == gui
            assert (client.get(HOME).status_code == 200) is value
    for value, gui in (("1", "workspace"), ("0", "existing")):
        monkeypatch.setenv("CC_WORKSPACE", value)
        with signed_in(build) as (_, client, _):
            assert opened(client) == gui
            assert (client.get(POLICY).status_code == 200) is (value == "1")


@pytest.mark.parametrize("build", ["development", "prerelease"])
def test_rollback_from_appearance_is_recorded_and_can_be_undone(build):
    with signed_in(build) as (app, client, headers):
        audit = app.extensions["cc_field"].audit
        result = choose(client, headers, "existing")
        assert result.status_code == 200, result.json
        assert result.json["result"] | {"written": None} == dict(
            gui="existing", build=build, setBy="setting", served=True, changeable=True,
            switch="CC_WORKSPACE", existing="/reform?workspace=legacy", written=None)
        assert result.json["result"]["written"] is True and kept() == "existing"
        assert opened(client) == opened(client, "/reform") == "existing"
        # The workspace stays served, so the person can return and change it back.
        assert opened(client, APPEARANCE) == "workspace"
        assert client.get(POLICY).json["setBy"] == "setting"

        assert choose(client, headers, "workspace").status_code == 200
        assert kept() == "workspace" and opened(client) == "workspace"

        records = [entry.args[0] for entry in audit.call_args_list]
        assert records.count("workspace_accepted") == 2
        assert [name for name in records if name.startswith("gui_")] == [
            "gui_default_existing", "gui_default_workspace"]
        assert all(entry.kwargs["user"] == "cc-desktop" for entry in audit.call_args_list
                   if entry.args[0].startswith("gui_"))
        words = activity_words.load(routes.ROOT.parent / "static/activity_words")
        assert set(records) <= words.keys()


BACK = b'id="open-workspace" href="/work/settings/appearance"'


@pytest.mark.parametrize("build", ["development", "prerelease"])
def test_after_a_rollback_the_existing_pages_link_back_to_appearance(build):
    """The desktop window has no address bar, so the way back has to be on the page."""
    with signed_in(build) as (_, client, headers):
        assert choose(client, headers, "existing").status_code == 200
        page = client.get("/reform")
        assert existing(page) and BACK in page.data
        assert opened(client, APPEARANCE) == "workspace"


@pytest.mark.parametrize("build", ["development", "prerelease", "release"])
def test_the_existing_pages_offer_no_way_to_a_workspace_that_is_not_served(build, monkeypatch):
    with signed_in(build, WORKSPACE_ENABLED=False) as (_, client, _):
        assert BACK not in client.get("/reform").data
    monkeypatch.setenv(development.SWITCH, "0")
    with signed_in(build) as (_, client, _):
        assert BACK not in client.get("/reform").data
    monkeypatch.delenv(development.SWITCH)
    if build == "release":
        with signed_in(build) as (_, client, _):
            page = client.get("/reform")
            assert existing(page) and BACK not in page.data


def test_rollback_refuses_unknown_choices_viewers_and_a_switch_that_decides():
    with signed_in("development") as (app, client, headers):
        assert choose(client, headers, "classic").status_code == 400
        remote = {"X-Forwarded-For": "192.0.2.1"}
        _, boot, _ = bootstrap(client, APPEARANCE, headers=remote)
        assert boot["role"] == "viewer"
        body = dict(id=CHOOSE, request={"gui": "existing"}, documentId=boot["documentId"],
                    revision=boot["revision"],
                    registryRevision=client.get(COMMANDS, headers=remote).json["revision"])
        assert client.post(INVOKE, headers=headers | remote, json=body).status_code == 403
        assert not app_settings.SETTINGS_PATH.exists()
    with signed_in("development", WORKSPACE_ENABLED=True) as (_, client, headers):
        refused = choose(client, headers, "existing")
        assert refused.status_code == 409 and "CC_WORKSPACE" in refused.json["error"]
        assert refused.json["refused"] is True
        assert not app_settings.SETTINGS_PATH.exists()


def test_a_choice_that_cannot_be_written_lasts_until_the_app_closes(monkeypatch):
    monkeypatch.setattr(app_settings, "last_change_written", lambda: False)
    with signed_in("development") as (_, client, headers):
        result = choose(client, headers, "existing").json["result"]
        assert result["written"] is False and result["gui"] == "existing"
