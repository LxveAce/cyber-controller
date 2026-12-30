"""Force the disk and receiver to finish in both orders."""

import time
import wave
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from threading import Event
from unittest.mock import Mock, patch

import pytest

from src.core.field import files
from src.core.sdr import audio, calibration, recordings, runner
from tests.workspace import test_audio_files as gaps
from tests.workspace import test_parity_audio_recording as takes
from tests.workspace.recording import save_wait, wait_for_writer
from tests.workspace.test_parity_audio_recording import PCM, approved, desktop
from tests.workspace.test_wire_listen_live import RTL, acknowledged, start

HZ = gaps.HZ
NEW = HZ + 100000
TUNE = "listen.retune"
LIMIT = "Recording reached its 64 MiB limit and ended."


def tuning(run, hz=NEW):
    return dict(runId=run, freq_hz=hz) | acknowledged(hz, "wfm")


def record(desk, kind):
    run = start(desk)
    if kind == "logged":
        gaps.begin(desk, run)
    elif kind == "session":
        approved(desk, takes.BEGIN, tuning(run, HZ))
    else:
        desk.audio.record(run, True)
    desk.stream.feed(PCM)
    return run, desk.stream.session.writer


@contextmanager
def hold(step):
    name = {"append": "append_bytes", "promote": "promote"}.get(step, "atomic_write_private")
    original = getattr(files, name)
    entered, release = Event(), Event()

    def delayed(path, *args, **kwargs):
        if name != "atomic_write_private" or path.suffix == step:
            entered.set()
            assert release.wait(30)
        return original(path, *args, **kwargs)

    with save_wait(held=True), patch.object(files, name, delayed):
        try:
            yield entered, release
        finally:
            release.set()


STEPS = [(kind, step) for kind in ("plain", "session", "logged")
         for step in ("append", "promote", ".json", ".gaps")
         if not (step == ".json" and kind == "plain" or step == ".gaps" and kind != "logged")]


@pytest.mark.parametrize("kind,step", STEPS)
def test_timeout_keeps_stream_until_explicit_retry(tmp_path, kind, step):
    with desktop(tmp_path) as desk, hold(step) as (entered, release):
        run, writer = record(desk, kind)
        session = desk.stream.session
        original = session.stream
        outcome = desk.audio.tune(run, NEW)
        assert entered.wait(5)
        assert session.stream is original
        assert not writer.done.is_set()
        assert outcome.state == "finishing" and outcome.freq_hz == HZ
        assert desk.owner.owner_of(RTL.id) == run
        assert desk.audio.active_recordings() == ((run, None),)
        assert desk.audio.status(run)["finishing"]
        assert desk.send(TUNE, tuning(run)).status_code == 409
        assert desk.send(takes.REMOVE, dict(runId=run, record=writer.record)).status_code == 409
        with pytest.raises(ValueError):
            desk.audio.record(run, True)
        desk.stream.feed(PCM)
        end = original.end
        if step == "append":
            assert desk.send(takes.LIST, {"runId": run}).json["result"]["unfinished"] == []
        release.set()
        wait_for_writer(writer)
        assert session.stream is original
        assert desk.audio.status(run)["file"]["record"] == writer.record
        result = approved(desk, TUNE, tuning(run))
        assert result["tuned"] and result["freq_hz"] == NEW
        assert not session.writer and not desk.audio.status(run)["audioReady"]
        desk.stream.feed(PCM)
        assert desk.audio.pcm(run, 0, 1024)[:2] == (b"", end)
        assert end % 2 == 0
        session.receive(session.stream, PCM)
        assert desk.audio.pcm(run, end, 1024)[1] == end + len(PCM)
        row, = recordings.list()
        assert row["freq_hz"] == HZ
        with wave.open(str(tmp_path / "recordings" / row["name"])) as wav:
            assert wav.readframes(10000) == b"\x12\x00\xee\xff" * (480 if kind == "session" else 240)


@pytest.mark.parametrize("kind,step", [("session", ".json"), ("logged", ".gaps")])
def test_done_means_metadata_published(tmp_path, kind, step):
    with desktop(tmp_path) as desk, hold(step) as (entered, release):
        run, writer = record(desk, kind)
        desk.audio.record(run, False)
        assert entered.wait(5)
        assert not writer.done.is_set()
        assert desk.send(takes.REMOVE, dict(runId=run, record=writer.record)).status_code == 409
        release.set()
        wait_for_writer(writer)
        assert writer.result.receipt and writer.result.log_saved is not False


@pytest.mark.parametrize("kind", ["plain", "session", "logged"])
def test_limit_is_visible_and_keeps_receiving(tmp_path, kind):
    with desktop(tmp_path) as desk, patch.object(recordings, "_LIMIT", 3 * len(PCM)):
        run, writer = record(desk, kind)
        desk.stream.feed(PCM * 3)
        wait_for_writer(writer)
        status = desk.audio.status(run)
        assert LIMIT in status["warning"]
        assert status["progress"] == "Receiving." and not status["recording"]
        assert status["file"]["state"] == "partial" and LIMIT in status["file"]["says"]
        assert writer.result.frames == 1440 and desk.owner.owner_of(RTL.id) == run


@pytest.mark.parametrize("action", ["record", "tune"])
def test_late_legacy_command_protects_new_take(tmp_path, action):
    with desktop(tmp_path) as desk:
        run, old = record(desk, "session")
        desk.audio.record(run, False)
        wait_for_writer(old)
        desk.stream.feed(PCM)
        desk.audio.record(run, True)
        current = desk.stream.session.writer
        desk.stream.feed(PCM)
        url = f"/api/sdr/listen/{run}/{action}"
        body = dict(on=False) if action == "record" else dict(freq_hz=NEW, acknowledged=True)
        for stale in (old.record, None):
            reply = desk.client.post(url, headers=desk.headers, json=dict(body, record=stale))
            assert reply.status_code == 409, reply.json
            assert "recording" in reply.json["message"].lower()
            assert not current.closing and desk.audio.status(run)["freq_hz"] == HZ
        reply = desk.client.post(url, headers=desk.headers, json=dict(body, record=current.record))
        assert reply.status_code == 200, reply.json
        wait_for_writer(current)
        assert current.result.frames == 480


def test_legacy_stop_still_waits_for_file_completion(tmp_path):
    with desktop(tmp_path) as desk, hold("promote") as (entered, release):
        run, writer = record(desk, "session")
        desk.stream.session.claim.cancel.set()
        desk.stream.eof.set()
        assert entered.wait(5)
        with patch("src.core.sdr.audio._STOP_WAIT", 0):
            assert not desk.audio.stop(run)
            assert not desk.audio.status(run)["released"]
        assert desk.audio.request_stop(run)
        assert not writer.done.is_set()
        release.set()
        assert desk.audio.stop(run)
        assert desk.audio.status(run)["released"]


def test_disconnect_during_gap_save_protects_the_wav(tmp_path):
    with desktop(tmp_path) as desk, hold(".gaps") as (entered, release):
        run, writer = record(desk, "logged")
        request = dict(runId=run, record=writer.record)
        writer.request_close()
        assert entered.wait(5)
        assert desk.send(takes.LIST, {"runId": run}).json["result"]["rows"][0]["state"] == "finishing"
        assert gaps.only(desk.send(gaps.LIST, {"runId": run}))["state"] == "Finishing"
        assert not recordings.list()
        assert desk.send(takes.REMOVE, request).status_code == 409
        desk.stream.session.stream.failure = "Receiver unavailable."
        desk.stream.session.claim.cancel.set()
        release.set()
        wait_for_writer(writer)
        assert writer.result.state == "partial" and writer.result.frames == 480
    with desktop(tmp_path) as reopened:
        assert reopened.send(takes.REMOVE, request).status_code == 409
        row, = reopened.send(takes.LIST, {"runId": run}).json["result"]["rows"]
        assert row["state"] == "partial"
        assert gaps.only(reopened.send(gaps.LIST, {"runId": run}))["state"] == "Interrupted"


def test_old_callback_cannot_enter_the_next_recording(tmp_path):
    with desktop(tmp_path) as desk:
        run, first = record(desk, "logged")
        session = desk.stream.session
        old = session.stream
        assert desk.audio.tune(run, NEW).state == "tuned"
        session.receive(session.stream, PCM)
        desk.audio.record(run, True)
        second = session.writer
        session.receive(old, PCM)
        session.receive(session.stream, PCM)
        session.finish_recording(timeout=5)
        assert second.result.frames == 480 and second.result.hz == NEW
        assert first.result.frames == 480 and first.result.hz == HZ


def test_stop_keeps_status_live_and_releases_before_disk(tmp_path):
    with desktop(tmp_path) as desk, ThreadPoolExecutor(4) as pool, hold("promote") as barrier:
        entered, release = barrier
        run, writer = record(desk, "session")
        desk.stream.session.claim.cancel.set()
        desk.stream.eof.set()
        assert entered.wait(5)
        status = pool.submit(desk.audio.status, run)
        active = pool.submit(desk.audio.active_recordings)
        shell = pool.submit(desk.client.get, "/api/work/status")
        assert not wait([status, active, shell], timeout=1).not_done
        assert status.result()["finishing"]
        assert active.result() == ((run, None),)
        assert shell.result().status_code == 200
        assert desk.owner.owner_of(RTL.id) is None
        second = takes.Stream()
        with patch.object(runner, "run_program", second.play):
            try:
                next_run = desk.audio.start(RTL.id, NEW, "wfm", 0, "auto")
                assert second.ready.wait(5)
                desk.audio.record(next_run, True)
                second.feed(PCM)
                assert not writer.done.is_set()
                assert desk.owner.owner_of(RTL.id) == next_run
                release.set()
                wait_for_writer(writer)
                desk.stream.session.thread.join(5)
                assert desk.owner.owner_of(RTL.id) == next_run
            finally:
                second.eof.set()
            desk.audio.stop(next_run)
        assert {row["freq_hz"] for row in recordings.list()} == {HZ, NEW}


def test_unconfirmed_exit_survives_recent_history(tmp_path):
    with desktop(tmp_path) as desk, patch.object(calibration, "select_receiver", return_value=RTL):
        with patch.object(runner, "run_program", return_value=runner.EndInfo(1, False, False, "", 0)):
            run = desk.audio.start(RTL.id, HZ, "wfm", 0, "auto")
            desk.audio._get(run).thread.join(5)
        with patch.object(runner, "run_program", return_value=runner.EndInfo(0, True, True, "", 0)):
            for _ in range(4):
                job = desk.audio.start("rtlsdr:other", HZ, "wfm", 0, "auto")
                desk.audio._get(job).thread.join(5)
        assert desk.owner.owner_of(RTL.id) == run
        assert desk.audio.running()
        assert desk.audio.status(run)["progress"] == "The receiver did not stop."


def test_unexpected_error_is_an_interruption(tmp_path):
    with desktop(tmp_path) as desk:
        def crash(*args, **kwargs):
            desk.stream.play(*args, **kwargs)
            raise KeyError("input")
        with patch.object(runner, "run_program", crash):
            run, writer = record(desk, "logged")
            desk.stream.end()
            assert desk.audio.status(run)["progress"] == "Listening failed. Check the log."
            assert writer.result.state == "partial"


def test_old_parts_exclude_header_and_live_files(tmp_path):
    with desktop(tmp_path) as desk, hold("promote") as (entered, release):
        folder = tmp_path / "recordings"
        folder.mkdir()
        old = folder / "listen_20251102-101010_99500000Hz_wfm.part"
        old.write_bytes(bytes(46))
        (folder / old.name.replace("101010", "101011")).write_bytes(bytes(44))
        (folder / "other.part").write_bytes(bytes(46))
        run, writer = record(desk, "plain")
        desk.audio.record(run, False)
        assert entered.wait(5)
        assert desk.send(takes.LIST, {"runId": ""}).json["result"]["unfinished"] == [old.name]
        assert old.read_bytes() == bytes(46)
        release.set()
        wait_for_writer(writer)



@pytest.mark.parametrize("kind,step", STEPS)
def test_cancel_and_rival_while_draining(tmp_path, kind, step):
    with ThreadPoolExecutor(2) as pool, desktop(tmp_path) as desk, hold(step) as barrier:
        entered, release = barrier
        run, writer = record(desk, kind)
        session = desk.stream.session
        old = session.stream
        wait_started = Event()
        wait_done = writer.done.wait

        def wait_for_close(timeout):
            assert timeout == 0.3
            wait_started.set()
            return wait_done(10)

        with patch.object(writer.done, "wait", wait_for_close):
            change = pool.submit(desk.audio.tune, run, NEW)
            assert wait_started.wait(5) and entered.wait(5)
            with pytest.raises(ValueError):
                desk.audio.tune(run, NEW + 1)
            rival = recordings.Writer(HZ, "wfm")
            with pytest.raises(ValueError):
                session.attach(rival, old)
            assert not rival._thread.is_alive() and not rival.done.is_set()
            stop = pool.submit(desk.audio.stop, run)
            assert session.claim.cancel.wait(2)
            assert desk.audio.status(run)["finishing"]
            release.set()
            assert change.result(5).state == "stopped"
            assert session.stream is old
            desk.stream.eof.set()
            stop.result(5)
        assert len(recordings.list()) == 1


@pytest.mark.parametrize("kind", ["session", "logged"])
def test_review_and_same_frequency_preserve_take(tmp_path, kind):
    from src.ui.web.workspace.kit.decisions import Decisions

    with desktop(tmp_path) as desk:
        run, writer = record(desk, kind)
        data = tuning(run)
        challenge = desk.send(TUNE, data)
        assert challenge.status_code == 428
        words = challenge.json["consequences"]
        for fact in (str(HZ), str(NEW), "wfm", kind, writer.record, run, "RTL-SDR "):
            assert fact in words
        assert RTL.serial not in words
        assert desk.send(TUNE, data | {"notice": "wrong"}).status_code == 403
        assert desk.send(TUNE, tuning(run, NEW + 1), challenge.json["decision"]).status_code == 403
        accepts = Decisions.accepts

        def expired_review(service, challenge, key):
            with patch.object(service, "_now", return_value=service._now() + 61):
                return accepts(service, challenge, key)

        expired = desk.send(TUNE, data).json["decision"]
        with patch.object(Decisions, "accepts", autospec=True, side_effect=expired_review):
            assert desk.send(TUNE, data, expired).status_code == 403
        result = approved(desk, TUNE, tuning(run, HZ))
        assert result["state"] == "same" and not result["tuned"]
        assert "Recording continues" in result["reason"]
        assert not writer.closing and desk.audio.status(run)["recording"]
        decision = desk.send(TUNE, data).json["decision"]
        desk.audio.record(run, False)
        wait_for_writer(writer)
        desk.stream.feed(PCM)
        desk.audio.record(run, True)
        assert desk.send(TUNE, data, decision).status_code == 403
        assert desk.audio.status(run)["recording"]
        desk.audio.record(run, False)
        decision = desk.send(TUNE, data).json["decision"]
        desk.audio.tune(run, NEW)
        desk.audio.tune(run, HZ)
        assert desk.send(TUNE, data, decision).status_code == 403
        assert desk.audio.status(run)["freq_hz"] == HZ


@pytest.mark.parametrize("kind", ["plain", "session", "logged"])
def test_activity_finishes_only_the_selected_writer(tmp_path, kind):
    with desktop(tmp_path) as desk:
        run, writer = record(desk, kind)
        jobs = desk.client.get("/api/work/status").json["jobs"]["value"]
        stop, = (row["stop"] for row in jobs if row["kind"] == "audio")
        assert stop == {"id": takes.END, "request": dict(runId=run, record=writer.record)}
        assert desk.send(stop["id"], stop["request"] | {"record": "f"*32}).status_code == 409
        result = desk.send(stop["id"], stop["request"])
        assert result.status_code == 200
        wait_for_writer(writer)
        assert writer.result.state == "closed"
        assert desk.audio.status(run)["phase"] == "idle"


@pytest.mark.parametrize("kind", ["session", "logged"])
@pytest.mark.parametrize("muted", [False, True])
def test_empty_take_tunes_without_a_second_review(tmp_path, kind, muted):
    with desktop(tmp_path) as desk:
        run = start(desk)
        with patch.object(desk.stream, "feed"):
            approved(desk, takes.BEGIN if kind == "session" else gaps.BEGIN, tuning(run, HZ))
        session = desk.stream.session
        writer = session.writer
        if muted:
            with session.lock:
                writer.offer(b"", False)
                session.stream.end += 14
        result = approved(desk, TUNE, tuning(run))
        assert result["state"] == "tuned" and result["freq_hz"] == NEW
        file = writer.result
        assert file.state == "silent" and file.frames == 0 and not file.name
        assert file.receipt is None and not recordings.list()
        assert "No audible audio. No WAV created." in result["file"]["says"]
        if kind == "logged":
            assert file.log_saved and file.omitted == (7 if muted else 0)


@pytest.mark.parametrize("kind", ["session", "logged"])
@pytest.mark.parametrize("fault", ["short", "header", "occupied", "promote", "receipt", "low"])
def test_disk_failures_block_combined_tune(tmp_path, kind, fault):
    from types import SimpleNamespace

    append = files.append_bytes
    promote = files.promote
    save = files.atomic_write_private
    write = files.write_at
    with desktop(tmp_path) as desk:
        def bad_append(path, data):
            assert writer._closing.wait(5)
            clock[0] = 10**12 if fault == "low" else 0
            if fault == "short":
                return append(path, data[:10])
            return append(path, data)

        def bad_promote(part, final):
            if fault == "promote":
                raise OSError("full")
            if fault == "occupied":
                final.write_bytes(recordings._header(2) + b"xx")
            promote(part, final)

        def bad_save(path, data):
            if fault == "receipt" and path.suffix == ".json":
                raise OSError("full")
            save(path, data)

        def bad_header(path, offset, data):
            write(path, offset, bytes(44) if fault == "header" else data)

        run = start(desk)
        clock = [0]
        with (patch.object(recordings, "time", time=time.time, monotonic=lambda: clock[0]),
              patch.object(desk.stream, "feed")):
            approved(desk, takes.BEGIN if kind == "session" else gaps.BEGIN, tuning(run, HZ))
        session = desk.stream.session
        writer = session.writer
        with (patch.object(files, "append_bytes", bad_append),
              patch.object(files, "promote", bad_promote),
              patch.object(files, "atomic_write_private", bad_save),
              patch.object(files, "write_at", bad_header),
              patch.object(recordings, "time", time=time.time, monotonic=lambda: clock[0]),
              patch.object(recordings.shutil, "disk_usage", return_value=SimpleNamespace(free=0))):
            desk.stream.feed(PCM * 2)
            result = desk.audio.tune(run, NEW)
            wait_for_writer(writer)
        file = writer.result
        assert result.freq_hz == HZ and result.state == "unchanged"
        assert "Recording is off" in result.reason
        assert file.state == ("partial" if fault in ("receipt", "short", "low") else "failed")
        assert file.reason and file.reason in file.says()
        assert file.receipt is (fault in ("short", "low"))
        if file.name:
            with wave.open(str(tmp_path / "recordings" / file.name)) as audio:
                assert audio.getnframes() == file.frames
            assert file.frames == {"short": 5, "low": 480, "receipt": 960}[fault]
        else:
            assert file.frames is None
        if kind == "logged":
            assert file.log_saved
            assert file.storage_loss == 960 - (file.frames or 0)
        if fault == "occupied":
            assert next(tmp_path.rglob("*.wav")).read_bytes()[-2:] == b"xx"
        target = dict(runId=run, record=writer.record)
        assert desk.send(takes.REMOVE, target).status_code == 409
        review = desk.send(TUNE, tuning(run))
        assert writer.record in review.json["consequences"] and file.state in review.json["consequences"]
        assert desk.send(TUNE, tuning(run), review.json["decision"]).json["result"]["tuned"]



@pytest.mark.parametrize("kind", ["session", "logged"])
def test_refused_attach_leaves_no_writer_or_history(tmp_path, kind):
    with desktop(tmp_path) as desk:
        run = start(desk)
        session = desk.stream.session
        command = takes.BEGIN if kind == "session" else gaps.BEGIN
        data = tuning(run, HZ)
        review = desk.send(command, data)
        assert review.status_code == 428
        attach = session.attach
        attempts = []

        def change(writer, stream, **asked):
            attempts.append(writer)
            desk.audio.tune(run, NEW)
            attach(writer, stream, **asked)

        with patch.object(session, "attach", change):
            assert desk.send(command, data, review.json["decision"]).status_code == 409
        writer, = attempts
        assert not writer._thread.is_alive() and writer._thread.ident is None
        assert not any(p.is_file() for p in tmp_path.rglob("*"))
        for name, key in ((takes.LIST, "rows"), (gaps.LIST, "logs")):
            assert not desk.send(name, {"runId": run}).json["result"][key]


@pytest.mark.parametrize("kind", ["session", "logged"])
def test_tail_gap_and_queue_loss_count_audio_only(tmp_path, kind):
    with desktop(tmp_path) as desk, hold("append") as (entered, release):
        run, writer = record(desk, kind)
        assert entered.wait(5)
        session = desk.stream.session
        with session.lock:
            writer.offer(b"", False)
            session.stream.end += 10
        desk.stream.feed(PCM[:6])
        desk.stream.feed(PCM * 64 + PCM[:8])
        assert writer.dropped == (3 if kind == "session" else 2)
        assert desk.audio.tune(run, NEW).state == "finishing"
        release.set()
        wait_for_writer(writer)
        file = writer.result
        assert file.state == "partial" and file.storage_loss == 0
        assert file.queue_loss == (964 if kind == "session" else 484)
        assert file.frames == 64 * 480 + 3 + file.padding
        assert file.padding == (6000 if kind == "session" else 0)
        assert ("File duration includes inserted silence" in file.says()) == (kind == "session")
        with wave.open(str(tmp_path / "recordings" / file.name)) as wav:
            assert wav.getnframes() == file.frames
        assert desk.send(takes.REMOVE, dict(runId=run, record=file.record)).status_code == 409
    with desktop(tmp_path) as desk:
        assert desk.send(takes.LIST, {"runId": run}).json["result"]["rows"][0]["state"] == "partial"
        if kind == "logged":
            row = gaps.only(desk.send(gaps.LIST, {"runId": run}))
            assert row["queueLoss"] == file.queue_loss and row["omitted"] == file.omitted == 5
            assert row["saved"] == file.frames


def test_unsaved_log_blocks_tune_but_allows_reviewed_recovery(tmp_path):
    save = files.atomic_write_private

    def fail(path, data):
        if path.suffix == ".gaps":
            raise OSError("log unavailable")
        save(path, data)

    with desktop(tmp_path) as desk, patch.object(files, "atomic_write_private", fail):
        run, writer = record(desk, "logged")
        result = approved(desk, TUNE, tuning(run))
        assert not result["tuned"] and result["freq_hz"] == HZ
        assert result["file"]["state"] == "partial"
        assert writer.result.receipt and not writer.result.log_saved
        assert "Gap log" in result["file"]["says"]
        target = dict(runId=run, record=writer.record)
        path = tmp_path / "recordings" / writer.result.name
        original = path.read_bytes()
        approved(desk, takes.REMOVE, target)
        assert not path.exists()
    with desktop(tmp_path) as desk:
        approved(desk, takes.UNDO, target)
        assert path.read_bytes() == original


def test_http_timeout_leaves_squelch_and_frequency_alone(tmp_path):
    with desktop(tmp_path) as desk, hold("promote") as (entered, release):
        run, writer = record(desk, "plain")
        url = f"/api/sdr/listen/{run}/tune"
        data = dict(freq_hz=NEW, acknowledged=True, squelch=4)
        response = desk.client.post(url, headers=desk.headers, json=data)
        assert entered.wait(5)
        assert response.status_code == 409 and response.json["freq_hz"] == HZ
        assert "finishing" in response.json["message"]
        assert desk.stream.session.squelch == 0
        release.set()
        wait_for_writer(writer)
        assert desk.audio.status(run)["freq_hz"] == HZ
        assert desk.client.post(url, headers=desk.headers, json=data).json["file"] is None


def test_a_silent_receiver_refuses_a_recording_until_audio_returns(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        stream = desk.stream.session.stream
        with patch.object(audio, "time", Mock(monotonic=lambda: 100.0)):
            stream.last_audio = 97.1
            assert desk.audio.status(run)["audioReady"]
            stream.last_audio = 97.0
            assert not desk.audio.status(run)["audioReady"]
            with pytest.raises(ValueError, match="Wait for receiver audio before recording."):
                desk.audio.record(run, True)
        assert not (tmp_path / "recordings").exists()
        desk.stream.feed(PCM)
        assert desk.audio.status(run)["audioReady"]
        assert desk.audio.record(run, True) == desk.stream.session.writer.record


def test_reservation_rechecks_claim_and_exact_record(tmp_path):
    from dataclasses import replace

    with desktop(tmp_path) as desk:
        run, writer = record(desk, "logged")
        target = desk.audio.target(run)
        with pytest.raises(ValueError):
            desk.audio.tune(run, NEW, expected=replace(target, record="0" * 32))
        assert not writer.closing
        wait_done = writer.done.wait

        def replace_owner(timeout):
            assert wait_done(5)
            desk.owner.release(desk.stream.session.claim)
            desk.owner.claim(RTL.id, "another")
            return True

        with patch.object(writer.done, "wait", replace_owner):
            result = desk.audio.tune(run, NEW, expected=target)
        assert result.state == "stopped" and result.freq_hz == HZ
        assert result.file == writer.result


def test_writer_callback_has_final_counts_and_cannot_suppress_done(tmp_path):
    with desktop(tmp_path) as desk:
        run, writer = record(desk, "session")
        seen = []

        def fail(current, file):
            assert not current.done.is_set()
            seen.append(file)
            raise RuntimeError("evidence callback")

        writer.finished = fail
        result = desk.audio.tune(run, NEW)
        assert result.state == "unchanged"
        file, = seen
        assert file.frames == 960 and file.receipt
        assert writer.done.is_set() and result.file == writer.result
        assert result.file.state == "partial" and "evidence" in result.file.says()


def test_review_invalidated_by_completed_take(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        data = tuning(run)
        first = desk.audio.target(run)
        before = desk.send(TUNE, data).json["decision"]
        desk.audio.record(run, True)
        writer = desk.stream.session.writer
        desk.stream.feed(PCM)
        desk.audio.record(run, False)
        wait_for_writer(writer)
        last = desk.audio.target(run)
        assert last.revision == first.revision + 3 and last.prior == writer.result
        assert desk.send(TUNE, data, before).status_code == 403
        assert desk.audio.status(run)["freq_hz"] == HZ


def test_unexpected_writer_exit_is_not_an_empty_take(tmp_path):
    with desktop(tmp_path) as desk, patch.object(recordings.Writer, "_run", side_effect=KeyError):
        run = start(desk)
        session = desk.stream.session
        writer = recordings.Writer(HZ, "wfm")
        session.attach(writer, session.stream)
        wait_for_writer(writer)
        assert writer.result.state == "failed" and writer.result.frames is None
        assert "Could not verify" in writer.result.says()
        assert "Check the log" in desk.audio.status(run)["warning"]
