import time

from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.evidence_log import EvidenceLog, export_redacted, read_jsonl
from src.core.field.alert import Alert
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef


SOURCE = SourceRef("host_ble", "radio", "", None, False)


def sighting(name, address="10:20:30:40:50:60", when=100.0, mfgr=None):
    return Observation(
        "ble", address, "public", name, None, "", None, None, None, "", -60,
        False, None, mfgr, "", when, when, None, None, None, None, SOURCE, None, None,
    )


def wait_for(watch, count):
    until = time.monotonic() + 2
    while time.monotonic() < until:
        if len(watch.feed().rows) >= count:
            return
        time.sleep(0.01)
    assert len(watch.feed().rows) >= count


def test_watch_list_alerts_and_skip_silences(tmp_path):
    hub = FieldHub()
    received = []
    hub.subscribe("alert", received.append)
    watch = DriveWatch(hub, lambda: {"alerts": {"watch": ["veh*"], "skip": ["AirTag"]}}, tmp_path)
    watch.start("session")
    hub.publish("observation", sighting("Vehicle Beacon"))
    wait_for(watch, 1)
    assert received[0].category == "mine"
    assert received[0].confidence == "high"
    hub.publish("observation", sighting("AirTag", "10:20:30:40:50:61"))
    time.sleep(0.05)
    assert len(received) == 1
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
    time.sleep(0.05)
    assert len(watch.feed().rows) == 1
    watch.stop()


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
    until = time.monotonic() + 2
    while time.monotonic() < until and not any(row["incident"] == "burst" for row in watch.feed().rows):
        time.sleep(0.01)
    assert any(row["incident"] == "burst" for row in watch.feed().rows)
    watch.stop()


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
    time.sleep(0.05)
    assert watch.feed().rows == []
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
    second["source"] = SourceRef("host_ble", "other-radio", "", None, False).to_json()
    hub.publish("observation", Observation.from_json(second))
    until = time.monotonic() + 2
    while time.monotonic() < until and len(revisions) < 3:
        time.sleep(0.01)
    assert len(revisions) == 3
    assert len({alert.id for alert in revisions}) == 1
    assert [alert.count for alert in revisions] == [1, 2, 3]
    assert len(revisions[-1].sources) == 2
    assert watch.feed().rows[0]["count"] == 3
    watch.stop()
