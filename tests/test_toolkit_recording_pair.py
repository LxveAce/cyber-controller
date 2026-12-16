import csv
from datetime import datetime, timezone
import struct
import wave

import pytest

from src.core.toolkit.recording_pair import ClipExport, RecordingPair


def wav(path, *, rate=8000, samples=160, width=2):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(width)
        output.setframerate(rate)
        if width == 1:
            output.writeframes(bytes((i % 256 for i in range(samples))))
        else:
            output.writeframes(b"".join(struct.pack("<h", i) for i in range(samples)))


def annotations(path, *, start="2026-12-16T12:00:00+00:00", rate="8000", offsets=("5",)):
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("phone_start_utc", "sample_rate_hz", "offset_ms", "label"))
        for offset in offsets:
            writer.writerow((start, rate, offset, "marker"))


def test_known_phone_offset_lands_on_exact_sample(tmp_path):
    audio, labels = tmp_path / "phone.wav", tmp_path / "phone.csv"
    wav(audio)
    annotations(labels)
    pair = RecordingPair.load(audio, labels, wav_start_utc="2026-12-16T11:59:59.990+00:00")
    assert pair.alignment == "aligned"
    assert pair.annotations[0].sample == 120
    assert pair.header.sample_rate == 8000


def test_uncertain_time_rate_and_missing_pair_suppress_alignment(tmp_path):
    audio, labels = tmp_path / "phone.wav", tmp_path / "phone.csv"
    wav(audio)
    annotations(labels, start="")
    assert RecordingPair.load(audio, labels, wav_start_utc=datetime.now(timezone.utc)).alignment == "unknown_phone_time"
    annotations(labels)
    assert RecordingPair.load(audio, labels).alignment == "unknown_phone_time"
    annotations(labels, rate="44100")
    assert RecordingPair.load(audio, labels, wav_start_utc="2026-12-16T12:00:00+00:00").alignment == "rate_mismatch"
    assert RecordingPair.load(audio, tmp_path / "absent.csv").alignment == "missing_pair"


def test_bad_header_format_and_out_of_bounds_rejected(tmp_path):
    audio, labels = tmp_path / "phone.wav", tmp_path / "phone.csv"
    wav(audio)
    data = audio.read_bytes()
    audio.write_bytes(data[:-2])
    with pytest.raises(ValueError, match="truncated"):
        RecordingPair.load(audio)
    wav(audio)
    annotations(labels, offsets=("20",))
    with pytest.raises(ValueError, match="outside"):
        RecordingPair.load(audio, labels, wav_start_utc="2026-12-16T12:00:00+00:00")
    labels.write_text("time,offset,label\n0,1,test\n", encoding="utf-8")
    with pytest.raises(ValueError, match="format"):
        RecordingPair.load(audio, labels)


def test_clip_export_retains_gaps_and_rebases_annotations(tmp_path):
    audio, labels = tmp_path / "phone.wav", tmp_path / "phone.csv"
    wav(audio)
    annotations(labels, offsets=("1", "5", "12"))
    pair = RecordingPair.load(audio, labels, wav_start_utc="2026-12-16T12:00:00+00:00")
    clipped, clipped_labels = tmp_path / "clip.wav", tmp_path / "clip.csv"
    ClipExport.save(pair, ((0, 16), (80, 112)), clipped, clipped_labels)
    with wave.open(str(clipped), "rb") as output:
        frames = struct.unpack("<" + "h" * output.getnframes(), output.readframes(output.getnframes()))
    assert len(frames) == 112
    assert frames[:16] == tuple(range(16))
    assert frames[16:80] == (0,) * 64
    assert frames[80:] == tuple(range(80, 112))
    with clipped_labels.open(newline="") as source:
        rows = list(csv.DictReader(source))
    assert [int(row["sample"]) for row in rows] == [8, 96]
    assert len(audio.read_bytes()) > 0
    with pytest.raises(FileExistsError):
        ClipExport.save(pair, ((0, 16),), clipped, tmp_path / "other.csv")
    with pytest.raises(ValueError, match="distinct"):
        ClipExport.save(pair, ((0, 16),), tmp_path / "other.wav", labels)


def test_eight_bit_gap_uses_unsigned_silence(tmp_path):
    audio, labels = tmp_path / "phone.wav", tmp_path / "phone.csv"
    wav(audio, width=1)
    annotations(labels, offsets=("1",))
    pair = RecordingPair.load(audio, labels, wav_start_utc="2026-12-16T12:00:00+00:00")
    clipped = tmp_path / "clip.wav"
    ClipExport.save(pair, ((0, 8), (16, 24)), clipped, tmp_path / "clip.csv")
    with wave.open(str(clipped), "rb") as output:
        assert output.readframes(24)[8:16] == b"\x80" * 8
