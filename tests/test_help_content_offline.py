"""Help must work without internet access in a packaged installation."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_source_layout_and_wheel_include_all_help_documents():
    build = (ROOT / "build.py").read_text(encoding="utf-8")
    wheel = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    files = tomllib.loads(wheel)["tool"]["setuptools"]["data-files"]
    assert files["share/cyber-controller"] == ["LICENSE"]
    for name, variable in (("HOWTO.md", "howto"), ("USER_GUIDE.md", "guide"),
                           ("WORKSPACE_GUIDE.md", "workspace_guide")):
        assert (ROOT / "docs" / name).is_file()
        assert f'{variable} = _ROOT / "docs" / "{name}"' in build
        assert f'cmd.extend(["--add-data", f"{{{variable}}}{{sep}}docs"])' in build
        assert f'"docs/{name}"' in wheel
