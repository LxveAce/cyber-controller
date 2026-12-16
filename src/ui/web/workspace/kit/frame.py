"""Render the workspace shell without starting a server or contacting devices."""

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

_KIT = Path(__file__).parent
_TEMPLATES = Environment(
    loader=FileSystemLoader(_KIT.parent), autoescape=True, undefined=StrictUndefined
)


def render_shell(*, csp_nonce: str, asset_root: str = "kit", standalone: bool = True) -> str:
    """Set standalone=False when the host supplies the frame's adapters."""
    return _TEMPLATES.get_template("shell.html").render(
        frame=json.loads((_KIT / "frame.json").read_text(encoding="utf-8")),
        csp_nonce=csp_nonce,
        asset_root=asset_root.rstrip("/"),
        standalone=standalone,
    )
