"""The manifest and service worker must be public. The cache must never contain authenticated
API responses or the live Socket.IO stream."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app

_SW = Path(__file__).resolve().parents[1] / "src" / "ui" / "web" / "static" / "sw.js"
_MANIFEST = _SW.parent / "manifest.webmanifest"


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _client():
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    return app.test_client()


def _authed_client():
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = new_csrf_token()
    return client


def test_manifest_route_is_public_valid_json():
    resp = _client().get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert "application/manifest+json" in resp.headers["Content-Type"]
    data = json.loads(resp.get_data(as_text=True))
    assert data["start_url"] == "/" and data["scope"] == "/"
    assert data["display"] == "standalone"
    assert data["theme_color"] == "#a371f7"


def test_sw_route_public_root_scope_headers():
    resp = _client().get("/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["Content-Type"]
    assert resp.headers.get("Service-Worker-Allowed") == "/"
    assert "no-cache" in resp.headers.get("Cache-Control", "")


def test_base_template_wires_pwa_head_and_registration():
    body = _authed_client().get("/devices").get_data(as_text=True)
    assert 'rel="manifest"' in body and 'href="/manifest.webmanifest"' in body
    assert 'name="theme-color"' in body and "#a371f7" in body
    assert "serviceWorker" in body and "/sw.js" in body


def _manifest_sources(node):
    """Every ``src`` the manifest names, at any depth (icons, screenshots, shortcut icons)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "src":
                yield value
            else:
                yield from _manifest_sources(value)
    elif isinstance(node, list):
        for item in node:
            yield from _manifest_sources(item)


def test_every_file_the_manifest_names_exists_under_static():
    data = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    for src in _manifest_sources(data):
        assert src.startswith("/static/"), src
        assert (_MANIFEST.parent / src[len("/static/"):]).is_file(), f"manifest names a missing file: {src}"
        assert _client().get(src).status_code == 200


def test_pages_link_no_touch_icon_that_does_not_exist():
    body = _authed_client().get("/").get_data(as_text=True)
    for href in re.findall(r'<link rel="apple-touch-icon" href="([^"]+)"', body):
        assert href.startswith("/static/"), href
        assert (_MANIFEST.parent / href[len("/static/"):]).is_file(), f"missing touch icon: {href}"


def _sw_text():
    return _SW.read_text(encoding="utf-8")


def _shell_assets():
    text = _sw_text()
    start = text.index("const SHELL_ASSETS = [")
    block = text[start:text.index("];", start)]
    return [ln.strip().strip("',") for ln in block.splitlines() if ln.strip().startswith("'")]


def test_shell_allowlist_is_static_only():
    assets = _shell_assets()
    assert assets, "SHELL_ASSETS should not be empty"
    for a in assets:
        assert not a.startswith("/api"), f"authenticated API path in shell allowlist: {a}"
        # The vendored Socket.IO client is a static asset. The live stream at /socket.io/ must
        # stay out of the cache.
        assert not a.startswith("/socket.io"), f"live serial stream in shell allowlist: {a}"
        assert "://" not in a, f"cross-origin URL in shell allowlist: {a}"
        assert a.startswith("/static/") or a == "/manifest.webmanifest", f"non-shell path: {a}"


def test_sw_fetch_guards_reject_sensitive_paths():
    text = _sw_text()
    assert "request.method !== 'GET'" in text
    assert "self.location.origin" in text
    assert "startsWith('/api/')" in text
    assert "startsWith('/socket.io/')" in text


def test_sw_cache_write_is_downstream_of_the_guard():
    text = _sw_text()
    # Both cache writes and respondWith depend on the early return in isShellAsset.
    assert text.count("cache.put(") == 1
    assert text.count("respondWith(") == 1
    guard = text.index("if (!isShellAsset(request))")
    assert guard < text.index("respondWith("), "respondWith must be gated by the isShellAsset early-return"
    assert guard < text.index("cache.put("), "cache write must be gated by the isShellAsset early-return"


def test_manifest_file_matches_route_and_is_valid():
    data = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    assert data["name"] == "Cyber Controller"
    assert data["background_color"] and data["theme_color"]


def _node_bin():
    return shutil.which("node") or next(
        (p for p in (r"C:\nvm4w\nodejs\node.exe", "/c/nvm4w/nodejs/node.exe") if os.path.exists(p)), None)


_DIAG_MAX_STDERR_LINES = 15
_DIAG_MAX_LINE_CHARS = 200
_DIAG_MAX_STDERR_CHARS = 2000
_DIAG_MAX_CHARS = 500
_DIAG_MAX_TOTAL_CHARS = 4000


def _diag_decode(raw):
    """Decode bytes with replacement so a bad byte can't hide line breaks or mask the original
    failure."""
    try:
        if raw is None:
            return ""
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw).decode("utf-8", "replace")
        return str(raw)
    except Exception:  # noqa: BLE001 — decoding must never raise into the diagnostic
        return ""


def _sw_gate_diagnostic(kind, elapsed, stdout, stderr, **info):
    """Keep diagnostics bounded even when a single line is huge. A missing marker doesn't rule
    out startup, and a final marker proves neither a flush nor an exit. Formatting errors must
    never hide the original failure."""
    try:
        parts = ["SW-gate harness failed: %s" % kind]
        if elapsed is not None:
            parts.append("elapsed=%.1fs (within-process monotonic; not a cross-process clock)" % elapsed)
        for key, value in info.items():
            parts.append(("%s=%r" % (key, value))[:_DIAG_MAX_LINE_CHARS])
        text = _diag_decode(stderr)[-_DIAG_MAX_STDERR_CHARS:]
        lines = [ln[:_DIAG_MAX_LINE_CHARS] for ln in text.splitlines() if ln.strip()][-_DIAG_MAX_STDERR_LINES:]
        tail = "\n  ".join(lines)
        parts.append("last stderr phase markers (bounded; absence != 'never started', final != 'flushed/exited'):"
                     + ("\n  " + tail if tail else " <none captured>"))
        preview = _diag_decode(stdout)[-_DIAG_MAX_CHARS:]
        parts.append("stdout tail (bounded, %d chars): %r" % (len(preview), preview))
        report = "\n".join(parts)
        if len(report) > _DIAG_MAX_TOTAL_CHARS:
            report = report[:_DIAG_MAX_TOTAL_CHARS - 20] + " ...[diag truncated]"
        return report
    except Exception as diag_exc:  # noqa: BLE001 — diagnostics must never mask the underlying failure
        return ("SW-gate harness failed: %s (diagnostic unavailable: %r)" % (kind, diag_exc))[:_DIAG_MAX_TOTAL_CHARS]


def _run_sw_gate_harness(node, harness, timeout=30):
    """Return the child's JSON on success. Chain the original exception on failure and measure
    elapsed time within one process."""
    start = time.monotonic()
    try:
        proc = subprocess.run([node, harness], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(_sw_gate_diagnostic(
            "timeout", time.monotonic() - start, exc.stdout, exc.stderr, timeout_s=timeout)) from exc
    elapsed = time.monotonic() - start
    if proc.returncode != 0:
        # Preserve the exit status as the cause, as for timeouts and invalid JSON.
        cause = subprocess.CalledProcessError(proc.returncode, [node, harness], output=proc.stdout,
                                              stderr=proc.stderr)
        raise AssertionError(_sw_gate_diagnostic(
            "nonzero-exit", elapsed, proc.stdout, proc.stderr, returncode=proc.returncode)) from cause
    return proc.stdout


def test_sw_gate_behavioral():
    """An inverted return can pass the source checks. Run isShellAsset with Node's URL
    parser."""
    node = _node_bin()
    if not node:
        pytest.skip("node not available for the behavioral SW-gate harness")
    harness = Path(__file__).parent / "_sw_gate_harness.js"
    out = _run_sw_gate_harness(node, str(harness))
    try:
        results = json.loads(out)
    except json.JSONDecodeError as exc:
        raise AssertionError(_sw_gate_diagnostic("malformed-output", None, out, "", parse_error=str(exc))) from exc
    for r in results:
        assert r["got"] == r["want"], f"gate({r['name']}) returned {r['got']}, expected {r['want']}"
    names = {r["name"] for r in results}
    # Guard against an empty result set.
    assert {"api", "socketio", "dashboard", "traversal", "enc_traversal",
            "crossorigin", "post_shell", "css", "manifest"} <= names
