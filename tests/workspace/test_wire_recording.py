import json
import sys
from base64 import b64encode
from contextlib import contextmanager, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import install
from src.core.toolkit.capture_flow import CaptureFlow, block_frames
from src.core.toolkit.packet_session import PacketSession
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_providers import VIEWER
from tests.workspace.test_wire_frames import PAGE as ANALYZE
from tests.workspace.test_wire_frames import classic, offline, request, sections

PAGE = "/work/capture/capture-packets"
SAVE = "capture-packets.saveOffline"
READ = "capture-packets.readSamples"


@contextmanager
def recording(folder):
    with offline() as (client, headers), patch.object(install, "config_dir", return_value=folder):
        boot = bootstrap(client, ANALYZE)[1]
        snapshot = client.get(COMMANDS).json

        def post(data, token=None, *, command=SAVE, extra=None, **changes):
            event = dict(id=command, request=data, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=snapshot["revision"])
            confirm = {"X-Workspace-Confirm": "true", "X-Workspace-Decision": token} if token else {}
            return client.post(INVOKE, json=event | changes, headers=headers | confirm | (extra or {}))

        refs = [post(request(data), command="packets.open").json["result"]["fileRef"]
                for data in (classic(17, 3), sections())]
        boot = bootstrap(client, PAGE)[1]
        snapshot = client.get(COMMANDS).json
        assert boot["openFiles"] == refs
        assert "fixture" not in boot["capabilities"]
        yield client, post, dict(file=refs[0], second="", maxFrames=4, maxBytes=30), refs[1]


@pytest.fixture
def opened(tmp_path):
    with recording(tmp_path) as page:
        yield page


def save(post, data):
    review = post(data)
    assert review.status_code == 428 and "PCAPNG" in review.json["consequences"]
    token = review.json["decision"]
    response = post(data, token)
    assert response.status_code == 200, response.json
    assert post(data, token).status_code == 403
    return response.json["result"]


def test_merged_frames_and_stop_receipts(opened, tmp_path):
    _, post, data, other = opened
    first = save(post, data | {"maxFrames": 1})
    assert first["stopReason"] == "frame_limit" and first["omittedFrames"] == 2
    second = save(post, data | {"second": other, "maxBytes": 6})
    assert second["stopReason"] == "byte_limit" and second["omittedFrames"] == 3
    assert second["sources"][0]["reportedDrops"] is None
    assert second["sources"][1]["reportedDrops"] == "7"
    assert sum(source["limitLoss"] for source in second["sources"]) == 1
    last = save(post, data | {"file": other})
    assert last["stopReason"] == "exhausted" and last["omittedFrames"] == 0
    assert len({r["runId"] for r in (first, second, last)}) == 3
    for result, payloads in [(first, [b"\x01\x00\x11"]), (second, [b"\x01\x00\x11", b"abc"]),
                             (last, [b"abc", b"xyz"])]:
        path = tmp_path / "offline-recordings" / result["fileName"]
        assert sha256(path.read_bytes()).hexdigest() == result["sha256"]
        with path.open("rb") as stream:
            assert [f.captured for f in block_frames(stream)] == payloads
        with PacketSession.from_file(path, tmp_path / result["runId"]) as session:
            assert len(session.frames) == result["frames"] == len(payloads)
        assert result["payloadBytes"] == result["withheldBytes"] == sum(map(len, payloads))


def test_refusal_precedes_engine(opened, tmp_path):
    client, post, data, other = opened
    with patch.object(CaptureFlow, "run", side_effect=AssertionError) as run:
        assert client.post(INVOKE, json={"id": SAVE}).status_code == 403
        assert post(data, extra=VIEWER).status_code == 403
        assert post(data, registryRevision="old").status_code == 409
        for invalid in ({"file": "../x"}, {"second": data["file"]}, {"maxFrames": 0},
                        {"maxBytes": 2**30}, {"file": "a" * 24}):
            assert post(data | invalid).status_code in (400, 403, 409)
        for change in ({"second": other}, {"maxBytes": 20}):
            token = post(data).json["decision"]
            assert post(data | change, token).status_code == 403
        token = post(data).json["decision"]
        assert post(data, token, revision=-1).status_code == 409
        token = post(data).json["decision"]
        with client.session_transaction() as session:
            session["workspace"] = {k: v for k, v in session["workspace"].items()
                                    if v[1] != "packets"}
        assert post(data, token).status_code in (403, 409)
        run.assert_not_called()
    assert not (tmp_path / "offline-recordings").exists()


def test_first_frame_exceeds_limit(opened, tmp_path):
    _, post, data, _ = opened
    result = save(post, data | {"maxBytes": 2})
    assert result["state"] == "empty" and result["fileName"] is None
    assert result["stopReason"] == "byte_limit" and result["omittedFrames"] == 3
    assert result["frames"] == result["payloadBytes"] == 0
    assert result["sources"][0]["limitLoss"] == 1
    assert not (tmp_path / "offline-recordings").exists()


@pytest.mark.parametrize("count, size", [(16, 4), (1, 16 * 1024 * 1024)])
def test_store_limit_preserves_existing_files(opened, tmp_path, count, size):
    _, post, data, _ = opened
    folder = tmp_path / "offline-recordings"
    folder.mkdir()
    content = b"keep" * (size // 4)
    for i in range(count):
        (folder / f"saved-{i}.pcap").write_bytes(content)
    token = post(data).json["decision"]
    response = post(data, token)
    assert response.status_code == 409 and "full" in response.json["error"]
    assert [path.read_bytes() for path in folder.iterdir()] == [content] * count


def test_saved_iq_gaps_and_refusal(opened, tmp_path):
    _, post, _, _ = opened
    meta = {"global": {"core:datatype": "ci8", "core:version": "1.2.6", "core:sample_rate": 8000},
            "captures": [{"core:sample_start": 0}, {"core:sample_start": 1, "core:global_index": 7}],
            "annotations": []}
    data = dict(metadata=b64encode(json.dumps(meta).encode()).decode(), samples="AQIDBA==")
    assert post(data, command=READ, extra=VIEWER).status_code == 403
    assert post(data, command=READ, revision=-1).status_code == 409
    assert post(data | {"samples": "AQ=="}, command=READ).status_code == 400
    result = post(data, command=READ).json["result"]
    assert result["gaps"] == 6 and result["sampleCount"] == 2
    assert result["blocks"] == 2 and result["withheldBytes"] == 4
    assert "AQIDBA" not in json.dumps(result)
    assert not (tmp_path / "offline-recordings").exists()


def serve():
    output = sys.stdout
    with redirect_stdout(StringIO()), TemporaryDirectory() as folder, recording(Path(folder)) as page:
        client, *_ = page
        for line in sys.stdin:
            response = client.open(**json.loads(line))
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), file=output, flush=True)


if __name__ == "__main__":
    serve()
