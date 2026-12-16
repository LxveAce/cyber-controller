"""Project metadata and the src package's version export must agree with src.version."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

import src
from src.version import __version__ as VERSION
from src.version import (
    is_prerelease, package_version, parse_release_tag, parse_version, release_tag)


def _pyproject_version() -> str:
    root = Path(__file__).resolve().parent.parent
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def test_package_version_reexports_ssot():
    assert src.__version__ == VERSION, "src.__version__ must re-export src.version.__version__"


def test_pyproject_matches_ssot():
    # Python packaging writes a prerelease its own way: 2.1.0-beta.1 is 2.1.0b1 there.
    pv = _pyproject_version()
    assert pv == package_version(), (
        f"pyproject.toml version ({pv}) != src/version.py ({VERSION} is {package_version()} as a "
        "package version); bump both together")


@pytest.mark.parametrize("version, packaged", [
    ("2.1.0", "2.1.0"), ("2.1.0-beta.1", "2.1.0b1"), ("2.1.0-alpha.3", "2.1.0a3"),
    ("3.0.0-rc.2", "3.0.0rc2"), ("10.20.30-beta.12", "10.20.30b12"),
])
def test_the_package_form_of_a_version(version, packaged):
    assert package_version(version) == packaged


@pytest.mark.parametrize("version", ["2.1", "2.1.0b1", "2.1.0-beta", "2.1.0-beta.1.2", "v2.1.0",
                                     "2.1.0-preview.1", "2.1.0 ", "", "2.1.0-beta.01x"])
def test_a_version_in_another_form_is_refused(version):
    with pytest.raises(ValueError):
        package_version(version)


@pytest.mark.parametrize("version, staged", [
    ("2.1.0", False), ("10.0.0", False), ("2.1.0-alpha.1", True), ("2.1.0-beta.2", True),
    ("3.0.0-rc.1", True),
])
def test_a_prerelease_is_a_version_with_a_stage(version, staged):
    assert is_prerelease(version) is staged


def test_a_version_in_another_form_is_not_called_a_prerelease_or_a_release():
    for version in ("2.1.0-beta", "2.1.0b2", "v2.1.0"):
        with pytest.raises(ValueError):
            is_prerelease(version)


def test_the_running_version_is_in_a_form_that_has_a_package_form():
    assert package_version(VERSION)


def test_a_release_tag_is_v_and_the_version():
    assert release_tag("2.1.0-beta.1") == "v2.1.0-beta.1"
    assert release_tag() == "v" + VERSION


def test_full_version_order_and_tag_boundary():
    versions = ["2.1.0-alpha.1", "2.1.0-alpha.2", "2.1.0-beta.1",
                "2.1.0-beta.2", "2.1.0-rc.1", "2.1.0"]
    keys = [parse_version(v) for v in versions]
    assert all(before < after for before, after in zip(keys, keys[1:]))
    assert parse_release_tag("v2.1.0-beta.2") == parse_version("2.1.0-beta.2")
    with pytest.raises(ValueError):
        parse_version("v2.1.0-beta.2")
    with pytest.raises(ValueError):
        parse_release_tag("2.1.0-beta.2")
