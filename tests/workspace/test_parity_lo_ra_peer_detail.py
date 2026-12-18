"""Run the registered peer reader against the workspace's offline receiver replay."""

import json
import re
import struct
import sys

from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_parity_lo_ra_listener import offline

COMMAND = "lora.peer"
RIDGE = "meshtastic:0000002a"
RELAY = "meshtastic:00000055"
UNKNOWN = "meshtastic:00000066"


def post(desk, peer="", listener="", **changes):
    event = desk.base | dict(id=COMMAND, request=dict(peer=peer, listener=listener)) | changes
    return desk.client.post(INVOKE, json=event, headers=desk.headers)


def read(desk, *args):
    response = post(desk, *args)
    assert response.status_code == 200, response.json
    assert "public_key" not in str(response.json["result"])
    assert b"receiver-a" not in response.data
    return response.json["result"]


def reports(desk):
    start = desk.clock.time()
    desk.clock.time = lambda: start + 1
    desk.reports()
    desk.clock.time = lambda: start + 2
    desk.hear(struct.pack("<IIIBB2x", 0xffffffff, 102, 6, 0, 255) + b"opaque")


def reorder(desk):
    start = desk.clock.time()
    desk.clock.time = lambda: start + 1
    desk.chat()


def restart(desk):
    desk.service.stop()
    desk.start()


def test_exact_peer_across_newer_reports_and_unknown_hops():
    with offline() as desk:
        first = read(desk)
        pin = first["listener"]
        assert first["detail"] is None
        original = read(desk, RIDGE, pin)["detail"]
        reports(desk)
        before = read(desk, RIDGE, pin)
        assert before["choices"][0]["key"] == UNKNOWN
        assert before["detail"]["position"] == [-1.234, 5.62]
        assert before["detail"]["receiver"] == [19, 29]
        assert before["detail"]["hops"] == 0
        assert read(desk, RELAY, pin)["detail"]["hops"] == 1
        unknown = read(desk, UNKNOWN, pin)["detail"]
        assert unknown["hops"] is None and unknown["position"] is None
        reorder(desk)
        latest = read(desk, RIDGE, pin)
        assert latest["choices"][0]["key"] == RIDGE
        peer = latest["detail"]
        assert peer["key"] == RIDGE and peer["role"] == "CLIENT_MUTE"
        assert peer["first"] == original["first"] and peer["heard"] == 3
        assert peer["reported"] < peer["last"] and peer["bestAt"] == original["first"]
        assert not desk.read()["decoding"]


def test_missing_node_bad_reference_and_stale_document_refused():
    with offline() as desk:
        pin = read(desk)["listener"]
        for key in ("Ridge", "0", "meshcore:0000002a", RIDGE + "\n"):
            assert post(desk, key, pin).status_code in (403, 409)
        assert post(desk, RIDGE).status_code == 403
        missing = post(desk, RELAY, pin)
        assert missing.status_code == 409 and "expired" in missing.json["error"]
        assert post(desk, RIDGE, pin, revision=desk.base["revision"] + 1).status_code == 409
        assert post(desk, RIDGE, pin, registryRevision="old").status_code == 409
        assert post(desk, RIDGE, pin, documentId="other").status_code != 200


def test_selection_expires_outside_latest_reports():
    with offline() as desk:
        pin = read(desk)["listener"]
        assert read(desk, RIDGE, pin)["detail"]["name"] == "Ridge"
        start = desk.clock.time()
        desk.clock.time = lambda: start + 1
        for node in range(100, 600):
            desk.hear(struct.pack("<IIIBB2x", 0xffffffff, node, 1, 0, 255) + b"opaque")
        expired = post(desk, RIDGE, pin)
        assert expired.status_code == 409 and "expired" in expired.json["error"]
        assert "result" not in expired.json
        latest = read(desk)
        assert latest["total"] == 501 and len(latest["choices"]) == 500


def test_meshcore_node_uses_its_full_network_key():
    with offline() as desk:
        desk.announcements()
        report = read(desk)
        node, = (item for item in report["choices"] if item["name"] == "Valley")
        assert node["key"].startswith("meshcore:")
        detail = read(desk, node["key"], report["listener"])["detail"]
        assert detail["role"] == "REPEATER" and detail["key"] == node["key"]


def test_same_radio_restart_and_cancelled_owner_refuse_old_selection():
    with offline() as desk:
        pin = read(desk)["listener"]
        restart(desk)
        assert post(desk, RIDGE, pin).status_code == 409
        current = read(desk)["listener"]
        assert current != pin and read(desk, RIDGE, current)["detail"]["heard"] == 1
        desk.owner.cancel_all()
        assert post(desk, RIDGE, current).status_code == 409


def test_viewer_gets_role_without_either_position():
    with offline() as desk:
        reports(desk)
        desk.headers["X-Forwarded-For"] = "192.0.2.1"
        registry = desk.client.get(COMMANDS, headers=desk.headers).json
        desk.base["registryRevision"] = registry["revision"]
        pin = read(desk)["listener"]
        peer = read(desk, RIDGE, pin)["detail"]
        assert peer["role"] == "CLIENT_MUTE"
        assert "receiver" not in peer and "position" not in peer and "reported" not in peer


def browser():
    with offline() as desk:
        client = desk.client
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            msg = json.loads(line)
            if "step" in msg:
                if msg["step"] == "expire":
                    for _ in range(4):
                        bootstrap(client)
                else:
                    {"reports": reports, "reorder": reorder, "restart": restart}[msg["step"]](desk)
                print(json.dumps(desk.opened), flush=True)
                continue
            headers = {"X-Workspace-Document": msg["document"]}
            if "event" in msg:
                assert msg["event"]["id"] in (COMMAND, "lora.refresh", "lora.peers")
                headers["X-CSRF-Token"] = msg["csrf"]
                response = client.post(INVOKE, json=msg["event"], headers=headers)
            else:
                response = client.get(COMMANDS, headers=headers)
            print(json.dumps(dict(status=response.status_code, json=response.json)), flush=True)


if __name__ == "__main__":
    browser()
