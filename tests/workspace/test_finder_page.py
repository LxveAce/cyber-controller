"""Finder on the Evidence page, through the real app, hub, engine and Bluetooth scanner."""

import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from unittest.mock import patch

import pytest

from src.core.alerts import finder as engine
from src.core.hostradio import ble_host
from src.core.safety import STOPPED_FIRST
from src.ui.web.workspace.handlers import finder as handler
from tests.test_stop_all_app_work import settle
from tests.workspace import bench, finder_rig
from tests.workspace.finder_rig import OTHER, TAG, access_point, advertise, begin_scan

VIEWER = ("Only an operator can start or stop a hunt here. STOP ALL ends it for everyone. "
          "Only an operator sees device names and addresses.")
NO_RADIO = ("Finder starts no radio. Start Passive survey on this page, start a drive, or open a "
            "scanner node's port.")
PRESSES = ("finder.stop", "finder.reset", "finder.colder", "finder.hotter", "finder.start")


class Desk:
    def __init__(self, app, clock):
        self.app = app
        self.clock = clock
        self.field = app.extensions["cc_field"]
        self.asked = []
        service = self.field.service
        self.field.service = lambda name: self.asked.append(name) or service(name)
        finder_rig.seat(self.field)
        self.built = self.asked.copy()
        self.asked.clear()
        self.page = bench.signed_in(app, "evidence")

    def pass_time(self, seconds):
        self.clock[0] += seconds

    def publish(self, observation):
        self.field.hub.publish("observation", observation)

    def read(self, page=None):
        outcome = (page or self.page).send("finder.read")
        assert outcome.state == "done", outcome
        return outcome.result

    def says(self):
        return self.read()["says"]

    def start(self, page=None, **request):
        request = {"kind": "Bluetooth", "address": TAG} | request
        return (page or self.page).send("finder.start", **request)

    def source(self, name):
        row, = (row for row in self.read()["sources"] if row["source"] == name)
        return row


@contextmanager
def opened():
    clock = [float(int(time.time()))]
    with (finder_rig.simulated_radio(), finder_rig.nothing_opens(),
          patch.object(engine, "time", lambda: clock[0]), patch.object(ble_host, "time", lambda: clock[0]),
          bench.workspace_app() as app):
        yield Desk(app, clock)
        assert app.extensions["cc_field"].hub.callback_errors == 0


@pytest.fixture
def desk():
    with opened() as made:
        yield made


def utc(stamp):
    return time.strftime("%H:%M:%S UTC", time.gmtime(stamp))


def test_opening_the_page_asks_for_finder_alone_and_starts_nothing(desk):
    assert desk.built == ["host_ble", "position"]
    outcome = desk.page.send("finder.read")
    assert (outcome.again, outcome.expires, desk.asked) == (1, 5, ["finder"])
    assert not desk.field._services["host_ble"].running()
    assert desk.field._services["position"]._subscription is None
    assert outcome.result["meter"] is None and outcome.result["nearby"] == []
    assert outcome.result["says"] == f"Choose a device to follow. Nothing heard since {utc(desk.clock[0])}. {NO_RADIO}"
    desk.pass_time(60)
    assert desk.says() == f"Choose a device to follow. Nothing heard in the last minute. {NO_RADIO}"


def test_a_person_picks_a_device_follows_it_and_stops(desk):
    begin_scan(desk.field)
    advertise(name="Beacon", rssi=-61)
    desk.pass_time(2)
    desk.publish(access_point(desk.clock[0]))
    page = desk.read()
    assert page["says"] == "Choose a device to follow."
    wifi, tag = page["nearby"]
    start = wifi.pop("start")
    assert wifi == {"id": "wifi::00:0C:42:01:02:03", "address": "00:0C:42:01:02:03", "name": "Shed",
                    "maker": handler.oui.lookup_vendor("00:0C:42:01:02:03"), "kind": "Wi-Fi", "channel": 6,
                    "signal": -60, "reading": 0, "heard": 0, "source": "host_wifi:wlan0"}
    assert wifi["maker"] and start["label"] == "Start"
    assert start["fixed"] == {"kind": "Wi-Fi", "address": "00:0C:42:01:02:03", "type": None}
    assert (tag["kind"], tag["maker"], tag["reading"], tag["heard"]) == ("Bluetooth, random address", "", 2, 2)
    begun = desk.clock[0]
    assert desk.page.send(tag["start"]).state == "done"
    page = desk.read()
    assert page["says"] == "Heard 2 s ago." and page["nearby"] == []
    assert page["meter"] == {
        "name": "Beacon", "address": TAG, "kind": "Bluetooth, random address", "since": utc(begun),
        "level": "HOT, 5 of 7", "smoothed": -61, "last": -61, "peak": -61, "trend": None, "scale": "+0 dB"}
    for _ in range(2):
        assert desk.page.send("finder.hotter").state == "done"
    assert desk.read()["meter"]["scale"] == "+8 dB" and desk.read()["meter"]["level"] == "VERY HOT, 6 of 7"
    for _ in range(9):
        desk.page.send("finder.colder")
    assert desk.read()["meter"]["scale"] == "-20 dB"
    advertise(rssi=-80)
    assert desk.read()["meter"]["peak"] == -61
    assert desk.page.send("finder.reset").state == "done"
    assert desk.read()["meter"]["peak"] == desk.read()["meter"]["smoothed"] < -61
    assert desk.page.send("finder.stop").state == "done"
    page = desk.read()
    assert page["meter"] is None and len(page["nearby"]) == 2


def test_the_status_says_each_state_in_its_words(desk):
    begin_scan(desk.field)
    assert desk.start().state == "done"
    assert desk.says() == f"Waiting for a first reading from {TAG}."
    advertise()
    desk.pass_time(1)
    assert desk.says() == "Heard 1 s ago."
    advertise()
    desk.pass_time(2)
    assert desk.says() == "Steady. host_ble:default heard the same reading again 2 s ago."
    desk.pass_time(2)
    assert desk.says() == "Last heard 4 s ago. The meter holds its last value."
    desk.pass_time(3)
    assert desk.says() == ("Not heard for 7 s. This device changes its address, so Finder looks for one "
                           "like it.")
    desk.page.send("finder.stop")
    desk.start(kind="Wi-Fi", address=OTHER)
    desk.publish(access_point(desk.clock[0], -57, address=OTHER))
    desk.pass_time(13)
    page = desk.read()
    assert page["says"] == "Lost. Last heard 13 s ago. Peak -57 dBm."
    assert page["meter"]["level"] is None and page["meter"]["peak"] == -57


def test_the_status_says_what_the_list_leaves_out(desk):
    for number in range(501):
        desk.publish(access_point(desk.clock[0], address=f"02:00:00:00:{number // 256:02X}:{number % 256:02X}"))
    assert desk.says() == "Choose a device to follow. Only the 500 heard last are listed."
    desk.pass_time(61)
    begin_scan(desk.field)
    advertise()
    row = replace(access_point(desk.clock[0]), kind="ble", address=None, label="Scale")
    desk.publish(row)
    assert desk.says() == ("Choose a device to follow. 1 report in the last minute gave no address and "
                           "cannot be followed.")
    desk.publish(row)
    assert desk.says() == ("Choose a device to follow. 2 reports in the last minute gave no address and "
                           "cannot be followed.")


@pytest.mark.parametrize("typed", ["a4-c1-38-0b-22-7f", "a4c1.380b.227f", "a4c1380b227f", f" {TAG} "])
def test_an_address_is_read_in_each_common_form(desk, typed):
    assert desk.start(address=typed).state == "done"
    assert desk.read()["meter"]["address"] == TAG


@pytest.mark.parametrize("typed", ["   ", "A4:C1:38", "A4:C1:38:0B:22:7F:", "A4:C1-38:0B:22:7F", "beacon", "A4:C1:38:0B:22:7G"])
def test_what_is_no_address_is_refused_at_its_field(desk, typed):
    refused = desk.start(address=typed)
    assert (refused.code, refused.field) == ("invalid", "address")
    assert refused.reason == "Enter 12 hex digits, such as A4:C1:38:0B:22:7F."
    assert desk.read()["meter"] is None


def test_a_second_hunt_is_refused_and_the_first_goes_on(desk):
    desk.start()
    refused = desk.start(address=OTHER)
    assert (refused.code, refused.reason) == ("conflict", f"Finder is following {TAG}. Stop it first.")
    assert desk.read()["meter"]["address"] == TAG
    assert desk.start().state == "done"


def test_presses_without_a_hunt_say_so(desk):
    for press in ("finder.reset", "finder.colder", "finder.hotter"):
        refused = desk.page.send(press)
        assert (refused.code, refused.reason) == ("missing", "No hunt is running."), press
    desk.start()
    assert desk.read()["meter"]["scale"] == "+0 dB"


def test_nothing_starts_while_the_app_closes_or_after_stop_all(desk):
    with patch.object(desk.field, "admit", lambda: lambda: True):
        refused = desk.start()
        assert (refused.code, refused.reason) == ("conflict", STOPPED_FIRST.format("hunt"))
    # A request can pass the door just before the app begins to close.
    with patch.object(desk.field, "starting", lambda: nullcontext(False)):
        refused = desk.start()
    assert (refused.code, refused.reason) == ("unavailable", "The application is closing.")
    assert not desk.field._services["finder"].running()


def test_an_engine_that_could_not_be_built_says_why(desk):
    held = desk.field._services.pop("finder")
    try:
        desk.field._failed["finder"] = time.monotonic() + 30, "Finder could not start. Try later."
        refused = desk.page.send("finder.read")
        assert (refused.code, refused.reason) == ("unavailable", "Finder could not start. Try later.")
    finally:
        desk.field._failed.pop("finder")
        desk.field._services["finder"] = held


class Producer:
    def __init__(self, status):
        self.said = status

    def status(self):
        if isinstance(self.said, Exception):
            raise self.said
        return self.said

    links = connected = status


def test_each_source_says_its_state_and_where_to_start_it(desk):
    rows = {row["source"]: (row["state"], row["reason"]) for row in desk.read()["sources"]}
    assert rows == {
        "host_ble:default": ("Idle", "Start a drive with Host Bluetooth."),
        "host_wifi": ("Off", "Start a drive with Wi-Fi adapters."),
        "deepscan": ("Off", "Start a drive with Deep scan."),
        "board": ("Off", "Start Passive survey on this page or start a drive."),
        "qm_node": ("Off", "Open a scanner node's port in Scanner nodes.")}
    begin_scan(desk.field)
    desk.field._services.update(
        hostradio=Producer({"running": True, "reason": "", "workers": [
            dict(interface="wlan0", error="", power_reason="", fallback=""),
            dict(interface="wlan1", error="Adapter gone.", power_reason="", fallback="")]}),
        deepscan=Producer({"state": "error", "reason": "No monitor mode.", "listeners": []}),
        boards=Producer({"running": True, "reason": "", "ports": ("COM7",)}),
        qm_links=Producer([dict(node_id="aabbccddeeff", port="COM8", state="ready", running=False,
                                relayed=["001122334455"]),
                           dict(node_id="", port="COM9", state="opening", running=False, relayed=[])]))
    try:
        rows = {row["source"]: (row["state"], row["reason"]) for row in desk.read()["sources"]}
    finally:
        for name in ("hostradio", "deepscan", "boards", "qm_links"):
            desk.field._services.pop(name)
    assert rows == {
        "host_ble:default": ("Running", ""), "host_wifi:wlan0": ("Running", ""),
        "host_wifi:wlan1": ("Failed", "Adapter gone."), "deepscan": ("Failed", "No monitor mode."),
        "board:COM7": ("Running", ""), "qm_node:aabbccddeeff": ("Running", ""),
        "qm_node:001122334455": (None, "Heard through aabbccddeeff."),
        "qm_node:COM9": ("Idle", "The port is opening.")}


def test_all_boards_are_named_when_none_was_chosen(desk):
    boards = Producer({"running": True, "reason": "", "ports": None})
    boards.connected = lambda: ["COM5", "COM6"]
    desk.field._services["boards"] = boards
    try:
        assert desk.source("board:COM5")["state"] == desk.source("board:COM6")["state"] == "Running"
    finally:
        desk.field._services.pop("boards")


def test_a_source_whose_status_fails_keeps_its_numbers_and_hides_no_other(desk):
    desk.start(kind="Wi-Fi", address=OTHER)
    desk.publish(access_point(desk.clock[0], -57, address=OTHER))
    desk.publish(access_point(desk.clock[0] - 1, -70, address=OTHER, source=("import", "log")))
    desk.field._services["hostradio"] = Producer(OSError("no"))
    try:
        row = desk.source("host_wifi:wlan0")
        assert row == {"id": "host_wifi:wlan0", "source": "host_wifi:wlan0", "meter": "Leading", "state": "Failed",
                       "readings": 1, "rate": 0.1, "signal": -57, "heard": 0, "reason": "Status could not be read."}
        assert (desk.source("import:log")["state"], desk.source("import:log")["readings"]) == (None, 1)
        assert desk.source("host_ble:default")["state"] == "Idle"
    finally:
        desk.field._services.pop("hostradio")


def test_the_scan_that_ends_leaves_the_meter_to_run_out(desk):
    begin_scan(desk.field)
    desk.start()
    advertise(type="public")
    desk.pass_time(1)
    advertise(type="public")
    assert desk.source("host_ble:default")["state"] == "Running"
    desk.field._services["host_ble"].stop()
    desk.pass_time(3)
    assert desk.says() == "Last heard 4 s ago. The meter holds its last value."
    row = desk.source("host_ble:default")
    assert (row["state"], row["readings"]) == ("Idle", 1)
    desk.field._services["host_ble"]._recovery = "manual"
    desk.field._services["host_ble"]._reason = "Bluetooth LE adapter timed out."
    row = desk.source("host_ble:default")
    assert (row["state"], row["reason"]) == ("Failed", "Bluetooth LE adapter timed out.")


def second_session(desk, **environ):
    client = desk.app.test_client()
    client.environ_base = client.environ_base | environ
    with desk.page.client.session_transaction() as first:
        held = dict(first)
    with client.session_transaction() as session:
        session.update(held)
    return bench.Bench(client, "evidence")


def test_another_session_finds_the_hunt_and_a_viewer_only_reads_it(desk):
    desk.start()
    assert desk.read(second_session(desk))["meter"]["address"] == TAG
    viewer = second_session(desk, HTTP_X_FORWARDED_FOR="192.0.2.1")
    page = desk.read(viewer)
    assert page["says"] == f"Waiting for a first reading from (hidden). {VIEWER}"
    for press in PRESSES:
        fields = {"kind": "Bluetooth", "address": OTHER} if press == "finder.start" else {}
        assert viewer.send(press, **fields).state == "refused", press
    assert desk.read()["meter"]["address"] == TAG and desk.read()["meter"]["scale"] == "+0 dB"
    drawn, = (panel for panel in viewer.description()["panels"] if panel["name"] == "finder")
    assert [command["id"] for command in drawn["commands"]] == ["finder.read"]
    reply = viewer.client.post(bench.INVOKE, headers={"X-CSRF-Token": viewer.csrf}, json={
        "id": "stop-all", "request": {}, "revision": viewer.boot["revision"],
        "documentId": viewer.document, "registryRevision": viewer.snapshot()["revision"]})
    # This app has no boards, so the receipt is not a clean one, and the hunt ends all the same.
    assert reply.status_code == 503 and "finder" in reply.json["field_stopped"]
    settle(desk.field)
    assert desk.read()["meter"] is None and desk.says().startswith("Choose a device to follow.")


def test_a_new_app_shows_no_hunt():
    with opened() as first:
        first.start()
        first.publish(access_point(first.clock[0]))
        assert first.read()["meter"]
    with opened() as second:
        page = second.read()
        assert page["meter"] is None and page["nearby"] == []
        assert page["says"].startswith("Choose a device to follow. Nothing heard since")


def test_the_presses_stand_in_the_order_a_person_meets_them(desk):
    panels = desk.page.description()["panels"]
    drawn, = (panel for panel in panels if panel["name"] == "finder")
    assert [command["id"] for command in drawn["commands"]] == [*PRESSES, "finder.read"]
    assert drawn["note"] == ("Follow a device you own or have permission to test. Finder only listens. "
                             "It sends nothing.")


def everything(value):
    """Every text in a reply, wherever it stands."""
    if isinstance(value, dict):
        return [text for item in value.values() for text in everything(item)]
    if isinstance(value, list):
        return [text for item in value for text in everything(item)]
    return [value] if isinstance(value, str) else []


def test_a_viewer_reads_the_hunt_and_no_device(desk):
    viewer = second_session(desk, HTTP_X_FORWARDED_FOR="192.0.2.1")

    def private(page):
        return [text for text in everything(page) for word in (TAG, OTHER, "Beacon", "Shed") if word in text]

    begin_scan(desk.field)
    advertise(name="Beacon")
    desk.publish(access_point(desk.clock[0], address=OTHER))
    page = desk.read(viewer)
    assert page["nearby"] == [] and private(page) == []
    assert page["says"] == f"Choose a device to follow. {VIEWER}"
    desk.start()
    page = desk.read(viewer)
    assert private(page) == []
    assert (page["meter"]["name"], page["meter"]["address"], page["meter"]["smoothed"]) == ("(hidden)", "(hidden)", -60)
    desk.page.send("finder.stop")
    desk.pass_time(61)
    desk.start(address="A4:C1:38:0B:22:81")
    page = desk.read(viewer)
    assert page["says"].startswith("Waiting for a first reading from (hidden).")
    assert not any("A4:C1:38" in text for text in everything(page))
    assert desk.read()["meter"]["address"] == "A4:C1:38:0B:22:81"


def test_what_a_receiver_says_and_a_device_calls_itself_is_cleaned(desk):
    desk.publish(access_point(desk.clock[0], name="Shed 00:11:22:33:44:55"))
    desk.field._services["hostradio"] = Producer({"running": True, "reason": "", "workers": [
        dict(interface="wlan0", error="Lost 00:11:22:33:44:55 at password=hunter2222", power_reason="", fallback="")]})
    try:
        page = desk.read()
    finally:
        desk.field._services.pop("hostradio")
    assert page["nearby"][0]["name"] == "Shed <mac>"
    reason = next(row["reason"] for row in page["sources"] if row["source"] == "host_wifi:wlan0")
    assert reason.startswith("Lost <mac>") and "hunter2222" not in reason
