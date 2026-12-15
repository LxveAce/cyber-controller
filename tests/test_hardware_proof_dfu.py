"""dfu-util availability and hardware proof in the firmware list."""

from __future__ import annotations

import json

import pytest

from src.core import flash_badges


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_dfu_tool_and_proof_are_separate_facts(tmp_path, monkeypatch, installed):
    path = tmp_path / "firmware.json"
    path.write_text(json.dumps({
        "id": "firmware", "name": "USB firmware", "backend": "dfu",
        "resolver": "github_release",
        "resolver_params": {"api_url": "https://example.invalid/releases/latest"},
    }), encoding="utf-8")
    monkeypatch.setattr(flash_badges.flash_backends, "program_choice",
                        lambda _backend, _first="": (
                            ("/usr/bin/dfu-util", "dfu-util") if installed else (None, "")))

    row, = flash_badges.rows(lambda _backend: installed, {"USB firmware": path})

    assert row.backend == "dfu"
    assert row.tool_found is installed
    assert row.why == ("not shown" if installed else "no tool")
    assert row.requirements["hardware_proven"] is False
    assert row.requirements["requirements"][0]["state"] == (
        "installed" if installed else "missing")


@pytest.mark.parametrize("build", ["", "usb", "rp2040", "other"])
def test_no_dfu_build_has_hardware_proof(build):
    assert flash_badges.hardware_proven("dfu", build) is False
