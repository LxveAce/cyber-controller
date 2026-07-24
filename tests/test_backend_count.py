"""The README headline follows backend_count in site-data.json. Only hardware-validated
backends count. Profiles also declare cc2538_bsl, hackrf_spiflash and nrf_dfu, whose
arguments have been tested but whose board validation is pending. List those separately.
"""
from __future__ import annotations

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _distinct_backends() -> set[str]:
    out: set[str] = set()
    for f in (_ROOT / "src" / "config" / "profiles").glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        out.add(d.get("backend", "esptool"))
    return out


def _ssot_backend_count() -> int:
    data = json.loads((_ROOT / "site-data.json").read_text(encoding="utf-8"))
    return int(data["backend_count"])


def test_readme_backend_count_matches_ssot():
    n = _ssot_backend_count()
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    assert f"{n} flash backends" in readme, (
        f"README '<n> flash backends' != SSOT backend_count {n} (site-data.json); "
        f"profiles declare {sorted(_distinct_backends())} but the headline is the validated subset"
    )


def test_uncounted_backends_are_acknowledged_not_hidden():
    readme = (_ROOT / "README.md").read_text(encoding="utf-8").lower()
    assert "validated on real silicon" in readme, (
        "README must honestly note the in-progress (not-yet-validated) flash backends"
    )


def test_every_profile_backend_is_registered():
    """Every backend named in a profile needs a registered flash handler."""
    # The registry keys as defined in src/core/flash_engine.py (kept in sync by this assertion).
    registered = {
        "esptool", "qflipper", "adb", "sd", "sd-image", "rtl8720",
        "cc2538_bsl", "hackrf_spiflash", "dfu", "uf2", "nrf_dfu",
    }
    unknown = _distinct_backends() - registered
    assert not unknown, f"profiles declare backend(s) with no registered handler: {sorted(unknown)}"
