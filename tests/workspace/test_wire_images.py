import base64
import hashlib
import json
import struct
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core import kept_files
from src.core.toolkit import backup_diff, image_ranges
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/firmware?pane=files"
INSPECT = "firmware-files.inspect"
LIST = "firmware-files.backups"
COMPARE = "firmware-files.compare"
LEFT = b"abcdefgh"
RIGHT = b"abXXefgh"


def save(folder, index, data, detected=True):
    path = folder / f"sample-{index}.bin"
    path.write_bytes(data)
    path.with_suffix(".bin.meta").write_text(
        f"chip=sample\nport=USB-A\nflash_size={hex(len(data))}\nsize_detected={detected}\n"
        f"sha256={hashlib.sha256(data).hexdigest()}\ntimestamp=2026010{index}_120000\n"
        "label=private description\n", encoding="utf-8")


@contextmanager
def offline(folder):
    save(folder, 1, LEFT)
    save(folder, 2, RIGHT)
    save(folder, 3, b"abcdefg!", False)
    with (
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("serial.Serial.open", side_effect=AssertionError) as serial,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        patch.object(kept_files.Kept, "folder", return_value=str(folder)),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)
        network.assert_not_called()
        serial.assert_not_called()
        process.assert_not_called()


@pytest.fixture
def opened(tmp_path):
    with offline(tmp_path) as (client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        snapshot = client.get(COMMANDS).json
        assert boot["scope"] == "firmware-files" and "fixture" not in boot["capabilities"]
        for key in (INSPECT, LIST, COMPARE):
            item, = [c for c in snapshot["commands"] if c["id"] == key]
            assert key not in snapshot["disabled"]
            assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"

        def post(key, data, extra=None, **changes):
            event = dict(id=key, registryRevision=snapshot["revision"],
                         documentId=boot["documentId"], revision=boot["revision"], request=data)
            return client.post(INVOKE, json=event | changes, headers=headers | (extra or {}))

        yield client, post


def image(data, offset=0, total=None):
    encoded = base64.b64encode(data).decode()
    return {"ref": f"1:{offset}:{total or len(data)}:{encoded}"}


def pair(rows, a=2, b=1, board="alpha"):
    return {"name": "1:" + rows[a]["key"] + ":alpha", "ref": "1:" + rows[b]["key"] + ":" + board}


def test_ranges_and_overlap(opened):
    _, post = opened
    data = b":020010000102EB\n:01002000AA35\n:00000001FF\n"
    parsed = image_ranges.parse_intel_hex(data)
    result = post(INSPECT, image(data)).json["result"]
    assert result["ranges"] == [{"start": r.start, "end": r.end} for r in parsed.ranges]
    assert result["withheldBytes"] == 3 and result["format"] == parsed.kind
    bad = data[:16] + data
    assert "overlaps" in post(INSPECT, image(bad)).json["result"]["error"]


def block(n, count):
    header = struct.pack("<8I", 0x0A324655, 0x9E5D5157, 0, 4 * n, 4, n, count, 0)
    return header + bytes(476) + struct.pack("<I", 0x0AB16F30)


def test_chunk_is_bound_to_document_and_offset(opened):
    client, post = opened
    data = b"".join(block(i, 91) for i in range(91))
    chunk = 46080
    assert post(INSPECT, image(data[:chunk], total=len(data))).json["result"]["received"] == chunk
    tail = image(data[chunk:], chunk, len(data))
    _, other, _ = bootstrap(client, PAGE)
    assert post(INSPECT, tail, documentId=other["documentId"]).status_code == 409
    assert post(INSPECT, image(data[chunk:], 1, len(data))).status_code == 409
    result = post(INSPECT, tail).json["result"]
    assert result["ranges"] == [{"start": 0, "end": 364}]
    assert result["format"] == "uf2"
    assert post(INSPECT, tail).status_code == 409


def test_saved_manifests_use_recorded_digests_and_report_uncertainty(opened, tmp_path):
    _, post = opened
    listing = post(LIST, {})
    assert b".bin" not in listing.data
    rows = listing.json["result"]["backups"]
    assert all(row["label"] == "private description" for row in rows)

    def manifest(data):
        digest = hashlib.sha256(data).hexdigest()
        extent = backup_diff.BackupExtent(0, len(data), digest)
        return backup_diff.BackupManifest("raw", "sample", "alpha", len(data), True,
                                          digest, (extent,))

    expected = backup_diff.compare_backups(manifest(LEFT), LEFT, manifest(RIGHT), RIGHT)
    reply = post(COMPARE, pair(rows))
    assert reply.json["result"]["comparison"] == json.loads(json.dumps(asdict(expected)))
    assert LEFT not in reply.data and RIGHT not in reply.data and b"alpha" not in reply.data
    different = post(COMPARE, pair(rows, board="beta")).json["result"]["comparison"]
    assert different["target_match"] is False and not different["changed"]
    uncertain = post(COMPARE, pair(rows, b=0)).json["result"]["comparison"]
    assert not uncertain["verified"] and "right: flash size was assumed" in uncertain["issues"]
    (tmp_path / "sample-2.bin").write_bytes(b"corrupt!")
    damaged = post(COMPARE, pair(rows)).json["result"]["comparison"]
    assert not damaged["changed"] and "right: image digest mismatch" in damaged["issues"]


def test_fragmented_changes_refuse_instead_of_returning_a_partial_diff(opened, tmp_path):
    _, post = opened
    save(tmp_path, 1, bytes(65538))
    save(tmp_path, 2, b"\x00\x01" * 32769)
    rows = post(LIST, {}).json["result"]["backups"]
    refused = post(COMPARE, pair(rows))
    assert refused.status_code == 413 and "result" not in refused.json
    save(tmp_path, 2, bytes(65535) + b"xyz")
    rows = post(LIST, {}).json["result"]["backups"]
    result = post(COMPARE, pair(rows)).json["result"]
    assert result["comparison"]["changed"] == [{"start": 65535, "end": 65538}]


def test_refusal_precedes_parsing_and_comparison(opened, tmp_path):
    client, post = opened
    rows = post(LIST, {}).json["result"]["backups"]
    with (
        patch.object(image_ranges, "parse_intel_hex", side_effect=AssertionError) as parse,
        patch.object(backup_diff, "compare_backups", side_effect=AssertionError) as compare,
    ):
        for key, data in ((INSPECT, image(b":00000001FF")), (COMPARE, pair(rows))):
            assert post(key, data, revision=99).status_code == 409
            assert post(key, data, extra={"X-CSRF-Token": "wrong"}).status_code == 403
            assert post(key, data, extra={"X-Forwarded-For": "192.0.2.2"}).status_code == 403
            assert post(key, dict(data, ref="../outside")).status_code == 403
        assert post(COMPARE, pair(rows, b=2)).status_code == 409
        save(tmp_path, 2, b"modified")
        assert post(COMPARE, pair(rows)).status_code == 409
        _, other, _ = bootstrap(client, PAGE)
        assert post(COMPARE, pair(rows), documentId=other["documentId"]).status_code == 409
        _, parent, _ = bootstrap(client, PAGE.split("?")[0])
        assert post(LIST, {}, documentId=parent["documentId"]).status_code == 403
        parse.assert_not_called()
        compare.assert_not_called()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, offline(Path(folder)) as (client, _):
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path in (
                PAGE, PAGE.split("?")[0], COMMANDS, INVOKE, "/api/work/describe?page=firmware")
            response = client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
