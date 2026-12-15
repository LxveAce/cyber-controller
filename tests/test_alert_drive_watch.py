import time

from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.evidence_log import EvidenceLog, export_redacted, read_jsonl
from src.core.field.alert import Alert
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef


SOURCE = SourceRef("host_ble", "radio", "", None, False)


def sighting(name, address="10:20:30:40:50:60", when=100.0):
    return Observation(
        "ble", address, "public", name, None, "", None, None, None, "", -60,
        False, None, None, "", when, when, None, None, None, None, SOURCE, None, None,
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
