"""Offline mono audio decoding from blocks of complex radio samples."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path
from typing import Iterable

from .sample_blocks import SampleBlock


class AudioDecode:
    """Stream AM or FM IQ into level-controlled, resampled mono PCM floats."""

    _DEVIATION = {"nfm": 5_000.0, "wfm": 75_000.0}

    def __init__(
        self,
        mode: str,
        *,
        output_rate: int = 48_000,
        level: float = 1.0,
        deviation_hz: float | None = None,
    ) -> None:
        if mode not in ("am", "nfm", "wfm"):
            raise ValueError("mode must be am, nfm, or wfm")
        if type(output_rate) is not int or not 1 <= output_rate <= 192_000:
            raise ValueError("output_rate must be between 1 and 192000")
        if not math.isfinite(level) or level < 0:
            raise ValueError("level must be finite and nonnegative")
        if deviation_hz is not None and (not math.isfinite(deviation_hz) or deviation_hz <= 0):
            raise ValueError("deviation_hz must be finite and positive")
        self.mode = mode
        self.output_rate = output_rate
        self.level = level
        self.deviation_hz = deviation_hz if deviation_hz is not None else self._DEVIATION.get(mode)
        self.discontinuities = 0
        self._expected_index: int | None = None
        self._input_rate: float | None = None
        self._reset_segment()

    def _reset_segment(self) -> None:
        self._input_count = 0
        self._output_count = 0
        self._previous_iq: complex | None = None
        self._previous_audio = 0.0
        self._filtered = 0.0
        self._dc: float | None = None

    def _demodulate(self, sample: complex, rate: float) -> float:
        if self.mode == "am":
            envelope = abs(sample)
            if self._dc is None:
                self._dc = envelope
            self._dc += (1 - math.exp(-2 * math.pi * 20 / rate)) * (envelope - self._dc)
            return (envelope - self._dc) / max(abs(self._dc), 1e-12)
        previous = self._previous_iq
        self._previous_iq = sample
        if previous is None or not previous or not sample:
            return 0.0
        turn = sample * previous.conjugate()
        return math.atan2(turn.imag, turn.real) * rate / (2 * math.pi * self.deviation_hz)

    def decode(self, block: SampleBlock) -> tuple[float, ...]:
        """Consume one block; consecutive calls preserve phase and resampler timing."""
        rate = block.sample_rate
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("sample_rate must be finite and positive")
        if any(not math.isfinite(v.real) or not math.isfinite(v.imag) for v in block.samples):
            raise ValueError("nonfinite IQ sample")
        pcm: list[float] = []
        if self._expected_index is not None and (
            block.gap_before or block.global_index != self._expected_index or rate != self._input_rate
        ):
            pcm.extend(self.finish())
            self.discontinuities += 1
            self._reset_segment()
        self._input_rate = rate
        self._expected_index = block.global_index + len(block.samples)
        alpha = 1 - math.exp(-2 * math.pi * min(self.output_rate * 0.4, rate * 0.4) / rate)
        for sample in block.samples:
            audio = self._demodulate(sample, rate)
            self._filtered += alpha * (audio - self._filtered)
            index = self._input_count
            while self._output_count * rate <= index * self.output_rate:
                position = self._output_count * rate / self.output_rate
                fraction = position - (index - 1)
                if index == 0:
                    value = self._filtered
                else:
                    value = self._previous_audio + fraction * (self._filtered - self._previous_audio)
                pcm.append(max(-1.0, min(1.0, value * self.level)))
                self._output_count += 1
            self._previous_audio = self._filtered
            self._input_count += 1
        return tuple(pcm)

    def finish(self) -> tuple[float, ...]:
        """Emit samples whose interpolation needs the last input sample."""
        if self._input_rate is None or self._input_count == 0:
            return ()
        pcm: list[float] = []
        while self._output_count * self._input_rate < self._input_count * self.output_rate:
            pcm.append(max(-1.0, min(1.0, self._filtered * self.level)))
            self._output_count += 1
        return tuple(pcm)

    def save_wav(self, path: str | Path, samples: Iterable[float]) -> int:
        """Write signed 16-bit mono PCM to a local WAV file and return its frame count."""
        count = 0
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(self.output_rate)
            for sample in samples:
                if not math.isfinite(sample):
                    raise ValueError("nonfinite audio sample")
                quantized = round(max(-1.0, min(1.0, sample)) * 32767)
                output.writeframesraw(struct.pack("<h", quantized))
                count += 1
        return count
