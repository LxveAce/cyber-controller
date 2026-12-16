"""Frequency error from recorded spectra. Positive error means the reading is high."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import fmean, stdev

from src.core import antenna_calc

from .spectrum_bins import Peak, SpectrumRow


@dataclass(frozen=True, slots=True)
class NoEstimate:
    reason: str
    global_index: int | None = None


@dataclass(frozen=True, slots=True)
class FrequencyMeasurement:
    source: str
    reference_hz: float
    reference_uncertainty_hz: float
    bin_hz: float
    peaks: tuple[Peak, ...]
    measured_hz: float
    repeatability_hz: float | None
    uncertainty_hz: float

    @property
    def error_hz(self) -> float:
        return self.measured_hz - self.reference_hz

    @property
    def error_ppm(self) -> float:
        return self.error_hz / self.reference_hz * 1e6

    @property
    def uncertainty_ppm(self) -> float:
        return self.uncertainty_hz / self.reference_hz * 1e6

    def antenna_comparison(self, velocity_factor: float = 1.0) -> dict:
        return {
            "reference": antenna_calc.compute(self.reference_hz, "hz", velocity_factor),
            "measured": antenna_calc.compute(self.measured_hz, "hz", velocity_factor),
        }


def _reference_peak(row: SpectrumRow, reference_hz: float, window_hz: float) -> Peak | NoEstimate:
    """Require a local maximum at least 12 dB above the median and no rival within 6 dB."""
    if row.center_hz is None or not math.isfinite(row.center_hz):
        return NoEstimate("missing_center", row.global_index)
    levels = row.power_db
    if not math.isfinite(row.noise_db) or not all(map(math.isfinite, levels)):
        return NoEstimate("invalid_spectrum", row.global_index)
    candidates = []
    for i, level in enumerate(levels):
        if level <= row.noise_db:
            continue
        if level < levels[i - 1] or level < levels[(i + 1) % len(levels)]:
            continue
        hz = row.center_hz + (i - len(levels) // 2) * row.bin_hz
        if hz > 0 and abs(hz - reference_hz) <= window_hz:
            candidates.append(Peak(row.global_index, i, hz, level))
    best = max(candidates, key=lambda p: p.power_db, default=None)
    if best is None or best.power_db < row.noise_db + 12:
        return NoEstimate("missing_peak", row.global_index)
    if any(p is not best and p.power_db >= best.power_db - 6 for p in candidates):
        return NoEstimate("competing_peaks", row.global_index)
    return best


def measure_reference(
    rows: Sequence[SpectrumRow], *, reference: float | str | None, source: str | None,
    window_hz: float, reference_uncertainty_hz: float = 0.0,
) -> FrequencyMeasurement | NoEstimate:
    """Measure independent frames (SpectrumBins alpha=1) from one recording segment.

    Bare reference values are Hz. Search within +/- window_hz of the named reference.
    Repeatability is the sample standard deviation. Standard uncertainty combines
    the standard error of the mean, uniform half-bin rounding and any supplied
    reference uncertainty in quadrature. A persistent bin offset does not average
    away. With one frame only the rounding and reference terms are known.
    Instrument calibration is outside this estimate.
    """
    if not source or not source.strip() or reference is None or not str(reference).strip():
        return NoEstimate("missing_reference")
    reference_hz = antenna_calc.normalize_freq(reference, "hz")
    if not math.isfinite(reference_hz):
        raise ValueError("Reference frequency must be finite.")
    if not math.isfinite(window_hz) or window_hz <= 0:
        raise ValueError("Search half-width must be finite and positive.")
    if not math.isfinite(reference_uncertainty_hz) or reference_uncertainty_hz < 0:
        raise ValueError("Reference uncertainty must be finite and nonnegative.")
    if not rows:
        return NoEstimate("missing_peak")

    first = rows[0]
    size = len(first.power_db)
    if not math.isfinite(first.bin_hz) or first.bin_hz <= 0:
        raise ValueError("Bin width must be finite and positive.")
    peaks = []
    for row in rows:
        if (row.segment != first.segment or row.center_hz != first.center_hz
                or row.bin_hz != first.bin_hz or len(row.power_db) != size
                or (peaks and row.global_index < peaks[-1].global_index + size)):
            return NoEstimate("inconsistent_frames", row.global_index)
        peak = _reference_peak(row, reference_hz, window_hz)
        if isinstance(peak, NoEstimate):
            return peak
        peaks.append(peak)

    readings = [peak.frequency_hz for peak in peaks]
    spread = stdev(readings) if len(readings) > 1 else None
    standard_error = spread / math.sqrt(len(readings)) if spread is not None else 0.0
    uncertainty = math.hypot(standard_error, first.bin_hz / math.sqrt(12), reference_uncertainty_hz)
    return FrequencyMeasurement(
        source.strip(), reference_hz, reference_uncertainty_hz, first.bin_hz,
        tuple(peaks), fmean(readings), spread, uncertainty,
    )
