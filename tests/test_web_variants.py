"""Web /api/variants — the read-only backend for the flash-page Board/Variant picker (task #37).

The picker POSTs its chosen asset name straight back as /api/flash's ``variant`` field (added beat
171, b02c70a). This endpoint feeds the dropdown: given a profile name it returns the selectable
release variants the engine would resolve, WITHOUT touching hardware or a live GitHub fetch in the
test (``list_variants`` is monkeypatched — the real one is network-backed and non-fatal on failure).

Covers: a valid profile lists its variants (name/label/chip mapped), missing ``profile`` -> 400,
unknown profile -> 404, an offline/empty release -> 200 with an empty list (so the picker stays at
"No build chosen", and the flash takes the only build for the board's chip or asks),
and that the route is auth-gated.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import flash_core
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import BuildList, FirmwareProfile, FlashEngine
from src.ui.web import app as web_app
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _a_real_profile_name() -> str:
    """A firmware profile that actually ships, so the endpoint clears its profiles.get() gate."""
    names = list(web_app._load_profiles().keys())
    assert names, "no shipped firmware profiles found"
    return names[0]


def _client(engine=None, authed=True):
    app, _sio = create_app(DeviceManager(), engine or FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    if authed:
        with client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
    return client


def test_variants_lists_engine_resolved_builds(monkeypatch):
    # Stub the network-backed resolver so the test is hermetic (real list_variants hits GitHub).
    fake = [
        {"name": "Bruce-m5stack-core4mb.bin", "label": "M5Stack Core (4MB)", "chip": "esp32"},
        {"name": "Bruce-cyd-2432S028.bin", "label": "CYD 2432S028", "chip": "esp32", "url": "x"},
    ]
    monkeypatch.setattr(FlashEngine, "builds_of",
                        lambda self, profile, chip=None: BuildList(fake))

    resp = _client().get("/api/variants?profile=" + _a_real_profile_name())
    assert resp.status_code == 200
    assert (resp.get_json()["fetched"], resp.get_json()["problem"]) == (True, "")
    variants = resp.get_json()["variants"]
    assert [v["name"] for v in variants] == [f["name"] for f in fake]
    # Only name/label/chip and the release of a kept copy are surfaced (no internal url),
    # exactly what the dropdown needs.
    assert variants[0] == {"name": "Bruce-m5stack-core4mb.bin", "label": "M5Stack Core (4MB)",
                           "chip": "esp32", "kept": ""}
    assert "url" not in variants[1]


def test_route_says_when_the_profiles_boards_accept_no_release_build(monkeypatch, tmp_path):
    build = {"name": "fw.dfu", "label": "DFU", "chip": "rp2040", "url": "unused"}

    class Release:
        def latest_release(self):
            return "v1", [build]

        def variants_for_chip(self, assets, chip):
            return [asset for asset in assets if asset["chip"] == chip]

    profile = FirmwareProfile(backend="dfu", core_id="synthetic", chip="rp2040", boards=[
        {"name": "Pico", "chip": "rp2040", "backend": "uf2"}])
    monkeypatch.setattr(flash_core, "PROFILES", {"synthetic": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda _id: Release())
    monkeypatch.setattr(web_app, "_load_profiles",
                        lambda: {"Synthetic": tmp_path / "synthetic.json"})
    engine = FlashEngine()
    monkeypatch.setattr(engine, "load_profile", lambda _path: profile)

    answer = _client(engine).get("/api/variants?profile=Synthetic").get_json()

    assert answer["variants"] == [] and answer["fetched"] is True
    assert answer["problem"] == ("This profile's board rules do not accept any build in this "
                                 "release. Nothing is offered for flashing.")


def test_variants_missing_profile_is_400():
    resp = _client().get("/api/variants")
    assert resp.status_code == 400
    assert "profile is required" in resp.get_json()["error"]


def test_variants_unknown_profile_is_404():
    resp = _client().get("/api/variants?profile=no-such-firmware-xyz")
    assert resp.status_code == 404
    assert "Unknown profile" in resp.get_json()["error"]


def test_variants_offline_release_yields_empty_list(monkeypatch):
    # The real list_variants() returns [] when the release can't be fetched (offline). The endpoint
    # must pass that through as a clean empty list, NOT a 500 — the picker then shows only "Default".
    why = ("GitHub could not be reached. The system said: offline. Check the connection and "
           "flash again.")
    monkeypatch.setattr(FlashEngine, "builds_of", lambda self, profile, chip=None: BuildList(
        [], why, not_asked="no network"))
    resp = _client().get("/api/variants?profile=" + _a_real_profile_name())
    assert resp.status_code == 200
    assert resp.get_json() == {"variants": [], "fetched": False, "problem": why, "asked": "",
                               "not_asked": "no network", "wait_until": ""}


def test_a_firmware_with_no_builds_to_choose_from_is_not_a_list_that_could_not_be_fetched(
        monkeypatch):
    """An empty list has two meanings, and a page has to be able to tell them apart."""
    monkeypatch.setattr(FlashEngine, "builds_of",
                        lambda self, profile, chip=None: BuildList([]))
    resp = _client().get("/api/variants?profile=" + _a_real_profile_name())
    assert resp.get_json() == {"variants": [], "fetched": True, "problem": "", "asked": "",
                               "not_asked": "", "wait_until": ""}


def test_a_list_github_gave_earlier_says_when_and_why_and_which_builds_are_kept(monkeypatch):
    problem = ("GitHub takes no more requests from this computer until 14:05. Without a GitHub "
               "token it allows 60 an hour. This is the list GitHub gave at 13:20.")
    listed = BuildList(
        [{"name": "rnode_firmware_t3s3.zip", "label": "T3S3", "chip": "esp32s3", "kept": "1.86"},
         {"name": "rnode_firmware_tdeck.zip", "label": "T-Deck", "chip": "esp32s3", "kept": ""}],
        problem, "2026-11-23T13:20:00+00:00", "limit", "2026-11-23T14:05:00+00:00")
    monkeypatch.setattr(FlashEngine, "builds_of", lambda self, profile, chip=None: listed)

    answer = _client().get("/api/variants?profile=" + _a_real_profile_name()).get_json()

    assert answer == {
        "variants": [
            {"name": "rnode_firmware_t3s3.zip", "label": "T3S3", "chip": "esp32s3", "kept": "1.86"},
            {"name": "rnode_firmware_tdeck.zip", "label": "T-Deck", "chip": "esp32s3",
             "kept": ""}],
        "fetched": True, "problem": problem, "asked": "2026-11-23T13:20:00+00:00",
        "not_asked": "limit", "wait_until": "2026-11-23T14:05:00+00:00"}


def test_a_kept_answer_of_no_real_time_is_no_list_and_no_failure(monkeypatch):
    """GitHub cannot be asked, and the answer kept for the firmware has a time that is none."""
    import urllib.error
    from pathlib import Path

    import conftest

    from src.core import releases
    from tests.github_stand_in import serve

    api = "https://api.github.com/repos/markqvist/RNode_Firmware/releases/latest"
    kept = Path(releases._path_of(api))
    assert Path(conftest.TEST_HOME).resolve() in kept.resolve().parents, kept
    kept.write_text(f'{{"address": "{api}", "tag": "1.86", "assets": [], "given": NaN}}')
    monkeypatch.setattr(releases, "_held_until", 0.0)
    serve(monkeypatch, {api: urllib.error.URLError("the network is down")})
    (rnode,) = [name for name, path in web_app._load_profiles().items() if path.stem == "rnode"]

    try:
        resp = _client().get("/api/variants?profile=" + rnode)
    finally:
        kept.unlink()

    assert resp.status_code == 200
    assert {key: resp.get_json()[key] for key in ("variants", "fetched", "asked", "not_asked")} == {
        "variants": [], "fetched": False, "asked": "", "not_asked": "no network"}


def test_variants_requires_auth():
    resp = _client(authed=False).get("/api/variants?profile=" + _a_real_profile_name())
    assert resp.status_code in (401, 403)
