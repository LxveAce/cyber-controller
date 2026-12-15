"""Read the workspace in document order for source-level checks."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src/ui/web"
_INCLUDE = re.compile(r"""\{%\s*include\s+['"]([^'"]+)['"]\s*%\}""")
_SCRIPT = re.compile(r"""<script\b[^>]*filename=['"]([^'"]+\.js)['"]""")


def template(root=WEB / "templates", *, mounted=None):
    seen = set()

    def expand(name):
        if name in seen:
            raise ValueError(f"Repeated or cyclic include {name}")
        seen.add(name)
        return _INCLUDE.sub(lambda m: expand(m[1]), (root / name).read_text(encoding="utf-8"))

    html = expand("reform.html")
    if mounted is not None:
        mounted.update(seen - {"reform.html"})
    return html


def scripts():
    files = {}
    for name in _SCRIPT.findall(template()):
        if name in files:
            raise ValueError(f"Repeated script {name}")
        files[name] = (WEB / "static" / name).read_text(encoding="utf-8")
    return files
