"""Exercise the installed Listen commands with a synthetic receiver inventory."""

import json
import sqlite3
import sys
from contextlib import closing, contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import install
from src.core.sdr import calibration, discovery, programs
from src.core.sdr.audio import ListenService
from src.core.sdr.owner import ReceiverOwner
from src.ui.web.workspace.handlers.parity_listening_preferences import Choices
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_listen_live import HOME, RTL

SECOND = replace(RTL, id="rtlsdr:second", index=7, serial="second")
READ = "listen.restoreChoices"
SAVE = "listen.saveChoices"
PLAN = "listen.bandPlan"
WEATHER = dict(country="US", preset="wx", freq_hz=162425000, mode="nfm", step_hz=0,
               gain="7.7", volume=0.25, squelch=3)
AIR = dict(country="DE", preset="air", freq_hz=121500000, mode="am", step_hz=8333,
           gain="33.8", volume=1, squelch=8)


@contextmanager
def desktop(folder):
    with (
        patch.object(install, "config_dir", return_value=folder),
        patch.object(discovery, "list_receivers", return_value=[RTL, SECOND]) as inventory,
        patch.object(calibration, "applied_ppm", return_value=0),
        patch.object(programs, "find", side_effect=AssertionError) as probe,
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        audio = field._services["listen"] = ListenService(owner, field)
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]
        revision = client.get(COMMANDS).json["revision"]

        def send(command, request, decision=None, **changes):
            event = dict(id=command, request=request, documentId=boot["documentId"],
                         registryRevision=revision, revision=boot["revision"])
            extra = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"
                     } if decision else {}
            return client.post(INVOKE, json=event | changes, headers=headers | extra)

        yield SimpleNamespace(**locals())
        probe.assert_not_called()
        assert not audio._sessions
        assert not any(owner.owner_of(device.id) for device in (RTL, SECOND))
        audio.close()


def keys(desk):
    response = desk.send("listen.discover", {})
    assert response.status_code == 200 and b"private-" not in response.data
    return [row["key"] for row in response.json["result"]["receivers"]]


def test_regional_presets_and_ordered_uses(tmp_path):
    with desktop(tmp_path) as desk:
        def plan(country, hz, preset=""):
            reply = desk.send(PLAN, dict(country=country, freq_hz=hz, preset=preset))
            assert reply.status_code == 200, reply.json
            return reply.json["result"]

        us = plan("US", 433920000)
        assert us["uses"] == ["Sensors or remotes", "Amateur 70 cm"]
        assert plan("JP", 433920000)["uses"] == ["Amateur 70 cm"]
        assert plan("DE", 121500000, "air")["uses"] == ["Air voice", "Air emergency"]
        assert plan("DE", 121500000)["uses"] == ["Air emergency", "Air voice"]
        assert plan("JP", 82500000, "fm")["uses"] == ["FM broadcast"]
        assert plan("US", 24000000)["uses"] == []
        assert "wx" in {row["key"] for row in us["presets"]}
        assert "wx" not in {row["key"] for row in plan("DE", 162425000)["presets"]}
        desk.inventory.assert_not_called()


def test_two_receivers_survive_app_reopen_silently(tmp_path):
    with desktop(tmp_path) as desk:
        first, second = keys(desk)
        for receiver, profile in [(first, WEATHER), (second, AIR)]:
            draft = dict(profile, receiver=receiver, generation=0)
            review = desk.send(SAVE, draft)
            assert review.status_code == 428
            saved = desk.send(SAVE, draft, review.json["decision"])
            assert saved.json["result"]["choices"] == profile
        assert desk.inventory.call_count == 1

    with desktop(tmp_path) as desk:
        desk.inventory.return_value = [SECOND, RTL]
        assert keys(desk) == [second, first]
        for receiver, profile in [(second, AIR), (first, WEATHER)]:
            restored = desk.send(READ, {"receiver": receiver}).json["result"]
            assert restored["choices"] == profile
            assert restored["generation"] == 1
        assert desk.inventory.call_count == 1


@pytest.mark.parametrize("change", [
    {"country": "ZZ"}, {"country": "JP"}, {"preset": "unknown"}, {"freq_hz": 162430000},
    {"freq_hz": 1766000001}, {"mode": "rtl_433"}, {"step_hz": 5000}, {"step_hz": 42},
    {"gain": "46"}, {"squelch": 10}, {"squelch": True}, {"volume": 0.555}, {"volume": True},
    {"receiver": "rtlsdr:unknown"}, {"acknowledged": True},
])
def test_unsupported_choices_are_refused_before_review(tmp_path, change):
    with desktop(tmp_path) as desk:
        receiver = keys(desk)[0]
        draft = dict(WEATHER, receiver=receiver, generation=0)
        reply = desk.send(SAVE, draft | change)
        assert reply.status_code in (400, 409) and reply.json["refused"]
        assert desk.send(READ, {"receiver": receiver}).json["result"]["generation"] == 0
        assert not (tmp_path / "listening.sqlite3").exists()


def test_every_whole_percent_is_a_valid_output_level():
    for percent in range(101):
        assert Choices("US", volume=percent / 100).plan()["country"] == "US"


def test_stored_output_is_never_rounded_or_coerced(tmp_path):
    with desktop(tmp_path) as desk:
        receiver = keys(desk)[0]
        draft = dict(AIR, receiver=receiver, generation=0, volume=0.55)
        review = desk.send(SAVE, draft)
        assert review.status_code == 428, review.json
        assert desk.send(SAVE, draft, review.json["decision"]).status_code == 200
        with closing(sqlite3.connect(tmp_path / "listening.sqlite3")) as db:
            for value in (True, False, "0.55", None, -0.01, 1.01, 0.5500000000000002,
                          float("nan"), float("inf"), float("-inf")):
                with db:
                    db.execute("UPDATE choices SET body=?", (json.dumps(dict(AIR, volume=value)),))
                assert desk.send(READ, {"receiver": receiver}).status_code == 400


def test_review_binds_choices_receiver_and_revision(tmp_path):
    with desktop(tmp_path) as desk:
        receiver, other = keys(desk)
        draft = dict(WEATHER, receiver=receiver, generation=0)
        assert desk.send(SAVE, draft, revision=-1).status_code == 409
        for change in ({"receiver": other}, {"volume": 1}):
            decision = desk.send(SAVE, draft).json["decision"]
            assert desk.send(SAVE, draft | change, decision).status_code == 403
        decision = desk.send(SAVE, draft).json["decision"]
        claim = desk.owner.claim(RTL.id, "other")
        assert desk.send(SAVE, draft, decision).status_code == 409
        desk.owner.release(claim)
        assert desk.send(READ, {"receiver": receiver}).json["result"]["generation"] == 0
        first = desk.send(SAVE, draft).json["decision"]
        changed = dict(draft, volume=1)
        second = desk.send(SAVE, changed).json["decision"]
        assert desk.send(SAVE, draft, first).status_code == 200
        assert desk.send(SAVE, changed, second).status_code == 409
        assert desk.send(READ, {"receiver": receiver}).json["result"]["choices"] == WEATHER
        desk.field.local_only = False
        assert desk.send(READ, {"receiver": receiver}).status_code == 403
        assert desk.send(SAVE, draft).status_code == 403


def browser_session():
    with TemporaryDirectory() as folder, desktop(Path(folder)) as desk:
        if "--plug-in" in sys.argv:
            desk.inventory.side_effect = [[], [RTL], [RTL]]
        for line in sys.stdin:
            data = json.loads(line)
            path = data["path"]
            assert path in (HOME, INVOKE, COMMANDS, "/api/work/describe?page=listen") or path.startswith("/work/assets/")
            if path == INVOKE:
                assert data["json"]["id"] in ("listen.discover", "listen.watch", READ, SAVE, PLAN)
            response = desk.client.open(**data)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    browser_session()
