"""Exercise the signed-in workspace with generated recordings and an in-memory inbox."""

import json
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict, replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.core.cross_comm import EventBus
from src.core.device_manager import DeviceManager
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.mesh_messages import MeshMessages
from src.core.toolkit.mesh_history import MeshHistory, MeshSession
from src.core.toolkit.tunnel_file import TunnelSummary
from src.models.device import Device
from src.ui.web.app import create_app
from tests.test_mesh_status_api import _row, _snap
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/devices/mesh"
END = int(time.time())
PORT = "USB-Mesh"


def recording(store, stale):
    saved = replace(store.create("live", "Survey"), state="stopped",
                    started_at=END - (7200 if stale else 7201), stopped_at=END,
                    counts={"mesh": 3, "dropped": 4})
    store.save(saved)
    samples = [(1, 0, 7), (2, None, 20), (3, 0, 15)]
    if stale:
        samples.append((4, 2, 3600))
    packets = tuple(
        MeshPacket(index, END - age, "meshtastic", 906000000, 7, 125000,
                   -85, 4.0, 30, f"{index:08x}", "Packet",
                   {"via_mqtt": index == 3, "id": f"{index:016x}", "text": "private"},
                   hops)
        for index, hops, age in samples
    )
    store.append(saved.id, "mesh_packets", [p.to_json() for p in packets] + [{"bad": "private"}])
    node = MeshPeer("meshtastic", "00000005", "a" * 64, "private", "", "", END - 50,
                    END - 48, 1, None, None, None, None, "import", False)
    store.write_snapshot(saved.id, "mesh_nodes", [node.to_json()])
    summary = TunnelSummary("unknown", saved.app_version, len(packets), None, None, saved.state)
    graph = MeshHistory((MeshSession(saved.id, "unknown", summary, packets),)).at(END)
    return saved, json.loads(json.dumps(asdict(graph)))


@contextmanager
def desktop(folder):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.socket.bind", "subprocess.Popen", "serial.Serial.open",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes", "src.ui.web.mesh_api.send",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        messages = MeshMessages(limit=2, clock=lambda: END)
        stack.enter_context(patch("src.core.mesh_messages.MeshMessages", return_value=messages))
        bus = EventBus()
        devices = DeviceManager()
        devices.add_device(Device(PORT, firmware="meshtastic"))
        devices.add_device(Device("USB-Other", firmware="other"))
        with redirect_stderr(StringIO()):
            app, _ = create_app(devices, MagicMock(), bus, MagicMock(), desktop_token="one-use",
                                host_shell_loopback=True, field=OfflineField)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        peer = _row(num=10, node_id="!0000000a", is_local=False, long_name="Ridge",
                    hops_away=None, position="private", last_heard=END - 30)
        snap = _snap(nodes=[_row(node_id="!00000007"), peer], channels=[], last_word_epoch=END - 10)
        hub = SimpleNamespace(mesh_ports=lambda: [PORT], mesh_snapshot=lambda port: snap)
        app.config.update(WORKSPACE_ENABLED=True, cc_hub=hub)
        store = SessionStore(folder, app_version="1.2")
        app.extensions["cc_field"]._services["drive_store"] = store
        app.extensions["cc_field"]._services["survey"] = Front(store, None, "")
        recordings = [recording(store, stale) for stale in (True, False)]
        store.create("live", "Not stopped")
        for number in range(1, 4):
            bus.publish("mesh.text", dict(port=PORT, from_num=9, from_id="!00000009", to_num=7,
                                         channel=1, text="private", rx_snr=1, rx_rssi=-84,
                                         packet_id=number, session_id=1))
        client, headers = sign_in(app)
        reads = stack.enter_context(patch.object(store, "read", wraps=store.read))
        yield SimpleNamespace(client=client, headers=headers, recordings=recordings, store=store,
                              reads=reads, devices=devices, messages=messages, snapshot=snap)
    for operation in blocked:
        operation.assert_not_called()


def submit(desk, event, **changes):
    return desk.client.post(INVOKE, json=event | changes, headers=desk.headers)


def open_mesh(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    commands = desk.client.get(COMMANDS).json
    assert not boot["capabilities"].get("fixture")
    assert commands["disabled"]["mesh.send"] == "Open the command's page first."
    event = dict(id="mesh.choose", documentId=boot["documentId"], revision=boot["revision"],
                 registryRevision=commands["revision"], request={})
    choices = submit(desk, event).json["result"]
    assert [row["port"] for row in choices["ports"]] == [PORT]
    assert [row["id"] for row in choices["recordings"]] == [s.id for s, _ in desk.recordings]
    return event, choices


def test_history_matches_engine_including_unknown_paths_and_loss(tmp_path):
    with desktop(tmp_path) as desk:
        event, choices = open_mesh(desk)
        for row, (_, expected) in zip(choices["recordings"], desk.recordings, strict=True):
            result = submit(desk, event, id="mesh.history", request={"recording": row["ref"]}).json["result"]
            assert result["graph"] == expected
            assert result["recordingDrops"] == 4
            assert result["packetLoss"] == {"unreadable": 1, "truncated": False}
            assert result["nodes"] == [dict(network="meshtastic", sender="00000005", lastSeen=END - 48)]
            assert "private" not in json.dumps(result) and "a" * 64 not in json.dumps(result)
        assert desk.reads.call_count == 4


def test_reject_stale_or_unauthorized_reference_before_reading(tmp_path):
    with desktop(tmp_path) as desk:
        event, choices = open_mesh(desk)
        event.update(id="mesh.history", request={"recording": choices["recordings"][0]["ref"]})
        assert desk.client.post(INVOKE, json=event).status_code == 403
        assert submit(desk, event, revision=event["revision"] + 1).status_code == 409
        assert submit(desk, event, registryRevision="old").status_code == 409
        assert submit(desk, event, documentId="expired").status_code == 409
        assert submit(desk, event, request={"recording": "../other"}).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=event, headers=remote).status_code == 403
        desk.store.save(replace(desk.recordings[0][0], state="running"))
        assert submit(desk, event).status_code == 409
        with desk.client.session_transaction() as session:
            session["user"] = "other"
        assert submit(desk, event).status_code == 403
        desk.reads.assert_not_called()


def test_incomplete_session_keeps_unknown_loss_and_withholds_unrecognized_event_ids(tmp_path):
    with desktop(tmp_path) as desk:
        saved = replace(desk.recordings[0][0], state="incomplete", stopped_at=None, counts={})
        desk.store.save(saved)
        extra = MeshPacket(5, END + 3, "meshtastic", 906000000, 7, 125000, -81, 2.0, 30,
                           "00000005", "Packet", {"id": "private"}, None)
        desk.store.append(saved.id, "mesh_packets", [extra.to_json()])
        event, choices = open_mesh(desk)
        selected = {"recording": choices["recordings"][0]["ref"]}
        result = submit(desk, event, id="mesh.history", request=selected).json["result"]
        assert result["stopped"] is None and result["recordingDrops"] is None
        graph = result["graph"]
        assert graph["at"] == END + 3 and graph["edges"][-1]["event_key"] == "[withheld]"
        assert graph["health"][0]["close_state"] == "incomplete"
        assert graph["health"][0]["explicit_drops"] is None
        assert "private" not in json.dumps(result)
        with patch("src.ui.web.workspace.handlers.wire_topology._LIMIT", 2):
            partial = submit(desk, event, id="mesh.history", request=selected).json["result"]
        assert partial["packetLoss"]["truncated"] and len(partial["graph"]["edges"]) == 2


def test_node_reports_and_inbox_keep_withholding_and_registration(tmp_path):
    with desktop(tmp_path) as desk:
        event, choices = open_mesh(desk)
        event.update(id="mesh.inbox", request={"port": choices["ports"][0]["ref"]})
        assert submit(desk, event, request={"port": PORT}).status_code == 403
        inbox = submit(desk, event).json["result"]["inbox"]
        assert inbox["dropped"] == 1 and inbox["kept"] == 2
        assert [m["text"] for m in inbox["messages"]] == ["[withheld]"] * 2
        assert all(m["text"] == "private" for m in desk.messages.messages(PORT)["messages"])
        report = submit(desk, event, id="mesh.refresh").json["result"]
        assert report["status"]["available"] and "private" not in json.dumps(report)
        assert report["nodes"]["nodes"][1]["hops_away"] is None
        desk.snapshot["config_status"]["inventory_stale"] = True
        stale = submit(desk, event, id="mesh.refresh").json["result"]
        assert stale["status"]["reason"] == "inventory-not-ready" and stale["nodes"] is None
        desk.devices.add_device(Device(PORT, firmware="meshtastic"))
        with patch.object(desk.messages, "messages", wraps=desk.messages.messages) as read:
            assert submit(desk, event).status_code == 409
            read.assert_not_called()


def browser(desk, data):
    if data.get("evidence"):
        return dict(graphs=[graph for _, graph in desk.recordings], reads=desk.reads.call_count,
                    inbox=desk.messages.messages(PORT))
    if data.get("expire"):
        desk.store.save(replace(desk.recordings[0][0], state="running"))
        return {}
    path = data["path"]
    assert path in {PAGE, COMMANDS, INVOKE} or path.startswith("/work/assets/")
    with desk.client.open(**data) as response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop(tempfile.mkdtemp()) as desk:
        for line in sys.stdin:
            print(json.dumps(browser(desk, json.loads(line))), flush=True)
