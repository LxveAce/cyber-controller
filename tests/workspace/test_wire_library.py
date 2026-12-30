import json
import secrets
import sys
import wave
from base64 import b64encode
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import log_files
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.sdr import recordings
from src.core.toolkit import survey_files
from src.core.toolkit.recording_pair import RecordingPair
from src.core.toolkit.squach_log import preview_squach_log
from src.ui.web import logs_api
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/capture/library"
COMMAND = "library.index"
WAV = "listen_20250101-120000_100000000Hz_fm.wav"


def survey(count):
    header = "WigleWifi-1.4,model=Recorder\n" + ",".join(survey_files.WIGLE_14) + "\n"
    rows = [f"02:00:00:00:00:0{i},Example,[OPEN],1700000000,6,-43,0,0,0,0,WIFI\n"
            for i in range(count)]
    rows.insert(1, "short,row\n")
    return (header + "".join(rows)).encode()


@contextmanager
def library(root):
    audio = root / "recordings" / WAV
    audio.parent.mkdir()
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 2, recordings.RATE, 0, "NONE", ""))
        wav.writeframes(bytes(4800))
    audio.with_suffix(".csv").write_text(
        "phone_start_utc,sample_rate_hz,offset_ms,label\n"
        "2025-01-01T12:00:00Z,8000,1,private label\n", encoding="utf-8")
    (root / log_files.NAME).write_bytes(b"private log contents\n")
    store = SessionStore(root)
    saved = store.create("import", "Field notes")
    originals = tuple(store.add_original(saved.id, name, survey(count))
                      for count, name in enumerate(("north.csv", "south.csv"), 1))
    store.save(replace(saved, state="stopped", files=originals, counts={"dropped": 3}))
    unfinished = store.create("live", "password=private-text")
    store.save(replace(unfinished, state="incomplete"))
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("socket.getaddrinfo", side_effect=AssertionError) as dns,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        patch("src.core.install.sdr_dir", return_value=root),
        patch.object(log_files, "folder", return_value=str(root)),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        app.extensions["cc_field"]._services["drive_store"] = store
        app.extensions["cc_field"]._services["survey"] = Front(store, None, "")
        client, headers = sign_in(app)
        yield client, headers, store, saved.id
    for boundary in (network, dns, port, process):
        boundary.assert_not_called()


def command(client, path=PAGE):
    _, boot, _ = bootstrap(client, path)
    snapshot = client.get(COMMANDS).json
    item, = [row for row in snapshot["commands"] if row["id"] == COMMAND]
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert boot["context"] == "grid" and "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request=dict(
                    source="", name="", data="", selection=0))


@pytest.fixture
def opened(tmp_path):
    with library(tmp_path) as state:
        yield state


def test_index_preserves_source_and_reports_losses(opened, tmp_path):
    client, headers, store, key = opened
    event = command(client)
    response = client.post(INVOKE, headers=headers, json=event)
    assert response.status_code == 200
    assert b"private" not in response.data and str(tmp_path).encode() not in response.data
    result = response.json["result"]
    assert result["logs"] == logs_api._picture()
    assert result["logs"]["files"][0]["name"] == log_files.NAME
    assert result["withheld"]["secret"] >= 1
    sessions = {row["id"]: row for row in result["sessions"]}
    assert sessions[key]["counts"] == {"dropped": 3}
    assert {row["state"] for row in sessions.values()} == {"stopped", "incomplete"}
    recording, = result["recordings"]
    audio = tmp_path / "recordings" / WAV
    pair = RecordingPair.load(audio, audio.with_suffix(".csv"),
                              wav_start_utc=datetime.fromtimestamp(recording["time_utc"], UTC))
    assert recording["alignment"] == pair.alignment == "rate_mismatch"
    assert recording["annotations"] == 0 and result["partial"]
    for count, file in enumerate(result["files"], 1):
        data = store.read_file(key, "originals", file["name"])
        assert file["sha256"] == sha256(data).hexdigest()
        event["request"]["source"] = file["ref"]
        result = client.post(INVOKE, headers=headers, json=event).json["result"]
        parsed = survey_files.read_survey_csv(data.decode())
        detail = result["survey"]
        assert detail["accepted"] == len(parsed.rows) == count
        assert detail["rejected"] == [asdict(row) for row in parsed.rejected]
        assert detail["rows"][0] == dict(row_number=3, source="Recorder", gps_status="no_fix")
        assert detail["header_version"] == parsed.header_version
        assert detail["sha256"] == file["sha256"] and detail["session"] == key


def test_fresh_files_are_read_in_memory(opened):
    client, headers, store, key = opened
    event = command(client)
    before = store.load(key)

    def preview(name, data):
        event["request"].update(name=name, data=b64encode(data).decode())
        return client.post(INVOKE, headers=headers, json=event).json["result"]

    csv = (",".join(survey_files.RECORDER_CSV) + "\n"
           "wifi,02:00:00:00:00:01,X,,6,2437,2.4,-50,1700000000,42,-71,,,,,\n")
    assert preview("trip.csv", csv.encode())["survey"]["accepted"] == 1
    obs = survey_files.read_survey_csv(csv).rows[0].observation.to_json()
    obs["source"]["id"] = "device-a"
    data = json.dumps(dict(session={"app_version": "4.2"}, observations=[obs, {}])).encode()
    parsed = preview("trip.json", data)["survey"]
    assert parsed["rows"][0]["source"] == "device-a"
    assert parsed["rejected"] == [{"row_number": 2, "reason": "missing_field"}]
    assert preview("trip.json", b"{")["survey"]["error"]
    assert store.load(key) == before


def test_sd_damaged_tail_does_not_hide_good_records(opened):
    client, headers, _, _ = opened
    event = command(client)
    data = ("WigleWifi-1.6,appRelease=sample,model=ESP32-2432S028R,release=sample,"
            "device=SquachWatch,display=SquachWatch,board=cyd-gps,brand=Sunton,"
            "star=Sol,body=3,subBody=0\n" + ",".join(survey_files.WIGLE_16) + "\n"
            "02:00:00:00:00:01,Test,[ESS],2025-01-01 12:00:01,6,2437,-50,"
            "12.0000000,-42.0000000,10,4,,,WIFI\n" + 'bad,"unfinished\n').encode()
    event["request"].update(name="sd.csv", data=b64encode(data).decode())
    result = client.post(INVOKE, json=event, headers=headers).json["result"]
    assert result["survey"]["sd"] == asdict(preview_squach_log(data))
    assert result["survey"]["accepted"] == 1 and result["partial"]


def test_preview_counts_beyond_the_display_limit(opened):
    client, headers, _, _ = opened
    event = command(client)
    original = survey(1).splitlines(keepends=True)
    data = b"".join(original[:2] + original[2:] * 107)
    event["request"].update(name="trip.csv", data=b64encode(data).decode())
    result = client.post(INVOKE, json=event, headers=headers).json["result"]
    detail = result["survey"]
    assert result["partial"] and detail["accepted"] == detail["rejectedCount"] == 107
    assert detail["acceptedOmitted"] == detail["rejectedOmitted"] == 7
    assert len(detail["rows"]) == len(detail["rejected"]) == 100


def test_only_authorized_sessions_and_unchanged_bytes(opened):
    client, headers, store, key = opened
    event = command(client, PAGE + "?run=" + key)
    result = client.post(INVOKE, json=event, headers=headers).json["result"]
    assert [row["id"] for row in result["sessions"]] == [key]
    (store.session_dir(key) / "originals" / "north.csv").write_bytes(survey(3))
    with patch.object(survey_files, "read_survey_csv", wraps=survey_files.read_survey_csv) as read:
        changed = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert changed["partial"] and changed["survey"]["error"]
        assert "accepted" not in changed["survey"]
        read.assert_not_called()


def test_refused_before_engine(opened):
    client, headers, store, key = opened
    event = command(client)
    with (
        patch.object(survey_files, "read_survey_csv", wraps=survey_files.read_survey_csv) as read,
        patch.object(recordings, "list", wraps=recordings.list) as audio,
        patch.object(logs_api, "_picture", wraps=logs_api._picture) as logs,
    ):
        assert client.post(INVOKE, json=event).status_code == 403
        for source, code in [("../other", 403), ("0" * 64, 404)]:
            bad = event | {"request": event["request"] | {"source": source}}
            assert client.post(INVOKE, json=bad, headers=headers).status_code == code
        remote = headers | {"X-Forwarded-For": "192.0.2.1"}
        assert client.post(INVOKE, json=event, headers=remote).status_code == 403
        stale = event | {"revision": event["revision"] + 1}
        assert client.post(INVOKE, json=stale, headers=headers).status_code == 409
        store.save(replace(store.load(key), name="Changed"))
        assert client.post(INVOKE, json=event, headers=headers).status_code == 409
        read.assert_not_called()
        audio.assert_not_called()
        logs.assert_not_called()


if __name__ == "__main__":
    with (
        TemporaryDirectory() as folder,
        library(Path(folder)) as (client, _, _, _),
        patch.object(survey_files, "read_survey_csv", wraps=survey_files.read_survey_csv) as reads,
    ):
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            if message["method"] == "POST":
                assert path in (INVOKE, "/api/work/query")
                reply = client.post(path, data=message["data"], headers=message["headers"])
            else:
                assert path in (PAGE, COMMANDS, "/api/work/describe?page=library") or path.startswith(
                    "/work/assets/")
                reply = client.get(path, headers=message["headers"])
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True), reads=reads.call_count)),
                  flush=True)
