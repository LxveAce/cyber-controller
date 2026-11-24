"""The workspace firmware list offers a Flash button only for what this build can flash here.

Runs against the real shipped profiles. Tool presence is injected, so the result does not depend
on what happens to be installed on the machine running the tests.
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("flask")

from conftest import PROFILES_DIR

from src.core import flash_badges, profile_loader, qflipper_tool
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_backends import BACKENDS
from src.core.flash_badges import categories, rows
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


def _flashable(listing):
    return [row for row in listing if not row.reason]


def _unavailable(listing):
    return [row for row in listing if row.reason]


@pytest.fixture(scope="module")
def profiles():
    loaded = _load_profiles()
    assert len(loaded) == len(list(PROFILES_DIR.glob("*.json")))
    return loaded


@pytest.fixture(autouse=True)
def _no_qflipper(monkeypatch):
    """No qFlipper of any kind, whatever the machine has."""
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda directory=None: qflipper_tool.QFlipperTools(None, None, ""))


def test_every_profile_is_listed_once_in_exactly_one_group(profiles):
    listing = _flash_rows(_no_tools)
    names = [row["name"] for row in listing["flashable"] + listing["unavailable"]]
    assert sorted(names) == sorted(profiles)


@pytest.mark.parametrize("tools", [_no_tools, _all_tools])
def test_the_page_is_handed_the_rows_of_the_core_as_data(tools):
    listing = rows(tools)
    page = _flash_rows(tools)

    assert page["flashable"] == [row.as_dict() for row in _flashable(listing)]
    assert page["unavailable"] == [row.as_dict() for row in _unavailable(listing)]
    assert page["cats"] == categories(listing)


def test_the_page_is_handed_only_the_groups_its_rows_are_in(tmp_path, monkeypatch):
    (tmp_path / "a.json").write_text('{"id": "a", "name": "Meshtastic"}', encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", tmp_path)

    assert _flash_rows(_no_tools)["cats"] == ["Mesh / LoRa"]


def test_the_page_asks_the_tool_check_of_the_core_when_it_is_not_handed_one(monkeypatch):
    monkeypatch.setattr(flash_badges, "tool_installed", _all_tools)

    assert len(_flash_rows()["flashable"]) == 31


@pytest.mark.parametrize("tools", [_no_tools, _all_tools])
def test_a_backend_the_route_cannot_drive_is_never_offered_a_flash_button(profiles, tools):
    listing = rows(tools)
    for row in _flashable(listing):
        assert row.backend in ROUTE_BACKENDS, row
        assert row.backend == _backend_of(row.name, profiles)
        assert row.reason == ""
    unavailable = {row.name: row for row in _unavailable(listing)}
    for name in profiles:
        if _backend_of(name, profiles) not in ROUTE_BACKENDS:
            assert name in unavailable, f"{name} must not be offered"
    for row in _unavailable(listing):
        assert row.reason.strip(), row
        assert "—" not in row.reason


def test_without_external_tools_only_esptool_firmware_is_offered():
    listing = rows(_no_tools)
    assert {row.backend for row in _flashable(listing)} == {"esptool"}
    reasons = {row.name: row.reason for row in _unavailable(listing)}
    assert "qFlipper" in reasons["Flipper Zero — Momentum"]
    assert "not installed" in reasons["Flipper Zero — Momentum"]
    assert "Realtek" in reasons["BW16 Deauther (RTL8720DN)"]


def test_an_installed_tool_makes_its_firmware_flashable():
    flashable = {row.name: row for row in _flashable(rows(_all_tools))}
    assert flashable["Flipper Zero — Momentum"].backend == "qflipper"
    assert flashable["BW16 Deauther (RTL8720DN)"].backend == "rtl8720"
    assert {row.backend for row in flashable.values()} == ROUTE_BACKENDS


@pytest.mark.parametrize("name, needle", [
    ("Kali Linux ARM", "no single image"),             # no image to write at all
    ("Pwnagotchi", "SD card"),
    ("RayHunter", "Orbic"),                            # adb backend, installed from its own card
    ("CatSniffer V3 (multiprotocol sniffer)", "cc2538-bsl"),
    ("RNode Firmware (nRF52)", "nrfutil"),
    ("PortaPack Mayhem (HackRF One / Pro / PortaRF)", "hackrf"),
    ("Custom / local .bin", "file of your own"),       # flashed as a file of one's own
    ("ESP-AT (Espressif)", "file"),
    ("Flock-You", "source code"),                      # source-first project, no prebuilt binary
    ("Chasing Your Tail NG", "source code"),
])
def test_unavailable_firmware_says_why_whatever_is_installed(name, needle):
    for tools in (_no_tools, _all_tools):
        reasons = {row.name: row.reason for row in _unavailable(rows(tools))}
        assert needle in reasons[name], reasons[name]


def test_the_nrf_sniffer_says_that_it_is_not_published_as_a_fixed_version():
    for tools in (_no_tools, _all_tools):
        reasons = {row.name: row.reason for row in _unavailable(rows(tools))}
        assert reasons["nRF Sniffer for 802.15.4 (nRF52840 Dongle)"] == (
            "The firmware is not published as a fixed version yet, so there is nothing to "
            "download.")


@pytest.mark.parametrize("tools, flashable, unavailable", [(_no_tools, 26, 26),
                                                           (_all_tools, 31, 21)])
def test_how_many_rows_can_be_flashed(tools, flashable, unavailable):
    listing = rows(tools)

    assert (len(_flashable(listing)), len(_unavailable(listing))) == (flashable, unavailable)


def test_firmware_that_works_stays_flashable():
    flashable = {row.name for row in _flashable(rows(_no_tools))}
    for name in ("ESP32 Marauder", "Bruce", "Meshtastic", "RNode (Reticulum LoRa)", "M5Gotchi",
                 "M5PORKCHOP", "POSEIDON", "ESP32 Dual-Band Wardriver"):
        assert name in flashable, name


def test_rows_keep_their_danger_label_in_both_groups(profiles):
    danger = {row.name: row.danger for row in rows(_no_tools)}
    assert danger["POSEIDON"] == "illegal-tx"                                   # flashable
    assert danger["PortaPack Mayhem (HackRF One / Pro / PortaRF)"] == "illegal-tx"   # unavailable
    assert danger["WHAD ButteRFly"] == "lab-only"
    assert danger["ESP32 Marauder"] == ""
    for name, path in profiles.items():
        assert danger[name] == str(profile_loader.load_rich(path).get("danger") or "")


def test_rows_are_grouped_by_category_and_categories_cover_both_groups():
    listing = rows(_no_tools)
    cats = categories(listing)
    assert {row.cat for row in listing} == set(cats)
    order = [cats.index(row.cat) for row in _flashable(listing)]
    assert order == sorted(order)
    assert "Flipper Zero" in cats          # present even with no flashable row


# -- the rendered page ────────────────────────────────────────────────

def _signed_in(monkeypatch, tmp_path, devices=None):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _sio = create_app(devices or DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
    return client


@pytest.fixture
def page(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_badges, "tool_installed", lambda backend: backend == "esptool")
    return _signed_in(monkeypatch, tmp_path).get("/reform").get_data(as_text=True)


def _flash_buttons(page):
    return re.findall(r'<button class="btn sm green fw-flash" data-profile="([^"]*)">', page)


def test_a_profile_file_that_cannot_be_read_leaves_the_page_and_every_other_row(
        monkeypatch, tmp_path):
    folder = tmp_path / "profiles"
    folder.mkdir()
    (folder / "broken.json").write_text("{ not json", encoding="utf-8")
    (folder / "fine.json").write_text('{"id": "fine", "name": "ESP32 Marauder"}',
                                      encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", folder)

    answer = _signed_in(monkeypatch, tmp_path).get("/reform")

    assert answer.status_code == 200
    page = answer.get_data(as_text=True)
    assert _flash_buttons(page) == ["ESP32 Marauder"]
    assert webapp_escape(flash_badges.UNREADABLE) in page
    assert 'data-name="broken"' in page


def test_the_page_and_the_flash_route_know_the_same_firmwares(monkeypatch, tmp_path):
    """The page lists the profiles the app read at its start, as the flash route takes them: a
    file added while the app runs appears after a restart, and one taken away says it cannot be
    read."""
    from src.models.device import Device
    from src.security.web_auth import new_csrf_token

    folder = tmp_path / "profiles"
    folder.mkdir()
    (folder / "a.json").write_text('{"id": "a", "name": "ESP32 Marauder"}', encoding="utf-8")
    (folder / "b.json").write_text('{"id": "b", "name": "Bruce"}', encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", folder)
    devices = DeviceManager()
    devices.add_device(Device(port="COM7", name="Marauder", firmware="marauder", connected=True))
    client = _signed_in(monkeypatch, tmp_path, devices)
    (folder / "c.json").write_text('{"id": "c", "name": "Ghost ESP"}', encoding="utf-8")
    (folder / "b.json").unlink()

    page = client.get("/reform").get_data(as_text=True)

    assert _flash_buttons(page) == ["ESP32 Marauder"]
    assert 'data-name="ghost esp"' not in page
    assert 'data-name="bruce"' in page and webapp_escape(flash_badges.UNREADABLE) in page
    token = new_csrf_token()
    with client.session_transaction() as sess:
        sess["csrf"] = token
    answer = client.post("/api/flash", json={"port": "COM7", "profile_id": "Ghost ESP",
                                             "_csrf": token}, headers={"X-CSRF-Token": token})
    assert answer.status_code == 404


def _rows(page):
    return re.findall(r'<div class="fwrow(?: [^"]*)?"[^>]*data-name="[^"]*"[^>]*>.*?</div>', page,
                      flags=re.S)


def _esptool_only():
    return rows(lambda backend: backend == "esptool")


def test_page_offers_flash_only_on_flashable_rows(page, profiles):
    buttons = re.findall(r'<button class="btn sm green fw-flash" data-profile="([^"]*)">', page)
    assert len(buttons) == len(_flashable(_esptool_only())) > 0
    assert len(_rows(page)) == len(profiles)
    for row in _rows(page):
        if "fw-flash" in row:
            assert "fw-variant" in row
        else:
            assert "fw-variant" not in row
            assert re.search(r'<span class="fwrow-why[^"]*"[^>]*>[^<]+</span>', row), row


def test_page_labels_esptool_only_on_esptool_rows(page):
    assert page.count("esptool bundled") == len(_flashable(_esptool_only()))
    for row in _rows(page):
        assert ("esptool bundled" in row) == ("fw-flash" in row)


def test_page_shows_each_reason_and_danger_label(page):
    listing = _esptool_only()
    assert "Not available from this workspace" in page
    page_rows = _rows(page)
    for entry in _unavailable(listing):
        assert any(webapp_escape(entry.reason) in row for row in page_rows), entry
    labelled = [row for row in page_rows
                if ">illegal-tx</span>" in row or ">lab-only</span>" in row]
    assert len(labelled) == len([row for row in listing if row.danger]) >= 6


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
