"""Exercise the desktop recording path with generated receiver blocks."""

import os
import shutil
import struct
import wave
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from src.core.sdr import recordings, runner
from tests.workspace.recording import wait_for_writer
from tests.workspace.test_parity_audio_recording import PCM, approved, desktop, target
from tests.workspace.test_wire_listen_live import acknowledged, start

BEGIN = "listen.logAudio"
END = "listen.finishLoggedAudio"
LIST = "listen.audioGaps"
HZ = 99500000
AM = struct.pack("<hh", 4000, 12000) * 240


def begin(desk, run, hz=HZ, mode="wfm"):
    rows = approved(desk, BEGIN, dict(runId=run, freq_hz=hz) | acknowledged(hz, mode))["logs"]
    row, = (item for item in rows if item["state"] == "Recording")
    assert row["hz"] == hz
    return target(row)


def only(reply):
    assert reply.status_code == 200, reply.json
    row, = reply.json["result"]["logs"]
    return row


def finish(desk, request):
    writer = desk.stream.session.writer
    row = only(desk.send(END, request))
    assert target(row) == request and row["state"] in ("Finishing", "Closed")
    # The log can still fail to save after the WAV is marked closed.
    wait_for_writer(writer)
    return only(desk.send(LIST, {"runId": request["runId"]}))


def samples(root, row):
    path = root / "recordings" / row["name"]
    assert recordings.validate(path)["valid"]
    with wave.open(str(path)) as audio:
        assert audio.getparams()[:4] == (1, 2, 24000, row["saved"])
        return audio.readframes(row["saved"])


def test_squelch_skips_exact_intervals_and_keeps_short_tail(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk, mode="am")
        gate = dict(runId=run, squelch=5)
        decision = desk.send("listen.gate", gate).json["decision"]
        assert desk.send("listen.gate", gate, decision).status_code == 200
        request = begin(desk, run, mode="am")
        desk.stream.feed(AM * 2)
        desk.stream.feed(bytes(960 * 22 + 10))
        desk.stream.feed(AM * 2)
        desk.stream.feed(bytes(960 * 20 + 6))
        row = finish(desk, request)
        assert row["state"] == "Closed"
        assert row["spans"] == [["Squelch", 10080, 11525], ["Squelch", 21605, 22088]]
        assert row["omitted"] == 1928
        assert row["saved"] == 20160
        assert row["queueLoss"] == row["storageLoss"] == 0
        data = samples(tmp_path, row)
        tone = struct.pack("<hh", -8192, 8192) * 240
        assert data[960:1920] == data[21120:22080] == tone
    with desktop(tmp_path) as reopened:
        assert only(reopened.send(LIST, {"runId": ""})) == row


def test_retune_seals_old_frequency_and_interruption_keeps_both_files(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        first = begin(desk, run)
        old_input = desk.stream.feed
        old_input(PCM * 2)
        retune = dict(runId=run, freq_hz=HZ + 1) | acknowledged(HZ + 1, "wfm")
        review = desk.send("listen.retune", retune)
        assert review.status_code == 428
        assert first["record"] in review.json["consequences"]
        assert desk.audio.status(run)["freq_hz"] == HZ
        assert desk.audio.status(run)["recording"]
        tune = f"/api/sdr/listen/{run}/tune"
        same = {"freq_hz": HZ, "acknowledged": True}
        assert desk.client.post(tune, json=same, headers=desk.headers).status_code == 200
        assert desk.audio.status(run)["recording"]
        ready, eof = Event(), Event()

        def next_input(argv, *, on_line, on_bytes, should_cancel):
            desk.stream.feed = on_bytes
            on_bytes(PCM)
            ready.set()
            assert eof.wait(10)
            return runner.EndInfo(0, True, True, "", 0)

        with patch.object(runner, "run_program", next_input):
            try:
                moved = {"freq_hz": HZ + 1, "acknowledged": True}
                writer = desk.stream.session.writer
                reply = desk.client.post(tune, json=moved, headers=desk.headers)
                assert reply.status_code == 200
                wait_for_writer(writer)
                desk.stream.eof.set()
                assert ready.wait(5)
                row = only(desk.send(LIST, {"runId": run}))
                assert target(row) == first and row["state"] == "Closed"
                original = samples(tmp_path, row)
                assert len(original) == 1920 and f"_{HZ}Hz_" in row["name"]
                second = begin(desk, run, HZ + 1)
                assert desk.send(END, first).status_code == 409
                old_input(PCM * 3)
                desk.stream.feed(PCM)
            finally:
                eof.set()
            desk.stream.end()
        latest, previous = desk.send(LIST, {"runId": run}).json["result"]["logs"]
        assert previous == row and samples(tmp_path, previous) == original
        assert target(latest) == second and latest["state"] == "Interrupted"
        assert f"_{HZ + 1}Hz_" in latest["name"]
        assert len(samples(tmp_path, latest)) == 960
    with desktop(tmp_path) as reopened:
        assert reopened.send(LIST, {"runId": run}).json["result"]["logs"] == [latest, row]


def test_storage_failure_keeps_written_samples_and_logs_unwritten_tail(tmp_path):
    real = Path.open
    writes = 0

    def disk(path, mode="r", *args, **kwargs):
        nonlocal writes
        if path.suffix == ".part" and mode == "ab":
            writes += 1
            if writes == 2:
                raise OSError("Disk full")
        return real(path, mode, *args, **kwargs)

    with desktop(tmp_path) as desk, patch.object(Path, "open", disk):
        request = begin(desk, start(desk))
        desk.stream.feed(PCM * 2)
        desk.stream.end()
        row = only(desk.send(LIST, {"runId": request["runId"]}))
        assert row["state"] == "Storage stopped" and row["storageLoss"] == 480
        assert row["dropped"] == 0 and len(samples(tmp_path, row)) == 960
    with desktop(tmp_path) as reopened:
        assert only(reopened.send(LIST, {"runId": ""})) == row


def test_full_queue_does_not_block_receiver_or_count_drops_as_storage_loss(tmp_path):
    real = Path.open
    blocked, release = Event(), Event()

    def disk(path, mode="r", *args, **kwargs):
        if path.suffix == ".part" and mode == "ab":
            blocked.set()
            assert release.wait(10)
        return real(path, mode, *args, **kwargs)

    with desktop(tmp_path, held=True) as desk, patch.object(Path, "open", disk):
        run = start(desk)
        request = begin(desk, run)
        try:
            desk.stream.feed(PCM)
            assert blocked.wait(5)
            desk.stream.feed(PCM * 67)
            live = only(desk.send(LIST, {"runId": run}))
            assert live["dropped"] == 3 and live["queueLoss"] == 1440
            writer = desk.stream.session.writer
            assert only(desk.send(END, request))["state"] == "Finishing"
            desk.stream.feed(PCM)
        finally:
            release.set()
        wait_for_writer(writer)
        row = only(desk.send(LIST, {"runId": run}))
        assert row["state"] == "Queue overflow" and row["storageLoss"] == 0
        assert row["spans"][0] == ["Queue", 31200, 31680]
        assert len(samples(tmp_path, row)) == 65 * 960


def test_unwritable_log_reports_loss_without_discarding_wav(tmp_path):
    replace = os.replace

    def full(source, destination):
        if Path(destination).suffix == ".gaps":
            raise OSError("Disk full")
        return replace(source, destination)

    with desktop(tmp_path) as desk, patch.object(os, "replace", full):
        request = begin(desk, start(desk))
        desk.stream.feed(PCM)
        row = finish(desk, request)
        assert row["logUnsaved"] and row["storageLoss"] == 0
        assert len(samples(tmp_path, row)) == 960
        assert only(desk.send(LIST, {"runId": ""})) == row
    with desktop(tmp_path) as reopened:
        assert recordings.list()[0]["name"] == row["name"]
        assert reopened.send(LIST, {"runId": ""}).json["result"]["logs"] == []


def test_review_refusal_low_space_and_stale_stop_have_no_side_effects(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        data = dict(runId=run, freq_hz=HZ) | acknowledged(HZ, "wfm")
        review = desk.send(BEGIN, data)
        assert review.status_code == 428
        assert desk.send(BEGIN, data | {"freq_hz": HZ + 1}, review.json["decision"]).status_code == 409
        assert desk.send(LIST, {"runId": "unknown"}).status_code == 409
        decision = desk.send(BEGIN, data).json["decision"]
        with patch.object(shutil, "disk_usage", return_value=SimpleNamespace(free=1000)):
            refusal = desk.send(BEGIN, data, decision)
        assert refusal.status_code == 409 and "32 MiB" in refusal.json["error"]
        assert not desk.audio.status(run)["recording"]
        assert not (tmp_path / "recordings").exists()
        assert not (tmp_path / "recording-history").exists()
        request = begin(desk, run)
        assert desk.send(END, request | {"record": "0" * 32}).status_code == 409
        assert desk.audio.status(run)["recording"]
        assert only(desk.send(END, request))["state"] == "No audible audio"
        assert recordings.list() == []
        desk.field.local_only = False
        assert desk.send(LIST, {"runId": run}).status_code == 403
