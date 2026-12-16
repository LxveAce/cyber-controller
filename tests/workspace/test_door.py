import tomllib
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import build
from src.ui.web.workspace.kit import bindings, routes
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, factory, sign_in


def test_same_installed_file_under_alias():
    original = bindings.find_spec

    def alias(name):
        spec = original(name)
        return Mock(origin=str(Path(spec.origin).parent) + "/./" + Path(spec.origin).name)

    with patch.object(bindings, "find_spec", alias):
        bindings.catalogue(routes.ROOT)
    with patch.object(bindings, "find_spec", return_value=Mock(origin=__file__)):
        with pytest.raises(ValueError, match="missing installed module"):
            bindings.catalogue(routes.ROOT)


def test_wheel_matches_frozen_assets():
    root = routes.ROOT.parents[2]
    config = tomllib.loads((root.parent / "pyproject.toml").read_text())
    patterns = config["tool"]["setuptools"]["package-data"]["src"]
    files = {path for pattern in patterns for path in root.glob(pattern) if path.is_file()}
    for pattern in config["tool"]["setuptools"]["exclude-package-data"]["src"]:
        files.difference_update(root.glob(pattern))
    frozen, _ = build._workspace_files()
    assert {path for path in files if routes.ROOT in path.parents} == set(frozen)
    assert set((routes.ROOT.parent / "static/activity_words").glob("*.json")) <= files


def test_launcher_explicit_host_and_restricted_fallback():
    from src.ui.web.app import create_desktop_server
    with factory() as app, patch("src.ui.web.app._build_web_runtime",
                                 return_value=(app, None, None, None)), patch(
        "src.ui.web.server_lifecycle.OwnedWebServer", side_effect=lambda build: build(0)
    ):
        for host in ("qtwebengine", "webview"):
            create_desktop_server(None, None, None, None, workspace_host=host)
            assert app.extensions["cc_workspace_host"] == host
        create_desktop_server(None, None, None, None)
        assert app.extensions["cc_workspace_host"] == "browser"


@pytest.fixture
def live():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        yield client, headers, app.extensions["cc_field"]


def test_off_hides_wrong_methods():
    with factory() as app:
        for client in (app.test_client(), sign_in(app)[0]):
            for path, method in ((COMMANDS, "POST"), (INVOKE, "GET"), (HOME, "POST"),
                                 ("/work/assets/kit/frame.js", "POST"),
                                 ("/api/work/query", "GET"), ("/api/work/state", "DELETE")):
                reply = client.open(path, method=method)
                assert reply.status_code == 404 and "Allow" not in reply.headers


@pytest.mark.parametrize("path", ["/device/USB-A", "/terminal/USB-A",
                                  "/terminal/USB-A?workspace=legacy"])
def test_unwired_alias_keeps_original_view(live, path):
    client, _, _ = live
    assert client.get(path).status_code == 200
