"""Single source of truth for the application version.

Imported by the UI (window title), the smart-install/version-state logic, and anywhere else that needs
the running version. ``pyproject.toml`` carries the same version in the form Python packaging uses
(:func:`package_version`), and a release is tagged :func:`release_tag`. Change all of it here.
"""
from __future__ import annotations

import re

__version__ = "2.1.0-beta.1"

_FORM = re.compile(r"(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)\.(\d+))?")
_BARE_STAGE = re.compile(r"\d+\.\d+\.\d+-(?:alpha|beta|rc)")
_PACKAGE_STAGE = {"alpha": "a", "beta": "b", "rc": "rc"}
_STAGE_ORDER = {"alpha": 0, "beta": 1, "rc": 2, None: 3}


def parse_version(version: str) -> tuple[int, int, int, int, int]:
    """Return the ordering key for a declared application version."""
    match = _FORM.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid application version: {version!r}")
    number, stage, serial = match.groups()
    major, minor, patch = (int(part) for part in number.split("."))
    return major, minor, patch, _STAGE_ORDER[stage], int(serial) if serial is not None else 0


def parse_recorded_version(version: str) -> tuple[int, int, int, int, int]:
    """Read a version written by this build or an older build with a bare stage."""
    if _BARE_STAGE.fullmatch(version):
        version += ".0"
    return parse_version(version)


def parse_release_tag(tag: str) -> tuple[int, int, int, int, int]:
    """Return the version key of a release tag with one leading v."""
    if not tag.startswith("v"):
        raise ValueError(f"invalid release tag: {tag!r}")
    return parse_version(tag[1:])


def package_version(version: str = __version__) -> str:
    """*version* as Python packaging writes it: ``2.1.0-beta.1`` is ``2.1.0b1``.

    Raises:
        ValueError: *version* is not ``X.Y.Z`` or ``X.Y.Z-alpha.N``, ``-beta.N`` or ``-rc.N``.
    """
    match = _FORM.fullmatch(version)
    if match is None:
        raise ValueError(f"{version!r} is not X.Y.Z or X.Y.Z-alpha.N, -beta.N or -rc.N")
    number, stage, serial = match.groups()
    return number if stage is None else f"{number}{_PACKAGE_STAGE[stage]}{int(serial)}"


def release_tag(version: str = __version__) -> str:
    """The tag a release of *version* carries."""
    return "v" + version
