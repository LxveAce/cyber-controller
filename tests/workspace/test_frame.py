import json
import re

from src.ui.web.workspace.kit.frame import render_shell


def test_standalone_frame_has_local_assets_nonce_and_no_live_request():
    html = render_shell(csp_nonce='x" onload="bad')
    assert "<title>Cyber Controller</title>" in html
    assert 'href="kit/frame.css"' in html
    assert 'src="kit/frame.js"' in html
    assert ' onload="bad"' not in html
    assert html.count('nonce="x&#34; onload=&#34;bad"') == 2
    assert "data-standalone" in html
    assert "/api/" not in html
    assert "NOT SURE" in html
    assert "STOP ALL" in html


def test_composition_keeps_one_menubar_and_one_emergency_command():
    html = render_shell(csp_nonce="preview", asset_root="/work/assets/kit", standalone=False)
    assert "data-standalone" not in html
    assert 'src="/work/assets/kit/frame.js"' in html
    assert html.count('role="menubar"') == 1
    assert len(set(re.findall(r' id="([^"]+)"', html))) == html.count(' id="')
    manifest = json.loads(re.search(r'application/json"[^>]*>(.*?)</script>', html, re.S)[1])
    assert manifest["menus"] == ["File", "Edit", "View", "Go", "Run", "Statistics", "Tools", "Help"]
    assert manifest["toolbar"] == [
        "open", "save", "start", "stop", "restart", "find", "export", "detach"
    ]
    by_id = {cmd["id"]: cmd for cmd in manifest["commands"]}
    assert len(by_id) == len(manifest["commands"])
    assert by_id["stop-all"]["dangerClass"] == ["STOP"]
    assert by_id["stop-all"]["shortcut"] == "Ctrl+Shift+F12"
    assert by_id["withdraw"]["dangerClass"] == ["WRITES"]
    assert all(stub["reason"] for stub in manifest["stubs"])


def test_the_existing_pages_are_a_plain_link_before_any_script_runs():
    for html in (render_shell(csp_nonce="preview"),
                 render_shell(csp_nonce="preview", asset_root="/work/assets/kit", standalone=False)):
        header = html[html.index("<header>"):html.index("</header>")]
        assert '<a id="existing-pages" href="/reform?workspace=legacy">Existing pages</a>' in header
