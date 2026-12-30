import struct
import time
import wave
from queue import Queue
from types import SimpleNamespace

import pytest

from src.core.field import files
from src.core.sdr import audio, recordings, runner
from src.core.sdr.owner import Busy, ReceiverOwner
from tests.workspace.recording import save_wait, unbroken_audio

STICK = "rtlsdr:index0"
TONE = struct.pack("<hh", 900, 1100) * 240


@pytest.fixture
def radio(tmp_path, monkeypatch):
    calls = Queue()
    owner = ReceiverOwner()
    device = SimpleNamespace(id=STICK, index=0, serial="")
    monkeypatch.setenv("CC_SDR_DIR", str(tmp_path))
    monkeypatch.setattr(audio.programs, "find", lambda name: SimpleNamespace(path=name))
    monkeypatch.setattr(audio.calibration, "select_receiver", lambda receiver_id: device)
    monkeypatch.setattr(audio.calibration, "applied_ppm", lambda receiver_id: -3)

    def run(argv, *, on_bytes, on_line, should_cancel):
        calls.put((argv, on_bytes))
        while not should_cancel():
            time.sleep(0.005)
        on_bytes(TONE)
        return runner.EndInfo(0, True, True, "", 0)

    monkeypatch.setattr(runner, "run_program", run)
    listen = audio.build(SimpleNamespace(service={"receiver_owner": owner}.get))
    try:
        yield listen, calls, owner
    finally:
        listen.close()


def test_split_samples_and_independent_cursors(radio):
    listen, calls, owner = radio
    job = listen.start(STICK, 100_000_000, "fm", 0, 12)
    argv, feed = calls.get(timeout=2)
    assert argv == ["rtl_fm", "-d", "0", "-f", "100000000", "-M", "fm",
                    "-s", "24000", "-g", "12.0", "-p", "-3", "-"]
    with pytest.raises(Busy):
        listen.start(STICK, 100_000_000, "am", 0, "auto")
    with pytest.raises(ValueError):
        listen.record(job, True)
    feed(TONE[:1])
    assert listen.pcm(job, 0, 100)[0] == b""
    feed(TONE[1:] + TONE)
    head, cursor, level, gate = listen.pcm(job, 0, 901)
    assert cursor == len(head) == 900
    assert 0 < level <= 1 and gate and any(head)
    tail, end, _, _ = listen.pcm(job, cursor, 4096)
    assert end == 2 * len(TONE)
    assert head + tail == listen.pcm(job, 0, 4096)[0]
    listen.cancel_all()
    assert owner.owner_of(STICK) is None


def test_slow_reader_resumes_at_oldest_sample_and_wide_fm_stays_open(radio):
    listen, calls, owner = radio
    job = listen.start(STICK, 101_700_000, "wfm", 10, "auto")
    argv, feed = calls.get(timeout=2)
    assert "wbfm" in argv and "-r" in argv and "24000" in argv
    feed(bytes(30 * 24000 * 2 + 2))
    assert listen.pcm(job, 0, 2) == (bytes(2), 4, 0, True)
    listen.close()
    assert owner.owner_of(STICK) is None


@save_wait()
@unbroken_audio()
def test_gate_omits_quiet_audio_and_tuning_finishes_wav(radio, tmp_path):
    listen, calls, owner = radio
    job = listen.start(STICK, 1_000_000, "am", 4, "auto")
    _, feed = calls.get(timeout=2)
    feed(TONE)
    listen.record(job, True)
    feed(TONE)
    feed(bytes(25 * len(TONE)))
    quiet, cursor, level, gate = listen.pcm(job, 22 * len(TONE), 9600)
    assert quiet == bytes(5 * len(TONE)) and level == 0 and not gate
    feed(TONE)
    listen.tune(job, 1_100_000)
    assert listen.pcm(job, cursor, 960)[0] == b""
    argv, new_feed = calls.get(timeout=2)
    assert "1100000" in argv and owner.owner_of(STICK) == job
    new_feed(TONE)
    assert len(listen.pcm(job, cursor, 4096)[0]) == len(TONE)
    listen.stop(job)
    assert owner.owner_of(STICK) is None

    row, = recordings.list()
    path = tmp_path / "recordings" / row["name"]
    assert row["valid"] and row["freq_hz"] == 1_000_000
    with wave.open(str(path)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (24000, 1, 2)
        assert wav.getnframes() == 21 * 480 + 6000
        assert any(wav.readframes(480))
        wav.setpos(20 * 480)
        assert wav.readframes(6000) == bytes(12000)
        assert any(wav.readframes(480))
    files.append_bytes(path, b"x")
    assert not recordings.validate(path)["valid"]
    assert recordings.list() == []


def test_invalid_requests_and_missing_program_do_not_hold_a_receiver(radio, monkeypatch):
    listen, _, owner = radio
    with pytest.raises(ValueError):
        listen.start(STICK, 0, "fm", 0, "auto")
    with pytest.raises(ValueError):
        listen.start(STICK, 100_000_000, "raw", 0, "auto")
    monkeypatch.setattr(audio.programs, "find", lambda name: None)
    with pytest.raises(ValueError, match="rtl_fm"):
        listen.start(STICK, 100_000_000, "wfm", 0, "auto")
    assert owner.owner_of(STICK) is None
