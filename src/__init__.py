"""Cyber Controller re-exports src.version.__version__ so the package and app agree.
Keep pyproject.toml in sync.
"""

from .version import __version__

__all__ = ["__version__"]
