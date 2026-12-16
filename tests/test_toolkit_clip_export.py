import hashlib
import json
import struct

import pytest

from src.core.toolkit.clip_export import export_clip
from src.core.toolkit.sample_blocks import SampleBlocks


def test_clip_crosses_gap_and_reopens_without_changing_source(tmp_path):
    source_meta = tmp_path / "source.sigmf-meta"
    source_data = tmp_path / "source.sigmf-data"
    samples = b"".join(struct.pack("<hh", n, -n) for n in range(10))
    source_data.write_bytes(samples)
    original = {
        "global": {"core:version": "1.2.6", "core:datatype": "ci16_le",
                   "core:sample_rate": 1000, "core:license": "Test terms",
                   "core:geolocation": {"type": "Point", "coordinates": [1, 2]}},
        "captures": [
            {"core:sample_start": 0, "core:global_index": 40, "core:frequency": 100},
            {"core:sample_start": 5, "core:global_index": 48, "core:frequency": 200,
             "core:geolocation": {"type": "Point", "coordinates": [3, 4]}},
        ],
        "annotations": [
            {"core:sample_start": 1, "core:sample_count": 3, "core:label": "left"},
            {"core:sample_start": 4, "core:sample_count": 4, "core:label": "cross",
             "core:geolocation": {"type": "Point", "coordinates": [5, 6]}},
            {"core:sample_start": 9, "core:label": "outside"},
        ],
    }
    raw_meta = json.dumps(original).encode()
    source_meta.write_bytes(raw_meta)
    output_meta = tmp_path / "clip.sigmf-meta"
    before = (source_meta.read_bytes(), source_data.read_bytes())

    meta_path, data_path = export_clip(source_meta, 2, 8, output_meta)

    assert (meta_path, data_path) == (output_meta, tmp_path / "clip.sigmf-data")
    assert data_path.read_bytes() == samples[2 * 4:8 * 4]
    assert (source_meta.read_bytes(), source_data.read_bytes()) == before
    document = json.loads(meta_path.read_text(encoding="utf-8"))
    assert document["captures"] == [
        {"core:sample_start": 0, "core:global_index": 0, "core:frequency": 100},
        {"core:sample_start": 3, "core:global_index": 6, "core:frequency": 200},
    ]
    assert document["annotations"] == [
        {"core:label": "left", "core:sample_start": 0, "core:sample_count": 2},
        {"core:label": "cross", "core:sample_start": 2, "core:sample_count": 4},
    ]
    assert document["global"]["clip:source_meta_sha256"] == hashlib.sha256(before[0]).hexdigest()
    assert document["global"]["clip:source_data_sha256"] == hashlib.sha256(before[1]).hexdigest()
    assert document["global"]["clip:sample_count"] == 6
    assert document["global"]["clip:discontinuities"] == [
        {"sample_start": 3, "missing_samples": 3}]
    assert document["global"]["core:license"] == "Test terms"
    assert "geolocation" not in meta_path.read_text(encoding="utf-8")
    reopened = SampleBlocks(meta_path, block_samples=2)
    assert reopened.sample_count == 6
    assert sum(len(block.samples) for block in reopened) == 6
    assert [block.gap_before for block in reopened] == [0, 0, 3, 0]


def test_occupied_output_and_invalid_bounds_leave_sources_untouched(tmp_path):
    meta = tmp_path / "source.sigmf-meta"
    data = tmp_path / "source.sigmf-data"
    data.write_bytes(struct.pack("<hh", 1, 2))
    meta.write_text(json.dumps({"global": {"core:version": "1.2.6",
                                          "core:datatype": "ci16_le", "core:sample_rate": 1000},
                                "captures": [{"core:sample_start": 0}], "annotations": []}),
                    encoding="utf-8")
    output = tmp_path / "clip.sigmf-meta"
    output.with_suffix(".sigmf-data").write_bytes(b"occupied")
    before = (meta.read_bytes(), data.read_bytes())
    with pytest.raises(FileExistsError):
        export_clip(meta, 0, 1, output)
    with pytest.raises(ValueError, match="bounds"):
        export_clip(meta, 0, 2, tmp_path / "other.sigmf-meta")
    with pytest.raises(ValueError, match="distinct"):
        export_clip(meta, 0, 1, meta)
    assert (meta.read_bytes(), data.read_bytes()) == before
    assert output.with_suffix(".sigmf-data").read_bytes() == b"occupied"
