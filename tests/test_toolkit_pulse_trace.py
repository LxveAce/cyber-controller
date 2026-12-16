import pytest

from src.core.toolkit.pulse_trace import EnvelopeTrace, PulseInterval, ir_durations


def test_envelope_recovers_pulses_across_chunks_and_preserves_tail():
    trace = EnvelopeTrace(1_000_000, low=0.2, high=0.8)
    assert trace.feed([0.0, 0.0, 1.0]) == (
        PulseInterval("space", 0.0, 2.0, 1.0, True),
    )
    assert trace.feed([1.0, 0.5, 0.5]) == (
        PulseInterval("mark", 2.0, 2.0, 1.0, True),
    )
    assert trace.feed([0.0]) == (
        PulseInterval("unknown", 4.0, 2.0, 1.0, True),
    )
    assert trace.finish() == PulseInterval("space", 6.0, 1.0, 1.0, False)
    with pytest.raises(ValueError, match="closed"):
        trace.feed([1.0])


def test_empty_trace_and_invalid_envelope():
    assert EnvelopeTrace(1000, low=0.1, high=0.9).finish() is None
    for rate, low, high in [(0, 0.1, 0.9), (1000, 1, 1), (1000, -1, 1)]:
        with pytest.raises(ValueError):
            EnvelopeTrace(rate, low=low, high=high)
    trace = EnvelopeTrace(1000, low=0.1, high=0.9)
    with pytest.raises(ValueError, match="finite"):
        trace.feed([float("nan")])
    with pytest.raises(ValueError, match="maximum duration"):
        trace.feed([1.0] * 10_001)


def test_ir_durations_preserve_signed_polarity_units_and_incomplete_tail():
    assert ir_durations([900, -450, 900], resolution_us=2, incomplete_tail=True) == (
        PulseInterval("mark", 0.0, 900.0, 2.0, True),
        PulseInterval("space", 900.0, 450.0, 2.0, True),
        PulseInterval("mark", 1350.0, 900.0, 2.0, False),
    )
    assert ir_durations([]) == ()


@pytest.mark.parametrize("durations", [[0], [10_000_001], [10, 20], [True], [1.5]])
def test_ir_rejects_impossible_durations(durations):
    with pytest.raises(ValueError):
        ir_durations(durations)


def test_ir_rejects_impossible_resolution_and_total_time():
    with pytest.raises(ValueError):
        ir_durations([1], resolution_us=0)
    with pytest.raises(ValueError, match="exceeds limit"):
        ir_durations([10_000_000, -10_000_000] * 181)
