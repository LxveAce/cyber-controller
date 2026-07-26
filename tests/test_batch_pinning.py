"""FlashEngine owns SHA-256 verification and zip extraction. Batch jobs must go through it
so pinned firmware gets the same checks as a single flash.
"""
from __future__ import annotations

import re

from src.core import batch


def test_deck_flash_plan_docstring_count_matches_actual():
    """Callers rely on the documented deck size when planning jobs."""
    plan = batch.create_deck_flash_plan()
    assert plan and all(isinstance(j, batch.FlashJob) for j in plan)

    doc = batch.create_deck_flash_plan.__doc__ or ""
    m = re.search(r"\((\d+)\s+devices\)", doc)
    assert m, f"docstring must state a '(N devices)' count, got: {doc!r}"
    assert int(m.group(1)) == len(plan), (
        f"docstring claims {m.group(1)} devices but the plan returns {len(plan)}"
    )


def test_pinned_firmware_flashes_through_the_engine_that_enforces_the_pin(monkeypatch):
    from src.core.flash_engine import FirmwareProfile, FlashEngine
    prof = FirmwareProfile(id="bluejammer_esp32", core_id="bluejammer_esp32", chip="esp32")
    monkeypatch.setattr(FirmwareProfile, "from_file", classmethod(lambda cls, p: prof))
    routed = []
    monkeypatch.setattr(FlashEngine, "flash",
                        lambda self, port, profile, progress=None: (routed.append(profile) or True))
    bf = batch.BatchFlasher(on_line=lambda _s: None)
    res = bf.flash_sequential([batch.FlashJob(port="COM3", profile_id="bluejammer_esp32")])
    assert routed and routed[0] is prof and res[0].success is True
