"""Nordic DFU tool availability and hardware proof in the firmware list."""

from __future__ import annotations

import re

import pytest

pytest.importorskip("flask")

from src.core import flash_badges
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app


NORDIC_PROFILES = ("nrf802154_sniffer", "rnode_nrf", "whad_butterfly")


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_nordic_tool_and_proof_are_separate_facts(installed):
    rows = {row.id: row for row in flash_badges.rows(lambda _backend: installed)}

    for profile_id in NORDIC_PROFILES:
        row = rows[profile_id]
        assert row.backend == "nrf_dfu"
        assert row.tool_found is installed
        assert row.requirements["hardware_proven"] is False
        if installed:
            assert row.why != "no tool"
        else:
            assert row.why != ""


@pytest.mark.parametrize("build", ["", "nrf52840", "rak4631", "techo", "heltec_t114"])
def test_no_nordic_build_has_hardware_proof(build):
    assert flash_badges.hardware_proven("nrf_dfu", build) is False


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_flash_page_keeps_nordic_hardware_proof_visible(monkeypatch, tmp_path, installed):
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
        names = {row.name.lower() for row in flash_badges.rows(lambda _backend: installed)
                 if row.id in NORDIC_PROFILES}
        for name in names:
            match = re.search(r'<div class="fwrow[^\"]*"[^>]*data-name="' + re.escape(name) +
                              r'[^\"]*"[^>]*>.*?</div>', page, re.S)
            assert match is not None
            row = match.group()
            assert ("Tool installed" if installed else "Tool not installed") in row
            assert "Not proven on real hardware yet." in row
        for profile_id in NORDIC_PROFILES:
            answer = client.get("/api/firmware-requirements", query_string={
                "profile_id": profile_id, "build": "nrf52840"})
            assert answer.status_code == 200
            assert answer.get_json()["hardware_proven"] is False
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
