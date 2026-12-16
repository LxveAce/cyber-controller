"""Create an offline SigMF IQ clip without changing its recording pair."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from src.core.sigmf_metadata import MAX_INPUT_BYTES
from src.core.toolkit.sample_blocks import SampleBlocks


_WIDTH = {"ci8": 2, "ci16_le": 4, "cf32_le": 8}
_COPY_BYTES = 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(_COPY_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def export_clip(meta_path: str | Path, start_sample: int, end_sample: int,
                output_meta_path: str | Path) -> tuple[Path, Path]:
    """Copy the half-open sample interval into a new pair with rebased metadata.

    Capture global indices retain skipped time as explicit discontinuities. The
    result contains only selected sample bytes, never fabricated gap samples.
    """
    recording = SampleBlocks(meta_path)
    if (type(start_sample) is not int or type(end_sample) is not int or
            not 0 <= start_sample < end_sample <= recording.sample_count):
        raise ValueError("clip bounds must select existing samples")
    output_meta = Path(output_meta_path)
    if output_meta.suffix != ".sigmf-meta":
        raise ValueError("expected a .sigmf-meta output path")
    output_data = output_meta.with_suffix(".sigmf-data")
    source_paths = {recording.meta_path.resolve(), recording.data_path.resolve()}
    if ({output_meta.resolve(), output_data.resolve()} & source_paths or
            output_meta.resolve() == output_data.resolve()):
        raise ValueError("output paths must be distinct from source paths")
    if output_meta.exists() or output_data.exists():
        raise FileExistsError("clip destination already exists")

    raw_meta = recording.meta_path.read_bytes()
    original = json.loads(raw_meta)
    source_data_hash = _sha256(recording.data_path)
    first_capture = max((c for c in recording.captures if c.sample_start <= start_sample),
                        key=lambda c: c.sample_start)
    first_global = first_capture.global_index + start_sample - first_capture.sample_start
    captures = []
    for capture in (first_capture, *(c for c in recording.captures
                                      if start_sample < c.sample_start < end_sample)):
        source_start = max(start_sample, capture.sample_start)
        entry = {"core:sample_start": source_start - start_sample,
                 "core:global_index": capture.global_index + source_start
                                      - capture.sample_start - first_global}
        if capture.frequency is not None:
            entry["core:frequency"] = capture.frequency
        captures.append(entry)
    discontinuities = []
    for previous, current in zip(captures, captures[1:]):
        missing = current["core:global_index"] - previous["core:global_index"] - (
            current["core:sample_start"] - previous["core:sample_start"])
        if missing:
            discontinuities.append({"sample_start": current["core:sample_start"],
                                    "missing_samples": missing})

    annotations = []
    for annotation in original["annotations"]:
        begin = annotation["core:sample_start"]
        stop = begin + annotation.get("core:sample_count", 1)
        overlap_start, overlap_end = max(begin, start_sample), min(stop, end_sample)
        if overlap_start >= overlap_end:
            continue
        entry = {key: value for key, value in annotation.items()
                 if key in ("core:label", "core:freq_lower_edge", "core:freq_upper_edge")}
        entry["core:sample_start"] = overlap_start - start_sample
        entry["core:sample_count"] = overlap_end - overlap_start
        annotations.append(entry)

    source_global = original["global"]
    global_ = {key: source_global[key] for key in
               ("core:version", "core:datatype", "core:sample_rate", "core:num_channels",
                "core:license") if key in source_global}
    global_.update({"clip:source_meta_sha256": hashlib.sha256(raw_meta).hexdigest(),
                    "clip:source_data_sha256": source_data_hash,
                    "clip:source_sample_start": start_sample,
                    "clip:source_sample_end": end_sample,
                    "clip:sample_count": end_sample - start_sample,
                    "clip:discontinuities": discontinuities})
    document = {"global": global_, "captures": captures, "annotations": annotations}
    encoded = (json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(encoded) > MAX_INPUT_BYTES:
        raise ValueError("clip metadata exceeds the supported size")

    width = _WIDTH[recording.datatype]
    with recording.data_path.open("rb") as source, output_data.open("xb") as target:
        source.seek(recording.data_offset + start_sample * width)
        remaining = (end_sample - start_sample) * width
        while remaining:
            block = source.read(min(remaining, _COPY_BYTES))
            if not block:
                raise ValueError("source samples changed during export")
            target.write(block)
            remaining -= len(block)
    if _sha256(recording.data_path) != source_data_hash:
        raise ValueError("source samples changed during export")
    with output_meta.open("xb") as target:
        target.write(encoded)
    return output_meta, output_data
