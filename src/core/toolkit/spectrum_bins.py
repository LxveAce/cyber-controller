"""Windowed spectra of saved complex samples, in dB relative to amplitude one."""

import cmath
import math
from dataclasses import dataclass
from statistics import median

from src.core.field.files import LiveRing

from .sample_blocks import SampleBlock


@dataclass(frozen=True, slots=True)
class Peak:
    global_index: int
    bin_index: int
    frequency_hz: float
    power_db: float


@dataclass(frozen=True, slots=True)
class SpectrumRow:
    """Bins increase from negative to positive offset, with DC at the midpoint.

    Frequencies are offsets in Hz when the recording has no center frequency.
    The noise estimate is the median bin power. Silence bottoms out at -240 dB.
    """

    global_index: int
    segment: int
    center_hz: float | None
    bin_hz: float
    power_db: tuple[float, ...]
    noise_db: float
    peak: Peak | None


def _db(power: float) -> float:
    return 10 * math.log10(max(power, 1e-24))


class SpectrumBins:
    """Feed consecutive SampleBlocks to build a bounded waterfall.

    Each complete, non-overlapping frame gets a periodic Hann window.
    alpha weights the latest frame in an exponential average of linear power.
    Set it to one for independent frames. Gaps and changes of frequency or
    sample rate start a new segment with no partial frame or prior average.
    """

    def __init__(self, *, fft_size: int = 1024, max_rows: int = 128, alpha: float = 0.5):
        if type(fft_size) is not int or not 4 <= fft_size <= 65536 or fft_size & (fft_size - 1):
            raise ValueError("fft_size must be a power of two from 4 to 65536")
        if type(max_rows) is not int or max_rows < 1:
            raise ValueError("max_rows must be a positive integer")
        if not 0 < alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        self._alpha = alpha
        self._rows = LiveRing(max_rows)
        self._pending: list[complex] = []
        self._average: list[float] | None = None
        self._expected: tuple[int, float, float | None] | None = None
        self._segment = 0

        bits = fft_size.bit_length() - 1
        self._order = [int(f"{i:0{bits}b}"[::-1], 2) for i in range(fft_size)]
        self._window = [(1 - math.cos(math.tau * i / fft_size)) / fft_size for i in self._order]
        self._roots = [cmath.exp(-1j * math.tau * i / fft_size) for i in range(fft_size // 2)]

    @property
    def rows(self) -> tuple[SpectrumRow, ...]:
        return tuple(self._rows.items())

    @property
    def peak_history(self) -> tuple[Peak, ...]:
        return tuple(row.peak for row in self.rows if row.peak is not None)

    @property
    def dropped(self) -> int:
        return self._rows.dropped

    def feed(self, block: SampleBlock) -> None:
        """Consume a block, retaining any incomplete frame for the next call."""
        rate, center = block.sample_rate, block.frequency
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("sample_rate must be finite and positive")
        if center is not None and not math.isfinite(center):
            raise ValueError("frequency must be finite")
        if any(not cmath.isfinite(value) for value in block.samples):
            raise ValueError("nonfinite IQ sample")

        start = block.global_index
        if self._expected is not None and (block.gap_before or self._expected != (start, rate, center)):
            self._pending.clear()
            self._average = None
            self._segment += 1
        self._expected = (start + len(block.samples), rate, center)
        size = len(self._order)
        for end, sample in enumerate(block.samples, start + 1):
            self._pending.append(sample)
            if len(self._pending) == size:
                self._rows.add(self._row(end - size, rate / size, center))
                self._pending.clear()

    def _fft_power(self) -> list[float]:
        """Radix-2 FFT with bit-reversed input and coherent gain correction."""
        values = [self._pending[i] * w for i, w in zip(self._order, self._window)]
        size = len(values)
        half = 1
        while half < size:
            stride = size // (2 * half)
            for base in range(0, size, 2 * half):
                for j in range(half):
                    i = base + j
                    even = values[i]
                    odd = values[i + half] * self._roots[j * stride]
                    values[i], values[i + half] = even + odd, even - odd
            half *= 2
        mid = size // 2
        return [abs(x) ** 2 for x in values[mid:] + values[:mid]]

    def _row(self, start: int, bin_hz: float, center: float | None) -> SpectrumRow:
        power = self._fft_power()
        if self._average is not None and self._alpha < 1:
            power = [self._alpha * new + (1 - self._alpha) * old
                     for new, old in zip(power, self._average)]
        self._average = power
        levels = tuple(map(_db, power))
        index = max(range(len(power)), key=power.__getitem__)
        peak = None
        if power[index] > 1e-24:
            hz = (center or 0.0) + (index - len(power) // 2) * bin_hz
            peak = Peak(start, index, hz, levels[index])
        return SpectrumRow(start, self._segment, center, bin_hz, levels, _db(median(power)), peak)
