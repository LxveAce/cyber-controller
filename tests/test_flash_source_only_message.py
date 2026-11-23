"""A successful release lookup may return no binaries. Only profiles marked source-only
justify telling the user to build from source. The network is mocked.
"""

from __future__ import annotations

import pytest

flash_engine = pytest.importorskip("src.core.flash_engine")
from src.core import flash_core  # noqa: E402
from src.core.flash_engine import FirmwareProfile, FlashEngine  # noqa: E402

pytestmark = pytest.mark.usefixtures("an_esp32_on_the_port")


class _FakeCore:
    """Stand-in flash_core profile whose release fetch yields the given ``assets``."""

    def __init__(self, assets):
        self._assets = assets

    def has_boot_chain(self, chip):
        return True

    def latest_release(self):
        return ("v3.7.2", [dict(a) for a in self._assets])

    def variants_for_chip(self, assets, chip):
        return [a for a in assets if a.get("chip") == chip]

    def default_variant(self, assets, chip):
        cands = self.variants_for_chip(assets, chip)
        return cands[0] if cands else None


def _profile(**over) -> FirmwareProfile:
    # Pin the chip to avoid serial detection. A registered profile key keeps the source-only flag
    # available.
    kw = dict(backend="esptool", chip="esp32", core_id="halehound",
              raw={"resolver_params": {"on_error": "source_only_empty"}})
    kw.update(over)
    return FirmwareProfile(**kw)


def _run(monkeypatch, profile, assets):
    monkeypatch.setattr(flash_core, "get_profile", lambda pid: _FakeCore(assets))
    lines: list[str] = []
    ok = FlashEngine().flash("COM5", profile, lambda pct, msg: lines.append(msg))
    return ok, " ".join(lines).lower()


def test_source_only_empty_release_says_build_from_source(monkeypatch):
    ok, joined = _run(monkeypatch, _profile(), [])
    assert ok is False
    assert "source-only" in joined and "build it from source" in joined
    assert "no firmware asset for chip" not in joined


def test_nonempty_release_with_no_chip_match_keeps_generic_message(monkeypatch):
    # A release with binaries for other chips has a coverage gap.
    ok, joined = _run(monkeypatch, _profile(), [{"name": "x-esp32s3.bin", "chip": "esp32s3"}])
    assert ok is False
    assert "no firmware asset for chip esp32" in joined
    assert "source-only" not in joined


def test_non_source_only_profile_keeps_generic_message(monkeypatch):
    # An empty release alone cannot establish that a profile is source-only.
    ok, joined = _run(monkeypatch, _profile(raw={"resolver_params": {}}), [])
    assert ok is False
    assert "no firmware asset for chip esp32" in joined
    assert "source-only" not in joined
