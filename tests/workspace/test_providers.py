"""Route capture views and Remote documents through the production document resolver."""

import base64
import ipaddress
import struct
from time import monotonic
from unittest.mock import patch

import pytest

from src.ui.web.workspace.kit import providers
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_frames import PAGE, offline

QUERY = "/api/work/query"
REMOTE = "/work/devices/remote"
VIEWER = {"X-Forwarded-For": "192.0.2.1"}


def udp(src, dst, port, payload=b"x"):
    datagram = struct.pack("!HHHH", 40000, port, 8 + len(payload), 0) + payload
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(datagram), 1, 0, 64, 17, 0,
                         ipaddress.ip_address(src).packed, ipaddress.ip_address(dst).packed)
    return bytes(6) + bytes.fromhex("020000000001") + b"\x08\x00" + header + datagram


def capture(*frames):
    header = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    return header + b"".join(struct.pack("<IIII", n, 0, len(f), len(f)) + f
                             for n, f in enumerate(frames))


FRAMES = (udp("10.0.0.1", "10.0.0.2", 53), udp("10.0.0.3", "10.0.0.2", 123), b"\x01\x02\x03")


@pytest.fixture
def desk():
    with offline() as (client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        revision = client.get(COMMANDS).json["revision"]
        data = dict(data=base64.b64encode(capture(*FRAMES)).decode(), fileRef="", row=1,
                    offset=0, final=True, byteOffset=0, selectionId=1)
        opened = client.post(INVOKE, headers=headers, json=dict(
            id="packets.open", registryRevision=revision, documentId=boot["documentId"],
            revision=boot["revision"], request=data)).json["result"]
        yield client, headers, opened["fileRef"]


def query(client, headers, document, **changes):
    body = dict(tableRef=document["documentId"], schemaVersion=1, expression="", sort=[],
                cursor=None, limit=2, revision=document["revision"])
    return client.post(QUERY, headers=headers, json=body | changes)


def test_capture_view_opens_as_a_read_only_table_of_typed_fields(desk):
    client, headers, ref = desk
    _, document, _ = bootstrap(client, f"{PAGE}?file={ref}")
    assert document["readOnly"] and document["hasTable"] and document["context"] == "grid"
    columns = {column["id"]: column for column in document["columns"]}
    assert document["rowKey"] == "frame.number" and columns["frame.number"]["type"] == "number"
    assert columns["ipv4.src"]["type"] == "string" and columns["ipv4.src"]["cardinality"] == "many"
    assert columns["udp.dst_port"]["type"] == "number" and columns["ipv4.df"]["type"] == "boolean"

    first = query(client, headers, document).json
    assert first["valid"] and first["total"] == 3 and first["matched"] == 3
    assert [row["frame.number"] for row in first["page"]] == [1, 2]
    assert first["page"][0]["frame.protocols"] == "eth:ipv4:udp"
    assert first["page"][0]["ipv4.src"] == ["10.0.0.1"]
    rest = query(client, headers, document, cursor=first["nextCursor"]).json
    assert [row["frame.number"] for row in rest["page"]] == [3] and rest["nextCursor"] is None
    assert rest["page"][0]["frame.protocols"] == "" and "ipv4.src" not in rest["page"][0]
    assert rest["page"][0]["frame.cap_len"] == 3 and rest["page"][0]["frame.time"] == "2"

    snapshot = client.get(COMMANDS).json
    assert "context.filter" not in snapshot["disabled"]

    def filtered(expression):
        return client.post(INVOKE, headers=headers, json=dict(
            id="context.filter", registryRevision=snapshot["revision"],
            documentId=document["documentId"], revision=document["revision"],
            request={"expression": expression})).json["result"]

    assert [r["frame.number"] for r in filtered('ipv4.src == "10.0.0.3"')["page"]] == [2]
    assert [r["frame.number"] for r in filtered("udp.dst_port == 53")["page"]] == [1]
    invalid = filtered("udp.dst_port ==")
    assert not invalid["valid"] and invalid["diagnostic"]["start"] == 15
    assert query(client, headers, document, cursor=first["nextCursor"],
                 expression="udp.dst_port == 53").status_code == 409


def test_seek_uses_the_current_filtered_order_and_checks_access(desk):
    client, headers, ref = desk
    _, document, _ = bootstrap(client, f"{PAGE}?file={ref}")
    seek = dict(cursor="seek:1", expression="exists(udp.dst_port)",
                sort=[dict(field="frame.number", direction="desc")])
    response = query(client, headers, document, **seek)
    assert response.status_code == 200
    assert response.headers["X-Workspace-Offset"] == "1"
    assert [row["frame.number"] for row in response.json["page"]] == [1]
    assert query(client, headers, document, **seek, revision=0).status_code == 409
    assert query(client, headers | VIEWER, document, **seek).status_code == 403
    for cursor in ("seek:-1", "seek:0", "seek:10000"):
        assert query(client, headers, document, **(seek | {"cursor": cursor})).status_code == 409


def test_seek_past_matching_rows_gives_the_grid_a_count_to_clamp_to(desk):
    client, headers, ref = desk
    _, document, _ = bootstrap(client, f"{PAGE}?file={ref}")
    for offset in (2, 128):
        response = query(client, headers, document, cursor=f"seek:{offset}",
                         expression="exists(udp.dst_port)")
        assert response.status_code == 200
        assert response.headers["X-Workspace-Offset"] == str(offset)
        assert response.json["matched"] == 2 and response.json["total"] == 3
        assert response.json["page"] == [] and response.json["nextCursor"] is None


def test_capture_view_needs_the_operator_its_document_and_the_same_devices(desk):
    client, headers, ref = desk
    path = f"{PAGE}?file={ref}"
    _, document, _ = bootstrap(client, path)
    protocols = path + "&pane=protocols"
    _, pane, _ = bootstrap(client, protocols)
    assert pane["scope"] == "protocols" and pane["hasTable"]
    assert client.get(protocols, headers=VIEWER).status_code == 404
    for denied in ("A" * 24, ref + "&pane=statistics", ref + "&device=" + "B" * 8,
                   ref + "&pane=protocols&device=" + "B" * 8):
        assert client.get(f"{PAGE}?file={denied}").status_code == 404
    assert client.get(path, headers=VIEWER).status_code == 404
    assert query(client, headers | VIEWER, document).status_code == 403
    with client.session_transaction() as session:
        user, session["user"] = session["user"], "someone else"
    assert query(client, headers, document).status_code == 403
    with client.session_transaction() as session:
        session["user"] = user
    assert query(client, headers, document).status_code == 200
    with client.session_transaction() as session:
        opener = next(key for key, (_, page, refs, *_) in session["workspace"].items()
                      if page == "packets" and not refs)
        session["workspace"] = {key: value for key, value in session["workspace"].items()
                                if key != opener}
    assert query(client, headers, document).status_code == 403
    assert client.get(path).status_code == 404
    assert client.get(protocols).status_code == 404


def test_refused_reopen_does_not_extend_capture_lifetime(desk):
    client, _, ref = desk
    path = f"{PAGE}?file={ref}"
    device = client.application.extensions["cc_field"].device_manager.get_device("USB-B")
    with patch("src.ui.web.workspace.handlers.wire_frames.monotonic") as clock:
        start = monotonic()
        clock.return_value = start
        assert client.get(path).status_code == 200
        clock.return_value = start + 1700
        device.connected = True
        assert client.get(path).status_code == 404
        device.connected = False
        clock.return_value = start + 1900
        assert client.get(path).status_code == 404


def test_device_change_retires_capture_views(desk):
    client, headers, ref = desk
    _, document, _ = bootstrap(client, f"{PAGE}?file={ref}")
    client.application.extensions["cc_field"].device_manager.get_device("USB-B").connected = True
    assert query(client, headers, document).status_code == 403
    assert client.get(f"{PAGE}?file={ref}").status_code == 404


def test_remote_routes_each_role_without_escalation(desk):
    client, headers, _ = desk
    field = client.application.extensions["cc_field"]
    documents = providers.FieldDocuments(field)
    usb_a = documents.resolve_port("USB-A")
    operator = bootstrap(client, REMOTE)[1]
    viewer = bootstrap(client, REMOTE, headers=VIEWER)[1]
    assert (operator["role"], viewer["role"]) == ("operator", "viewer")
    assert operator["context"] == viewer["context"] == "document"
    assert bootstrap(client, f"{REMOTE}?device={usb_a}")[1]["role"] == "operator"
    for refs in ("device=" + "C" * 64, "pane=terminal", f"device={usb_a}&file={'A' * 24}"):
        assert client.get(f"{REMOTE}?{refs}").status_code == 404
    with patch.object(providers.FieldDocuments, "role", return_value="guest"):
        assert client.get(REMOTE).status_code == 404
    assert client.get("/remote").status_code == 200
    assert client.application.test_client().get("/remote").status_code == 401
    assert client.get("/device/USB-A").status_code == 200
    assert b"workspace-config" not in client.get("/device/USB-A").data
