from fractions import Fraction

import pytest

from src.core.field.source import SourceRef
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.survey_log import SurveyLog


def packet(ordinal: int = 0, data: bytes = b"frame") -> FramePacket:
    return FramePacket(0, 1, ordinal, 128 + ordinal, 1000, Fraction(1, 1000),
                       105, len(data), data)


def test_two_receivers_keep_observations_and_need_common_evidence_to_match():
    log = SurveyLog()
    a = SourceRef("host_wifi", "receiver-a", via="", hops=None, air=False)
    b = SourceRef("host_wifi", "receiver-b", via="", hops=None, air=False)
    first = log.add_frame("a", packet(), heard_at=10, channel=6,
                          address="AA:BB:CC:DD:EE:FF", source=a, capture="capture-a")
    log.add_frame("b", packet(), heard_at=10.01, channel=6,
                  address="AA:BB:CC:DD:EE:FF", source=b, capture="capture-b")
    assert len(log.frames) == 2
    assert log.matched_events == 0
    assert first.observation.source == a
    assert first.locator.capture == "capture-a"
    assert first.locator.offset == 128

    log.add_frame("a", packet(2, b"different"), heard_at=10.02, channel=6,
                  address="AA:BB:CC:DD:EE:FF", source=a, event_key="same-key")
    log.add_frame("b", packet(3), heard_at=10.02, channel=6,
                  address="AA:BB:CC:DD:EE:FF", source=b, event_key="same-key")
    assert log.matched_events == 0

    matched = SurveyLog()
    matched.add_frame("a", packet(), heard_at=10, channel=6,
                      address="AA:BB:CC:DD:EE:FF", source=a, event_key="shared-1")
    matched.add_frame("b", packet(), heard_at=10.01, channel=6,
                      address="AA:BB:CC:DD:EE:FF", source=b, event_key="shared-1")
    assert len(matched.frames) == 2
    assert matched.matched_events == 1
    assert sum(row.observations for row in matched.channel_counts()) == 2
    matched.add_frame("a", packet(1), heard_at=10.02, channel=6,
                      address="AA:BB:CC:DD:EE:FF", source=a, event_key="shared-1")
    assert matched.frames[-1].duplicate
    assert matched.matched_events == 1
    assert matched.channel_counts()[0].duplicates == 1


def test_unmonitored_time_and_missing_interval_stay_distinct():
    log = SurveyLog()
    log.add_interval("a", 1, 0, 5)
    log.add_interval("a", 1, 5, 7, state="missing")
    assert log.coverage("a", 1, 3) == "dwell"
    assert log.coverage("a", 1, 6) == "missing"
    assert log.coverage("a", 1, 8) == "unknown"
    assert log.coverage("b", 1, 3) == "unknown"
    assert log.channel_counts()[0].dwell_s == 5
    assert log.channel_counts()[0].missing_s == 2
    with pytest.raises(ValueError, match="overlap"):
        log.add_interval("a", 1, 4, 6)
    with pytest.raises(ValueError, match="overlap"):
        log.add_interval("a", 6, 4, 6)


def test_interrupted_log_replays_complete_records_only():
    log = SurveyLog()
    log.add_interval("a", 11, 0, 2)
    item = log.add_frame("a", packet(), heard_at=1, channel=11,
                         address="AA:BB:CC:DD:EE:FF", capture="sample")
    assert item.observation.source.id == "unknown"
    recovered = SurveyLog.replay(log.lines() + '{"version":1,"type":"frame"')
    assert recovered.intervals == log.intervals
    assert recovered.frames == log.frames
    assert recovered.lines() == log.lines()
    assert recovered.coverage("a", 11, 3) == "unknown"
