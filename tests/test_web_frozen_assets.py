"""A source checkout can hide missing PyInstaller assets. The build must include templates and
static files, and the app must find them through resource_path."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def test_app_resolves_web_assets_via_resource_path():
    src = (_ROOT / "src" / "ui" / "web" / "app.py").read_text(encoding="utf-8")
    assert "_TEMPLATE_DIR = resource_path(" in src, "templates must resolve via resource_path (MEIPASS-safe)"
    assert "_STATIC_DIR = resource_path(" in src, "static must resolve via resource_path (MEIPASS-safe)"
    # In a frozen build, __file__ can point to an empty location under MEIPASS.
    assert 'Path(__file__).parent / "templates"' not in src
    assert 'Path(__file__).parent / "static"' not in src


def test_build_bundles_web_assets():
    b = (_ROOT / "build.py").read_text(encoding="utf-8")
    assert "src/ui/web/templates" in b, "build.py must --add-data the web templates dir"
    assert "src/ui/web/static" in b, "build.py must --add-data the web static dir"


def test_resource_path_web_dirs_exist_and_have_content():
    from src.core.resources import resource_path

    tpl = resource_path("src", "ui", "web", "templates")
    stat = resource_path("src", "ui", "web", "static")
    assert tpl.is_dir() and any(tpl.glob("*.html")), "web templates dir missing or empty"
    assert stat.is_dir(), "web static dir missing"
