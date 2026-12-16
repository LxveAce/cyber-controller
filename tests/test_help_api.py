"""Help answers are authenticated reads of three fixed offline texts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from src.core import legal, resources
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
from src.ui.web.workspace.kit import providers

ROOT = Path(__file__).resolve().parents[1]


def _app_and_client(authenticated=True):
    app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    if authenticated:
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "test-token"
    return app, client


@pytest.mark.parametrize("kind,source", [
    ("guide", "WORKSPACE_GUIDE.md"), ("howto", "HOWTO.md"), ("terms", None),
])
def test_help_reads_the_canonical_text(kind, source):
    _, client = _app_and_client()
    answer = client.get(f"/api/help/{kind}")
    expected = ((ROOT / "docs" / source).read_text(encoding="utf-8")
                if source else legal.terms_markdown())
    assert answer.status_code == 200
    assert answer.mimetype == "text/plain"
    assert answer.get_data(as_text=True) == expected


def test_help_requires_authentication():
    _, client = _app_and_client(authenticated=False)
    assert client.get("/api/help/terms").status_code == 401


@pytest.mark.parametrize("name", ["fourth", "..", "C:%5CWindows", "/etc/passwd"])
def test_unknown_and_path_shaped_names_are_refused(name):
    _, client = _app_and_client()
    assert client.get(f"/api/help/{name}").status_code == 404


def test_terms_uses_the_live_canonical_function(monkeypatch):
    monkeypatch.setattr(legal, "terms_markdown", lambda: "<script>alert(1)</script>")
    _, client = _app_and_client()
    answer = client.get("/api/help/terms")
    assert answer.get_data(as_text=True) == "<script>alert(1)</script>"
    assert answer.mimetype == "text/plain"


def _bundled_client(monkeypatch, root):
    # This bundle has only Help documents. Keep the source workspace out of the frozen app.
    monkeypatch.setattr(providers, "mount", lambda app, field: None)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    assert resources.is_frozen()
    app, client = _app_and_client()
    assert "workspace" not in app.blueprints
    return client


def test_bundled_markup_is_returned_as_text(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "WORKSPACE_GUIDE.md").write_text("<script>alert(1)</script>", encoding="utf-8")
    client = _bundled_client(monkeypatch, tmp_path)
    answer = client.get("/api/help/guide")
    assert answer.get_data(as_text=True) == "<script>alert(1)</script>"
    assert answer.mimetype == "text/plain"


def test_frozen_layout_reads_only_its_bundled_documents(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "WORKSPACE_GUIDE.md").write_text("frozen guide", encoding="utf-8")
    (docs / "HOWTO.md").write_text("frozen how-to", encoding="utf-8")
    client = _bundled_client(monkeypatch, tmp_path)
    assert client.get("/api/help/guide").get_data(as_text=True) == "frozen guide"
    assert client.get("/api/help/howto").get_data(as_text=True) == "frozen how-to"
    (docs / "HOWTO.md").unlink()
    answer = client.get("/api/help/howto")
    assert answer.status_code == 503
    assert "unavailable" in answer.get_data(as_text=True).lower()
    (docs / "WORKSPACE_GUIDE.md").unlink()
    missing = client.get("/api/help/guide")
    assert missing.status_code == 503
    assert "unavailable" in missing.get_data(as_text=True).lower()


def test_help_read_changes_no_document_or_local_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path))
    before = {path: path.read_bytes() for path in
              (ROOT / "docs/HOWTO.md", ROOT / "docs/USER_GUIDE.md",
               ROOT / "docs/WORKSPACE_GUIDE.md")}
    _, client = _app_and_client()
    local_before = set(tmp_path.rglob("*"))
    for kind in ("guide", "howto", "terms"):
        assert client.get(f"/api/help/{kind}").status_code == 200
    assert set(tmp_path.rglob("*")) == local_before
    assert all(path.read_bytes() == data for path, data in before.items())
