"""The SD workspace asks for a local, reviewed drive and a current image release."""

import pytest
from flask import Flask, request

from src.core.backends import sd_backend
from src.core.flash_engine import FlashEngine
from src.ui.web import board_api

DRIVE = {
    "device": "/dev/card", "name": "Test card", "size": 16_000_000_000,
    "bus": "USB", "identity": "card-1", "medium_id": "medium-1", "disk_id": "disk-1",
    "removable": True, "system": False, "boot": False, "fixed": False,
    "labels": ["CARD"], "labels_known": True,
}
IMAGE = {"name": "image.img.xz", "url": "https://github.com/example/image.img.xz", "size": 100}


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.secret_key = "sd-route-test"
    cards = [DRIVE.copy()]
    images = [IMAGE.copy()]
    calls = {"scan": 0, "lookup": 0, "write": [], "events": [], "audit": []}

    def detect(_line):
        calls["scan"] += 1
        return [card.copy() for card in cards]

    def discover(_profile, _line):
        calls["lookup"] += 1
        return [item.copy() for item in images]

    monkeypatch.setattr(sd_backend, "detect_sd_cards", detect)
    monkeypatch.setattr(sd_backend, "discover_images", discover)
    monkeypatch.setattr(sd_backend, "raw_write_permission_reason", lambda: None)

    class Engine:
        busy = False
        result = True
        message = "[sd] verification FAILED: card contents differ"

        def let_work_in(self):
            pass

        def is_port_busy(self, _device):
            return self.busy

        def busy_words(self, _device, words):
            return words

        def flash_sd_image(self, profile, asset, device, progress_callback, **options):
            calls["write"].append((profile, asset, device, options))
            progress_callback(100, "[sd] verification passed" if self.result else self.message)
            return self.result

    engine = Engine()
    board_api.register(
        app, engine=engine, emit=lambda event, data: calls["events"].append((event, data)),
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        body=lambda: request.get_json(silent=True) or {},
        audit=lambda *args, **kwargs: calls["audit"].append((args, kwargs)),
        load_settings=lambda: {}, limited=lambda: False, known_port=lambda _port: False,
        release_port=lambda _port: None, hand_over=lambda _port, _board: lambda: True,
        dispatch=lambda run, _label, **_kwargs: run(), local_only=True, behind_proxy=False,
    )
    return app.test_client(), cards, images, engine, calls


def request_write(client, **changes):
    body = {"profile": "pwnagotchi", "device": DRIVE["device"], "image": IMAGE["name"],
            "url": IMAGE["url"], "confirm": True}
    body.update(changes)
    return client.post("/api/sd/write", json=body)


def test_network_session_cannot_list_or_write(workspace):
    client, _cards, _images, _engine, calls = workspace
    for method, path in (("get", "/api/sd/drives"),
                         ("get", "/api/sd/images?profile=pwnagotchi"),
                         ("post", "/api/sd/write")):
        response = getattr(client, method)(path, json={} if method == "post" else None,
                                           environ_overrides={"REMOTE_ADDR": "192.0.2.10"})
        assert response.status_code == 403
        assert response.json["error"] == "not_here"
    assert calls["scan"] == calls["lookup"] == 0
    assert calls["write"] == []


@pytest.mark.parametrize("change", [
    {"fixed": True}, {"system": True}, {"boot": True},
    {"identity": ""}, {"size": sd_backend._MAX_SD_BYTES},
])
def test_only_identified_removable_cards_are_listed(workspace, change):
    client, cards, _images, _engine, _calls = workspace
    cards[0].update(change)
    response = client.get("/api/sd/drives")
    assert response.status_code == 200
    assert response.json["drives"] == []


def test_write_requires_explicit_confirmation(workspace):
    client, _cards, _images, _engine, calls = workspace
    client.get("/api/sd/drives")
    response = request_write(client, confirm=False)
    assert response.status_code == 409
    assert response.json["error"] == "confirm_required"
    assert calls["lookup"] == 0
    assert calls["write"] == []


def test_drive_must_be_in_last_list(workspace):
    client, _cards, _images, _engine, calls = workspace
    client.get("/api/sd/drives")
    response = request_write(client, device="/dev/other")
    assert response.status_code == 409
    assert calls["lookup"] == 0
    assert calls["write"] == []


def test_changed_image_is_refused(workspace):
    client, _cards, images, _engine, calls = workspace
    client.get("/api/sd/drives")
    client.get("/api/sd/images?profile=pwnagotchi")
    images[0]["url"] = "https://github.com/example/other.img.xz"
    response = request_write(client)
    assert response.status_code == 409
    assert calls["write"] == []


def test_busy_drive_is_refused(workspace):
    client, _cards, _images, engine, calls = workspace
    client.get("/api/sd/drives")
    engine.busy = True
    response = request_write(client)
    assert response.status_code == 409
    assert calls["lookup"] == 0
    assert calls["write"] == []


def test_confirmed_request_uses_engine_and_records_request(workspace):
    client, _cards, _images, _engine, calls = workspace
    client.get("/api/sd/drives")
    response = request_write(client)
    assert response.status_code == 200
    assert len(calls["write"]) == 1
    profile, asset, device, options = calls["write"][0]
    assert (profile, asset, device) == ("pwnagotchi", IMAGE, DRIVE["device"])
    assert options["expected_target"] == DRIVE
    assert options["verify"] is True and options["confirmed"] is True
    assert options["work_id"] == response.json["work"]
    assert calls["audit"][0][0] == ("sd_image",)
    assert calls["events"][-1][1]["verified"] is True


def test_failed_job_keeps_engine_reason_in_final_event(workspace):
    client, _cards, _images, engine, calls = workspace
    client.get("/api/sd/drives")
    engine.result = False
    assert request_write(client).status_code == 200
    assert calls["events"][-1][1]["verified"] is False
    assert calls["events"][-1][1]["message"] == engine.message


def test_engine_passes_reviewed_target_to_backend(monkeypatch):
    received = {}

    def flash(_profile, _asset, target, _line, _progress, **options):
        received.update(options, target=target)
        options["before_open"]()
        return 0

    monkeypatch.setattr(sd_backend, "flash_sd", flash)
    engine = FlashEngine()
    assert engine.flash_sd_image("pwnagotchi", IMAGE, DRIVE["device"], confirmed=True,
                                 expected_target=DRIVE, work_id="job") is True
    assert received["target"] == sd_backend.DriveTarget.from_card(DRIVE)
    assert received["verify"] is True
