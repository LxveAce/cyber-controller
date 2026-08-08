"""CSI parsing and capability labels can be checked without hardware. These tests can't establish
what the radio actually senses.
"""
from __future__ import annotations

import re
from pathlib import Path

from src.core import sensing as S

_NODE_INO = Path(__file__).resolve().parents[1] / "firmware" / "node" / "node.ino"


def test_presence_and_motion_are_proven():
    assert S.capability_tier("presence") == S.PROVEN
    assert S.capability_tier("motion") == S.PROVEN
    assert S.is_supported("presence") and S.is_supported("motion")


def test_zone_breathing_peoplecount_are_experimental():
    for k in ("zone_localization", "breathing", "people_count", "gesture"):
        assert S.capability_tier(k) == S.EXPERIMENTAL, k
        assert S.is_supported(k), k


def test_imaging_pose_throughwall_gaitid_are_not_supported():
    for k in ("imaging", "pose", "through_wall", "multi_person_separation", "gait_id",
              "metric_tracking"):
        assert S.capability_tier(k) == S.NOT_SUPPORTED, k
        assert not S.is_supported(k), k


def test_unknown_capability_is_not_supported():
    assert S.capability_tier("x-ray_vision") is None
    assert S.is_supported("x-ray_vision") is False


def test_table_is_internally_consistent():
    keys = [c.key for c in S.SENSING_TIERS]
    assert len(keys) == len(set(keys))
    assert all(c.tier in (S.PROVEN, S.EXPERIMENTAL, S.NOT_SUPPORTED) for c in S.SENSING_TIERS)
    assert all(c.label and c.note for c in S.SENSING_TIERS)


def test_parse_a_normal_verdict():
    v = S.parse_verdict("csi presence=1 motion=0.42 conf=0.82", node_id="n3")
    assert v is not None
    assert v.presence is True and v.motion == 0.42 and v.confidence == 0.82
    assert v.tier == S.PROVEN and v.node_id == "n3"


def test_presence_zero_and_falsey_forms():
    assert S.parse_verdict("csi presence=0 motion=0 conf=0.9").presence is False
    assert S.parse_verdict("csi presence=false").presence is False
    assert S.parse_verdict("csi presence=1").presence is True


def test_motion_and_conf_are_clamped():
    v = S.parse_verdict("csi presence=1 motion=9.9 conf=-3")
    assert v.motion == 1.0 and v.confidence == 0.0


def test_confidence_accepts_long_key_and_node_token():
    v = S.parse_verdict("csi presence=1 confidence=0.5 node=kitchen")
    assert v.confidence == 0.5 and v.node_id == "kitchen"


def test_tolerant_on_junk():
    assert S.parse_verdict("") is None
    assert S.parse_verdict("not a verdict line") is None
    assert S.parse_verdict("csi motion=0.3") is None
    assert S.parse_verdict("csi presence=x motion=nan conf=y") is None
    assert S.parse_verdict("flock camera=1") is None          # a different protocol's line


def test_explicit_node_id_arg_wins_over_token():
    v = S.parse_verdict("csi presence=1 node=fromline", node_id="fromarg")
    assert v.node_id == "fromarg"


def test_verdict_fits_nodelink():
    assert S.verdict_fits_nodelink("csi presence=1 motion=0.42 conf=0.82") is True
    assert S.verdict_fits_nodelink("x" * S.NODELINK_MAX_PLAINTEXT) is True
    assert S.verdict_fits_nodelink("x" * (S.NODELINK_MAX_PLAINTEXT + 1)) is False
    assert S.NODELINK_MAX_PLAINTEXT == 219                                    # node_crypto cap


# Read the format from node.ino so changes on either side of the wire are visible here.
def test_node_firmware_emits_a_host_parseable_verdict():
    src = _NODE_INO.read_text(encoding="utf-8")
    m = re.search(r'snprintf\(line,[^,]+,\s*\n?\s*"([^"]*csi[^"]*)"', src)
    assert m, "could not find the CSI verdict snprintf format in node.ino"
    fmt = m.group(1)
    assert "presence=%d" in fmt and "motion=%.2f" in fmt and "conf=%.2f" in fmt
    line = fmt.replace("presence=%d", "presence=1").replace("motion=%.2f", "motion=0.42") \
              .replace("conf=%.2f", "conf=0.82")
    v = S.parse_verdict(line, node_id="1")
    assert v is not None and v.presence is True
    assert abs(v.motion - 0.42) < 1e-6 and abs(v.confidence - 0.82) < 1e-6
    assert v.tier == S.PROVEN
    # The firmware uses line[48] and the sealed frame allows 219 bytes.
    assert S.verdict_fits_nodelink(line)


def test_node_firmware_idle_verdict_parses():
    v = S.parse_verdict("csi presence=0 motion=0.00 conf=0.00", node_id="1")
    assert v is not None and v.presence is False
    assert v.motion == 0.0 and v.confidence == 0.0
