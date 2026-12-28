import base64
import json
import os
import struct
import sys
import wave
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import install
from src.core.field import files
from src.core.sdr import discovery, recordings
from src.core.sdr.owner import ReceiverOwner
from src.core.toolkit import clip_export
from src.core.toolkit.audio_decode import AudioDecode
from src.core.toolkit.sample_blocks import SampleBlocks
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/capture/listen"
LIST = "listen.recordings"
PLAY = "listen.previewAudio"
SAVE = "listen.exportClip"
META = "local.sigmf-meta"
WAV = "listen_20260602-120000_99500000Hz_wfm.wav"


def generate(folder):
    folder.mkdir()
    metadata = {
        "global": {"core:version": "1.2.6", "core:datatype": "ci16_le",
                   "core:sample_rate": 24000, "core:description": "private description"},
        "captures": [
            {"core:sample_start": 0, "core:frequency": 99500000},
            {"core:sample_start": 6000, "core:global_index": 6120},
        ],
        "annotations": [{"core:sample_start": 4500, "core:label": "private label"}],
    }
    (folder / META).write_text(json.dumps(metadata), encoding="utf-8")
    iq = b"".join(struct.pack("<hh", 500 + i % 101, i % 53) for i in range(12000))
    (folder / "local.sigmf-data").write_bytes(iq)
    with wave.open(str(folder / WAV), "wb") as audio:
        audio.setparams((1, 2, recordings.RATE, 0, "NONE", ""))
        audio.writeframes(iq[:24000])


@contextmanager
def offline(home):
    generate(home / "recordings")
    with (
        patch.object(install, "sdr_dir", return_value=home),
        patch.object(discovery, "list_receivers", return_value=[]),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("socket.getaddrinfo", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_field"]._services["receiver_owner"] = ReceiverOwner()
        client, headers = sign_in(app)
        yield client, headers, app.extensions["cc_field"]


@pytest.fixture
def session(tmp_path):
    with offline(tmp_path) as (client, headers, field):
        _, boot, _ = bootstrap(client, HOME)
        snapshot = client.get(COMMANDS).json
        assert "fixture" not in boot["capabilities"]
        ids = {command["id"] for command in snapshot["commands"]}
        assert {LIST, PLAY, SAVE} <= ids and "listen.wav" not in ids
        assert client.post(INVOKE, json={}).status_code == 403

        def send(command, data=None, decision=None, **changes):
            event = dict(id=command, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=snapshot["revision"], request=data or {})
            review = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"}
            return client.post(INVOKE, json=event | changes,
                               headers=headers | (review if decision else {}))

        yield send, field


def selection(send, kind="SigMF"):
    rows = send(LIST).json["result"]["recordings"]
    row, = [item for item in rows if item["format"] == kind]
    assert row["samples"] == 12000 and row["sampleRate"] == 24000
    return dict(record=row["record"], start=0, end=9000)


def verify_clip(home, result):
    paths = [home / "clips" / name for name in result["files"]]
    assert all(path.is_file() for path in paths)
    if os.name != "nt":
        assert all(path.stat().st_mode & 0o077 == 0 for path in paths)
    start, end = result["start"], result["end"]
    original = home / "recordings"
    if result["format"] == "SigMF":
        meta, data = paths
        clip = SampleBlocks(meta)
        assert clip.sample_count == end - start == result["samples"]
        assert sum(b.gap_before for b in clip) == result["missing"]
        source = (original / "local.sigmf-data").read_bytes()
        assert data.read_bytes() == source[start * 4:end * 4]
    else:
        with wave.open(str(paths[0])) as audio:
            assert audio.getnframes() == end - start == result["samples"]
            source = (original / WAV).read_bytes()
            assert audio.readframes(end) == source[44 + 2 * start:44 + 2 * end]


def test_decoder_preserves_gaps_and_private_export_matches_source(session, tmp_path):
    send, _ = session
    data = selection(send)
    decoder = AudioDecode("am", output_rate=recordings.RATE)
    pcm = []
    for block in SampleBlocks(tmp_path / "recordings" / META):
        pcm.extend(decoder.decode(block))
    pcm.extend(decoder.finish())
    for end in (5000, 9000):
        data["end"] = end
        reply = send(PLAY, data | {"mode": "am"})
        assert reply.status_code == 200 and b"private" not in reply.data
        result = reply.json["result"]
        assert result["frames"] == end
        assert result["missing"] == (120 if end > 6000 else 0)
        assert result["gaps"] == ([{"at": 6000, "missing": 120}] if end > 6000 else [])
        assert base64.b64decode(result["pcm16"]) == struct.pack(
            f"<{end}h", *(round(v * 32767) for v in pcm[:end]))
        review = send(SAVE, data)
        assert review.status_code == 428 and str(end) in review.json["consequences"]
        token = review.json["decision"]
        with patch.object(files, "atomic_write_private", wraps=files.atomic_write_private) as write:
            saved = send(SAVE, data, token)
        assert saved.status_code == 200, saved.json
        assert b"private" not in saved.data
        private = [args[1] for args, _ in write.call_args_list
                   if args[0].parent == tmp_path / "clips"]
        meta, samples = saved.json["result"]["files"]
        assert private == [(tmp_path / "clips" / name).read_bytes() for name in (samples, meta)]
        verify_clip(tmp_path, saved.json["result"])
        assert send(SAVE, data, token).status_code == 403
    assert len(list((tmp_path / "clips").iterdir())) == 4


def test_finished_wav_uses_recording_metadata_and_exact_pcm(session, tmp_path):
    send, _ = session
    data = selection(send, "WAV") | {"start": 25}
    result = send(PLAY, data | {"mode": "pcm"}).json["result"]
    assert result["frames"] == 8975 and result["missing"] is None
    assert result["frequency"] == 99500000 and result["bands"]
    source = (tmp_path / "recordings" / WAV).read_bytes()
    assert base64.b64decode(result["pcm16"]) == source[94:18044]
    decision = send(SAVE, data).json["decision"]
    verify_clip(tmp_path, send(SAVE, data, decision).json["result"])


def test_limits_and_withheld_pairs(session, tmp_path):
    send, _ = session
    folder = tmp_path / "recordings"
    (folder / "incomplete.sigmf-meta").write_bytes(b"{}")
    assert send(LIST).json["result"]["withheld"] == 1
    with wave.open(str(folder / WAV), "wb") as audio:
        audio.setparams((1, 2, recordings.RATE, 0, "NONE", ""))
        audio.writeframes(bytes(2_000_002))
    row, = [r for r in send(LIST).json["result"]["recordings"] if r["format"] == "WAV"]
    data = dict(record=row["record"], start=0, end=1_000_001)
    assert send(SAVE, data).status_code == 400
    assert send(PLAY, data | {"end": 120001, "mode": "pcm"}).status_code == 400
    assert not (tmp_path / "clips").exists()


def test_offset_range_crosses_a_gap_without_padding(session, tmp_path):
    send, _ = session
    data = selection(send) | {"start": 5990, "end": 6010}
    preview = send(PLAY, data | {"mode": "nfm"}).json["result"]
    assert preview["frames"] == 20 and preview["missing"] == 120
    token = send(SAVE, data).json["decision"]
    result = send(SAVE, data, token).json["result"]
    assert result["gaps"] == preview["gaps"]
    verify_clip(tmp_path, result)
    after = send(PLAY, data | {"start": 6000, "mode": "wfm"}).json["result"]
    assert after["frames"] == 10 and after["missing"] == 0


def test_refuse_before_engine_on_stale_denied_or_changed_selection(session, tmp_path):
    send, field = session
    data = selection(send)
    play = data | {"mode": "am"}
    with (
        patch.object(AudioDecode, "decode", side_effect=AssertionError) as decode,
        patch.object(clip_export, "export_clip", side_effect=AssertionError) as export,
    ):
        assert send(SAVE, data, revision=-1).status_code == 409
        assert send(SAVE, data, registryRevision="old").status_code == 409
        assert send(PLAY, play, documentId="closed").status_code == 409
        for change in ({"start": -1}, {"end": 12001}, {"end": 0}, {"record": "../other"}):
            assert send(PLAY, play | change).status_code in (400, 409)
            assert send(SAVE, data | change).status_code in (400, 409)
        assert send(PLAY, play | {"mode": "other"}).status_code == 400
        token = send(SAVE, data).json["decision"]
        assert send(SAVE, data | {"end": 8000}, token).status_code == 403
        token = send(SAVE, data).json["decision"]
        path = tmp_path / "recordings" / "local.sigmf-data"
        before = path.stat()
        path.write_bytes(bytes(before.st_size))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert send(SAVE, data, token).status_code in (403, 409)
        field.local_only = False
        for command, request in ((LIST, {}), (PLAY, play), (SAVE, data)):
            assert send(command, request).status_code == 403
        decode.assert_not_called()
        export.assert_not_called()
    assert not (tmp_path / "clips").exists()


def serve():
    with (
        redirect_stderr(StringIO()),
        TemporaryDirectory() as folder,
        offline(Path(folder)) as (client, _, _),
    ):
        for line in sys.stdin:
            request = json.loads(line)
            path = request["path"]
            assert path in (HOME, INVOKE, COMMANDS, "/api/work/describe?page=listen") or path.startswith("/work/assets/")
            if path == INVOKE:
                command = request["json"]["id"]
                assert command in (LIST, PLAY, SAVE, "listen.discover", "listen.watch")
            response = client.open(**request)
            if path == INVOKE and command == SAVE and response.status_code == 200:
                verify_clip(Path(folder), response.json["result"])
                (Path(folder) / "recordings" / "incomplete.sigmf-meta").touch()
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    serve()
