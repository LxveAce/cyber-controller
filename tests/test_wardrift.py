import gzip
import json

import pytest

from src.core.uploads import keys
from src.core.uploads.queue import UploadFile
from src.core.uploads.wardrift import WardriftProvider


@pytest.fixture(autouse=True)
def _own_settings_file(data_root):
    """The key below is saved for real."""


def provider(transport):
    keys.save("wardrift", "example-key")
    saved = {"uploads": {"wardrift_reporter": "", "wardrift_sequence": 0}}

    def patch(change):
        saved["uploads"].update(change["uploads"])

    return WardriftProvider(lambda: saved, patch=patch, transport=transport), saved


def mesh_file(tmp_path, count=2, sent=0):
    path = tmp_path / "mesh.json.gz"
    rows = [{"network": "meshtastic", "node_id": f"{i + 1:08x}", "last_seen": 1704067201,
             "name": "Node", "reported": None, "rssi": -45} for i in range(count)]
    path.write_bytes(gzip.compress(json.dumps({"nodes": rows}).encode()))
    return UploadFile("mesh", path, path.name, "mesh_gz", sent)


def test_mesh_receipt_and_resume(tmp_path):
    seen = []

    def transport(method, url, headers, body, timeout):
        message = json.loads(body)
        seen.append(message)
        assert method == "POST" and url.endswith("/mesh") and timeout == 90
        assert "rssi" not in message["nodes"][0]
        return 200, json.dumps({"ok": True, "batch_id": message["batch_id"], "receipt_id": "receipt"})

    client, saved = provider(transport)
    result = client.send(mesh_file(tmp_path, 105, 100))
    assert result["state"] == "done" and result["sent"] == 105
    assert len(seen) == 1 and len(seen[0]["nodes"]) == 5
    assert saved["uploads"]["wardrift_sequence"] > 0
    assert saved["uploads"]["wardrift_reporter"] == seen[0]["reporter_id"]


def test_mesh_conflict_and_unconfirmed_reply(tmp_path):
    client, _ = provider(lambda *args: (409, '{"error":"sequence_conflict"}'))
    assert client.send(mesh_file(tmp_path))["state"] == "retry"
    client, _ = provider(lambda *args: (200, '{"ok":true,"batch_id":"wrong","receipt_id":"receipt"}'))
    assert client.send(mesh_file(tmp_path))["state"] == "rejected"


def test_mesh_403_and_duplicate_csv(tmp_path):
    client, _ = provider(lambda *args: (403, ""))
    assert client.send(mesh_file(tmp_path))["state"] == "retry"
    client, _ = provider(lambda *args: (403, '{"error":"node_key_required"}'))
    assert client.send(mesh_file(tmp_path))["state"] == "rejected"
    csv = tmp_path / "wigle.csv"
    csv.write_text("WigleWifi-1.6,appRelease=CC\nMAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,AltitudeMeters,AccuracyMeters,Type\na,b,c,d,1,-40,1,2,3,4,WIFI\n")
    client, _ = provider(lambda *args: (200, '{"duplicate":true,"item_count":0}'))
    assert client.send(UploadFile("csv", csv, csv.name, "wigle"))["state"] == "duplicate"


def test_key_check_does_not_use_dashboard_and_aircraft_read_is_bounded(tmp_path, monkeypatch):
    def transport(*args):
        raise AssertionError("key check must not call the dashboard")

    client, _ = provider(transport)
    assert client.test_key()["state"] == "unavailable"
    monkeypatch.setattr("src.core.uploads.wardrift._MAX_FILE", 64)
    path = tmp_path / "aircraft.json.gz"
    path.write_bytes(gzip.compress(b" " * 65))
    result = client.send(UploadFile("aircraft", path, path.name, "aircraft_gz"))
    assert result["state"] == "rejected"
