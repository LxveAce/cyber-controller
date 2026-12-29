"""Exercise the signed-in message panel against a fake serial connection."""

import json
import sys
from contextlib import closing, contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin, SendRefused
from src.models.device import Device
from src.security.audit_trail import AuditTrail
from src.ui.web import mesh_api
from src.ui.web.app import create_app
from tests.test_mesh_messages_api import PEER, Writes, went_out
from tests.test_mesh_messages_api import PORT as WIRE_PORT
from tests.test_mesh_status_api import _burst, _channel_frame, _node_frame
from tests.test_meshtastic_hub_wireup import _plug
from tests.workspace.bench import Bench, signed_in, workspace_app
from tests.workspace.panel_shell import respond

PORT = "USB-Mesh"


class AdmittedWrites(Mock):
    def __call__(self, port, conn, payload, *, origin, unless=None):
        if unless is not None and unless():
            raise SendRefused(f"The run was stopped before its line to {port}. Nothing was sent.")
        return super().__call__(port, conn, payload, origin=origin)


def attach(app):
    dm = app.extensions["cc_field"].device_manager
    dm.add_device(Device(PORT, firmware="meshtastic", connected=True))
    snap = dict(my_node_num=7, config_status=dict(state="ready", inventory_confirmed=True,
                                                  resync_required=False),
                channels=[dict(index=0, role=1, name="Valley"), dict(index=2, role=2, name="Hill")],
                nodes=[dict(num=7), dict(num=9), dict(num=0xffffffff), dict(num=1)])
    board = SimpleNamespace(session_id="a" * 32, snapshot=lambda: snap)
    connection = SimpleNamespace(mesh_backend=board)
    before = dm.get_connection
    dm.get_connection = lambda port: connection if port == PORT else before(port)
    dm.send_bytes = AdmittedWrites()
    app.config["cc_hub"] = SimpleNamespace(mesh_backend=lambda port: board if port == PORT else None)
    return dm, board, snap


@contextmanager
def opened(audit=None):
    with (
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch.dict("os.environ", CC_WEB_USER="admin", CC_WEB_PASS="offline-test-only"),
        patch("tests.workspace.test_dispatch.create_app",
              lambda *args, **kwargs: create_app(*args, audit=audit, **kwargs)),
        workspace_app(specimen=False) as app,
    ):
        yield app


@pytest.fixture
def rig():
    with opened() as app:
        dm, board, snap = attach(app)
        desk = signed_in(app, "messages")
        yield desk, dm, board, snap


def inbox(desk):
    answer = desk.send("mesh.boards")
    assert answer.state == "done", answer
    result = desk.send(answer.result["rows"][0]["read"])
    assert result.state == "done", result
    return result.result


def test_identified_board_writes_one_frame_visible_on_both_pages():
    with opened() as app:
        dm = app.extensions["cc_field"].device_manager
        hub = CrossCommHub(dm)
        try:
            app.config["cc_hub"] = hub
            conn = _plug(hub, WIRE_PORT)
            _burst(conn, others=[_node_frame(PEER, "Hill", hops=0), _channel_frame(1, "Friends", 2)])
            writes = Writes(dm)
            desk = signed_in(app, "messages")
            target = inbox(desk)["targets"][1]["pick"]
            sent = desk.send(target, channel=1, text="Go to the hill.")
            assert sent.state == "done", sent
            assert went_out(SimpleNamespace(writes=writes, hub=hub)) == {
                "to": PEER, "channel": 1, "text": "Go to the hill."}
            assert desk.client.get("/api/mesh/messages", query_string={"port": WIRE_PORT}).json[
                "messages"][0]["id"] == sent.result["id"]
        finally:
            hub.close()


def test_review_and_write(rig):
    desk, dm, _, _ = rig
    page = inbox(desk)
    broadcast, direct = page["targets"]
    body = "é" * 116 + "z"
    sent = desk.send(direct["pick"], channel=2, text=body)
    assert sent.state == "done", sent
    assert all(word in sent.review for word in ("233/233", PORT, "Hill", "!00000009", "!00000007"))
    assert body not in str(sent.result) + sent.review + str(desk.unseen())
    assert sent.result["state"] == "sent"
    assert dm.send_bytes.call_count == 1
    assert body.encode() in dm.send_bytes.call_args.args[2]
    assert dm.send_bytes.call_args.kwargs == {"origin": Origin.PERSON}
    assert inbox(desk)["rows"][0]["text"] == body
    assert desk.send(broadcast["pick"], channel=0, text="x").state == "done"
    assert dm.send_bytes.call_count == 2


def test_draft_stays_out_of_audit_activity_and_unseen_outcomes():
    audit = AuditTrail()
    with opened(audit) as app:
        attach(app)
        desk = signed_in(app, "messages")
        body = "Private words\nCafé at noon"
        sent = desk.send(inbox(desk)["targets"][0]["pick"], channel=0, text=body)
        assert sent.state == "done"
        assert "workspace_review" in str(audit.entries) and "mesh_message_sent" in str(audit.entries)
        assert "Private words" not in str(audit.entries)
        activity = desk.client.get("/api/activity-log")
        assert activity.status_code == 200 and "mesh_message_sent" in str(activity.json)
        assert "Private words" not in str(activity.json)
        assert "mesh.send" in str(desk.unseen())
        assert "Private words" not in str(desk.unseen())


def test_bad_text_or_channel_and_cancel_never_write(rig):
    desk, dm, _, _ = rig
    pick = inbox(desk)["targets"][0]["pick"]
    for text, channel in [("é" * 117, 0), (" ", 0), ("ok", True), ("ok", 1), ("ok", -1)]:
        assert desk.send(pick, channel=channel, text=text).state == "refused"
    assert desk.send(pick, channel=2, text="x", confirm=False).status == 428
    for key in ("board", "to"):
        assert desk.send("mesh.send", **(pick["fixed"] | {key: "0" * 32}),
                         channel=0, text="x").state == "refused"
    dm.send_bytes.assert_not_called()


def test_gate_and_changed_approval_keep_send_unwritten(rig):
    desk, dm, _, _ = rig
    target = inbox(desk)["targets"][0]["pick"]
    post = desk.client.post

    def edit(path, **kwargs):
        if "X-Workspace-Decision" in kwargs["headers"]:
            kwargs["json"]["request"]["text"] = "other"
        return post(path, **kwargs)

    with patch.object(desk.client, "post", edit):
        changed = desk.send(target, channel=0, text="first")
        assert changed.state == "refused" and changed.review
    dm.send_bytes.assert_not_called()
    dm.send_bytes.side_effect = SendRefused("Port unavailable.")
    answer = desk.send(target, channel=0, text="first")
    assert answer.state == "refused" and "Nothing was sent" in answer.reason
    assert not inbox(desk)["rows"]


def test_scope_and_viewer_keep_bodies_private(rig):
    desk, dm, _, _ = rig
    target = inbox(desk)["targets"][0]["pick"]
    assert desk.send(target, channel=0, text="private-text").state == "done"
    other = Bench(desk.client, "messages")
    assert other.send(target, channel=0, text="again").state == "refused"
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        viewer = Bench(desk.client, "messages")
        page = inbox(viewer)
        assert not page["targets"] and not page["clear"] and not page["rows"][0]["remove"]
        assert "private-text" not in json.dumps(page)
        assert viewer.send(target, channel=0, text="again").state == "refused"
    assert dm.send_bytes.call_count == 1


def test_changed_radio_and_channel_at_handoff(rig):
    desk, dm, board, snap = rig
    pick = inbox(desk)["targets"][1]["pick"]
    real = mesh_api.send

    def change(*args, **kwargs):
        snap["channels"][0]["name"] = "New"
        return real(*args, **kwargs)

    with patch.object(mesh_api, "send", change):
        changed = desk.send(pick, channel=0, text="test")
        assert changed.review and changed.state == "refused"
    pick = inbox(desk)["targets"][1]["pick"]
    board.session_id = "c" * 32
    assert desk.send(pick, channel=0, text="test").state == "refused"
    pick = inbox(desk)["targets"][1]["pick"]
    snap["nodes"].pop(1)
    assert desk.send(pick, channel=0, text="test").state == "refused"
    snap["config_status"]["resync_required"] = True
    assert not inbox(desk)["targets"]
    dm.send_bytes.assert_not_called()


def test_stop_all_at_handoff_cancels_mesh_write(rig):
    desk, dm, _, _ = rig
    pick = inbox(desk)["targets"][0]["pick"]
    real = mesh_api.send

    def interrupted(*args, **kwargs):
        desk.client.application.extensions["cc_field"].ask_to_stop()
        return real(*args, **kwargs)

    with patch.object(mesh_api, "send", interrupted):
        answer = desk.send(pick, channel=0, text="keep this draft")
        assert answer.review and answer.state == "refused"
    dm.send_bytes.assert_not_called()


def test_uncertain_and_failed_notification(rig, caplog):
    desk, dm, _, _ = rig
    pick = inbox(desk)["targets"][0]["pick"]
    dm.send_bytes.side_effect = OSError("private-body")
    result = desk.send(pick, channel=0, text="private-body")
    assert result.result["state"] == "uncertain"
    assert inbox(desk)["rows"][0]["state"] == "uncertain"
    dm.send_bytes.side_effect = None
    with patch("flask_socketio.SocketIO.emit", side_effect=RuntimeError("private-body")):
        assert desk.send(pick, channel=0, text="private-body").result["state"] == "sent"
    assert "private-body" not in caplog.text + str(desk.unseen())
    assert dm.send_bytes.call_count == 2


def test_erase_only_reviewed_rows_even_if_count_stays_the_same(rig):
    desk, dm, _, _ = rig
    store = desk.client.application.extensions["cc_mesh"].store
    store.limit = 2
    target = inbox(desk)["targets"][0]["pick"]
    for body in ["one", "two", "three"]:
        assert desk.send(target, channel=0, text=body).state == "done"
    page = inbox(desk)
    assert page["dropped"] == 1
    remove = page["rows"][0]["remove"]
    assert desk.send(remove).result["count"] == 1
    assert desk.send(remove).state == "refused"
    assert desk.send(page["clear"]).state == "refused"
    page = inbox(desk)
    real = store.clear

    def change(port, **kwargs):
        store.sent(port, text="late")
        return real(port, **kwargs)

    with patch.object(store, "clear", change):
        refused = desk.send(page["clear"])
        assert refused.state == "refused" and refused.review
    page = inbox(desk)
    assert page["kept"] == 2 and page["rows"][0]["state"] == "Unreadable"
    dm.add_device(Device(PORT, firmware="other"))
    offline = Bench(desk.client, "messages")
    page = inbox(offline)
    assert not page["targets"] and all(row["text"] is None for row in page["rows"])
    assert offline.send(page["clear"]).result["count"] == 2
    assert store.messages(PORT)["dropped"] == 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    with opened() as app, closing(CrossCommHub(DeviceManager())) as hub:
        dm, _, _ = attach(app)
        hub.mesh_backend = app.config["cc_hub"].mesh_backend
        app.config["cc_hub"] = hub
        client = signed_in(app, "messages").client
        for line in sys.stdin:
            request = json.loads(line)
            if "tell" in request:
                dm.send_bytes.side_effect = OSError() if request["tell"] == "loss" else None
                reply = {"writes": dm.send_bytes.call_count}
            else:
                reply = respond(client, request)
            print(json.dumps(reply), flush=True)
