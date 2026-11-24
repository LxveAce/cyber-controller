"""The workspace firmware list offers a Flash button only for what this build can flash here.

Runs against the real shipped profiles. Tool presence is injected, so the result does not depend
on what happens to be installed on the machine running the tests.
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("flask")

from conftest import PROFILES_DIR

from src.core import flash_badges, profile_loader
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_backends import BACKENDS
from src.core.flash_engine import FlashEngine
from src.ui.web import app as webapp
from src.ui.web.app import _flash_rows, _load_profiles, create_app

ROUTE_BACKENDS = {name for name, backend in BACKENDS.items() if backend.offered}


def _no_tools(_backend):
    return False


def _all_tools(_backend):
    return True


def _backend_of(name, profiles):
    return str(profile_loader.load_rich(profiles[name]).get("backend") or "esptool").lower()


@pytest.fixture(scope="module")
def profiles():
    loaded = _load_profiles()
    assert len(loaded) == len(list(PROFILES_DIR.glob("*.json")))
    return loaded


def test_every_profile_is_listed_once_in_exactly_one_group(profiles):
    listing = _flash_rows(profiles, _no_tools)
    names = [row["name"] for row in listing["flashable"] + listing["unavailable"]]
    assert sorted(names) == sorted(profiles)


@pytest.mark.parametrize("tools", [_no_tools, _all_tools])
def test_a_backend_the_route_cannot_drive_is_never_offered_a_flash_button(profiles, tools):
    listing = _flash_rows(profiles, tools)
    for row in listing["flashable"]:
        assert row["backend"] in ROUTE_BACKENDS, row
        assert row["backend"] == _backend_of(row["name"], profiles)
        assert row["reason"] == ""
    unavailable = {row["name"]: row for row in listing["unavailable"]}
    for name in profiles:
        if _backend_of(name, profiles) not in ROUTE_BACKENDS:
            assert name in unavailable, f"{name} must not be offered"
    for row in listing["unavailable"]:
        assert row["reason"].strip(), row
        assert "—" not in row["reason"]


def test_without_external_tools_only_esptool_firmware_is_offered(profiles):
    listing = _flash_rows(profiles, _no_tools)
    assert {row["backend"] for row in listing["flashable"]} == {"esptool"}
    reasons = {row["name"]: row["reason"] for row in listing["unavailable"]}
    assert "qFlipper" in reasons["Flipper Zero — Momentum"]
    assert "not installed" in reasons["Flipper Zero — Momentum"]
    assert "Realtek" in reasons["BW16 Deauther (RTL8720DN)"]


def test_an_installed_tool_makes_its_firmware_flashable(profiles):
    flashable = {row["name"]: row for row in _flash_rows(profiles, _all_tools)["flashable"]}
    assert flashable["Flipper Zero — Momentum"]["backend"] == "qflipper"
    assert flashable["BW16 Deauther (RTL8720DN)"]["backend"] == "rtl8720"
    assert {row["backend"] for row in flashable.values()} == ROUTE_BACKENDS


@pytest.mark.parametrize("name, needle", [
    ("Kali Linux ARM", "no single image"),             # no image to write at all
    ("Pwnagotchi", "SD card"),
    ("RayHunter", "Orbic"),                            # adb backend, installed from its own card
    ("CatSniffer V3 (multiprotocol sniffer)", "cc2538-bsl"),
    ("RNode Firmware (nRF52)", "nrfutil"),
    ("PortaPack Mayhem (HackRF One / Pro / PortaRF)", "hackrf"),
    ("Custom / local .bin", "file"),                   # nothing in the workspace supplies a local file
    ("ESP-AT (Espressif)", "file"),
    ("Flock-You", "source code"),                      # source-first project, no prebuilt binary
    ("Chasing Your Tail NG", "source code"),
])
def test_unavailable_firmware_says_why_whatever_is_installed(profiles, name, needle):
    for tools in (_no_tools, _all_tools):
        reasons = {row["name"]: row["reason"] for row in _flash_rows(profiles, tools)["unavailable"]}
        assert needle in reasons[name], reasons[name]


def test_the_nrf_sniffer_says_that_it_is_not_published_as_a_fixed_version(profiles):
    for tools in (_no_tools, _all_tools):
        unavailable = _flash_rows(profiles, tools)["unavailable"]
        reasons = {row["name"]: row["reason"] for row in unavailable}
        assert reasons["nRF Sniffer for 802.15.4 (nRF52840 Dongle)"] == (
            "The firmware is not published as a fixed version yet, so there is nothing to "
            "download.")


@pytest.mark.parametrize("tools, flashable, unavailable", [(_no_tools, 26, 26),
                                                           (_all_tools, 31, 21)])
def test_how_many_rows_can_be_flashed(profiles, tools, flashable, unavailable):
    listing = _flash_rows(profiles, tools)

    assert (len(listing["flashable"]), len(listing["unavailable"])) == (flashable, unavailable)


def test_firmware_that_works_stays_flashable(profiles):
    flashable = {row["name"]: row for row in _flash_rows(profiles, _no_tools)["flashable"]}
    for name in ("ESP32 Marauder", "Bruce", "Meshtastic", "RNode (Reticulum LoRa)", "M5Gotchi",
                 "M5PORKCHOP", "POSEIDON", "ESP32 Dual-Band Wardriver"):
        assert name in flashable, name


def test_rows_keep_their_danger_label_in_both_groups(profiles):
    listing = _flash_rows(profiles, _no_tools)
    danger = {row["name"]: row["danger"] for row in listing["flashable"] + listing["unavailable"]}
    assert danger["POSEIDON"] == "illegal-tx"                                   # flashable
    assert danger["PortaPack Mayhem (HackRF One / Pro / PortaRF)"] == "illegal-tx"   # unavailable
    assert danger["WHAD ButteRFly"] == "lab-only"
    assert danger["ESP32 Marauder"] == ""
    for name, path in profiles.items():
        assert danger[name] == str(profile_loader.load_rich(path).get("danger") or "")


def test_rows_are_grouped_by_category_and_categories_cover_both_groups(profiles):
    listing = _flash_rows(profiles, _no_tools)
    rows = listing["flashable"] + listing["unavailable"]
    assert {row["cat"] for row in rows} == set(listing["cats"])
    order = [listing["cats"].index(row["cat"]) for row in listing["flashable"]]
    assert order == sorted(order)
    assert "Flipper Zero" in listing["cats"]          # present even with no flashable row


def test_the_default_tool_check_reads_files_only(monkeypatch):
    import socket
    import subprocess

    def refuse(*_args, **_kwargs):
        raise AssertionError("the tool check must not start a process or open a socket")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    for backend in flash_badges.WORKSPACE_BACKENDS:
        assert flash_badges.tool_installed(backend) in (True, False)
    assert flash_badges.tool_installed("esptool") is True


# ── the rendered page ────────────────────────────────────────────────

@pytest.fixture
def page(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(flash_badges, "tool_installed", lambda backend: backend == "esptool")
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
    return client.get("/reform").get_data(as_text=True)


def _rows(page):
    return re.findall(r'<div class="fwrow(?: [^"]*)?"[^>]*data-name="[^"]*"[^>]*>.*?</div>', page,
                      flags=re.S)


def test_page_offers_flash_only_on_flashable_rows(page, profiles):
    listing = _flash_rows(profiles, lambda backend: backend == "esptool")
    buttons = re.findall(r'<button class="btn sm green fw-flash" data-profile="([^"]*)">', page)
    assert len(buttons) == len(listing["flashable"]) > 0
    assert len(_rows(page)) == len(profiles)
    for row in _rows(page):
        if "fw-flash" in row:
            assert "fw-variant" in row
        else:
            assert "fw-variant" not in row
            assert re.search(r'<span class="fwrow-why[^"]*"[^>]*>[^<]+</span>', row), row


def test_page_labels_esptool_only_on_esptool_rows(page, profiles):
    listing = _flash_rows(profiles, lambda backend: backend == "esptool")
    assert page.count("esptool bundled") == len(listing["flashable"])
    for row in _rows(page):
        assert ("esptool bundled" in row) == ("fw-flash" in row)


def test_page_shows_each_reason_and_danger_label(page, profiles):
    listing = _flash_rows(profiles, lambda backend: backend == "esptool")
    assert "Not available from this workspace" in page
    rows = _rows(page)
    for entry in listing["unavailable"]:
        assert any(webapp_escape(entry["reason"]) in row for row in rows), entry
    labelled = [row for row in rows if ">illegal-tx</span>" in row or ">lab-only</span>" in row]
    expected = [e for e in listing["flashable"] + listing["unavailable"] if e["danger"]]
    assert len(labelled) == len(expected) >= 6


def webapp_escape(text):
    from markupsafe import escape

    return str(escape(text))


def test_reform_page_builds_the_list_once_per_render(monkeypatch, tmp_path):
    calls = []
    real = webapp._flash_rows
    monkeypatch.setattr(webapp, "_flash_rows", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
    assert client.get("/reform").status_code == 200
    assert calls == [1]
