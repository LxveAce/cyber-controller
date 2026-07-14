"""Reject unresolved placeholders before a staged release can produce a bogus flash command or a
download error. A complete pin must still resolve.
"""
from __future__ import annotations

import pytest

from src.core import flash_core


@pytest.mark.parametrize("pid", ["nrf802154_sniffer", "bluestress"])
def test_staged_pinned_profile_raises_clear_error(pid):
    core = flash_core.get_profile(pid)
    with pytest.raises(ValueError) as ei:
        core.latest_release()
    msg = str(ei.value)
    assert pid in msg, "the error must name the staged profile"
    assert "staged" in msg.lower() or "not finalized" in msg.lower()


def test_pinned_url_rejects_unresolved_placeholder():
    cfg = {
        "id": "stub",
        "resolver_params": {"url_sources": {"raw": "https://raw.githubusercontent.com/o/r/<sha>"}},
    }
    with pytest.raises(ValueError):
        flash_core._pinned_url(cfg, "raw", "fw.bin")


def test_finalized_pin_still_resolves():
    core = flash_core.get_profile("rtl8720")
    _tag, assets = core.latest_release()
    assert assets
    assert all("<" not in a["url"] and ">" not in a["url"] for a in assets)
