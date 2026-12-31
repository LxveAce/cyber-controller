"""Drive the signed-in workspace with saved sessions and synthetic Wi-Fi inventory."""

import json
import sys
from contextlib import closing, contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.drive.front import Front, Home
from src.core.drive.store import SessionStore
from src.core.field.drive import DriveSession
from src.core.field.surveydb import open_survey
from src.core.hostradio import service, wifi_inventory
from src.security import win_acl
from tests.test_drive_front import move
from tests.test_drive_report import sighting
from tests.test_folder_checks import passes
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import HOME, blocked

SAVED = "receivers.inputs.saved"
REFRESH = "receivers.inputs.refresh"
COMPARE = "receivers.inputs.compare"
INTERNAL = dict(interface="wifi0", external=False, bands=[], driver="", reason="Wi-Fi radio is off.",
                mac="private-address", guid="private-guid")
USB = dict(interface="wifi1", external=True, phy="phy1", bands=["2.4", "5"], driver="test-driver",
           serial="private-serial", product="private-product", usb_id="private-usb")


def seed(store):
    ids = []
    for start, sightings in [
        (1000, [(1, 7, 2412), (1, 2, 2412), (2, 6, 2412), (3, 4, 5180), (4, 1, 5955)]),
        (1100, [(1, 8, 2412), (3, 11, 5180), (5, 6, None)]),
        (1200, [(1, 3, 2412), (2, 9, 2412), (3, 2, 5180)]),
        (1300, [(1, 5, 2412), (2, 5, 2412), (3, 4, 5180)]),
    ]:
        lap = store.create("live", "private-title")
        rows = [sighting(key, heard_at=start + delay, received_at=start + delay, name="private-name",
                         frequency_mhz=mhz, band=wifi_inventory.band_of(mhz), session_id=lap.id)
                for key, delay, mhz in sightings]
        store.append(lap.id, "observations", rows)
        store.save(replace(lap, started_at=start, stopped_at=start + 20 if start != 1300 else None,
                           counts={"rows": len(rows)}, state="stopped"))
        ids.append(lap.id)
    return ids


@contextmanager
def desktop(root):
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(wifi_inventory, "wifi_adapters", return_value=[USB, INTERNAL]) as hardware,
        patch.object(wifi_inventory, "missing_reason", return_value="Check USB power.") as diagnosis,
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        field = app.extensions["cc_field"]
        host = field._services["hostradio"] = service.build(field)
        store = SessionStore(root)
        field._services.update(drive_store=store, survey=Front(store, None, ""))
        ids = seed(store)
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, hardware=hardware, diagnosis=diagnosis,
                              host=host, store=store, ids=ids, field=field)


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as desk:
        _, boot, _ = bootstrap(desk.client, HOME)
        snapshot = desk.client.get(COMMANDS).json
        assert "fixture" not in boot["capabilities"]
        assert all(key not in snapshot["disabled"] for key in (SAVED, REFRESH, COMPARE))
        desk.event = dict(documentId=boot["documentId"], revision=boot["revision"],
                          registryRevision=snapshot["revision"])
        yield desk


def invoke(desk, action, data=None, status=200, **changes):
    event = dict(desk.event, id=action, request=data or {"usbOnly": False}) | changes
    response = desk.client.post(INVOKE, headers=desk.headers, json=event)
    assert response.status_code == status, response.json
    assert b"private-" not in response.data and b"02:00:00" not in response.data
    if status == 200:
        return response.json["result"]
    assert response.json["refused"]


def groups(desk):
    laps = invoke(desk, SAVED)["laps"]
    refs = {row["record"]: row["ref"] for row in laps}
    a, b, c, d = (refs[key] for key in desk.ids)
    return dict(a=a + "," + b, b=c + "," + d)


def test_saved_inventory_and_explicit_refresh_have_separate_evidence(desk):
    before = invoke(desk, SAVED)["inventory"]
    assert before["checkedAt"] is None and not before["checked"]
    desk.hardware.assert_not_called()
    with patch("src.ui.web.workspace.handlers.parity_host_inputs.time", return_value=1010):
        fresh = invoke(desk, REFRESH)["inventory"]
    assert fresh["checkedAt"] == 1010
    assert fresh["total"] == 2 and fresh["usb"] == 1
    usb, internal = fresh["adapters"]
    assert usb["bands"] == ["2.4", "5"] and usb["enabledKnown"]
    assert not internal["bands"] and internal["reason"] == "Wi-Fi radio is off."
    with patch("src.ui.web.workspace.handlers.parity_host_inputs.time", return_value=1040):
        cached = invoke(desk, SAVED, {"usbOnly": True})["inventory"]
    assert cached["readAt"] - cached["checkedAt"] == 30 and cached["adapters"] == [usb]
    desk.hardware.assert_called_once_with()
    desk.hardware.return_value = [INTERNAL]
    desk.host.adapters(refresh=True)
    changed = invoke(desk, SAVED)["inventory"]
    assert changed["checkedAt"] is None and "driver" in changed["hint"]
    desk.diagnosis.assert_not_called()
    desk.hardware.return_value = []
    empty = invoke(desk, REFRESH, {"usbOnly": True})["inventory"]
    assert empty["checked"] and empty["total"] == 0 and empty["hint"] == "Check USB power."
    desk.diagnosis.assert_called_once_with()


def test_grouped_laps_count_common_identities_once_and_keep_missing_intervals_unknown(desk):
    data = groups(desk)
    result = invoke(desk, COMPARE, data)
    assert result["a"] == result["b"] == 2
    assert result["unknownBandA"] == 1 and result["unknownBandB"] == 0
    low, high, six = result["bands"]
    assert low["shared"] == low["union"] == 2
    assert low["a"] == dict(distinct=2, delay=dict(samples=3, medianSeconds=6), unknown=1,
                             interval=dict(samples=1, medianSeconds=106), missing=1)
    assert low["b"] == dict(distinct=2, delay=dict(samples=2, medianSeconds=6), unknown=2,
                             interval=dict(samples=0, medianSeconds=None), missing=2)
    assert high["a"]["interval"] == dict(samples=1, medianSeconds=107)
    assert high["a"]["delay"] == dict(samples=2, medianSeconds=7.5)
    assert high["b"]["delay"] == dict(samples=1, medianSeconds=2)
    assert six["a"]["distinct"] == 1 and six["b"]["distinct"] == six["shared"] == 0
    assert six["a"]["delay"] == dict(samples=0, medianSeconds=None)
    swapped = invoke(desk, COMPARE, dict(a=data["b"], b=data["a"]))
    assert swapped["bands"][0]["b"] == low["a"]
    desk.hardware.assert_not_called()


def test_overlapping_laps_keep_first_sightings_but_have_no_ordered_interval(desk):
    first = desk.store.load(desk.ids[0])
    desk.store.save(replace(first, stopped_at=1110))
    low = invoke(desk, COMPARE, groups(desk))["bands"][0]["a"]
    assert low["delay"]["samples"] == 3
    assert low["missing"] == 2 and low["interval"] == dict(samples=0, medianSeconds=None)
    desk.hardware.assert_not_called()


def test_stale_or_invalid_groups_cannot_mix_versions_or_read_other_files(desk):
    data = groups(desk)
    invoke(desk, COMPARE, data | {"b": data["a"]}, 400)
    invoke(desk, COMPARE, data | {"a": "../invalid"}, 400)
    invoke(desk, COMPARE, data | {"b": "0" * 64}, 409)
    desk.store.append(desk.ids[0], "observations", [{"bad": "private-row"}])
    invoke(desk, COMPARE, data, 409)
    invoke(desk, COMPARE, groups(desk), 409)
    desk.hardware.assert_not_called()


def test_a_lap_that_moves_to_the_database_is_still_compared(desk, monkeypatch):
    passes(monkeypatch)
    data = groups(desk)
    before = invoke(desk, COMPARE, data)
    # The move keeps a drive only where its folder can be made private, which the desktop's own
    # patch refuses. This one has to end before that one does.
    with (patch.object(win_acl, "_run_icacls", return_value=True),
          closing(open_survey(desk.store.root, app_version="1")) as survey):
        front = desk.field._services["survey"] = Front(desk.store, survey, "")
        assert isinstance(move(front, desk.ids[0]), DriveSession)
        assert front.home(desk.ids[0]) is Home.DATABASE
        assert len(invoke(desk, SAVED)["laps"]) == 4
        invoke(desk, COMPARE, data, 409)
        assert invoke(desk, COMPARE, groups(desk)) == before
    desk.hardware.assert_not_called()


@pytest.mark.parametrize("action", [SAVED, REFRESH, COMPARE])
def test_local_access_and_revisions_are_checked_before_reading(desk, action):
    data = groups(desk) if action == COMPARE else {"usbOnly": True}
    event = dict(desk.event, id=action, request=data)
    assert desk.client.post(INVOKE, json=event).status_code == 403
    foreign = desk.headers | {"Forwarded": "for=192.0.2.1"}
    assert desk.client.post(INVOKE, headers=foreign, json=event).status_code == 403
    invoke(desk, action, data, 409, revision=event["revision"] + 1)
    invoke(desk, action, data, 409, registryRevision="old")
    desk.hardware.assert_not_called()


def test_unavailable_hardware_does_not_hide_saved_laps(desk):
    desk.field._services["hostradio"] = None
    saved = invoke(desk, SAVED)
    assert saved["inventory"] is None and len(saved["laps"]) == 4
    invoke(desk, REFRESH, status=503)
    assert invoke(desk, COMPARE, groups(desk))["a"] == 2
    desk.hardware.assert_not_called()


def browser(desk):
    for line in sys.stdin:
        req = json.loads(line)
        path = req["path"]
        if path == INVOKE:
            event = json.loads(req["body"])
            assert event["id"] in (SAVED, REFRESH, COMPARE)
            stage = req["stage"]
            desk.hardware.return_value = [] if stage == "empty" else [USB, INTERNAL]
            if stage == "expired":
                for _ in range(4):
                    bootstrap(desk.client)
            if stage == "changed":
                desk.store.append(desk.ids[1], "observations", [sighting()])
            probes = desk.hardware.call_count
            response = desk.client.post(path, headers=req["headers"], data=req["body"])
            expected = event["id"] == REFRESH and response.status_code == 200
            assert desk.hardware.call_count - probes == int(expected)
            assert b"private-" not in response.data
        else:
            assert path in (HOME, COMMANDS) or path.startswith("/work/assets/")
            response = desk.client.get(path, headers=req["headers"])
        with response:
            print(json.dumps(dict(status=response.status_code, body=response.get_data(as_text=True),
                                  contentType=response.content_type)), flush=True)


if __name__ == "__main__":
    with redirect_stderr(StringIO()), desktop(Path(mkdtemp())) as session:
        browser(session)
