"""The authorized use notice holds every workspace address until this profile accepts it, and the
existing pages stay one plain link away. first-use.test.cjs drives the same app in a browser."""

import json
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from markupsafe import escape

from src.config import settings as app_settings
from src.core import safety
from src.ui.web.workspace.kit import development
from tests.workspace.test_dispatch import HOME, factory, sign_in

LEGACY = 'href="/reform?workspace=legacy"'


@contextmanager
def unaccepted(folder):
    """A signed-in prerelease, which opens the workspace, whose profile, kept in *folder*, has
    not accepted the notice yet."""
    with patch.object(app_settings, "SETTINGS_DIR", Path(folder)), \
            patch.object(app_settings, "SETTINGS_PATH", Path(folder) / "settings.json"), \
            factory() as app:
        app.config[development.BUILD] = development.PRERELEASE
        app.extensions["cc_field"].load_settings = app_settings.load_settings
        client, headers = sign_in(app)
        yield client, headers


def notice(page):
    found = re.search(r'<dialog id="first-use" open [^>]*>.*?</dialog>', page, re.S)
    return found and found[0]


def test_every_workspace_address_opens_behind_the_notice_until_it_is_accepted(tmp_path):
    with unaccepted(tmp_path) as (client, headers):
        for path in ("/", "/reform", "/devices", HOME, "/work/settings/appearance"):
            page = client.get(path, follow_redirects=True).get_data(as_text=True)
            assert 'id="workspace-config"' in page, path
            shown = notice(page)
            assert shown, path
            for paragraph in safety.legal_disclaimer_text().split("\n\n"):
                assert f">{escape(paragraph)}</p>" in shown
            assert re.search(r'<button [^>]*class="emergency"[^>]*>STOP ALL</button>', shown)
            assert LEGACY in shown
        accepted = client.post("/api/first-run", json={}, headers=headers)
        assert accepted.status_code == 200 and accepted.json == {"due": False}
        assert json.loads((tmp_path / "settings.json").read_text("utf-8"))["_disclaimer_ack"]
        page = client.get(HOME).get_data(as_text=True)
        assert 'id="workspace-config"' in page and 'id="first-use"' not in page


def test_the_existing_pages_are_a_plain_link_on_every_workspace_page(tmp_path):
    with unaccepted(tmp_path) as (client, headers):
        client.post("/api/first-run", json={}, headers=headers)
        page = client.get(HOME).get_data(as_text=True)
    head = page.index("<header>")
    assert f'<a id="existing-pages" {LEGACY}>Existing pages</a>' in page[head:page.index("</header>")]


def browser(desk, headers, message):
    if message.get("accept"):
        return desk.post("/api/first-run", json={}, headers=headers).status_code
    path = message["path"]
    assert path in (HOME, "/api/first-run") or path.startswith(("/work/assets/", "/api/work/"))
    with desk.open(path, method=message["method"], headers=message["headers"],
                   data=message["body"]) as response:
        policy = response.headers.get("Content-Security-Policy")
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True),
                    headers={"Content-Security-Policy": policy} if policy else {})


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, unaccepted(folder) as (desk, headers):
        for line in sys.stdin:
            print(json.dumps(browser(desk, headers, json.loads(line))), flush=True)
