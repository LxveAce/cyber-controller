"""Listen to saved PCM or paired IQ and keep a private, sample-exact selection."""

import base64
import io
import struct
import wave
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import abort

from src.core import install, kept_files, local_paths
from src.core.field import files
from src.core.sdr import bands, recordings
from src.core.sigmf_metadata import MAX_INPUT_BYTES
from src.core.toolkit import clip_export
from src.core.toolkit.audio_decode import AudioDecode
from src.core.toolkit.sample_blocks import SampleBlocks

MAX_IQ_BYTES = 16 * 1024 * 1024
MAX_SAMPLES = 1_000_000
MAX_FRAMES = 5 * recordings.RATE


def _folder(name):
    root = install.sdr_dir()
    path = root / name
    if (not local_paths.is_local_path(str(path), folder=True)
            or any(p.is_symlink() or p.is_junction() for p in (root, path))):
        abort(409, description="Choose a local SDR folder without links.")
    return path


def _regular(path, limit):
    info = path.lstat()
    if (not S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_junction()
            or not 0 < info.st_size <= limit):
        raise ValueError("Expected a bounded recording.")
    return info.st_size, info.st_mtime_ns, info.st_ino


@dataclass(frozen=True)
class Source:
    record: str
    path: Path
    samples: int
    rate: float
    frequency: float | None
    mode: str | None
    iq: SampleBlocks | None = None
    time_utc: float | None = None

    @property
    def format(self):
        return "SigMF" if self.iq else "WAV"

    def summary(self):
        return dict(record=self.record, format=self.format, samples=self.samples,
                    sampleRate=self.rate, frequency=self.frequency, mode=self.mode,
                    timeUtc=self.time_utc)

    def gaps(self, start, end):
        if not self.iq:
            return None
        gaps = []
        for previous, current in zip(self.iq.captures, self.iq.captures[1:]):
            missing = (current.global_index - previous.global_index
                       - current.sample_start + previous.sample_start)
            if missing and start < current.sample_start < end:
                gaps.append(dict(at=current.sample_start, missing=missing))
        return gaps

    def pcm(self, start, end):
        with self.path.open("rb") as stream:
            stream.seek(44 + 2 * start)
            data = stream.read(2 * (end - start))
        if len(data) != 2 * (end - start):
            raise ValueError("Recording shortened.")
        return data

    def export_bytes(self, start, end):
        if not self.iq:
            return [self.pcm(start, end)]
        parts = []
        for path, limit in ((self.path, MAX_INPUT_BYTES), (self.iq.data_path, MAX_IQ_BYTES)):
            size, _, _ = _regular(path, limit)
            with path.open("rb") as handle:
                data = handle.read(size + 1)
            if len(data) != size:
                raise ValueError("Recording changed.")
            parts.append(data)
        return parts


def _record_id(path, *stats):
    return sha256(repr((path.name, stats)).encode()).hexdigest()[:24]


def _sources(selected=None):
    folder = _folder("recordings")
    for path in sorted(folder.glob("*.sigmf-meta")):
        if kept_files.is_device_name(path.name) or not local_paths.is_local_filename(path.name):
            continue
        try:
            meta = _regular(path, MAX_INPUT_BYTES)
            data = _regular(path.with_suffix(".sigmf-data"), MAX_IQ_BYTES)
            record = _record_id(path, meta, data)
            if selected is not None and record != selected:
                continue
            iq = SampleBlocks(path)
            if not iq.sample_count or iq.sample_rate <= 0:
                raise ValueError("Empty recording.")
            yield Source(record, path, iq.sample_count, iq.sample_rate,
                         iq.captures[0].frequency, None, iq)
        except (OSError, ValueError, OverflowError):
            yield None
    for row in recordings.list():
        path = folder / row["name"]
        try:
            info = _regular(path, row["bytes"])
            record = _record_id(path, info)
            if selected is None or record == selected:
                yield Source(record, path, (row["bytes"] - 44) // 2, row["sample_rate"],
                             row["freq_hz"], row["mode"], time_utc=row["time_utc"])
        except (OSError, ValueError):
            yield None


def _catalog(call):
    rows = []
    withheld = 0
    for source in _sources():
        if source is None or len(rows) >= 100:
            withheld += 1
        else:
            rows.append(source.summary())
    return dict(kind="audioLibrary", recordings=rows, withheld=withheld)


def _selection(call):
    data = call.request
    source = next((s for s in _sources(data["record"]) if s), None)
    if not source:
        abort(409, description="Recording unavailable or changed. List recordings again.")
    start, end = data["start"], data["end"]
    if not 0 <= start < end <= source.samples or end - start > MAX_SAMPLES:
        abort(400, description="Select 1 to 1,000,000 existing samples. The end is exclusive.")
    return source, start, end


def _evidence(source, start, end):
    gaps = source.gaps(start, end)
    missing = None if gaps is None else sum(gap["missing"] for gap in gaps)
    return dict(record=source.record, format=source.format, start=start, end=end,
                samples=end - start, sampleRate=source.rate, gaps=gaps, missing=missing)


def _pcm(source, start, end, mode):
    if not source.iq:
        return source.pcm(start, end)
    decoder = AudioDecode(mode, output_rate=recordings.RATE)
    pcm = bytearray()
    for block in source.iq:
        stop = block.sample_start + len(block.samples)
        if stop <= start:
            continue
        offset = max(0, start - block.sample_start)
        selected = replace(block, samples=block.samples[offset:end - block.sample_start],
                           global_index=block.global_index + offset)
        frames = decoder.decode(selected)
        if stop >= end:
            frames += decoder.finish()
        if len(pcm) + 2 * len(frames) > 2 * MAX_FRAMES:
            abort(400, description="Choose up to five seconds of audio.")
        pcm.extend(struct.pack(f"<{len(frames)}h", *(round(v * 32767) for v in frames)))
        if stop >= end:
            break
    return bytes(pcm)


def _preview(call, country):
    source, start, end = _selection(call)
    mode = call.request["mode"]
    if mode not in (("am", "nfm", "wfm") if source.iq else ("pcm",)):
        abort(400, description="Choose a decoder for this recording.")
    if (end - start) * recordings.RATE > MAX_FRAMES * source.rate:
        abort(400, description="Choose up to five seconds of audio.")
    try:
        pcm = _pcm(source, start, end, mode)
    except (OSError, ValueError, OverflowError):
        abort(409, description="Cannot read this audio. Check the recording and try again.")
    frequency = source.frequency
    if source.iq:
        frequency = next(c.frequency for c in reversed(source.iq.captures)
                         if c.sample_start <= start)
    return dict(kind="audioPreview", **_evidence(source, start, end), mode=mode,
                frequency=frequency, bands=bands.labels(frequency, country),
                frames=len(pcm) // 2, outputRate=recordings.RATE,
                pcm16=base64.b64encode(pcm).decode("ascii"))


def _subjects(source, parts):
    destination = sha256(str(_folder("clips")).encode()).hexdigest()
    return (source.record, source.format, destination, *(sha256(p).hexdigest() for p in parts))


def _review(call):
    data = call.request
    detail = ("Keep original IQ, gaps and any matching annotation labels."
              if call.subjects[1] == "SigMF" else "Keep recorded PCM.")
    return (f"Save a private {call.subjects[1]} clip in the SDR clips folder. "
            f"Document revision {call.document.revision}. Recording {call.subjects[0]}, "
            f"sample {data['start']} up to but excluding {data['end']}. "
            f"{detail} The original stays unchanged.")


def _publish(path, data):
    stage = path.with_name(uuid4().hex + ".part")
    files.atomic_write_private(stage, data)
    files.promote(stage, path)


def _save(call):
    source, start, end = _selection(call)
    parts = source.export_bytes(start, end)
    if call.subjects != _subjects(source, parts):
        abort(409, description="The recording changed. Review the selection again.")
    target = _folder("clips") / ("clip-" + uuid4().hex)
    if source.iq:
        # Give the path-based exporter only the reviewed bytes, even if the source changes.
        with TemporaryDirectory() as directory:
            meta = Path(directory) / "source.sigmf-meta"
            files.atomic_write_private(meta, parts[0])
            files.atomic_write_private(meta.with_suffix(".sigmf-data"), parts[1])
            output = meta.with_name("clip.sigmf-meta")
            header, data = clip_export.export_clip(meta, start, end, output)
            paths = [target.with_suffix(header.suffix), target.with_suffix(data.suffix)]
            _publish(paths[1], data.read_bytes())
            _publish(paths[0], header.read_bytes())
    else:
        output = io.BytesIO()
        with wave.open(output, "wb") as audio:
            audio.setparams((1, 2, recordings.RATE, 0, "NONE", ""))
            audio.writeframes(parts[0])
        paths = [target.with_suffix(".wav")]
        _publish(paths[0], output.getvalue())
    return dict(kind="audioClip", **_evidence(source, start, end), files=[p.name for p in paths])


def bind(services):
    def preview(call):
        country = services.field.load_settings().get("scanners", {}).get("country", "US")
        return _preview(call, country)

    def subjects(call):
        source, start, end = _selection(call)
        return _subjects(source, source.export_bytes(start, end))

    preview.classify = lambda call: ({"READ"}, set())
    _save.subjects = subjects
    _save.review = _review
    return {"listen.recordings": _catalog, "listen.previewAudio": preview, "listen.exportClip": _save}
