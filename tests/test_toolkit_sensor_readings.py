"""Synthetic Nexus-TH timings following rtl_433's src/devices/nexus.c."""

import json
from dataclasses import replace
from itertools import chain, repeat

import pytest

from src.core.toolkit.pulse_trace import MAX_INTERVALS, EnvelopeTrace, ir_durations
from src.core.toolkit.sensor_readings import DecodedBurst, Reading, RejectedBurst, decode_pulses

# Independent wire example for the Nexus-TH values in test_sdr_jobs.py.
WORD = "2A90CDF53"
RECORD = {
    "model": "Nexus-TH", "id": 42, "channel": 2, "battery_ok": 1,
    "temperature_C": 20.5, "humidity": 83,
}


def _samples(word):
    yield from repeat(1, 5)
    yield from repeat(0, 40)
    for bit in f"{int(word, 16):036b}":
        yield from repeat(1, 5)
        yield from repeat(0, 10 if bit == "0" else 20)


def _burst(first=WORD, second=WORD):
    trace = EnvelopeTrace(10_000, low=0.2, high=0.8)
    # The rising edge closes the final data gap. Leave the next run outside the burst.
    return trace.feed(chain(_samples(first), _samples(second), [1]))


def test_recorded_envelope_and_decoder_json_agree_in_both_measurements():
    pulses = _burst()
    result = decode_pulses(iter(pulses))
    assert isinstance(result, DecodedBurst)
    assert result.pulses == pulses
    assert result.reading == Reading("recorded pulses", 42, 2, 20.5, 83)
    assert result.reading.protocol == "Nexus-TH"
    assert result.reading.temperature_unit == "°C"
    assert result.reading.humidity_unit == "% RH"
    comparison = result.compare_json(json.dumps(RECORD))
    assert comparison.imported == Reading("decoder JSON", 42, 2, 20.5, 83)
    assert comparison.temperature_matches and comparison.humidity_matches


def test_signed_temperature_and_full_humidity():
    result = decode_pulses(_burst("3C8F85F64", "3C8F85F64"))
    assert result.reading == Reading("recorded pulses", 60, 1, -12.3, 100)


@pytest.mark.parametrize("word, reason", [
    ("2A90CDE53", "fixed bits"),
    ("2A90CDF65", "range"),
    ("2A97FFF53", "range"),
])
def test_identically_damaged_frames_fail_structural_checks(word, reason):
    pulses = _burst(word, word)
    result = decode_pulses(pulses)
    assert isinstance(result, RejectedBurst)
    assert reason in result.reason
    assert result.pulses == pulses


def test_one_changed_data_bit_in_a_plausible_reading_invalidates_the_burst():
    pulses = _burst(WORD, "2A90CDF52")
    result = decode_pulses(pulses)
    assert isinstance(result, RejectedBurst)
    assert "disagree" in result.reason
    assert result.pulses == pulses


@pytest.mark.parametrize("index, change", [
    (0, {"duration_us": 1000}),
    (1, {"duration_us": 2000}),
    (2, {"kind": "unknown"}),
    (3, {"kind": "mark"}),
    (3, {"duration_us": 1500}),
    (3, {"uncertainty_us": 300}),
    (4, {"start_us": 0}),
    (5, {"uncertainty_us": float("nan")}),
    (-1, {"duration_us": float("nan")}),
    (-1, {"complete": False}),
])
def test_bad_timing_stays_viewable(index, change):
    pulses = list(_burst())
    pulses[index] = replace(pulses[index], **change)
    result = decode_pulses(pulses)
    assert isinstance(result, RejectedBurst)
    assert result.reason
    assert result.pulses == tuple(pulses)


def test_unknown_truncated_and_unconfirmed_pulses_have_no_sensor_label():
    burst = _burst()
    for pulses in ((), ir_durations([900, -450, 900]), burst[:-1], burst[:74]):
        result = decode_pulses(pulses)
        assert isinstance(result, RejectedBurst)
        assert result.pulses == pulses
        assert result.reason


def test_pulse_input_is_bounded():
    with pytest.raises(ValueError, match="Too many"):
        decode_pulses(repeat(_burst()[0], MAX_INTERVALS + 1))


@pytest.mark.parametrize("change, temperature_matches, humidity_matches", [
    ({"temperature_C": 20.4}, False, True),
    ({"humidity": 82}, True, False),
    ({"temperature_C": 0, "humidity": 0}, False, False),
])
def test_json_discrepancies_are_independent_and_do_not_change_the_reading(
    change, temperature_matches, humidity_matches,
):
    result = decode_pulses(_burst())
    comparison = result.compare_json(json.dumps({**RECORD, **change, "extra": "ignored"}))
    assert comparison.temperature_matches is temperature_matches
    assert comparison.humidity_matches is humidity_matches
    assert comparison.recorded == result.reading == Reading("recorded pulses", 42, 2, 20.5, 83)


@pytest.mark.parametrize("change", [
    {"model": "unrelated"}, {"channel": 3}, {"id": 41}, {"id": 42.0},
    {"temperature_C": True}, {"temperature_C": "20.5"}, {"temperature_C": float("nan")},
    {"humidity": None}, {"humidity": -1}, {"humidity": 101}, {"humidity": False},
])
def test_invalid_or_unrelated_records_cannot_confirm_a_reading(change):
    with pytest.raises(ValueError):
        decode_pulses(_burst()).compare_json(json.dumps({**RECORD, **change}))


def test_import_requires_one_bounded_unambiguous_json_object():
    result = decode_pulses(_burst())
    record = json.dumps(RECORD)
    for text in ("", "[]", record + record, '{"humidity": 12,' + record[1:],
                 " " * 16_384 + record, "[" * 2000 + "]" * 2000):
        with pytest.raises(ValueError):
            result.compare_json(text)
