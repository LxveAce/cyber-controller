"""The three Help texts come from fixed local sources in source and frozen layouts."""

from __future__ import annotations

import ast
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class _Words(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.words = []

    def handle_data(self, data):
        self.words.append(data)


def _guide_sections():
    tree = ast.parse((ROOT / "src/ui/qt/main_window.py").read_text(encoding="utf-8"))
    method = next(node for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) and node.name == "_on_user_guide")
    content = next(node.value for node in method.body
                   if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "guide_content"
                           for target in node.targets))
    return ast.literal_eval(content)


def test_guide_preserves_every_qt_section():
    guide = (ROOT / "docs/USER_GUIDE.md").read_text(encoding="utf-8")
    for name, body in _guide_sections().items():
        words = _Words()
        words.feed(body)
        assert name in guide
        assert all(" ".join(word.split()) in " ".join(guide.split())
                   for word in words.words if word.strip())


def test_source_layout_and_wheel_include_all_help_documents():
    build = (ROOT / "build.py").read_text(encoding="utf-8")
    wheel = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for name, variable in (("HOWTO.md", "howto"), ("USER_GUIDE.md", "guide"),
                           ("WORKSPACE_GUIDE.md", "workspace_guide")):
        assert (ROOT / "docs" / name).is_file()
        assert f'{variable} = _ROOT / "docs" / "{name}"' in build
        assert f'cmd.extend(["--add-data", f"{{{variable}}}{{sep}}docs"])' in build
        assert f'"docs/{name}"' in wheel
