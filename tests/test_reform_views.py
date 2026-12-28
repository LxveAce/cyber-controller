"""The page Flask serves must have all the mounts the source fixtures exercise."""
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from reform_views import WEB, scripts, template

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.scripts = []
        self.focus = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "script":
            self.scripts.append(attrs)
        if "tabindex" in attrs:
            self.focus.append((attrs.get("id"), attrs["tabindex"]))


@pytest.mark.parametrize("desktop", [False, True])
def test_rendered_workspace(monkeypatch, tmp_path, desktop):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                        desktop_token="test-only" if desktop else None)
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(authenticated=True, csrf=new_csrf_token(),
                           cred_gen=app.extensions["cc_web_credentials"].generation)
        response = client.get("/reform")
        assert response.status_code == 200
        page = Page(response.get_data(as_text=True))
        source = Page(template())
        # The Workspace button shows only where the workspace is served; this app is an
        # unnamed build, so it keeps the existing pages and hides the button.
        assert "open-workspace" not in page.ids
        assert page.ids == [name for name in source.ids
                            if (desktop or not name.startswith("desktop-close-"))
                            and name != "open-workspace"]
        assert len(set(page.ids)) == len(page.ids)
        assert page.focus == [(name, index) for name, index in source.focus
                              if desktop or not (name or "").startswith("desktop-close-")]
        assert ("first-run-text", "0") in page.focus
        nonce = page.scripts[0]["nonce"]
        assert nonce and f"'nonce-{nonce}'" in response.headers["Content-Security-Policy"]
        assert all(tag["nonce"] == nonce for tag in page.scripts)
        files = scripts()
        expected = list(files)
        assert {name for name in files if name.startswith("views/")} == {
            "views/" + p.name for p in (WEB / "static/views").glob("*.js")
        }
        for name, source in files.items():
            if name.startswith("views/") or not source:
                asset = client.get("/static/" + name)
                assert asset.status_code == 200
                assert asset.get_data(as_text=True).replace("\r\n", "\n") == source
                asset.close()
        assert expected[-2:] == ["reform.js", "desktop_close_notice.js"]
        if not desktop:
            expected.pop()
        assert [tag["src"] for tag in page.scripts if "src" in tag] == [
            "/static/" + name for name in expected
        ]
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_each_partial_is_included_once():
    mounted = set()
    template(mounted=mounted)
    root = WEB / "templates"
    assert mounted == {p.relative_to(root).as_posix() for p in root.glob("views/*.html")}


def test_factories_focus_url_cleanup_and_subscriptions():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to exercise the workspace")
    subprocess.run([node, str(Path(__file__).with_name("reform_views.cjs"))],
                   check=True, timeout=60)
