"""An unreadable profile still appears under its file stem. The flash route should return the
reason shown on that row and leave other profiles usable."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from src.core import flash_badges
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome
from src.models.device import Device
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app


class _Devices(DeviceManager):
    """A board on COM7 that is only a record: no connection is closed, no port is scanned."""

    def close_connection(self, port, owner=None):
        pass

    def scan_ports(self):
        return []


def _make_client(monkeypatch, tmp_path, *, profile_body: str, engine=None, more=None):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")

    prof_dir = tmp_path / "profiles"
    prof_dir.mkdir()
    (prof_dir / "corrupt.json").write_text(profile_body, encoding="utf-8")
    for name, body in (more or {}).items():
        (prof_dir / name).write_text(body, encoding="utf-8")
    # Register the corrupt profile so the request reaches the file check.
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", prof_dir)

    dm = _Devices()
    dm.add_device(Device(port="COM7", name="Marauder", firmware="marauder", connected=True))

    app, _sio = create_app(dm, engine or FlashEngine(), EventBus(), TargetPool())
    token = new_csrf_token()
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = token
    return client, token


def _post_flash(client, token, profile_id):
    return client.post(
        "/api/flash",
        json={"port": "COM7", "profile_id": profile_id, "_csrf": token},
        headers={"X-CSRF-Token": token},
    )


#: Files the flash cannot read: not JSON, and JSON of a shape it cannot take.
CANNOT_BE_READ = {"not JSON": "{ this is not valid json",
                  "a baud that is no number": '{"name": "Corrupt", "flash_baud": "fast"}',
                  "a board that is no object": '{"name": "Corrupt", "boards": ["no"]}'}
#: A file the flash reads, but the firmware list's checks cannot take.
WRONG_SHAPE = '{"name": "Corrupt", "resolver": "local", "resolver_params": ["no"]}'


class _Engine(FlashEngine):
    """Ends each flash at once, and notes it."""

    def __init__(self):
        super().__init__()
        self.flashed = []

    def flash_outcome(self, port, profile, progress_callback=None, **_kw):
        self.flashed.append(profile.name)
        return FlashOutcome(True, wrote=True, verified=True)


@pytest.mark.parametrize("params", [["no"], "no"], ids=["list", "string"])
def test_bad_resolver_params_have_a_refusal_row_without_hiding_healthy_firmware(
        monkeypatch, tmp_path, params):
    from conftest import PROFILES_DIR

    engine = _Engine()
    body = json.dumps({"name": "Corrupt", "resolver": "local", "resolver_params": params})
    client, token = _make_client(
        monkeypatch, tmp_path, profile_body=body, engine=engine,
        more={"bruce.json": (PROFILES_DIR / "bruce.json").read_text(encoding="utf-8")})
    try:
        listed = client.get("/api/firmware-list")
        assert listed.status_code == 200
        rows = {row["name"]: row for row in listed.get_json()["rows"]}
        assert set(rows) == {"Corrupt", "Bruce"}
        assert (rows["Corrupt"]["why"], rows["Corrupt"]["reason"]) == (
            "unreadable", flash_badges.UNREADABLE)
        assert rows["Bruce"]["reason"] == ""

        refused = _post_flash(client, token, "Corrupt")
        assert refused.status_code == 409
        assert refused.get_json() == {"error": flash_badges.UNREADABLE,
                                      "why": "unreadable", "key": ""}
        assert engine.flashed == []

        healthy = _post_flash(client, token, "Bruce")
        assert healthy.status_code == 200
        assert healthy.get_json()["status"] == "flashing"
    finally:
        client.application.extensions["cc_begin_close"]()
        client.application.extensions["cc_finish_close"]()
    # Closing waits for the worker that the successful request dispatched.
    assert engine.flashed == ["Bruce"]


@pytest.mark.parametrize("body", CANNOT_BE_READ.values(), ids=CANNOT_BE_READ.keys())
def test_a_profile_that_cannot_be_read_is_refused_with_its_row(monkeypatch, tmp_path, body):
    engine = _Engine()
    client, token = _make_client(monkeypatch, tmp_path, profile_body=body, engine=engine)
    resp = _post_flash(client, token, "corrupt")
    assert resp.status_code == 409
    assert resp.get_json() == {"error": flash_badges.UNREADABLE, "why": "unreadable", "key": ""}
    assert engine.flashed == []


@pytest.mark.parametrize("body", [*CANNOT_BE_READ.values(), WRONG_SHAPE],
                         ids=[*CANNOT_BE_READ.keys(), "a shape the list cannot take"])
def test_a_profile_that_cannot_be_read_never_stops_another_firmwares_flash(monkeypatch, tmp_path,
                                                                           body):
    from conftest import PROFILES_DIR

    engine = _Engine()
    client, token = _make_client(monkeypatch, tmp_path, profile_body=body, engine=engine,
                                 more={"bruce.json": (PROFILES_DIR / "bruce.json").read_text(
                                     encoding="utf-8")})
    resp = _post_flash(client, token, "Bruce")
    client.application.extensions["cc_begin_close"]()
    client.application.extensions["cc_finish_close"]()
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["status"] == "flashing"
    assert engine.flashed == ["Bruce"]


def test_unknown_profile_still_404(monkeypatch, tmp_path):
    # An unregistered ID would give a 404 before the profile could be read.
    client, token = _make_client(monkeypatch, tmp_path, profile_body="{ this is not valid json")
    resp = _post_flash(client, token, "does-not-exist")
    assert resp.status_code == 404
