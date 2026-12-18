"""Exercise the workspace against the LoRa service's in-memory receive history."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from src.core.field.files import LiveRing
from src.core.lora import session
from src.ui.web.workspace.handlers import wire_air_log
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/scan/lora-packets"
COMMAND = "lora.history"
NOW = 1_700_000_000


def populate(service, changed=False):
    first = dict(seq=1, network="meshtastic", kind="Message", node_id="00000001",
                 name="North", time_utc=NOW - 45, rssi=-89, snr=3.5,
                 decoded={"id": "a123", "text": "private message"})
    rows = [
        first,
        dict(seq=2, network="meshcore", kind="Advert", node_id="0000000000000002",
             rssi=-104, snr=0),
        dict(seq=3, network="lorawan", kind="Uplink", decoded={"net_id": "01abcd"},
             time_utc=NOW - 12, rssi=-91),
        dict(seq=4, network="meshcore", kind="", text="private data"),
        dict(first, seq=5, node_id="00000005", name="East", time_utc=NOW - 8),
    ]
    if changed:
        rows.append(dict(first, seq=6, time_utc=NOW - 2))
    ring = service._feed.packets = LiveRing(len(rows))
    ring.add(dict(first, seq=0))
    for row in rows:
        ring.add(row)


@contextmanager
def offline():
    with ExitStack() as stack:
        guards = [stack.enter_context(patch(path, side_effect=AssertionError(path))) for path in (
            "socket.socket.connect", "socket.socket.bind", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.lora.radios.open_radio", "src.core.lora.radios.list_radios",
            "src.core.lora.session.LoraService.start", "src.core.lora.session.LoraService.radio",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        stack.enter_context(patch.object(wire_air_log, "time", SimpleNamespace(time=lambda: NOW)))
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_workspace_host"] = "webview"
        field = app.extensions["cc_field"]
        service = field._services["lora"] = session.build(field)
        reads = stack.enter_context(patch.object(service, "packets", wraps=service.packets))
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, field=field, service=service, reads=reads)
    for guard in guards:
        guard.assert_not_called()


def open_page(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    command, = [c for c in snapshot["commands"] if c["id"] == COMMAND]
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert boot["host"] == "webview" and not boot["capabilities"].get("fixture")
    assert COMMAND not in snapshot["disabled"]
    assert all(c["id"] != "lora.packets" for c in snapshot["commands"])
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request={})


def expected_history(service):
    page = session.LoraService.packets(service, 0, 500).to_json()
    for row in page["rows"]:
        for field in ("decoded", "text"):
            if field in row:
                row[field] = "[withheld]"
    return page


def test_receive_order_grouping_ages_and_loss():
    with offline() as desk:
        event = open_page(desk)
        for changed in (False, True):
            populate(desk.service, changed)
            result = desk.client.post(INVOKE, headers=desk.headers, json=event).json["result"]
            assert result["history"] == expected_history(desk.service)
            assert result["history"]["dropped"] == 1
            assert "private" not in json.dumps(result)
            summary = result["summary"]
            assert summary["networks"] == {"meshcore": 1, "meshtastic": 2, "lorawan": 1}
            assert summary["kinds"] == {"Advert": 1, "Message": 2, "Uplink": 1}
            assert summary["malformed"] == summary["missingTime"] == 1
            assert summary["duplicates"] == int(changed)
            rows = [(row["source"], row["age"]) for row in summary["recent"]]
            north = ("North", 2 if changed else 45)
            rest = [("East", 8), ("01ABCD", 12), ("0000000000000002", None)]
            assert rows == ([north, *rest] if changed else [*rest, north])
        assert desk.reads.call_count == 2


def test_empty_duplicate_sequence_and_invalid_times():
    with offline() as desk:
        event = open_page(desk)

        def summary():
            return desk.client.post(INVOKE, headers=desk.headers, json=event).json["result"]["summary"]

        assert summary()["recent"] == []
        desk.service._feed.packets.add("private malformed row")
        for seq, stamp in [(1, NOW), (1, NOW + 1), (2, False), (3, "bad"), (True, NOW)]:
            desk.service._feed.packets.add(dict(seq=seq, time_utc=stamp, network="unknown", kind="Data"))
        result = summary()
        assert result["malformed"] == 2 and result["duplicates"] == 1
        assert result["missingTime"] == len(result["recent"]) == 3
        assert all(row["age"] is None and row["source"] is None for row in result["recent"])


def test_stale_denied_and_unavailable_never_read():
    with offline() as desk:
        event = open_page(desk)
        assert desk.client.post(INVOKE, json=event).status_code == 403
        for change in (dict(revision=event["revision"] + 1), dict(registryRevision="old"),
                       dict(request={"port": "USB-A"}), dict(documentId="expired")):
            assert desk.client.post(INVOKE, headers=desk.headers, json=event | change).status_code == 409
        desk.field._services["lora"] = None
        assert desk.client.post(INVOKE, headers=desk.headers, json=event).status_code == 503
        desk.field._services["lora"] = desk.service
        with desk.client.session_transaction() as state:
            state["user"] = "other"
        assert desk.client.post(INVOKE, headers=desk.headers, json=event).status_code == 403
        desk.reads.assert_not_called()


def browser(desk, message):
    if "changed" in message:
        populate(desk.service, message["changed"])
        return expected_history(desk.service)
    if message.get("expire"):
        desk.field.device_manager.get_device("USB-A").connected = False
        return {}
    path = message["path"]
    assert path in {PAGE, COMMANDS, INVOKE} or path.startswith("/work/assets/")
    with desk.client.open(**message) as reply:
        return dict(status=reply.status_code, contentType=reply.content_type,
                    body=reply.get_data(as_text=True), reads=desk.reads.call_count)


if __name__ == "__main__":
    with offline() as desktop:
        for line in sys.stdin:
            print(json.dumps(browser(desktop, json.loads(line))), flush=True)
