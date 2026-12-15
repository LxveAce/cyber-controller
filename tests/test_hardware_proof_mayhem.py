"""HackRF tool availability and hardware proof in the firmware list."""

from __future__ import annotations

import re

import pytest

pytest.importorskip("flask")

from src.core import flash_badges
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_hackrf_tool_and_proof_are_separate_facts(installed):
    row = next(row for row in flash_badges.rows(lambda _backend: installed)
               if row.id == "mayhem")

    assert row.backend == "hackrf_spiflash"
    assert row.tool_found is installed
    assert row.why == ("not shown" if installed else "no tool")
    assert row.requirements["hardware_proven"] is False


@pytest.mark.parametrize("build", ["", "hackrf", "portarf", "hpro"])
def test_no_hackrf_build_has_hardware_proof(build):
    assert flash_badges.hardware_proven("hackrf_spiflash", build) is False


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_flash_page_keeps_hardware_proof_visible(monkeypatch, tmp_path, installed):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(flash_badges, "tool_installed", lambda _backend: installed)
    app, _socket = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        response = client.get("/reform")

        assert response.status_code == 200
        page = response.get_data(as_text=True)
        match = re.search(r'<div class="fwrow[^\"]*"[^>]*data-name="portapack mayhem[^\"]*"'
                          r'[^>]*>.*?</div>', page, re.S)
        assert match is not None
        row = match.group()
        assert ("Tool installed" if installed else "Tool not installed") in row
        assert "Not proven on real hardware yet." in row
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
