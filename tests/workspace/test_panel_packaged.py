"""The packaged app gets the files the loader lists for a described panel."""

import importlib.util
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from src.ui.web.workspace.kit import bindings, routes
from tests.workspace import bench

REPO = Path(__file__).resolve().parents[2]
FOLDER = "pages/operate/broadcast"


@pytest.fixture(scope="module")
def build():
    spec = importlib.util.spec_from_file_location("cc_build_for_panels", REPO / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def names(root, paths):
    return {path.relative_to(root).as_posix() for path in paths}


def test_a_described_panel_and_its_view_are_packaged(build, tmp_path, monkeypatch):
    # A copy of the tree is read as a frozen build reads its own: the declared modules are
    # imported by name, so the copy holds no Python source.
    root = tmp_path / "workspace"
    shutil.copytree(routes.ROOT, root, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    for name in ("specimen.panel.js", "gauge.view.js"):
        (root / FOLDER / name).write_text("// drawn\n", encoding="utf-8")
    with patch.object(bindings.commands, "collect", bench._open_specimen):
        paths, _ = build._workspace_files(root)
        modules = routes.described(root, bindings.catalogue(root).modules,
                                   bindings.catalogue(root).declared)
    packaged = names(root, paths)
    assert {f"{FOLDER}/specimen.panel.js", f"{FOLDER}/gauge.view.js"} <= packaged
    assert f"{FOLDER}/specimen.json" not in packaged
    # Every file the loader would serve is one the build packages.
    (broadcast,) = [module for module in modules if module["slug"] == "broadcast"]
    assert set(broadcast["extensions"]) <= packaged


def test_the_real_tree_packages_exactly_the_described_views_and_panels(build):
    paths, _ = build._workspace_files()
    found = names(routes.ROOT, paths)
    assert "kit/panel.js" in found
    book = bindings.catalogue(routes.ROOT)
    modules = routes.described(routes.ROOT, book.modules, book.declared)
    suffixes = (".panel.js", ".view.js")
    expected = {name for module in modules for name in module["extensions"] if name.endswith(suffixes)}
    assert "pages/settings/updates/release-link.view.js" in expected
    assert "pages/analyze/evidence/finder.panel.js" in expected
    assert "pages/analyze/evidence/finder-meter.view.js" in expected
    assert "pages/devices/inventory/positioning.panel.js" in expected
    assert "pages/devices/scanner-nodes/boards.panel.js" in expected
    assert "pages/devices/scanner-nodes/radio-hub.panel.js" in expected
    assert "pages/devices/scanner-nodes/scanner-firmware.view.js" in expected
    assert "pages/capture/listen/listen-state.view.js" in expected
    assert "pages/analyze/evidence/history.panel.js" in expected
    assert "pages/analyze/evidence/recon-file.view.js" in expected
    assert {name for name in found if name.endswith(suffixes)} == expected
