import cmath
import math
import wave

import pytest

from src.core.toolkit.audio_decode import AudioDecode
from src.core.toolkit.sample_blocks import SampleBlock


def block(start, rate, samples, *, gap=0):
    return SampleBlock(start, start, 0, rate, None, tuple(samples), (), gap)


def iq_tone(mode, rate, count, audio_hz):
    if mode == "am":
        return [complex(1 + 0.5 * math.sin(2 * math.pi * audio_hz * n / rate), 0)
                for n in range(count)]
    deviation = 2_000 if mode == "nfm" else 40_000
    phase = 0.0
    samples = []
    for n in range(count):
        phase += 2 * math.pi * deviation * math.sin(2 * math.pi * audio_hz * n / rate) / rate
        samples.append(cmath.exp(1j * phase))
    return samples


def peak_bin(values):
    data = list(map(complex, values))
    size = len(data)
    index = 0
    for j in range(1, size):
        bit = size >> 1
        while index & bit:
            index ^= bit
            bit >>= 1
        index ^= bit
        if j < index:
            data[j], data[index] = data[index], data[j]
    step = 2
    while step <= size:
        turn = cmath.exp(-2j * math.pi / step)
        for offset in range(0, size, step):
            factor = 1
            for j in range(step // 2):
                left = data[offset + j]
                right = factor * data[offset + j + step // 2]
                data[offset + j] = left + right
                data[offset + j + step // 2] = left - right
                factor *= turn
        step *= 2
    return max(range(1, size // 2), key=lambda k: abs(data[k]))


@pytest.mark.parametrize("mode,rate", [("am", 48_000), ("nfm", 48_000), ("wfm", 240_000)])
def test_tone_and_sample_count_across_blocks(mode, rate):
    output_rate = 8_000
    expected_count = 1024
    audio_hz = 125
    samples = iq_tone(mode, rate, rate * expected_count // output_rate, audio_hz)
    decoder = AudioDecode(mode, output_rate=output_rate)
    pcm = []
    for start in range(0, len(samples), 173):
        pcm.extend(decoder.decode(block(start, rate, samples[start:start + 173])))
    pcm.extend(decoder.finish())
    assert len(pcm) == expected_count
    assert abs(peak_bin(pcm) - audio_hz * expected_count / output_rate) <= 1
    assert max(map(abs, pcm)) > 0.1
    assert decoder.discontinuities == 0


def test_gap_resets_phase_and_resampler_state():
    rate = 48_000
    tone = iq_tone("nfm", rate, 600, 400)
    decoder = AudioDecode("nfm", output_rate=8_000)
    first = decoder.decode(block(0, rate, tone[:300]))
    second = decoder.decode(block(400, rate, tone[300:], gap=100)) + decoder.finish()
    fresh = AudioDecode("nfm", output_rate=8_000)
    assert second == fresh.decode(block(400, rate, tone[300:])) + fresh.finish()
    assert len(first) + len(second) == 100
    assert decoder.discontinuities == 1


def test_level_and_wav_output(tmp_path):
    rate = 48_000
    samples = iq_tone("am", rate, 480, 500)
    normal = AudioDecode("am", output_rate=8_000)
    quiet = AudioDecode("am", output_rate=8_000, level=0.25)
    a = normal.decode(block(0, rate, samples)) + normal.finish()
    b = quiet.decode(block(0, rate, samples)) + quiet.finish()
    assert b == pytest.approx(tuple(value * 0.25 for value in a))
    path = tmp_path / "decoded.wav"
    assert quiet.save_wav(path, b) == len(b)
    with wave.open(str(path), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()) == (
            1, 2, 8_000, len(b)
        )
        assert len(audio.readframes(len(b))) == len(b) * 2


def test_am_level_is_independent_of_iq_storage_scale():
    samples = iq_tone("am", 48_000, 480, 500)
    plain = AudioDecode("am", output_rate=8_000)
    scaled = AudioDecode("am", output_rate=8_000)
    a = plain.decode(block(0, 48_000, samples)) + plain.finish()
    b = scaled.decode(block(0, 48_000, [20 * value for value in samples])) + scaled.finish()
    assert b == pytest.approx(a)


def test_fractional_rate_has_exact_frame_count():
    decoder = AudioDecode("am", output_rate=16_000)
    samples = iq_tone("am", 44_100, 441, 1_000)
    pcm = decoder.decode(block(0, 44_100, samples[:77]))
    pcm += decoder.decode(block(77, 44_100, samples[77:])) + decoder.finish()
    assert len(pcm) == 160


def test_invalid_input_rejected():
    with pytest.raises(ValueError, match="mode"):
        AudioDecode("ssb")
    with pytest.raises(ValueError, match="level"):
        AudioDecode("am", level=float("nan"))
    decoder = AudioDecode("nfm")
    with pytest.raises(ValueError, match="nonfinite IQ"):
        decoder.decode(block(0, 48_000, [complex(float("inf"), 0)]))
