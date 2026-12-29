"""Finder on the Evidence page, through the real app, hub, engine and Bluetooth scanner."""

import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from unittest.mock import patch

import pytest

from src.core.alerts import finder as engine
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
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
PIN = "finder.pin"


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
        "level": "HOT, 5 of 7", "smoothed": -61, "last": -61,
        "lastFrom": "host_ble:default", "peak": -61, "trend": None, "scale": "+0 dB",
        "range": "Unavailable. This device states no reference power."}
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
    assert desk.says() == ("Not heard for 7 s. Its address is random and may have changed. Finder never changes "
                           "device by itself. Devices with its name and maker are listed under Lookalikes.")
    assert desk.read()["meter"]["level"] is not None
    desk.pass_time(6)
    page = desk.read()
    assert page["says"].startswith("Not heard for 13 s. ")
    meter = page["meter"]
    assert (meter["level"], meter["smoothed"], meter["last"]) == (None, None, None)
    assert (meter["range"], meter["peak"]) == ("Unavailable. No reading.", -60)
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
    assert desk.says() == "Last heard 3 s ago. The meter holds its last value."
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
    assert [command["id"] for command in drawn["commands"]] == [*PRESSES, "finder.read", PIN]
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


IBEACON = "1aff4c000215" + "11" * 16 + "00010002c5"


def tag(desk, rssi=-60, address=TAG, type="random", payload=None, source=SourceRef("board", "COM7")):
    desk.publish(replace(Observation.ble(
        address=address, address_type=type, name="Beacon", rssi=rssi, heard_at=desk.clock[0],
        received_at=desk.clock[0], source=source, mfgr_id=76), advertisement_hex=payload))


def test_the_last_seconds_are_read_as_a_graph_and_a_table(desk):
    page = desk.read()
    assert page["graph"] is None and page["history"]["rows"] == [] and page["dropped"] == 0
    tag(desk, -61)
    desk.start()
    desk.pass_time(2)
    tag(desk, -63)
    desk.page.send("finder.hotter")
    desk.page.send("finder.reset")
    page = desk.read()
    first = utc(desk.clock[0] - 2)
    now = utc(desk.clock[0])
    columns = ("id", "time", "age", "source", "reading", "smoothed")
    assert [tuple(row[name] for name in columns) for row in page["history"]["rows"]] == [
        (4, now, 0, "Peak reset", None, None), (3, now, 0, "Scale +4 dB", None, None),
        (2, now, 0, "board:COM7", -63, page["meter"]["smoothed"]), (1, first, 2, "board:COM7", -61, -61)]
    assert [point["age"] for point in page["graph"]["points"]] == [2, 0]
    assert (page["graph"]["level"], page["graph"]["word"]) == (4, page["meter"]["level"])
    assert page["graph"]["smoothed"] == page["meter"]["smoothed"]


def test_a_long_history_is_sorted_here_and_says_what_it_lost(desk):
    desk.start()
    start = desk.clock[0]
    for number in range(1000):
        desk.clock[0] = start + number / 40
        tag(desk, -60 - number % 7)
    asked = {"sort": "reading", "down": False, "find": ""}
    page = desk.page.send("finder.read", sift=asked).result
    assert (len(page["history"]["rows"]), page["history"]["total"], page["dropped"]) == (500, 900, 100)
    assert page["history"]["rows"][0]["reading"] == -66
    assert len(page["graph"]["points"]) == 900


def test_the_range_is_a_band_and_what_it_rests_on(desk):
    tag(desk)
    desk.start()
    assert desk.read()["meter"]["range"] == "Unavailable. This device states no reference power."
    for rssi, band in ((-62, "Near"), (-63, "A few metres"), (-77, "A few metres"), (-78, "Far")):
        desk.page.send("finder.stop")
        desk.pass_time(11)
        tag(desk, rssi, type="public", payload=IBEACON)
        desk.start()
        assert desk.read()["meter"]["range"] == (
            f"{band}. From the power this beacon states (iBeacon, -59 dBm at 1 m), read by board:COM7, in open "
            "space. Walls and bodies change it."), rssi
    desk.pass_time(13)
    assert desk.read()["meter"]["range"] == "Unavailable. No reading."


def test_a_beacon_reads_the_same_range_when_switched_to(desk):
    for _ in range(4):
        tag(desk, -40, payload=IBEACON)
    desk.start()
    tag(desk, -90, OTHER, payload=IBEACON)
    assert desk.read()["meter"]["range"].startswith("Near.")
    desk.page.send(desk.read()["lookalikes"][0]["follow"])
    switched = desk.read()["meter"]["range"]
    desk.page.send("finder.stop")
    desk.start(address=OTHER)
    assert switched == desk.read()["meter"]["range"] and switched.startswith("Far.")


def test_the_last_reading_says_who_took_it(desk):
    desk.start()
    for _ in range(3):
        tag(desk, -60)
    desk.pass_time(1)
    tag(desk, -80, source=SourceRef("board", "COM8"))
    assert desk.source("board:COM7")["meter"] == "Leading"
    meter = desk.read()["meter"]
    assert (meter["last"], meter["lastFrom"]) == (-80, "board:COM8")


def test_a_lookalike_is_followed_by_its_offer(desk):
    assert desk.read()["compared"] == "No hunt is running."
    tag(desk)
    desk.start()
    assert desk.read()["compared"] == "No other device has this name and maker."
    tag(desk, -70, OTHER)
    page = desk.read()
    row, = page["lookalikes"]
    follow = row.pop("follow")
    assert row == {"id": f"bluetooth:random:{OTHER}", "address": OTHER, "name": "Beacon",
                   "kind": "Bluetooth, random address", "first": utc(desk.clock[0]), "age": 0, "signal": -70}
    assert page["compared"] == "1 other device has this name and maker."
    assert desk.page.send(follow).state == "done"
    page = desk.read()
    assert page["meter"]["address"] == OTHER
    assert page["history"]["rows"][1]["source"] == f"Address changed to {OTHER}"
    tag(desk, -70, "A4:C1:38:0B:22:81")
    assert desk.read()["compared"] == "2 other devices have this name and maker."
    gone = desk.read()["lookalikes"]
    desk.pass_time(31)
    refused = desk.page.send(gone[0]["follow"])
    assert (refused.code, refused.reason) == ("missing", f"{gone[0]['address']} was not heard in the last 30 seconds.")
    desk.page.send("finder.stop")
    refused = desk.page.send(gone[0]["follow"])
    assert (refused.code, refused.reason) == ("missing", "No hunt is running.")


def test_what_cannot_be_compared_says_why(desk):
    desk.start(kind="Wi-Fi", address=OTHER)
    assert desk.read()["compared"] == "Only Bluetooth devices are compared."
    desk.page.send("finder.stop")
    desk.start()
    assert desk.read()["compared"] == "This device gives no name and maker to compare."


def test_a_viewer_reads_the_history_and_no_device(desk):
    viewer = second_session(desk, HTTP_X_FORWARDED_FOR="192.0.2.1")
    tag(desk)
    desk.start()
    tag(desk, -70, OTHER)
    desk.page.send(desk.read()["lookalikes"][0]["follow"])
    page = desk.read(viewer)
    assert page["lookalikes"] == [] and page["compared"] == "1 other device has this name and maker."
    assert "Address changed to (hidden)" in [row["source"] for row in page["history"]["rows"]]
    assert len(page["graph"]["points"]) == 2
    assert not [text for text in everything(page) if TAG in text or OTHER in text or "Beacon" in text]


@pytest.mark.parametrize("address", [
    "7c:df:a1:e2:33:44", "7C-DF-A1-E2-33-44", "7cdf.a1e2.3344", "7CDFA1E23344", "7C_DF_A1_E2_33_44", "7c.df.a1.e2.33.44"])
@pytest.mark.parametrize("before", ["board:usb-", "board:", "qm_node:", "Lost ", "import:MAC"])
def test_a_viewer_reads_no_receiver_address_in_any_form(desk, address, before):
    row = handler.Source(before + address, before + address, "", None, None, None, None, None, f"Lost {address}.")
    look = replace(desk.field._services["finder"].look(), raw_source=before + address)
    look, (row,) = handler._masked(look, [row])
    for text in (row.id, row.source, row.reason, look.raw_source):
        assert text.endswith(("(hidden 1)", "(hidden 1).", "(hidden 2).")) and "33" not in text, text


def test_a_viewer_tells_the_scanner_nodes_apart_and_reads_no_address_of_one(desk):
    nodes = ["aabbccddeeff", "001122334455"]
    viewer = second_session(desk, HTTP_X_FORWARDED_FOR="192.0.2.1")
    desk.field._services["qm_links"] = Producer([
        dict(node_id=nodes[0], port="COM8", state="ready", running=False, relayed=[nodes[1]])])
    desk.field._services["hostradio"] = Producer({"running": True, "reason": "", "workers": [
        dict(interface="wlx00c0caabcdef", error="", power_reason="", fallback="")]})
    desk.field._services["boards"] = Producer({
        "running": True, "reason": "", "ports": ("/dev/serial/by-id/usb-Serial_7C:DF:A1:E2:33:44-if00",)})
    try:
        desk.start()
        tag(desk, -60, source=SourceRef("qm_node", nodes[1]), payload=IBEACON)
        page = desk.read(viewer)
        assert desk.source(f"qm_node:{nodes[1]}")["reason"] == f"Heard through {nodes[0]}."
    finally:
        for name in ("qm_links", "hostradio", "boards"):
            desk.field._services.pop(name)
    assert not [text for text in everything(page) for part in ("eeff", "4455", "cdef", "33:44") if part in text]
    rows = {row["source"]: (row["id"], row["readings"], row["reason"]) for row in page["sources"]}
    assert rows["qm_node:(hidden 3)"] == ("qm_node:(hidden 3)", None, "")
    assert rows["qm_node:(hidden 4)"] == ("qm_node:(hidden 4)", 1, "Heard through (hidden 3).")
    assert {"host_ble:default", "host_wifi:wlx(hidden 1)",
            "board:/dev/serial/by-id/usb-Serial_(hidden 2)-if00"} <= rows.keys()
    assert page["meter"]["lastFrom"] == page["history"]["rows"][0]["source"] == "qm_node:(hidden 4)"
    assert "read by qm_node:(hidden 4)," in page["meter"]["range"]
