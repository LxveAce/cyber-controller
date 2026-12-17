"""Render the workspace shell without starting a server or contacting devices."""

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

_KIT = Path(__file__).parent
_TEMPLATES = Environment(
    loader=FileSystemLoader(_KIT.parent), autoescape=True, undefined=StrictUndefined
)
# The authorized use notice, rendered open so it covers the workspace before any script runs.
# frame.js makes it modal and records acceptance. It is added to the rendered page rather than
# to shell.html, which offline previews load as raw text.
_NOTICE = _TEMPLATES.from_string("""\
<dialog id="first-use" open aria-modal="true" aria-labelledby="first-use-title" \
aria-describedby="first-use-text" style="position:fixed;inset:0;z-index:2147483647;width:auto;\
height:auto;max-width:none;max-height:none;margin:0;border:0;padding:12px;box-sizing:border-box;\
overflow:auto;background:#000c">
  <div style="box-sizing:border-box;width:560px;max-width:100%;margin:10dvh auto 0;padding:16px;\
border:1px solid var(--secondary,#abb9c8);background:var(--chrome,#171e26);color:var(--text,#e4ebf2)">
    <h2 id="first-use-title" style="margin:0">Authorized use only</h2>
    <div id="first-use-text" tabindex="0" autofocus style="max-height:50dvh;overflow:auto;\
margin:10px 0;line-height:1.5">{% for paragraph in notice %}<p style="margin:0 0 10px">\
{{ paragraph }}</p>{% endfor %}</div>
    <p id="first-use-status" role="status"></p>
    <p id="first-use-stop-result" role="status"></p>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:end">
      <button type="button" class="emergency" id="first-use-stop" \
aria-keyshortcuts="Control+Shift+F12">STOP ALL</button>
      <a href="/reform?workspace=legacy">Open the existing pages</a>
      <button type="button" id="first-use-accept">Accept</button>
    </div>
  </div>
</dialog>
""")


def render_shell(*, csp_nonce: str, asset_root: str = "kit", standalone: bool = True,
                 boot=None, catalog=None, notice=None) -> str:
    """Set standalone=False when the host supplies the frame's adapters. *notice* holds the
    paragraphs of the authorized use notice while it is due."""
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
    html = _TEMPLATES.get_template("shell.html").render(
        frame=frame,
        csp_nonce=csp_nonce,
        asset_root=asset_root.rstrip("/"),
        standalone=standalone,
        boot=boot,
        catalog=catalog,
        styles=dict.fromkeys(styles),
        scripts=dict.fromkeys(scripts),
    )
    if not notice:
        return html
    page, end, rest = html.rpartition("</body>")
    return page + _NOTICE.render(notice=notice) + end + rest
