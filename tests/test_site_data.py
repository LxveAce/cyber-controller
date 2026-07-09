"""The sites read site-data.json. Refresh it with python scripts/gen_site_data.py when the app
version, profiles or protocol registry change.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _load_gen():
    spec = importlib.util.spec_from_file_location("gen_site_data", _ROOT / "scripts" / "gen_site_data.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_site_data_derived_block_matches_code():
    gen = _load_gen()
    assert gen.check() == 0, "site-data.json is stale — run: python scripts/gen_site_data.py"


def test_site_data_internally_consistent():
    gen = _load_gen()
    data = json.loads((_ROOT / "site-data.json").read_text(encoding="utf-8"))

    disk_profiles = len(list((_ROOT / "src" / "config" / "profiles").glob("*.json")))
    assert data["profile_count"] == disk_profiles == len(data["profiles"])

    assert data["parser_count"] == len(data["parsers"])
    assert "Generic / Raw" not in data["parsers"]

    ver_text = (_ROOT / "src" / "version.py").read_text(encoding="utf-8")
    m = re.search(r"""__version__\s*=\s*["']([^"']+)["']""", ver_text)
    assert m and data["cc_version"] == m.group(1)

    assert data["products"]["cyber_controller"] == data["cc_version"]
