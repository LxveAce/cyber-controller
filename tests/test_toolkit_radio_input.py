import cmath
import math

import pytest

from src.core.toolkit.audio_decode import AudioDecode
from src.core.toolkit.radio_input import RadioInput, ReceiveBatch
from src.core.toolkit.spectrum_bins import SpectrumBins


class FakeReceiver:
    def __init__(self, batches):
        self.batches = iter(batches)
        self.requests = []
        self.closes = 0

    def read_samples(self, maximum):
        self.requests.append(maximum)
        return next(self.batches)

    def close(self):
        self.closes += 1


def tone(start, count, *, size=8):
    return tuple(cmath.exp(1j * math.tau * n / size) for n in range(start, start + count))


def test_short_transfers_overflow_retune_and_independent_consumers():
    receiver = FakeReceiver([
        ReceiveBatch(tone(0, 8), 8000, 100_000),
        ReceiveBatch(tone(8, 4), 8000, 100_000),
        ReceiveBatch(tone(12, 8), 8000, 100_000, missing_samples=3),
        ReceiveBatch(tone(20, 8), 8000, 200_000),
    ])
    radio = RadioInput(receiver, max_blocks=2)
    spectrum_cursor = radio.cursor()
    audio_cursor = radio.cursor()
    spectrum = SpectrumBins(fft_size=8, alpha=1)
    audio = AudioDecode("nfm", output_rate=8000)

    first = radio.pump(8)
    assert first.global_index == 0
    spectrum.feed(spectrum_cursor.read())
    assert audio.decode(audio_cursor.read())

    assert radio.pump(8).samples == tone(8, 4)
    spectrum.feed(spectrum_cursor.read())
    third = radio.pump(8)
    assert (third.global_index, third.gap_before) == (15, 3)
    spectrum.feed(spectrum_cursor.read())
    fourth = radio.pump(8)
    assert fourth.frequency == 200_000
    spectrum.feed(spectrum_cursor.read())

    delayed = audio_cursor.read()
    assert delayed.global_index == 15
    assert delayed.gap_before == 7
    assert audio_cursor.lost_samples == 4
    audio.decode(delayed)
    assert audio.discontinuities == 1
    assert audio_cursor.read().frequency == 200_000
    assert spectrum_cursor.read() is None
    assert [row.global_index for row in spectrum.rows] == [0, 15, 23]
    assert [row.segment for row in spectrum.rows] == [0, 1, 2]
    assert [row.peak.frequency_hz for row in spectrum.rows] == [101_000, 101_000, 201_000]
    assert radio.short_transfers == 1
    assert radio.overflow_samples == 3
    assert receiver.requests == [8] * 4

    audio_cursor.close()
    audio_cursor.close()
    assert receiver.closes == 0
    spectrum_cursor.close()
    spectrum_cursor.close()
    assert receiver.closes == 1
    with pytest.raises(RuntimeError, match="closed"):
        radio.pump(8)


def test_empty_overflow_is_carried_to_next_block_and_invalid_transfer_is_atomic():
    receiver = FakeReceiver([
        ReceiveBatch((), 8000, None, missing_samples=2),
        ReceiveBatch((1 + 0j,), math.nan, None),
        ReceiveBatch((1 + 0j,), 8000, None),
    ])
    radio = RadioInput(receiver)
    cursor = radio.cursor()
    assert radio.pump(4) is None
    with pytest.raises(ValueError, match="invalid receiver transfer"):
        radio.pump(4)
    block = radio.pump(4)
    assert (block.global_index, cursor.read().gap_before) == (2, 2)
    assert radio.overflow_samples == 2
    cursor.close()
    assert receiver.closes == 1


def test_slow_cursor_counts_only_evicted_iq_samples():
    receiver = FakeReceiver([ReceiveBatch((complex(n),) * 3, 8000, None) for n in range(4)])
    radio = RadioInput(receiver, max_blocks=1)
    cursor = radio.cursor()
    for _ in range(4):
        radio.pump(3)
    block = cursor.read()
    assert (block.global_index, block.gap_before, cursor.lost_samples) == (9, 9, 9)
    cursor.close()
