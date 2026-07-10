"""The README badge and profile count must agree with the JSON files shipped on disk."""
from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _profile_json_count() -> int:
    return len(list((_ROOT / "src" / "config" / "profiles").glob("*.json")))


def test_readme_firmware_count_matches_disk():
    n = _profile_json_count()
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    badge = re.search(r"firmware%20profiles-(\d+)-", readme)
    assert badge and int(badge.group(1)) == n, f"README badge != {n} shipped profiles"
    assert f"**{n} firmware profiles** across" in readme, f"README body count != {n}"
    assert f"{n} firmware profiles ship in" in readme, f"README 'ship in' count != {n}"


def test_readme_firmware_table_rows_match_disk():
    """A correct headline count can hide a missing table row. Count the custom profile too."""
    n = _profile_json_count()
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    m = re.search(r"\| Firmware \| Purpose \| Chips / boards \| Backend \|\n\|[-| ]+\|\n((?:\|.*\n)+)", readme)
    assert m, "Supported-Firmwares table not found (header/format changed?)"
    rows = [ln for ln in m.group(1).splitlines() if ln.strip().startswith("|")]
    assert len(rows) == n, f"firmware table has {len(rows)} rows but {n} profiles ship on disk"
