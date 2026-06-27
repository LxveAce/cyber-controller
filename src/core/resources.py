"""Resolve shipped resources by repository-relative path in source and PyInstaller builds.
Bundle destinations must mirror the repository. Under --onefile, paths relative to __file__
point into temporary extraction and miss data without a matching destination, including the
QSS theme needed at startup.
"""
from __future__ import annotations

import sys
from pathlib import Path

__all__ = ["resource_path", "is_frozen"]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False)) and hasattr(sys, "_MEIPASS")


def _base_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    # dev: src/core/resources.py -> repo root
    return Path(__file__).resolve().parents[2]


def resource_path(*parts: str) -> Path:
    """Absolute path to a bundled resource given its repo-relative parts."""
    return _base_dir().joinpath(*parts)
