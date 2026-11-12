"""Single source of truth for the application version.

Imported by the UI (window title), the smart-install/version-state logic, and anywhere else that needs
the running version. ``pyproject.toml`` carries the same version in the form Python packaging uses
(:func:`package_version`), and a release is tagged :func:`release_tag`. Change all of it here.
"""
from __future__ import annotations

import re

__version__ = "2.1.0-beta.1"

_FORM = re.compile(r"(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)\.(\d+))?")
_PACKAGE_STAGE = {"alpha": "a", "beta": "b", "rc": "rc"}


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
