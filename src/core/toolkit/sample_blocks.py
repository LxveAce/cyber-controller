"""Bounded, offline reading of paired SigMF IQ recordings."""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from src.core.sigmf_metadata import MAX_INPUT_BYTES, summarize_sigmf_metadata


class SampleBlocksError(ValueError):
    """A recording pair is malformed or outside the supported subset."""


_FORMATS = {"ci8": ("<bb", 2), "ci16_le": ("<hh", 4), "cf32_le": ("<ff", 8)}


@dataclass(frozen=True, slots=True)
class Capture:
    sample_start: int
    global_index: int
    frequency: float | None


@dataclass(frozen=True, slots=True)
class SampleBlock:
    sample_start: int
    global_index: int
    byte_offset: int
    sample_rate: float
    frequency: float | None
    samples: tuple[complex, ...]
    annotations: tuple[dict, ...]
    gap_before: int = 0


class SampleBlocks:
    """A validated pair whose iterator keeps at most one block of IQ values in memory."""

    def __init__(self, meta_path: str | Path, *, block_samples: int = 4096):
        if type(block_samples) is not int or block_samples < 1 or block_samples > 1_000_000:
            raise ValueError("block_samples must be between 1 and 1000000")
        meta = Path(meta_path)
        if meta.suffix != ".sigmf-meta":
            raise SampleBlocksError("expected a .sigmf-meta path")
        data = meta.with_suffix(".sigmf-data")
        if not meta.is_file() or not data.is_file():
            raise SampleBlocksError("paired metadata and sample files are required")
        with meta.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        verdict = summarize_sigmf_metadata(raw)
        if verdict["status"] != "summarized":
            raise SampleBlocksError(f"invalid or unsupported SigMF metadata: {verdict['diagnostics']}")
        document = json.loads(raw)
        global_ = document["global"]
        datatype = global_["core:datatype"]
        if datatype not in _FORMATS:
            raise SampleBlocksError(f"unsupported sample format: {datatype}")
        if global_.get("core:num_channels", 1) != 1:
            raise SampleBlocksError("only one channel is supported")
        if global_.get("core:metadata_only", False):
            raise SampleBlocksError("metadata-only recordings have no sample bytes")
        if "core:dataset" in global_:
            raise SampleBlocksError("external datasets are not supported by paired reading")
        rate = global_.get("core:sample_rate")
        if rate is None:
            raise SampleBlocksError("sample rate is required")
        offset = global_.get("core:offset", 0)
        trailing = global_.get("core:trailing_bytes", 0)
        format_, width = _FORMATS[datatype]
        size = data.stat().st_size
        if offset + trailing > size or (size - offset - trailing) % width:
            raise SampleBlocksError("partial final sample or invalid data extent")
        count = (size - offset - trailing) // width
        captures = document["captures"]
        if not captures:
            captures = [{"core:sample_start": 0}]
        if captures[0]["core:sample_start"] != 0:
            raise SampleBlocksError("first capture must begin at sample zero")
        parsed: list[Capture] = []
        for item in captures:
            start = item["core:sample_start"]
            if item.get("core:header_bytes", 0):
                raise SampleBlocksError("capture headers are not supported")
            if start >= count and count != 0:
                raise SampleBlocksError("capture starts beyond sample extent")
            parsed.append(Capture(start, item.get("core:global_index", start), item.get("core:frequency")))
        if count == 0 and any(c.sample_start != 0 for c in parsed):
            raise SampleBlocksError("capture starts beyond sample extent")
        for prior, current in zip(parsed, parsed[1:]):
            if current.sample_start <= prior.sample_start:
                raise SampleBlocksError("capture starts must increase")
            if current.global_index < prior.global_index + current.sample_start - prior.sample_start:
                raise SampleBlocksError("capture global index moves backward")
        self.meta_path = meta
        self.data_path = data
        self.datatype = datatype
        self.sample_rate = rate
        self.sample_count = count
        self.data_offset = offset
        self.captures = tuple(parsed)
        self.annotations = tuple(document["annotations"])
        self.block_samples = block_samples
        self._format = format_
        self._width = width

    def __iter__(self) -> Iterator[SampleBlock]:
        with self.data_path.open("rb") as stream:
            stream.seek(self.data_offset)
            for index, capture in enumerate(self.captures):
                end = self.captures[index + 1].sample_start if index + 1 < len(self.captures) else self.sample_count
                gap = 0
                if index:
                    prior = self.captures[index - 1]
                    gap = capture.global_index - (prior.global_index + capture.sample_start - prior.sample_start)
                start = capture.sample_start
                while start < end:
                    take = min(self.block_samples, end - start)
                    raw = stream.read(take * self._width)
                    if len(raw) != take * self._width:
                        raise SampleBlocksError("sample file shortened during reading")
                    values = tuple(complex(i, q) for i, q in struct.iter_unpack(self._format, raw))
                    if self.datatype == "cf32_le" and any(
                        not math.isfinite(value.real) or not math.isfinite(value.imag) for value in values
                    ):
                        raise SampleBlocksError("nonfinite IQ sample")
                    relevant = tuple(a for a in self.annotations if
                                     a["core:sample_start"] < start + take and
                                     a["core:sample_start"] + a.get("core:sample_count", 1) > start)
                    yield SampleBlock(start, capture.global_index + start - capture.sample_start,
                                      self.data_offset + start * self._width, self.sample_rate,
                                      capture.frequency, values, relevant, gap if start == capture.sample_start else 0)
                    start += take
