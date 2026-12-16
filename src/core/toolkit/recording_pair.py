"""Validate saved PCM audio and align a supplied phone annotation export.

The supported CSV format has exactly these columns: phone_start_utc,
sample_rate_hz, offset_ms, label. Each row repeats the session start and rate.
Times use ISO 8601 with a UTC offset; offsets are milliseconds from phone start.
The WAV start time is supplied separately because a WAV header has no clock.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import struct
import wave


MAX_AUDIO_BYTES = 512 * 1024 * 1024
MAX_CSV_BYTES = 1024 * 1024
MAX_ROWS = 10_000
CSV_FIELDS = ("phone_start_utc", "sample_rate_hz", "offset_ms", "label")


@dataclass(frozen=True)
class AudioHeader:
    channels: int
    sample_width: int
    sample_rate: int
    frames: int


@dataclass(frozen=True)
class Annotation:
    sample: int
    label: str


def _instant(value: str | datetime | None) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        result = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise ValueError("invalid session time") from exc
    if not isinstance(result, datetime) or result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("session time must include a UTC offset")
    return result


def _header(path: Path) -> AudioHeader:
    size = path.stat().st_size
    if size < 44 or size > MAX_AUDIO_BYTES:
        raise ValueError("WAV size is outside the supported range")
    with path.open("rb") as source:
        riff = source.read(12)
    if riff[:4] != b"RIFF" or riff[8:] != b"WAVE" or struct.unpack("<I", riff[4:8])[0] + 8 > size:
        raise ValueError("invalid or truncated WAV header")
    try:
        with wave.open(str(path), "rb") as source:
            channels, width, rate, frames = (source.getnchannels(), source.getsampwidth(),
                                              source.getframerate(), source.getnframes())
            if source.getcomptype() != "NONE" or channels not in (1, 2) or width not in (1, 2, 3, 4):
                raise ValueError("unsupported WAV encoding")
            if not 1 <= rate <= 384_000 or frames < 1 or frames * channels * width > MAX_AUDIO_BYTES:
                raise ValueError("invalid WAV duration or rate")
            source.setpos(frames - 1)
            if len(source.readframes(1)) != channels * width:
                raise ValueError("truncated WAV samples")
    except (EOFError, wave.Error) as exc:
        raise ValueError("invalid WAV header") from exc
    return AudioHeader(channels, width, rate, frames)


@dataclass(frozen=True)
class RecordingPair:
    wav_path: Path
    csv_path: Path | None
    header: AudioHeader
    annotations: tuple[Annotation, ...]
    alignment: str

    @classmethod
    def load(cls, wav_path: str | Path, csv_path: str | Path | None = None,
             *, wav_start_utc: str | datetime | None = None) -> RecordingPair:
        audio_path = Path(wav_path)
        header = _header(audio_path)
        if csv_path is None or not Path(csv_path).is_file():
            return cls(audio_path, None, header, (), "missing_pair")
        csv_file = Path(csv_path)
        if csv_file.stat().st_size > MAX_CSV_BYTES:
            raise ValueError("annotation CSV is too large")
        with csv_file.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source, strict=True)
            if tuple(reader.fieldnames or ()) != CSV_FIELDS:
                raise ValueError("unsupported annotation CSV format")
            rows = []
            try:
                for row in reader:
                    if len(rows) >= MAX_ROWS or None in row or any(value is None for value in row.values()):
                        raise ValueError("invalid annotation CSV row")
                    rows.append(row)
            except csv.Error as exc:
                raise ValueError("invalid annotation CSV") from exc
        if not rows:
            return cls(audio_path, csv_file, header, (), "unknown_phone_time")
        phone_starts = {row["phone_start_utc"] for row in rows}
        rates = {row["sample_rate_hz"] for row in rows}
        if len(phone_starts) != 1 or len(rates) != 1:
            raise ValueError("inconsistent phone session metadata")
        phone_start = _instant(next(iter(phone_starts)))
        wav_start = _instant(wav_start_utc)
        if phone_start is None or wav_start is None:
            return cls(audio_path, csv_file, header, (), "unknown_phone_time")
        try:
            phone_rate = int(next(iter(rates)))
        except ValueError as exc:
            raise ValueError("invalid phone sample rate") from exc
        if phone_rate != header.sample_rate:
            return cls(audio_path, csv_file, header, (), "rate_mismatch")
        delta = phone_start - wav_start
        base_ms = (Decimal(delta.days * 86400 + delta.seconds) * 1000
                   + Decimal(delta.microseconds) / 1000)
        annotations = []
        for row in rows:
            label = row["label"]
            if not label or len(label) > 256 or any(ord(char) < 32 for char in label):
                raise ValueError("invalid annotation label")
            try:
                offset_ms = Decimal(row["offset_ms"])
            except InvalidOperation as exc:
                raise ValueError("invalid annotation offset") from exc
            if not offset_ms.is_finite() or offset_ms < 0:
                raise ValueError("invalid annotation offset")
            sample = int(((base_ms + offset_ms) * header.sample_rate / 1000)
                         .to_integral_value(rounding=ROUND_HALF_UP))
            if not 0 <= sample < header.frames:
                raise ValueError("annotation lies outside WAV samples")
            annotations.append(Annotation(sample, label))
        return cls(audio_path, csv_file, header, tuple(annotations), "aligned")


class ClipExport:
    """Write selected frame ranges, keeping their original gaps as silence."""

    @staticmethod
    def save(pair: RecordingPair, ranges: tuple[tuple[int, int], ...],
             wav_path: str | Path, csv_path: str | Path) -> tuple[Path, Path]:
        if pair.alignment != "aligned" or not ranges:
            raise ValueError("an aligned recording and ranges are required")
        previous = -1
        for start, end in ranges:
            if (type(start) is not int or type(end) is not int or
                    start <= previous or not start < end <= pair.header.frames):
                raise ValueError("invalid or overlapping frame ranges")
            previous = end - 1
        source_path, audio_path, labels_path = pair.wav_path, Path(wav_path), Path(csv_path)
        paths = (source_path, audio_path, labels_path)
        if pair.csv_path is not None:
            paths += (pair.csv_path,)
        if len({path.resolve() for path in paths}) != len(paths):
            raise ValueError("export paths must be distinct from each other and the sources")
        if audio_path.exists() or labels_path.exists():
            raise FileExistsError("export destination already exists")
        if _header(source_path) != pair.header:
            raise ValueError("source WAV changed since pairing")
        frame_size = pair.header.channels * pair.header.sample_width
        with wave.open(str(source_path), "rb") as source, audio_path.open("xb") as output_file:
            with wave.open(output_file, "wb") as output:
                output.setparams(source.getparams())
                cursor = ranges[0][0]
                for start, end in ranges:
                    gap = start - cursor
                    while gap:
                        count = min(gap, 8192)
                        silence = b"\x80" if pair.header.sample_width == 1 else b"\x00" * pair.header.sample_width
                        output.writeframesraw(silence * (count * pair.header.channels))
                        gap -= count
                    source.setpos(start)
                    remaining = end - start
                    while remaining:
                        count = min(remaining, 8192)
                        block = source.readframes(count)
                        if len(block) != count * frame_size:
                            raise ValueError("source WAV changed during export")
                        output.writeframesraw(block)
                        remaining -= count
                    cursor = end
        with labels_path.open("x", encoding="utf-8", newline="") as output_file:
            writer = csv.writer(output_file)
            writer.writerow(("sample", "offset_ms", "label"))
            for annotation in pair.annotations:
                if any(start <= annotation.sample < end for start, end in ranges):
                    sample = annotation.sample - ranges[0][0]
                    label = annotation.label
                    if label.startswith(("=", "+", "-", "@", "\t", "\r")):
                        label = "'" + label
                    writer.writerow((sample, str(Decimal(sample) * 1000 / pair.header.sample_rate), label))
        return audio_path, labels_path
