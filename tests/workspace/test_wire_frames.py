import base64
import json
import struct
import sys
from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch

import pytest

from src.core.toolkit.block_file import BlockFile, Interface, Option, Packet, Section
from src.core.toolkit.capture_flow import block_frames, classic_frames
from src.core.toolkit.packet_index import PacketIndex
from src.core.toolkit.packet_session import PacketSession
from src.ui.web.workspace.handlers import wire_frames
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/packets"


def classic(last, count=1):
    header = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    return header + b"".join(
        struct.pack("<IIII", n, 0, 3, 5) + bytes((1, n, last)) for n in range(count)
    )


def sections():
    return BlockFile([
        Section(blocks=[Interface(1), Packet(b"abc", 4, timestamp_ticks=9,
                                             options=(Option(4, struct.pack("<Q", 7)),))]),
        Section(">", blocks=[Interface(105), Packet(b"xyz", 3, timestamp_ticks=13)]),
    ]).to_bytes()


@contextmanager
def offline(*, target_pool=None):
    with (
        patch("socket.socket.connect", side_effect=AssertionError) as connect,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        factory(target_pool=target_pool) as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)
        connect.assert_not_called()
        port.assert_not_called()
        process.assert_not_called()


def request(data=b"", ref="", row=1, offset=0, final=True, byte=0):
    return dict(data=base64.b64encode(data).decode(), fileRef=ref, row=row, offset=offset,
                final=final, byteOffset=byte, selectionId=1)


@pytest.fixture
def opened():
    with offline() as (client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        snapshot = client.get(COMMANDS).json
        assert "fixture" not in boot["capabilities"]
        for name in ("packets.open", "packets.view"):
            item = next(c for c in snapshot["commands"] if c["id"] == name)
            assert name not in snapshot["disabled"]
            assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"

        def post(data, *, extra=None, **changes):
            event = dict(id="packets.open", registryRevision=snapshot["revision"],
                         documentId=boot["documentId"], revision=boot["revision"], request=data)
            return client.post(INVOKE, json=event | changes, headers=headers | (extra or {}))

        yield client, post


def test_select_and_reopen_real_offsets(opened):
    _, post = opened
    data = classic(170, 21)
    frames = list(classic_frames(BytesIO(data)))
    with patch.object(PacketSession, "from_frames", wraps=PacketSession.from_frames) as build:
        result = post(request(data)).json["result"]
        assert result["readOnly"] and result["total"] == 21
        assert result["capturedHex"] == frames[0].captured.hex()
        assert result["reportedDrops"] is None
        assert len(result["frames"]) == 20
        ref = result["fileRef"]
        assert ref and "/" not in ref and "\\" not in ref
        with patch.object(PacketIndex, "open", wraps=PacketIndex.open) as reopen:
            last = post(request(ref=ref, row=21)).json["result"]
            assert reopen.call_count == 1
            assert last["frames"][0]["offset"] == frames[-1].source_offset
            assert last["capturedHex"] == frames[-1].captured.hex()
            assert dict(post({}, id="packets.view").json["result"], selectionId=1) == last
            assert post(request(ref=ref)).json["result"] == result
        assert build.call_count == 1
    other = post(request(classic(171, 21))).json["result"]
    assert other["capturedHex"] == "0100ab"
    assert other["fileRef"] != ref
    assert post(request(ref=ref, row=21)).json["result"] == last


def test_mixed_sections_loss_and_bad_tails(opened, caplog):
    _, post = opened
    data = sections()
    frames = list(block_frames(BytesIO(data)))
    first = post(request(data)).json["result"]
    assert first["format"] == "PCAPNG" and first["reportedDrops"] == "7"
    assert first["frames"][0]["original"] == 4 and first["frames"][0]["captured"] == 3
    assert first["frames"][1]["section"] == 1
    assert first["frames"][1]["offset"] == frames[1].source_offset
    second = post(request(ref=first["fileRef"], row=2)).json["result"]
    assert second["capturedHex"] == frames[1].captured.hex()
    result = post(request(b"unknown")).json["result"]
    assert "error" in result and "fileRef" not in result
    assert dict(post({}, id="packets.view").json["result"], selectionId=1) == second
    cuts = (
        (data[:-1], frames[1].source_offset),
        (classic(1) + b"\x02", len(classic(1))),
        (classic(1, 2)[:-1], len(classic(1))),
    )
    for cut, offset in cuts:
        caplog.clear()
        result = post(request(cut)).json["result"]
        assert len(result["frames"]) == 1
        reason = f"truncated record at offset {offset}"
        assert reason in caplog.text
        assert reason in result["format"]
        assert "complete frames" in result["format"]
        assert post({}, id="packets.view").json["result"]["format"] == result["format"]


def single_frame(payload):
    return classic(1, 0) + struct.pack("<IIII", 0, 0, len(payload), len(payload)) + payload


def another_document(client):
    _, other, _ = bootstrap(client, PAGE)
    return dict(documentId=other["documentId"],
                registryRevision=client.get(COMMANDS).json["revision"])


def test_chunks_and_byte_window(opened):
    _, post = opened
    payload = bytes(range(256)) * 200
    data = single_frame(payload)
    part = post(request(data[:46080], final=False)).json["result"]
    assert part["received"] == 46080
    changed = dict(request(data[46080:], part["fileRef"], offset=46080), selectionId=2)
    assert post(changed).status_code == 403
    assert post(request(data[46080:], part["fileRef"], offset=3)).status_code == 409
    result = post(request(data[46080:], part["fileRef"], offset=46080)).json["result"]
    assert result["capturedHex"] == payload[:4096].hex()
    assert result["remaining"] == len(payload) - 4096
    end = post(request(ref=result["fileRef"], byte=49152)).json["result"]
    assert end["capturedHex"] == payload[49152:].hex() and end["remaining"] == 0


def test_new_upload_preserves_an_active_transfer_in_another_document(opened):
    client, post = opened
    payload = bytes(range(256)) * 200
    data = single_frame(payload)
    first = request(data[:46080], final=False)
    ref = post(first).json["result"]["fileRef"]
    scope = another_document(client)
    tail = request(data[46080:], ref, offset=46080)
    assert post(tail, **scope).status_code == 403
    for n in range(3):
        assert post(dict(first, selectionId=n), **scope).json["result"]["received"] == 46080
    extra = post(dict(first, selectionId=4), **scope).json["result"]
    finished = post(tail)
    assert finished.status_code == 200
    assert finished.json["result"]["capturedHex"] == payload[:4096].hex()
    assert "full" in extra["error"] and "fileRef" not in extra
    assert post(first, **scope).json["result"]["received"] == 46080
    assert post(tail).status_code == 403


def test_decoding_one_capture_leaves_other_documents_readable():
    index = wire_frames.Captures()
    with patch.object(wire_frames, "Captures", return_value=index), offline() as (client, headers):
        def send(scope, data):
            document = scope["documentId"]
            snapshot = client.get(COMMANDS, headers={"X-Workspace-Document": document}).json
            return client.post(INVOKE, headers=headers, json=dict(
                id="packets.open", revision=scope["revision"], documentId=document,
                registryRevision=snapshot["revision"], request=data))

        for n in (3, 4):
            assert send(bootstrap(client, PAGE)[1], request(classic(n))).status_code == 200
        first = bootstrap(client, PAGE)[1]
        ref = send(first, request(classic(1, 21))).json["result"]["fileRef"]
        second = bootstrap(client, PAGE)[1]
        extra = bootstrap(client, PAGE)[1]
        table = wire_frames.Capture.table
        reads = []

        def during_decode(capture, key):
            if not index.lock.locked() and not reads:
                reads.append(send(first, request(ref=ref, row=21)))
                reads.append(send(extra, request(classic(5))))
            return table(capture, key)

        with patch.object(wire_frames.Capture, "table", during_decode):
            assert send(second, request(classic(2))).status_code == 200
        assert len(reads) == 2
        assert reads[0].json["result"]["selected"] == 21
        assert "full" in reads[1].json["result"]["error"]
        assert not index.building


def test_opening_more_files_elsewhere_preserves_the_current_page(opened):
    client, post = opened
    ref = post(request(classic(170, 21))).json["result"]["fileRef"]
    scope = another_document(client)
    for n in range(5):
        assert post(request(classic(n)), **scope).json["result"]["total"] == 1
    last = post(request(ref=ref, row=21))
    assert last.status_code == 200
    assert last.json["result"]["capturedHex"] == "0114aa"


def test_listing_a_file_neither_renews_it_nor_bypasses_a_closed_opener(opened, monkeypatch):
    client, post = opened
    now = 0
    monkeypatch.setattr("src.ui.web.workspace.handlers.wire_frames.monotonic", lambda: now)
    ref = post(request(classic(170))).json["result"]["fileRef"]
    now = 1799
    assert bootstrap(client)[1]["openFiles"] == [ref]
    now = 1800
    assert bootstrap(client)[1]["openFiles"] == []

    other = post(request(classic(171))).json["result"]["fileRef"]
    assert bootstrap(client)[1]["openFiles"] == [other]
    assert bootstrap(client)[1]["openFiles"] == []
    assert client.get(PAGE + "?file=" + other).status_code == 404


def test_full_viewer_refuses_new_files_until_a_view_is_idle(opened, monkeypatch):
    client, post = opened
    now = 0
    monkeypatch.setattr("src.ui.web.workspace.handlers.wire_frames.monotonic", lambda: now)
    post(request(classic(1)))
    for n in range(3):
        scope = another_document(client)
        assert post(request(classic(n)), **scope).json["result"]["total"] == 1
    extra = another_document(client)
    now = 1799
    active = post({}, id="packets.view", **scope).json["result"]
    assert "full" in post(request(classic(5)), **extra).json["result"]["error"]
    now = 1800
    assert post(request(classic(5)), **extra).json["result"]["capturedHex"] == "010005"
    assert post({}, id="packets.view", **scope).json["result"] == active


def test_only_valid_progress_extends_an_unfinished_upload(opened, monkeypatch):
    _, post = opened
    now = 0
    monkeypatch.setattr("src.ui.web.workspace.handlers.wire_frames.monotonic", lambda: now)
    first = request(bytes(46080), final=False)
    refs = [post(first).json["result"]["fileRef"] for _ in range(4)]
    now = 119
    assert post(dict(first, fileRef=refs[0], offset=46080)).json["result"]["received"] == 92160
    assert post(dict(first, fileRef=refs[1], offset=1)).status_code == 409
    now = 120
    assert post(first).json["result"]["received"] == 46080
    assert post(dict(first, fileRef=refs[1], offset=46080)).status_code == 403
    assert post(dict(first, fileRef=refs[0], offset=92160)).json["result"]["received"] == 138240


def test_temporary_indexes_are_bounded_and_empty_captures_are_explicit(opened):
    _, post = opened
    empty = post(request(classic(0, 0))).json["result"]
    assert empty["total"] == 0 and empty["selected"] is None and not empty["frames"]
    for n in range(4):
        latest = post(request(classic(n))).json["result"]
    assert post(request(ref=empty["fileRef"])).status_code == 403
    assert post(request(ref=latest["fileRef"])).json["result"] == latest
    assert post(request(ref=latest["fileRef"], row=2)).status_code == 409
    assert post(request(ref=latest["fileRef"], byte=3)).status_code == 409
    assert post(request(b"x" * 46081)).status_code == 413
    assert post(dict(request(), data="!")).status_code == 400


def test_large_capture_keeps_paging_without_offering_an_unusable_table(opened):
    client, post = opened
    data = classic(0, 0) + bytes(16 * 10001)
    ref = ""
    for offset in range(0, len(data), 46080):
        final = offset + 46080 >= len(data)
        result = post(request(data[offset:offset + 46080], ref=ref, offset=offset,
                              final=final)).json["result"]
        ref = result["fileRef"]
    assert result["total"] == 10001
    assert "10,000" in result["fieldsUnavailable"]
    assert client.get(f"{PAGE}?file={ref}").status_code == 404
    last = post(request(ref=ref, row=10001)).json["result"]
    assert last["selected"] == 10001 and last["fieldsUnavailable"] == result["fieldsUnavailable"]


def test_frame_limit_never_publishes_a_partial_index(opened):
    _, post = opened
    data = classic(0, 0) + bytes(16 * 32769)
    ref = ""
    for offset in range(0, len(data), 46080):
        chunk = data[offset:offset + 46080]
        final = offset + len(chunk) == len(data)
        result = post(request(chunk, ref, offset=offset, final=final)).json["result"]
        if not final:
            ref = result["fileRef"]
    assert "32,768" in result["error"]
    assert post(request(ref=ref)).status_code == 403


def test_changed_document_refuses_the_previous_selection(opened):
    client, post = opened
    ref = post(request(classic(42))).json["result"]["fileRef"]
    client.application.extensions["cc_field"].device_manager.get_device("USB-B").connected = True
    fresh = client.get(COMMANDS, headers={"X-Workspace-Refresh": "1"}).json
    with patch.object(PacketIndex, "open", side_effect=AssertionError) as reopen:
        assert post(request(ref=ref)).status_code == 409
        assert post(request(ref=ref), revision=fresh["document"]["revision"],
                    registryRevision=fresh["registry"]["revision"]).status_code == 403
        reopen.assert_not_called()


def test_reject_before_engine(opened):
    client, post = opened
    data = request(classic(42))
    ref = post(data).json["result"]["fileRef"]
    with (
        patch.object(PacketSession, "from_frames", side_effect=AssertionError) as build,
        patch.object(PacketIndex, "open", side_effect=AssertionError) as reopen,
        patch("src.ui.web.workspace.handlers.wire_frames.classic_frames",
              side_effect=AssertionError) as parse,
    ):
        assert post(data, revision=99).status_code == 409
        assert post(data, documentId="expired").status_code == 409
        assert post(request(ref=ref), revision=99).status_code == 409
        assert post({}, id="packets.view", revision=99).status_code == 409
        assert post(data, extra={"X-CSRF-Token": "invalid"}).status_code == 403
        remote = {"X-Forwarded-For": "192.0.2.1"}
        assert post(data, extra=remote).status_code == 403
        revision = client.get(COMMANDS, headers=remote).json["revision"]
        denied = post({}, id="packets.view", extra=remote, registryRevision=revision)
        assert denied.status_code == 403
        invalid = post(request(ref="../missing"))
        assert invalid.status_code == 403 and "classification" in invalid.json["error"]
        assert post(dict(data, data="open /path")).status_code == 400
        assert post(dict(data, path="other")).status_code == 409
        assert post(dict(data, row=True)).status_code == 409
        _, boot, _ = bootstrap(client, PAGE)
        assert post(request(ref=ref), documentId=boot["documentId"],
                    registryRevision=client.get(COMMANDS).json["revision"]).status_code == 403
        with client.session_transaction() as session:
            session["user"] = "different"
        assert post(data).status_code == 403
        parse.assert_not_called()
        build.assert_not_called()
        reopen.assert_not_called()


def serve_test_client():
    with offline() as (client, _):
        print(base64.b64encode(sections()).decode(), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            response = client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    serve_test_client()
