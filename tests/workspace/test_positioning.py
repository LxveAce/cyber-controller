import json
import time
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.geo import gpsd, position
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.workspace.kit.providers import board_id
from tests.test_gps_sure_by_what_the_board_showed import _Board
from tests.test_position import GGA, sentence
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.test_readiness import passive, visit

READ = "inventory.position"


@contextmanager
def station():
    with workspace_app() as app, passive() as guards, patch.object(
            gpsd.socket, "create_connection", side_effect=ConnectionRefusedError):
        desk = signed_in(app, "inventory")
        desk.guards = guards
        desk.field = app.extensions["cc_field"]
        desk.manager = desk.field.device_manager
        desk.manager.port_arbiter = PortArbiter()
        desk.field._services["position"] = desk.service = position.build(desk.field)
        desk.service._load_settings = Mock(return_value={})
        desk.tracker = desk.field.gps_tracker
        hub = app.config["cc_hub"] = CrossCommHub(desk.manager)
        try:
            yield desk
        finally:
            desk.service.close()
            hub.close()
            desk.manager.scan_ports.assert_not_called()


@pytest.fixture
def desk():
    with station() as bench:
        yield bench


def test_passive_read(desk):
    assert READ in {item["id"] for item in desk.snapshot()["commands"]}
    reply = desk.send(READ)
    assert reply.state == "done" and reply.again == 2, reply
    assert reply.result["choice"] == "Not started"
    desk.service._load_settings.assert_not_called()
    assert not desk.tracker._listeners


def test_reserved_after_receipt(desk):
    attach(desk, "COM7", firmware="lxveos")
    fix = desk.service.current()
    assert fix.source == "nmea:COM7"
    lease = desk.manager.port_arbiter.reserve("com07")
    try:
        assert desk.service.current() is None
        assert desk.service.nearest(fix.time_utc) is None
    finally:
        lease.close()


def attach(desk, port, description="", serial="private-usb", firmware="", *, feed=True):
    device = Device(port, connected=True, firmware=firmware, description=description,
                    vid="10C4", pid="ea60", serial_number=serial)
    desk.manager.add_device(device)
    board = desk.manager._connections[port] = _Board(port)
    desk.manager._fire_conn_opened(port, board)
    token = desk.tracker.links()[port]
    board.on_line(lambda line: desk.tracker.update(line, port, token=token))
    if feed:
        board.say(sentence(GGA))
    return board


def read(desk):
    reply = desk.send(READ)
    assert reply.state == "done", reply
    assert reply.again == 2
    return reply.result


def rows(desk):
    return {r["receiver"]: r for r in read(desk)["sources"]["rows"]}


def test_inventory_and_air_rule(desk):
    attach(desk, "USB-C", "private-description GPS")
    attach(desk, "USB-D", "CP210x", "other-id")
    attach(desk, "USB-E", "CP2104", "", feed=False)
    attach(desk, "USB-F", "notgps", feed=False)
    assert desk.service.current() is None
    attach(desk, "USB-G", firmware="lxveos")
    assert desk.service.current().source == "nmea:USB-G"
    result = read(desk)
    assert result["inUse"] == "USB-G"
    assert "Other ports without GPS evidence: 3" in result["why"]
    assert not any(word in json.dumps(result) for word in (
        "private-", "other-id", "48.117", "127.0.0.1", "GNGGA", "10C4", "ea60"))
    table = rows(desk)
    assert table["USB-C"]["kind"] == "Dedicated candidate"
    assert table["USB-D"]["kind"] == "Board stream"
    assert table["USB-E"]["kind"] == "Possible handheld"
    assert "USB-F" not in table
    for port in ("USB-C", "USB-D"):
        assert table[port]["fix"].startswith("Not trusted")
    for port in ("USB-C", "USB-D", "USB-E", "USB-G"):
        assert table[port]["id"] == board_id(port, desk.manager.generation(port))
    assert table["USB-G"]["fix"] == "Usable fix"
    assert table["USB-G"]["received"].endswith("Z")
    assert table["USB-G"]["fixTime"] is None


def test_ambiguous_alias_and_reservation_failure(desk):
    for port in ("COM9", "com09", "invalid\n", "a" * 60):
        attach(desk, port, "GNSS", firmware="lxveos")
    assert desk.service.current() is None
    assert [r.availability for r in desk.service.inspect().sources if r.port] == [
        "Ambiguous"] * 4
    attach(desk, "USB-C", firmware="lxveos")
    assert desk.service.current().source == "nmea:USB-C"
    for arbiter in (None, Mock(is_reserved=Mock(side_effect=RuntimeError))):
        desk.manager.port_arbiter = arbiter
        assert desk.service.current() is None
        assert next(r.availability for r in desk.service.inspect().sources
                    if r.label == "USB-C") == "Reservation unknown"


def test_read_scope_and_missing_service(desk):
    visit(desk, "?pane=health&device=" + board_id("USB-A", desk.manager.generation("USB-A")))
    with patch.object(desk.field, "loaded_service", side_effect=AssertionError):
        assert desk.send(READ).code == "denied"
    visit(desk, "?pane=health")
    desk.field._services.pop("position")
    assert desk.send(READ).code == "unavailable"
    desk.field._failed["position"] = "unavailable"
    assert desk.send(READ).code == "unavailable"


def test_preference_recovery_and_history(desk, monkeypatch):
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now)
    desk.tracker._clock = lambda: now
    board = attach(desk, "USB-C", firmware="lxveos")
    first = desk.service.current()
    assert first.source == "nmea:USB-C"
    now += 1
    attach(desk, "USB-D", "NMEA", firmware="lxveos")
    assert desk.service.current().source == "nmea:USB-D"
    assert desk.service.nearest(first.time_utc) is None
    assert desk.service.inspect().previous == board_id("USB-C", desk.manager.generation("USB-C"))
    lease = desk.manager.port_arbiter.reserve("USB-D")
    try:
        board.say(sentence(GGA))
        assert desk.service.current().source == "nmea:USB-C"
        assert "Reserved" in read(desk)["why"]
    finally:
        lease.close()
    assert desk.service.current().source == "nmea:USB-D"


CHANGE = "inventory.choosePosition"


def test_pin_vouches_for_only_one_link(desk):
    attach(desk, "USB-C", "NMEA")
    visit(desk, "")
    assert desk.service.current() is None
    offer = rows(desk)["USB-C"]["pin"]
    assert desk.send(offer, confirm=False).status == 428
    assert desk.service.current() is None
    outcome = desk.send(offer)
    assert outcome.state == "done", outcome
    assert "Uses every position this port prints." in outcome.review
    assert "Pinned GPS does not switch receivers." in outcome.review
    fix = desk.service.current()
    assert fix.sure and fix.source == "nmea:USB-C"
    assert not desk.tracker.snapshot()["sure"]
    assert not desk.tracker.fix_of("USB-C").sure
    token = desk.tracker.begin_link("USB-C")
    desk.tracker.update(sentence(GGA), "USB-C", token=token)
    assert desk.service.current() is None
    assert rows(desk)["USB-C"]["pin"]["label"] == "Pin"


def test_off_holds_after_stop_and_reads(desk):
    desk.service.start()
    with patch.object(desk.service, "_load_settings", side_effect=OSError):
        outcome = desk.send(read(desk)["off"])
        assert outcome.state == "done", outcome
        assert "Detached" in outcome.result["release"]
        release = desk.service.inspect().release
        desk.service.cancel_all()
        with patch.object(desk.tracker, "subscribe", side_effect=AssertionError):
            for _ in range(3):
                assert desk.service.current() is None
                assert desk.service.nearest(time.time()) is None
        assert desk.service.inspect().release == release
    assert desk.send(read(desk)["automatic"]).state == "done"
    assert desk.tracker._listeners


def prepare(desk, offer):
    data = dict(id=CHANGE, request=offer["fixed"], documentId=desk.document,
                revision=desk.boot["revision"], registryRevision=desk.snapshot()["revision"])
    headers = {"X-CSRF-Token": desk.csrf}
    path = "/api/work/invoke"
    review = desk.client.post(path, json=data, headers=headers)
    assert review.status_code == 428, review.json
    return lambda: desk.client.post(path, json=data, headers=headers | {
        "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})


def test_review_is_bound_to_configuration_and_restart(desk):
    confirm = prepare(desk, read(desk)["automatic"])
    desk.service.start()
    assert confirm().json["refused"]
    desk.service.cancel_all()
    confirm = prepare(desk, read(desk)["gpsd"])
    desk.service.start()
    assert confirm().status_code == 200
    confirm = prepare(desk, read(desk)["automatic"])
    desk.service._load_settings.return_value = {"gps": {"gpsd_host": "private-endpoint", "max_hdop": 2}}
    refused = confirm()
    assert refused.json["refused"] and "private-endpoint" not in refused.text
    assert desk.service.inspect().mode == "gpsd"
    previous = desk.service.inspect()
    with pytest.raises(position.ChoiceError):
        desk.service.choose("auto", None, previous.version, "old")
    assert previous.version == desk.service.inspect().version


def test_changed_connection_and_reservation_at_confirmation(desk):
    attach(desk, "COM7", "GPS")
    visit(desk, "")
    pin = rows(desk)["COM7"]["pin"]
    confirm = prepare(desk, pin)
    link = desk.tracker.begin_link("COM7")
    desk.tracker.update(sentence(GGA), "COM7", token=link)
    assert confirm().json["refused"]
    confirm = prepare(desk, pin)
    lease = desk.manager.port_arbiter.reserve("com07")
    try:
        assert confirm().json["refused"]
        visit(desk, "")
        assert rows(desk)["COM7"]["pin"]["blocked"] == "Port reserved. GPS left it alone."
        assert desk.send(pin).code == "conflict"
        assert desk.manager.port_arbiter.is_reserved("COM7")
    finally:
        lease.close()
    visit(desk, "")
    with patch.object(position, "reservation", return_value="Reserved"):
        assert desk.send(pin).code == "conflict"
    assert desk.service.inspect().mode == "idle"
    assert desk.manager.get_connection("COM7").is_connected


@pytest.mark.parametrize("firmware", [False, True])
def test_generation_ends_a_pin(desk, firmware):
    desk.manager._firmware_generation["USB-B"] = 6
    board = attach(desk, "USB-B", "GPS")
    visit(desk, "")
    pin = rows(desk)["USB-B"]["pin"]
    assert pin["fixed"]["key"] == board_id("USB-B", 7)
    assert desk.send(pin).state == "done"
    assert desk.service.current().sure
    if firmware:
        with patch.object(desk.manager, "_set_line"):
            assert desk.manager.set_firmware("USB-B", "marauder", forced=True)
    else:
        attach(desk, "USB-B", "GPS", "replacement")
        board.say(sentence(GGA))
    assert desk.service.current() is None
    by_key = {r["id"]: r for r in read(desk)["sources"]["rows"]}
    old = by_key[board_id("USB-B", 7)]
    assert old["availability"] == "Gone"
    assert old["fix"] == "Board or firmware changed. Choose again."
    assert by_key[board_id("USB-B", 8)]["pin"]


def test_handheld_name_tracks_one_device_and_only_one_vouch(desk):
    attach(desk, "USB-C", "CP210x")
    attach(desk, "USB-D", "CP2104", "", feed=False)
    visit(desk, "")
    assert desk.send(read(desk)["automatic"]).state == "done"
    table = rows(desk)
    assert table["USB-D"]["name"]["blocked"] == "Cannot distinguish this USB receiver."
    assert desk.send(table["USB-C"]["name"]).state == "done"
    assert desk.service.current().source == "nmea:USB-C"
    assert not desk.tracker.snapshot()["sure"]
    attach(desk, "USB-E", "CP2104")
    assert desk.service.current() is None
    assert rows(desk)["USB-C"]["availability"] == "Ambiguous"
    attach(desk, "USB-C", "CP210x", "other")
    visit(desk, "")
    table = rows(desk)
    assert table["USB-C"]["kind"] == "Board stream"
    assert table["USB-E"]["kind"] == "Handheld fallback"
    assert table["USB-E"]["fix"] == "Not trusted until you choose it"
    assert desk.service.current() is None
    assert desk.send(table["USB-E"]["name"]).state == "done"
    assert desk.service.current().source == "nmea:USB-E"
    assert desk.send(rows(desk)["USB-E"]["name"]).state == "done"
    assert desk.service.current() is None


def test_known_firmware_cannot_be_vouched_for(desk):
    from tests.test_prints_from_air_by_port import PORTAL_UP

    attach(desk, "USB-C", firmware="marauder")
    board = attach(desk, "USB-D", firmware="lxveos", feed=False)
    board.say(PORTAL_UP, sentence(GGA))
    visit(desk, "")
    for name in ("USB-C", "USB-D"):
        outcome = desk.send(rows(desk)[name]["pin"])
        assert outcome.state == "done"
        assert "Positions from this port are not trusted and will not be used." in outcome.review
        assert desk.service.current() is None


def test_saved_port_never_vouches_and_drive_overrides_only_with_gps(desk):
    attach(desk, "USB-C", "GPS")
    visit(desk, "")
    assert desk.send(rows(desk)["USB-C"]["pin"]).state == "done"
    assert desk.service.current().sure
    original = desk.service.inspect().version
    drive = desk.field._services["drive"] = Mock()
    drive.preferences.return_value = {"gps": {"source": "nmea:USB-C"}}
    with patch.object(desk.field, "patch_settings"):
        def save(body):
            response = desk.client.post("/api/drive/prefs", json=body, headers={"X-CSRF-Token": desk.csrf})
            assert response.status_code == 200
        save({"drive": {"row_policy": "full"}})
        assert desk.service.inspect().version == original
        save({"gps": {"source": "nmea:USB-C"}})
        assert desk.service.inspect().version > original
        assert desk.service.current() is None
        assert read(desk)["choice"] == "Saved port USB-C"
        later = desk.service.inspect().version
        save({"gps": {"source": "nmea:USB-C"}})
        assert desk.service.inspect().version > later
    other = position.build(desk.field)
    try:
        other.set_source("nmea:USB-C")
        assert other.current() is None
    finally:
        other.close()


def test_release_outcomes_and_late_callback(desk):
    done = desk.send(read(desk)["off"])
    assert done.state == "done" and "No reader" in done.result["release"]
    original = desk.service.inspect()
    assert desk.send(read(desk)["off"]).state == "done"
    assert desk.service.inspect().version == original.version
    assert desk.send(read(desk)["gpsd"]).state == "done"
    assert "May connect to the configured GPS service." in read_review(desk, "automatic")
    watch = desk.service._watch
    with patch.object(watch, "cancel", side_effect=OSError):
        try:
            result = desk.send(read(desk)["off"])
            assert "Unconfirmed" in result.result["release"]
            assert "GPS stopped. Its reader may still be ending." in result.result["release"]
            assert not desk.tracker._listeners
        finally:
            watch.stop.set()
    assert desk.send(read(desk)["automatic"]).state == "done"
    desk.service.cancel_all()
    state = desk.service.inspect()
    assert state.release.reader == "Detached" and state.release != original.release
    desk.service.cancel_all()
    assert desk.service.inspect().release == state.release


def read_review(desk, name):
    return desk.send(read(desk)[name], confirm=False).review


def test_pinned_service_does_not_borrow_or_release_a_board(desk):
    board = attach(desk, "USB-C", firmware="lxveos")
    visit(desk, "")
    assert desk.send(read(desk)["gpsd"]).state == "done"
    assert desk.service.current() is None
    assert read(desk)["why"].startswith("Pinned GPS service unavailable.")
    assert desk.send(rows(desk)["USB-C"]["pin"]).state == "done"
    assert desk.service.inspect().release.reader == "Detached"
    assert desk.service.current().sure
    lease = desk.manager.port_arbiter.reserve("USB-C")
    try:
        attach(desk, "USB-D", firmware="lxveos")
        assert desk.service.current() is None
        assert desk.service.inspect().reason.startswith("No usable fix.")
        assert desk.manager.get_connection("USB-C") is board
        assert desk.manager.port_arbiter.is_reserved("USB-C")
    finally:
        lease.close()


def test_handheld_without_a_sentence_then_absent(desk):
    board = attach(desk, "USB-C", "CP2104", feed=False)
    visit(desk, "")
    table = rows(desk)
    assert "Waiting for a GPS stream" in table["USB-C"]["pin"]["blocked"]
    assert desk.send(table["USB-C"]["name"]).state == "done"
    assert desk.service.inspect().mode == "idle"
    board.say(sentence(GGA))
    assert desk.service.current().sure
    desk.manager._connections.pop("USB-C")
    desk.manager.remove_device("USB-C")
    visit(desk, "")
    row = rows(desk)["USB-C"]
    assert row["availability"] == "Gone"
    assert desk.send(row["name"]).state == "done"
    assert desk.service.inspect().handheld is None


def test_no_change_on_wrong_or_forged_input(desk):
    original = desk.service.inspect()
    for values, field in ((dict(op="other"), "op"), (dict(key="bad"), "key"),
                          (dict(version="0" * 21), "version"), (dict(key="f" * 64), "key"),
                          (dict(op="pin"), "key")):
        request = dict(op="off", key=None, version="1") | values
        answer = desk.send(CHANGE, **request)
        assert (answer.code, answer.field) == ("invalid", field), answer
    assert desk.send(CHANGE, op="off", version="2").code == "stale"
    assert desk.send(CHANGE, op="pin", key="0" * 64, version="1").code == "missing"
    offer = read(desk)["off"]
    data = dict(id=CHANGE, request=offer["fixed"], documentId=desk.document,
                revision=desk.boot["revision"], registryRevision=desk.snapshot()["revision"])
    for headers in ({}, {"X-CSRF-Token": desk.csrf, "X-Forwarded-For": "192.0.2.1"}):
        assert desk.client.post("/api/work/invoke", json=data, headers=headers).status_code == 403
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        assert desk.send(offer).state == "refused"
        assert read(desk)["off"] is None
    visit(desk, "?pane=health&device=" + board_id("USB-A", desk.manager.generation("USB-A")))
    assert desk.send(offer).code == "denied"
    visit(desk, "")
    desk.field._services.pop("position")
    assert desk.send(offer).code == "unavailable"
    assert desk.service.inspect().version == original.version


def test_stale_document_closing_and_unseen_outcome(desk):
    confirm = prepare(desk, read(desk)["off"])
    attach(desk, "USB-C", "GPS")
    assert confirm().json["refused"]
    visit(desk, "")
    response = prepare(desk, read(desk)["off"])()
    assert response.status_code == 200
    assert any(item["id"] == CHANGE for item in desk.unseen())
    version = desk.service.inspect().version
    assert read(desk)["choice"] == "Off"
    assert desk.service.inspect().version == version
    desk.service.close()
    assert desk.send(read(desk)["automatic"]).state == "refused"


def test_service_dedicated_board_handheld_loss_and_recovery(desk, monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    desk.tracker._clock = lambda: now
    board = attach(desk, "USB-C", firmware="lxveos")
    dedicated = attach(desk, "USB-D", "GNSS", "desk", "lxveos")
    handheld = attach(desk, "USB-E", "CP2104", "portable")
    visit(desk, "")
    assert desk.send(rows(desk)["USB-E"]["name"]).state == "done"
    assert desk.send(read(desk)["automatic"]).state == "done"
    receiver = gpsd._Receiver()
    receiver.update({"class": "TPV", "mode": 3, "lat": 12, "lon": 34, "device": "private-path"})

    def check(name):
        fix = desk.service.current()
        state = desk.service.inspect()
        assert desk.service.status()["usable"] == bool(name)
        if name:
            assert fix.source == name == desk.service.status()["source"]
            assert next(s.label for s in state.sources if s.key == state.active) == (
                "GPS service" if name == "gpsd" else name[5:])
            assert desk.service.nearest(now).source == name
        else:
            assert fix is None and state.active is None

    desk.service._gpsd = receiver.fix, receiver.details
    check("gpsd")
    assert "private-path" not in json.dumps(read(desk))
    desk.service._gpsd = None, {}
    now += 1
    check("nmea:USB-D")
    empty = sentence(GGA.replace(",2,08", ",0,08"))
    now += 1
    dedicated.say(empty)
    check("nmea:USB-C")
    now += 1
    board.say(empty)
    check("nmea:USB-E")
    now += 3
    check(None)
    handheld.say(sentence(GGA))
    check("nmea:USB-E")
    board.say(sentence(GGA))
    check("nmea:USB-C")
    dedicated.say(sentence(GGA))
    check("nmea:USB-D")
    now += 5
    assert desk.send(READ).expires == 0
    now += .001
    check(None)


def test_untrusted_correction_and_duplicate_choices(desk):
    attach(desk, "USB-C", "GPS")
    visit(desk, "")
    assert desk.send(rows(desk)["USB-C"]["pin"]).state == "done"
    state = desk.service.inspect()
    result = desk.send(CHANGE, op="pin", key=state.pin, version=str(state.version))
    assert result.state == "done" and desk.service.inspect().version == state.version
    assert desk.send(read(desk)["automatic"]).state == "done"
    assert desk.service.current() is None
    assert rows(desk)["USB-C"]["pin"]


def test_before_review_and_new_handheld_after_replug(desk):
    attach(desk, "USB-C", "CP2104", "first")
    attach(desk, "USB-D", "CP210x", "second")
    visit(desk, "")
    assert desk.send(rows(desk)["USB-C"]["name"]).state == "done"
    result = desk.send(rows(desk)["USB-D"]["name"])
    assert "USB-C" in result.review and "USB-D" in result.review
    assert desk.service.current().source == "nmea:USB-D"
    attach(desk, "USB-D", "CP210x", "second")
    assert desk.service.current() is None
    visit(desk, "")
    row = rows(desk)["USB-D"]
    assert row["kind"] == "Handheld fallback" and row["name"]["fixed"]["op"] == "handheld"
    assert desk.send(row["name"]).state == "done"
    assert desk.service.current().sure
    assert desk.send(rows(desk)["USB-D"]["name"]).state == "done"
    assert desk.service.current() is None


def test_shutdown_does_not_reopen_inventory(desk):
    attach(desk, "USB-C", firmware="lxveos")
    assert desk.service.current().sure
    with patch.object(desk.manager, "list_devices", side_effect=AssertionError("Inventory is closed")):
        desk.service.cancel_all()
        desk.service.close()
    assert not desk.tracker._listeners
    state = desk.service.inspect()
    assert state.active is None and state.previous == board_id("USB-C", desk.manager.generation("USB-C"))
    assert state.release.reader == "Detached"
