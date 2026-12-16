import cmath
import json
import math
import struct

import pytest

from src.core.toolkit.sample_blocks import SampleBlock, SampleBlocks
from src.core.toolkit.spectrum_bins import SpectrumBins


def block(start, samples, *, gap=0, rate=8000, center=None):
    return SampleBlock(start, start, start * 8, rate, center, tuple(samples), (), gap)


@pytest.mark.parametrize("offset", [-11, 7])
def test_saved_tone_has_the_same_waterfall_across_chunk_sizes(tmp_path, offset):
    size = 64
    center = 100_000_000
    meta = tmp_path / "tone.sigmf-meta"
    meta.write_text(json.dumps({
        "global": {"core:version": "1.2.6", "core:datatype": "cf32_le", "core:sample_rate": 8000},
        "captures": [{"core:sample_start": 0, "core:global_index": 13, "core:frequency": center}],
        "annotations": [],
    }), encoding="utf-8")
    tone = [cmath.exp(1j * math.tau * offset * n / size) for n in range(size)]
    frame = b"".join(struct.pack("<ff", x.real, x.imag) for x in tone)
    meta.with_suffix(".sigmf-data").write_bytes(frame * 4 + frame[:24])

    def analyze(chunk):
        spectrum = SpectrumBins(fft_size=size)
        for part in SampleBlocks(meta, block_samples=chunk):
            spectrum.feed(part)
        return spectrum.rows

    rows = analyze(9)
    assert rows == analyze(145)
    assert [row.global_index for row in rows] == [13, 77, 141, 205]
    for row in rows:
        assert row.bin_hz == 125
        assert row.peak.bin_index == size // 2 + offset
        assert row.peak.frequency_hz == center + offset * row.bin_hz
        assert row.peak.power_db == pytest.approx(0, abs=1e-6)
        assert row.power_db[row.peak.bin_index - 1] == pytest.approx(-6.0206, abs=1e-4)


def test_all_bins_match_a_direct_windowed_fourier_sum():
    samples = (1j, 2-3j, -0.5j, 1, 3+4j, 0, 2j, -1)
    size = len(samples)
    spectrum = SpectrumBins(fft_size=size)
    spectrum.feed(block(0, samples))
    row, = spectrum.rows
    window = [math.sin(math.pi * n / size) ** 2 for n in range(size)]
    expected = []
    for k in range(-size // 2, size // 2):
        value = sum(x * window[n] * cmath.exp(-1j * math.tau * k * n / size)
                    for n, x in enumerate(samples)) / sum(window)
        expected.append(abs(value) ** 2)
    assert row.power_db == pytest.approx([10 * math.log10(p) for p in expected])
    assert row.noise_db == pytest.approx(10 * math.log10(sum(sorted(expected)[3:5]) / 2))


@pytest.mark.parametrize("change", [
    {"gap": 2}, {"start": 100}, {"center": 100_000}, {"rate": 16000},
])
def test_discontinuity_breaks_partial_frame_and_linear_power_average(change):
    spectrum = SpectrumBins(fft_size=8, alpha=0.25)
    spectrum.feed(block(0, [1] * 8 + [0] * 8 + [1] * 5))
    first, second = spectrum.rows
    assert first.peak.power_db == pytest.approx(0)
    assert second.peak.power_db == pytest.approx(10 * math.log10(0.75))

    params = {"start": 21, **change}
    spectrum.feed(block(samples=[0] * 3, **params))
    assert spectrum.rows == (first, second)
    spectrum.feed(block(params["start"] + 3, [0] * 5, rate=params.get("rate", 8000),
                        center=params.get("center")))
    prior, averaged, silent = spectrum.rows
    assert (prior, averaged) == (first, second)
    assert spectrum.peak_history == (first.peak, second.peak)
    assert spectrum.dropped == 0
    assert silent.global_index == params["start"]
    assert silent.segment == first.segment + 1
    assert silent.power_db == (-240.0,) * 8
    assert silent.noise_db == -240.0
    assert silent.peak is None


def test_waterfall_and_peak_history_keep_only_newest_rows_and_count_losses():
    spectrum = SpectrumBins(fft_size=8, max_rows=2, alpha=1)
    for i, k in enumerate((0, 1, -4, 3, -2)):
        spectrum.feed(block(8 * i, [cmath.exp(1j * math.tau * k * n / 8) for n in range(8)]))
        assert spectrum.dropped == max(0, i - 1)
    assert [row.global_index for row in spectrum.rows] == [24, 32]
    assert spectrum.peak_history == tuple(row.peak for row in spectrum.rows)
    assert [p.frequency_hz for p in spectrum.peak_history] == [3000, -2000]


@pytest.mark.parametrize("options", [
    {"fft_size": 2}, {"fft_size": 12}, {"fft_size": 131072}, {"max_rows": 0},
    {"max_rows": 1.5}, {"alpha": 0}, {"alpha": 1.1}, {"alpha": math.nan},
])
def test_invalid_configuration(options):
    with pytest.raises(ValueError):
        SpectrumBins(**options)


@pytest.mark.parametrize("invalid", [
    block(4, [complex(0, math.nan)]), block(4, [1], rate=0), block(4, [1], center=math.inf),
])
def test_rejected_block_leaves_partial_frame_intact(invalid):
    spectrum = SpectrumBins(fft_size=8)
    spectrum.feed(block(0, [1] * 4))
    with pytest.raises(ValueError):
        spectrum.feed(invalid)
    spectrum.feed(block(4, [1] * 4))
    row, = spectrum.rows
    assert row.peak.frequency_hz == 0
    assert row.peak.power_db == pytest.approx(0)
