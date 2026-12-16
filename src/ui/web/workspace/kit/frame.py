"""Render the workspace shell without starting a server or contacting devices."""

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

_KIT = Path(__file__).parent
_TEMPLATES = Environment(
    loader=FileSystemLoader(_KIT.parent), autoescape=True, undefined=StrictUndefined
)


def render_shell(*, csp_nonce: str, asset_root: str = "kit", standalone: bool = True,
                 boot=None, catalog=None) -> str:
    """Set standalone=False when the host supplies the frame's adapters."""
    frame = json.loads((_KIT / "frame.json").read_text(encoding="utf-8"))
    scripts = []
    styles = []
    if boot:
        frame = {"menus": frame["menus"], "receipts": frame["receipts"]}
        for item in catalog["modules"]:
            if item["page"] and item["slug"] not in {boot["route"]["slug"], boot["scope"]}:
                continue
            scripts.extend(path for path in [item["script"], *item["extensions"]] if path)
            if item["style"]:
                styles.append(item["style"])
    return _TEMPLATES.get_template("shell.html").render(
        frame=frame,
        csp_nonce=csp_nonce,
        asset_root=asset_root.rstrip("/"),
        standalone=standalone,
        boot=boot,
        catalog=catalog,
        styles=dict.fromkeys(styles),
        scripts=dict.fromkeys(scripts),
    )
