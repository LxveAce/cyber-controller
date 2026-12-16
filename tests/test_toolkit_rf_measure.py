"""Synthetic recordings with a 100 MHz reference and 100 Hz bins."""

import cmath
import math
from dataclasses import replace

import pytest

from src.core import antenna_calc
from src.core.toolkit.rf_measure import FrequencyMeasurement, NoEstimate, measure_reference
from src.core.toolkit.sample_blocks import SampleBlock
from src.core.toolkit.spectrum_bins import SpectrumBins


def spectra(*frames, center=100_000_000):
    size = 64
    spectrum = SpectrumBins(fft_size=size, alpha=1)
    for i, tones in enumerate(frames):
        samples = tuple(
            sum(amplitude * cmath.exp(1j * math.tau * offset * n / size)
                for offset, amplitude in tones)
            for n in range(size)
        )
        start = i * size
        spectrum.feed(SampleBlock(start, start, 8 * start, 6400, center, samples, (), 0))
    return spectrum.rows


def measure(rows, **changes):
    options = dict(reference="100 MHz", source="synthetic tone", window_hz=1000)
    return measure_reference(rows, **{**options, **changes})


@pytest.mark.parametrize("offset", [-10, 0, 7])
def test_signed_error_and_resolution_floor(offset):
    rows = spectra(*[[(offset, 1)]] * 3)
    result = measure(rows)
    assert isinstance(result, FrequencyMeasurement)
    assert result.source == "synthetic tone"
    assert result.peaks == tuple(row.peak for row in rows)
    assert result.measured_hz == 100_000_000 + 100 * offset
    assert result.error_hz == 100 * offset
    assert result.error_ppm == pytest.approx(offset)
    assert result.repeatability_hz == 0
    assert result.uncertainty_hz == pytest.approx(100 / math.sqrt(12))


def test_scatter_of_readings_and_uncertainty_of_mean_are_distinct():
    rows = spectra([(-4, 1)], [(-3, 1)], [(-2, 1)])
    result = measure(rows, reference_uncertainty_hz=20)
    assert result.error_ppm == pytest.approx(-3)
    assert result.repeatability_hz == pytest.approx(100)
    expected = math.sqrt(100**2 / 3 + 100**2 / 12 + 20**2)
    assert result.uncertainty_hz == pytest.approx(expected)
    assert result.uncertainty_ppm == pytest.approx(expected / 100)


def test_one_reading_has_no_repeatability():
    result = measure(spectra([(3, 1), (20, 2)]))
    assert result.error_hz == 300
    assert result.repeatability_hz is None
    assert result.uncertainty_hz == pytest.approx(100 / math.sqrt(12))


@pytest.mark.parametrize("reference", [100_000_000, "100000 kHz", "100 MHz", "0.1 GHz"])
def test_same_frequency_preserves_antenna_dimensions(reference):
    result = measure(spectra([(8, 1)]), reference=reference)
    lengths = result.antenna_comparison(velocity_factor=0.95)
    assert lengths["reference"] == antenna_calc.compute(100, "mhz", 0.95)
    assert lengths["measured"] == antenna_calc.compute(100_000_800, "hz", 0.95)
    quarter = lengths["measured"]["elements"]["quarter"]
    assert quarter["cm"] == pytest.approx(quarter["in"] * 2.54, abs=0.02)
    assert result.error_ppm == pytest.approx(8)


@pytest.mark.parametrize("changes", [
    {"reference": None}, {"reference": " "}, {"source": ""}, {"source": None},
])
def test_missing_reference_or_source_suppresses_estimate(changes):
    assert measure(spectra([(1, 1)]), **changes) == NoEstimate("missing_reference")


def test_missing_or_ambiguous_frame_invalidates_the_whole_series():
    clean = [(2, 1)]
    for missing in ([], [(14, 1)]):
        assert measure(spectra(clean, missing, clean)) == NoEstimate("missing_peak", 64)
    competing = [(2, 1), (-4, 0.8)]
    assert measure(spectra(clean, competing, clean)) == NoEstimate("competing_peaks", 64)
    assert measure(()) == NoEstimate("missing_peak")


def test_weak_secondary_peak_and_hann_shoulders_are_not_competitors():
    result = measure(spectra([(2, 1), (-4, 0.1)]))
    assert result.error_hz == 200


def test_close_rival_counts_even_below_the_primary_detection_threshold():
    row, = spectra([(2, 1)])

    def reading(noise, rival):
        levels = [noise] * len(row.power_db)
        levels[34] = 0
        levels[28] = rival
        return measure((replace(row, power_db=tuple(levels), noise_db=noise),))

    assert reading(-12, -6) == NoEstimate("competing_peaks", 0)
    assert reading(-12, -6.1).error_hz == 200
    assert reading(-11.9, -6.1) == NoEstimate("missing_peak", 0)


def test_nonfinite_power_cannot_hide_a_competing_peak():
    row, = spectra([(2, 1)])
    levels = list(row.power_db)
    levels[28] = math.nan
    assert measure((replace(row, power_db=tuple(levels)),)) == NoEstimate("invalid_spectrum", 0)


def test_relative_spectrum_cannot_establish_absolute_error():
    rows = spectra([(5, 1)], center=None)
    assert measure(rows, reference="500 Hz") == NoEstimate("missing_center", 0)


def test_repeated_frames_and_segment_changes_cannot_reduce_uncertainty():
    first, second = spectra([(2, 1)], [(3, 1)])
    assert measure((first, first)) == NoEstimate("inconsistent_frames", 0)
    assert measure((first, replace(second, segment=1))) == NoEstimate("inconsistent_frames", 64)


@pytest.mark.parametrize("changes", [
    {"reference": 0}, {"reference": "nan MHz"}, {"reference": math.inf},
    {"window_hz": 0}, {"window_hz": math.nan},
    {"reference_uncertainty_hz": -1}, {"reference_uncertainty_hz": math.inf},
])
def test_invalid_measurement_inputs(changes):
    with pytest.raises(ValueError):
        measure(spectra([(1, 1)]), **changes)
