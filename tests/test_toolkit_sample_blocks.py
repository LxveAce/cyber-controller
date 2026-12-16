import json
import math
import struct

import pytest

from src.core.toolkit.sample_blocks import SampleBlocks, SampleBlocksError


def pair(tmp_path, datatype, payload, *, captures=None, annotations=None, **global_fields):
    meta = tmp_path / "tone.sigmf-meta"
    data = tmp_path / "tone.sigmf-data"
    document = {
        "global": {"core:version": "1.2.6", "core:datatype": datatype,
                   "core:sample_rate": 8000, **global_fields},
        "captures": captures if captures is not None else [{"core:sample_start": 0}],
        "annotations": annotations if annotations is not None else [],
    }
    meta.write_text(json.dumps(document), encoding="utf-8")
    data.write_bytes(payload)
    return meta, data


@pytest.mark.parametrize("datatype,fmt", [("ci8", "<bb"), ("ci16_le", "<hh"), ("cf32_le", "<ff")])
def test_tone_crosses_chunks_and_tuning_change(tmp_path, datatype, fmt):
    values = [(round(20 * math.cos(n * math.pi / 2)), round(20 * math.sin(n * math.pi / 2)))
              for n in range(7)]
    payload = b"".join(struct.pack(fmt, *pair_) for pair_ in values)
    meta, _ = pair(
        tmp_path, datatype, b"header" + payload + b"tail",
        captures=[{"core:sample_start": 0, "core:frequency": 1000, "core:global_index": 40},
                  {"core:sample_start": 4, "core:frequency": 2000, "core:global_index": 46}],
        annotations=[{"core:sample_start": 3, "core:sample_count": 2, "core:label": "edge"}],
        **{"core:offset": 6, "core:trailing_bytes": 4},
    )
    reader = SampleBlocks(meta, block_samples=3)
    blocks = list(reader)
    assert reader.sample_count == 7
    assert [len(b.samples) for b in blocks] == [3, 1, 3]
    assert [b.sample_start for b in blocks] == [0, 3, 4]
    assert [b.global_index for b in blocks] == [40, 43, 46]
    assert [b.byte_offset for b in blocks] == [6, 6 + 3 * len(payload) // 7, 6 + 4 * len(payload) // 7]
    assert [b.frequency for b in blocks] == [1000, 1000, 2000]
    assert [b.gap_before for b in blocks] == [0, 0, 2]
    assert blocks[1].annotations[0]["core:label"] == "edge"
    assert blocks[2].annotations[0]["core:label"] == "edge"
    assert [sample for block in blocks for sample in block.samples] == [complex(*v) for v in values]
    assert all(block.sample_rate == 8000 for block in blocks)


def test_missing_pair_and_partial_sample(tmp_path):
    meta, data = pair(tmp_path, "ci16_le", b"\x00\x01\x02")
    with pytest.raises(SampleBlocksError, match="partial final sample"):
        SampleBlocks(meta)
    data.unlink()
    with pytest.raises(SampleBlocksError, match="paired"):
        SampleBlocks(meta)
    data.write_bytes(b"\0" * 4)
    meta.unlink()
    with pytest.raises(SampleBlocksError, match="paired"):
        SampleBlocks(meta)


def test_rejects_nonfinite_and_unsupported(tmp_path):
    meta, _ = pair(tmp_path, "cf32_le", struct.pack("<ff", float("nan"), 0))
    with pytest.raises(SampleBlocksError, match="nonfinite"):
        list(SampleBlocks(meta))
    meta, _ = pair(tmp_path, "cu8", b"\0\0")
    with pytest.raises(SampleBlocksError, match="unsupported sample format"):
        SampleBlocks(meta)


def test_rejects_invalid_capture_and_channels(tmp_path):
    meta, _ = pair(tmp_path, "ci8", b"\0" * 4,
                   captures=[{"core:sample_start": 1}])
    with pytest.raises(SampleBlocksError, match="sample zero"):
        SampleBlocks(meta)
    meta, _ = pair(tmp_path, "ci8", b"\0" * 4, **{"core:num_channels": 2})
    with pytest.raises(SampleBlocksError, match="one channel"):
        SampleBlocks(meta)
    meta, _ = pair(tmp_path, "ci8", b"\0" * 4,
                   captures=[{"core:sample_start": 0, "core:header_bytes": 1}])
    with pytest.raises(SampleBlocksError, match="capture headers"):
        SampleBlocks(meta)
