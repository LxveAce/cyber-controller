import time
from dataclasses import replace

import pytest

from src.core.alerts.classify import Verdict
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.evidence_log import EvidenceLog, export_redacted, read_jsonl
from src.core.field.alert import Alert
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from tests.test_packet_workspace import FIND_MY_KINDS, away_frame
from tests.test_packet_workspace import sighting as advert

HANG = 120
SOURCE = SourceRef("host_ble", "radio", via="", hops=None, air=False)


def sighting(name, address="10:20:30:40:50:60", when=100.0, mfgr=None):
    return Observation(
        "ble", address, "public", name, None, "", None, None, None, "", -60,
        False, None, mfgr, "", when, when, None, None, None, None, SOURCE, None, None,
    )


def wait_until(condition):
    deadline = time.monotonic() + HANG
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail(f"Alert watch did not respond within {HANG} seconds")
        time.sleep(0.01)


def wait_for(watch, count):
    wait_until(lambda: len(watch.feed().rows) >= count)


def test_watch_list_alerts_and_skip_silences(tmp_path):
    hub = FieldHub()
    received = []
    hub.subscribe("alert", received.append)
    settings = {"alerts": {"watch": ["veh*", "AirTag"], "skip": ["AirTag"]}}
    watch = DriveWatch(hub, lambda: settings, tmp_path)
    watch.start("session")
    hub.publish("observation", sighting("Vehicle Beacon"))
    wait_until(lambda: received)
    assert received[0].category == "mine"
    assert received[0].confidence == "high"
    hub.publish("observation", sighting("AirTag", "10:20:30:40:50:61"))
    later = sighting("Vehicle Two", "10:20:30:40:50:62")
    hub.publish("observation", later)
    wait_until(lambda: any(alert.key == later.address for alert in received))
    assert [alert.name for alert in received] == ["Vehicle Beacon", "Vehicle Two"]
    assert [row["name"] for row in watch.feed().rows] == ["Vehicle Beacon", "Vehicle Two"]
    watch.stop()


def test_quiet_keeps_record_and_no_duplicate_alert(tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"watch": ["Beacon"]}}, tmp_path)
    watch.start("session")
    watch.quiet(10)
    hub.publish("observation", sighting("Beacon"))
    wait_for(watch, 1)
    assert watch.feed().rows[0]["state"] == "silenced"
    hub.publish("observation", sighting("Beacon", when=101.0))
    later = sighting("Beacon", "10:20:30:40:50:61", when=102.0)
    hub.publish("observation", later)
    wait_until(lambda: any(row["key"] == later.address for row in watch.feed().rows))
    assert [(row["key"], row["count"]) for row in watch.feed().rows] == [
        ("10:20:30:40:50:60", 2), (later.address, 1),
    ]
    watch.stop()


@pytest.fixture
def notices(tmp_path):
    watch = DriveWatch(FieldHub(), dict, tmp_path)
    watch._settings = {"categories": ["mine", "tile", "airtag", "deauth", "eviltwin", "hacker"]}
    watch._evidence = []
    published = []
    watch.hub.subscribe("alert", published.append)

    def hear(category, when, incident=""):
        watch._consider("ble", "10:20:30:40:50:60", "Example", -60, when, SOURCE,
                        [Verdict(category, "Example", "high", "Example")], None, "public",
                        incident=incident)
        return [row["state"] for row in watch.feed().rows]

    return watch, hear, published


@pytest.mark.parametrize("category, incident", [
    ("deauth", "deauth"), ("eviltwin", "eviltwin"), ("hacker", "burst"),
])
def test_held_incident_is_announced_once(notices, category, incident):
    watch, hear, published = notices
    watch.quiet(10)
    assert hear(category, 100, incident) == ["silenced"]
    assert hear(category, 101, incident) == ["silenced"]
    assert watch.feed().rows[0]["count"] == 2
    watch.quiet(0)
    assert hear(category, 102, incident) == ["silenced", "new"]
    assert hear(category, 103, incident) == ["silenced", "new"]
    assert [row.state for row in published] == ["silenced", "silenced", "new"]


def test_held_tile_keeps_its_threshold_after_a_gap(notices):
    watch, hear, _ = notices
    watch.quiet(10)
    assert hear("tile", 100) == []
    assert hear("tile", 101) == ["silenced"]
    watch.quiet(0)
    assert hear("tile", 200) == ["silenced", "new"]


def test_new_category_still_needs_two_sightings(notices):
    watch, hear, _ = notices
    watch.quiet(10)
    assert hear("mine", 100) == ["silenced"]
    watch.quiet(0)
    assert hear("airtag", 200) == ["silenced"]
    assert hear("airtag", 201) == ["silenced", "new"]


def test_held_repeat_preserves_the_last_delivery_time(notices):
    watch, hear, _ = notices
    watch._settings["again"] = 600
    assert hear("mine", 100) == ["new"]
    watch.quiet(10)
    assert hear("mine", 701) == ["new", "silenced"]
    assert watch._devices.get(("ble", "public", "10:20:30:40:50:60"))["notified_at"] == 100
    watch.quiet(0)
    assert hear("mine", 702) == ["new", "silenced", "new"]
    assert hear("mine", 703) == ["new", "silenced", "new"]


def test_evidence_redacts_sensitive_fields(tmp_path):
    alert = Alert("hit", 100.0, "mine", "My alert", "high", ("secret address",), "ble",
                  "10:20:30:40:50:60", "Private name", "", -60, 1, 100.0, 100.0,
                  (SOURCE,), {"lat": 1.0, "lon": 2.0}, 100, "new", "", "session")
    log = EvidenceLog(tmp_path / "recon" / "run.jsonl")
    assert log.append(alert)
    rows = read_jsonl(log.path.read_text(encoding="utf-8"))
    assert rows == [alert]
    text = export_redacted(rows)
    assert "10:20:30:40:50:60" not in text
    assert "Private name" not in text
    assert "secret address" not in text


def test_burst_and_flood_are_bounded_notices(tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["hacker"], "min": "low"}}, tmp_path)
    watch.start("session")
    for number in range(16):
        hub.publish("observation", sighting("Flipper", f"10:20:30:40:50:{number:02X}", 100 + number / 10))
    wait_for(watch, 16)
    rows = watch.feed().rows
    assert sum(row["key"].startswith("flood:") for row in rows) == 1
    assert sum(row["key"].startswith("10:20") for row in rows) == 15
    watch.stop()

    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["hacker"]}}, tmp_path)
    watch.start("session")
    for number in range(12):
        hub.publish("observation", sighting("", f"10:20:30:40:51:{number:02X}", 200 + number / 10, 0x08C3))
    wait_until(lambda: any(row["incident"] == "burst" for row in watch.feed().rows))
    watch.stop()


@pytest.fixture
def tags(tmp_path):
    watch = DriveWatch(FieldHub(), dict, tmp_path)
    watch._settings = {"categories": ["airtag"]}
    watch._evidence = []

    def hear(status, number, when, source=SOURCE):
        address = f"C2:00:00:00:{number >> 8:02X}:{number & 255:02X}"
        for moment in (when, when + 0.5):
            watch._process("observation", replace(advert(away_frame(status)), address=address,
                                                  source=source, heard_at=moment))

    return watch, hear


def messages(watch, kind="detection"):
    return [row.message for row in watch.notices({}).rows if row.kind == kind]


@pytest.mark.parametrize("status, name, grade", FIND_MY_KINDS)
def test_a_notice_names_the_kind_the_frame_states(tags, status, name, grade):
    watch, hear = tags
    hear(status, 1, 100)
    assert messages(watch) == [name]


def test_a_notice_never_shows_a_label_the_classifier_does_not_own(tags):
    watch, _ = tags
    for when in (100, 101):
        watch._consider("ble", "C2:00:00:00:00:01", "", -60, when, SOURCE,
                        [Verdict("airtag", "private", "high", "private")], None, "random")
    assert messages(watch) == ["AirTag / Find My"]


def test_a_crowd_of_apple_devices_cannot_mute_a_tracker(tags):
    watch, hear = tags
    for number in range(40):
        hear(0x30 if number % 2 else 0x00, number, 100 + number)
    crowd = messages(watch)
    assert len(crowd) == 15 and set(crowd) == {"Apple device or homemade tag", "Find My headphones"}
    assert messages(watch, "flood") == ["Many at once · Apple devices and headphones"]
    hear(0x10, 1000, 141)
    hear(0x20, 1001, 142)
    assert messages(watch)[15:] == ["AirTag", "Find My accessory"]


@pytest.mark.parametrize("status", [0x00, 0x10, 0x20, 0x30])
def test_a_flood_that_goes_on_stays_bounded(tags, status):
    watch, hear = tags
    for number in range(450):
        hear(status, number, 100 + number * 2)
    assert len(messages(watch)) <= 45
    assert len(messages(watch, "flood")) == 3


def test_a_tracker_held_back_by_a_flood_is_announced_when_it_ends(tags):
    watch, hear = tags
    for number in range(16):
        hear(0x10, number, 100 + number)
    hear(0x20, 1000, 120)
    assert "Find My accessory" not in messages(watch)
    hear(0x20, 1000, 420)
    assert messages(watch)[-1] == "Find My accessory"


@pytest.mark.parametrize("source", [SOURCE, SourceRef("board", "other", via="", hops=None, air=False)])
def test_an_unnamed_frame_from_the_same_address_cannot_hide_a_tracker(tags, source):
    watch, hear = tags
    hear(0x00, 1, 100)
    for when in (102, 104, 106):
        hear(0x10, 1, when, source)
        hear(0x00, 1, when + 1)
    assert messages(watch) == ["Apple device or homemade tag", "AirTag"]


@pytest.mark.parametrize("quiet", [False, True])
def test_one_address_that_changes_kind_is_announced_once_for_each(tags, quiet):
    watch, hear = tags
    watch.quiet(10 if quiet else 0)
    for turn in range(20):
        hear(0x10 if turn % 2 else 0x00, 1, 100 + turn * 2)
    assert messages(watch) == ["Apple device or homemade tag", "AirTag"]


def test_a_muted_tracker_does_not_repeat_the_notice_of_the_apple_device(tags):
    watch, hear = tags
    for number in range(16):
        hear(0x10, number, 100 + number)
    assert messages(watch, "flood") == ["Many at once · AirTag / Find My"]
    for turn in range(100):
        hear(0x10 if turn % 2 else 0x00, 1000, 120 + turn * 2)
    assert messages(watch)[15:] == ["Apple device or homemade tag"]
    hear(0x10, 1000, 420)
    assert messages(watch)[15:] == ["Apple device or homemade tag", "AirTag"]


def test_return_and_saved_lists(tmp_path):
    hub = FieldHub()
    patches = []
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["hacker"], "min": "low", "again": 900}},
                       tmp_path, patches.append)
    watch.start("session")
    watch.set_lists(["vehicle*"], ["quiet"])
    assert patches == [{"alerts": {"watch": ["vehicle*"], "skip": ["quiet"]}}]
    hub.publish("observation", sighting("Flipper"))
    wait_for(watch, 1)
    hub.publish("observation", sighting("Flipper", when=1100))
    wait_for(watch, 2)
    assert len(watch.feed().rows) == 2
    watch.stop()


def test_open_and_protected_networks_raise_one_incident(tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["eviltwin"]}}, tmp_path)
    watch.start("session")
    for address, auth in (("10:20:30:40:50:60", "open"), ("20:30:40:50:60:70", "WPA2")):
        for when in (100.0, 100.3, 100.6):
            row = sighting("Shared network", address, when).to_json()
            row.update({"kind": "wifi", "auth": auth, "band": "2.4", "address_type": ""})
            hub.publish("observation", Observation.from_json(row))
    wait_for(watch, 1)
    assert watch.feed().rows[0]["incident"] == "eviltwin"
    assert watch.feed().rows[0]["key"] == "10:20:30:40:50:60"
    watch.stop()


def test_drive_ignore_blocks_watch_entry(tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"watch": ["vehicle*"]},
                                        "drive": {"ignore": ["Vehicle beacon"]}}, tmp_path)
    watch.start("session")
    hub.publish("observation", sighting("Vehicle beacon"))
    later = sighting("Vehicle Two", "10:20:30:40:50:61")
    hub.publish("observation", later)
    wait_until(lambda: any(row["key"] == later.address for row in watch.feed().rows))
    assert [row["key"] for row in watch.feed().rows] == [later.address]
    watch.stop()


def test_repeat_and_second_source_keep_alert_identity(tmp_path):
    hub = FieldHub()
    revisions = []
    hub.subscribe("alert", revisions.append)
    watch = DriveWatch(hub, lambda: {"alerts": {"watch": ["Beacon"]}}, tmp_path)
    watch.start("session")
    hub.publish("observation", sighting("Beacon", when=100))
    hub.publish("observation", sighting("Beacon", when=101))
    second = sighting("Beacon", when=102).to_json()
    second["source"] = SourceRef("host_ble", "other-radio", via="", hops=None, air=False).to_json()
    hub.publish("observation", Observation.from_json(second))
    wait_until(lambda: len(revisions) >= 3)
    assert len(revisions) == 3
    assert len({alert.id for alert in revisions}) == 1
    assert [alert.count for alert in revisions] == [1, 2, 3]
    assert len(revisions[-1].sources) == 2
    assert watch.feed().rows[0]["count"] == 3
    watch.stop()
