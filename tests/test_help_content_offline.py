"""The three Help texts come from fixed local sources in source and frozen layouts."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_source_layout_and_wheel_include_all_help_documents():
    build = (ROOT / "build.py").read_text(encoding="utf-8")
    wheel = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for name, variable in (("HOWTO.md", "howto"), ("USER_GUIDE.md", "guide"),
                           ("WORKSPACE_GUIDE.md", "workspace_guide")):
        assert (ROOT / "docs" / name).is_file()
        assert f'{variable} = _ROOT / "docs" / "{name}"' in build
        assert f'cmd.extend(["--add-data", f"{{{variable}}}{{sep}}docs"])' in build
        assert f'"docs/{name}"' in wheel
