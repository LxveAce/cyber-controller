"""Page decoded capture fields and inspect a frame's bytes through the real workspace."""

import base64
import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from src.ui.web.workspace.handlers import wire_fields
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_providers import capture, query, udp
from tests.workspace.test_wire_frames import PAGE, offline

FIELDS = "packets.fields"
VIEWER = {"X-Forwarded-For": "192.0.2.1"}
SHORT = b"\x01\x02\x03"


@contextmanager
def opened(*frames):
    """Open a synthetic capture in Packets, then its decoded fields at their own address."""
    with offline() as (client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        revision = client.get(COMMANDS).json["revision"]
        raw = capture(*frames)
        ref = ""
        for offset in range(0, len(raw), 46080):
            chunk = raw[offset:offset + 46080]
            data = dict(data=base64.b64encode(chunk).decode(), fileRef=ref, row=1, offset=offset,
                        final=offset + len(chunk) == len(raw), byteOffset=0, selectionId=1)
            result = client.post(INVOKE, headers=headers, json=dict(
                id="packets.open", registryRevision=revision, documentId=boot["documentId"],
                revision=boot["revision"], request=data)).json["result"]
            ref = result["fileRef"]
        assert not result["fieldsUnavailable"]
        path = f"{PAGE}?file={ref}"
        _, document, _ = bootstrap(client, path)
        snapshot = client.get(COMMANDS).json
        assert FIELDS not in snapshot["disabled"] and "fixture" not in document["capabilities"]
        engine = patch.object(wire_fields, "evaluate", wraps=wire_fields.evaluate)
        decoder = patch.object(wire_fields, "decoded", wraps=wire_fields.decoded)
        with engine as evaluate, decoder as decode:
            desk = SimpleNamespace(client=client, headers=headers, ref=ref, path=path,
                                   document=document, snapshot=snapshot, opener=boot,
                                   evaluate=evaluate, decode=decode)

            def post(request=None, *, extra=None, **changes):
                event = dict(id=FIELDS, registryRevision=snapshot["revision"],
                             documentId=document["documentId"], revision=document["revision"],
                             request=dict(dict(expression="", cursor="", frame=0), **(request or {})))
                return client.post(INVOKE, json=event | changes, headers=headers | (extra or {}))

            desk.post = post
            yield desk


def frames(desk, reply):
    return [row["frame.number"] for row in reply.json["result"]["query"]["page"]]


def test_display_filter_pages_decoded_fields_through_the_shared_query():
    many = [udp(f"10.0.{n // 250}.{n % 250 + 1}", "10.9.9.9", 53 if n % 2 else 123)
            for n in range(503)]
    with opened(*many) as desk:
        first = desk.post().json["result"]
        assert first["readOnly"] and first["fileRef"] == desk.ref
        query = first["query"]
        assert query["valid"] and query["total"] == query["matched"] == 503
        assert len(query["page"]) == 500 and query["page"][0]["ipv4.src"] == ["10.0.0.1"]
        rest = desk.post({"cursor": query["nextCursor"]}).json["result"]["query"]
        assert [r["frame.number"] for r in rest["page"]] == [501, 502, 503]
        assert rest["nextCursor"] is None

        dns = desk.post({"expression": "udp.dst_port == 53"})
        ntp = desk.post({"expression": "udp.dst_port == 123"})
        assert frames(desk, dns)[:3] == [2, 4, 6] and frames(desk, ntp)[:3] == [1, 3, 5]
        assert dns.json["result"]["query"]["matched"] == 251
        assert desk.evaluate.call_count == 4

        shared = desk.client.post(INVOKE, headers=desk.headers, json=dict(
            id="context.filter", registryRevision=desk.snapshot["revision"],
            documentId=desk.document["documentId"], revision=desk.document["revision"],
            request={"expression": ""})).json["result"]
        follow = desk.post({"cursor": shared["nextCursor"]})
        assert frames(desk, follow) == [501, 502, 503]
        moved = {"cursor": shared["nextCursor"], "expression": "udp.dst_port == 53"}
        assert desk.post(moved).status_code == 409

        invalid = desk.post({"expression": "udp.dst_port =="}).json["result"]["query"]
        assert not invalid["valid"] and invalid["page"] == []
        assert invalid["diagnostic"]["start"] == invalid["diagnostic"]["end"] == 15


def test_over_budget_filter_explains_how_to_keep_reading_the_capture():
    with opened(*([udp("10.0.0.10", "10.0.0.2", 53)] * 7900)) as desk:
        assert desk.post().json["result"]["query"]["matched"] == 7900
        expression = "udp.dst_port == 53"
        grid = query(desk.client, desk.headers, desk.document, expression=expression)
        fields = desk.post({"expression": expression})
        shared = desk.client.post(INVOKE, headers=desk.headers, json=dict(
            id="context.filter", registryRevision=desk.snapshot["revision"],
            documentId=desk.document["documentId"], revision=desk.document["revision"],
            request={"expression": expression}))
        assert (grid.status_code, fields.status_code, shared.status_code) == (200, 200, 200)
        for reply in (grid.json, fields.json["result"]["query"], shared.json["result"]):
            assert not reply["valid"] and not reply["page"] and reply["matched"] is None
            assert "filter exceeds the limit" in reply["diagnostic"]["message"]
            assert "clear" in reply["diagnostic"]["message"]
        assert desk.post().json["result"]["query"]["matched"] == 7900
        assert desk.post({"frame": 7900}).json["result"]["frame"] == 7900


def test_frame_fields_carry_the_byte_ranges_of_their_values():
    with opened(udp("10.0.0.1", "10.0.0.2", 53), SHORT, udp("10.0.0.3", "10.0.0.2", 123)) as desk:
        result = desk.post({"frame": 1}).json["result"]
        data = bytes.fromhex(result["bytesHex"])
        assert result["captured"] == result["original"] == len(data) and not result["bytesWithheld"]
        assert "query" not in result and desk.evaluate.call_count == 0
        labels = {tuple(p["path"]): p for p in result["paths"]}
        spans = {tuple(s["path"]): (s["start"], s["end"]) for s in result["byteSpans"]}
        source = next(path for path, item in labels.items() if item["label"] == "ipv4.src")
        assert labels[source]["value"] == "10.0.0.1" and labels[source]["type"] == "string"
        start, end = spans[source]
        assert data[start:end] == bytes((10, 0, 0, 1))
        assert [labels[(0,)]["label"], labels[source[:-1]]["label"]] == ["eth", "ipv4"]
        port = next(path for path, item in labels.items() if item["label"] == "udp.dst_port")
        assert labels[port]["value"] == 53 and data[slice(*spans[port])] == b"\x00\x35"

        short = desk.post({"frame": 2}).json["result"]
        assert short["paths"] == [dict(path=[0], label="Undecoded data", type="bytes",
                                       value="undecoded", expanded=False)]
        assert short["byteSpans"] == [dict(path=[0], start=0, end=3)]
        other = desk.post({"frame": 3}).json["result"]
        assert other["bytesHex"] != result["bytesHex"] and desk.decode.call_count == 3


def test_stale_denied_and_malformed_requests_never_reach_the_engine():
    with opened(udp("10.0.0.1", "10.0.0.2", 53)) as desk:
        assert desk.post(revision=desk.document["revision"] + 1).status_code == 409
        assert desk.post(documentId="expired").status_code == 409
        assert desk.post({"frame": 2}).status_code == 409
        assert desk.post({"cursor": "../other"}).status_code == 403
        assert desk.post(dict(path="other")).status_code == 409
        assert desk.post(extra={"X-CSRF-Token": "invalid"}).status_code == 403
        viewer = desk.client.get(COMMANDS, headers=VIEWER)
        assert viewer.status_code == 403
        assert desk.post(extra=VIEWER).status_code == 403
        assert desk.post(documentId=desk.opener["documentId"]).status_code in (403, 409)
        desk.client.application.extensions["cc_field"].device_manager.get_device(
            "USB-B").connected = True
        assert desk.post().status_code == 403
        assert desk.client.get(desk.path).status_code == 404
        desk.evaluate.assert_not_called()
        desk.decode.assert_not_called()


def browser(desk, message):
    if message.get("retire"):
        desk.client.application.extensions["cc_field"].device_manager.get_device(
            "USB-B").connected = True
    if "path" not in message:
        return dict(path=desk.path, calls=desk.evaluate.call_count + desk.decode.call_count)
    path = message["path"]
    assert path in (desk.path, desk.path + "&pane=protocols", COMMANDS, INVOKE,
                    "/api/work/query") or path.startswith(
        "/work/assets/")
    headers = message["headers"]
    if path in (INVOKE, "/api/work/query"):
        response = desk.client.post(path, data=message["body"], headers=headers)
    else:
        response = desk.client.get(path, headers=headers)
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    headers={k: v for k, v in response.headers if k.startswith("X-Workspace-")},
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    sample = [udp("10.0.0.1", "10.0.0.2", 53), udp("10.0.0.3", "10.0.0.2", 123), SHORT]
    if "large" in sys.argv:
        sample = [b"X" * 5000] + [SHORT] * 502
    with opened(*sample) as desk:
        for line in sys.stdin:
            print(json.dumps(browser(desk, json.loads(line))), flush=True)
