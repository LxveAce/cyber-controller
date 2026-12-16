import tomllib
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import build
from src.ui.web.workspace.kit import bindings, routes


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
