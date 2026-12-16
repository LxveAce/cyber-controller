from src.core.aircraft import modes
from src.core.toolkit.air_frames import beast_frames, iq_frames


FRAMES = (
    bytes.fromhex("8D40621D58C382D690C8AC2863A7"),
    bytes.fromhex("8D40621D58C386435CC412692AD6"),
)
PREAMBLE = (1, 0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0)


def _iq(frame):
    chips = list(PREAMBLE)
    for byte in frame:
        for shift in range(7, -1, -1):
            bit = (byte >> shift) & 1
            chips.extend((bit, 1 - bit))
    return [complex(chip, 0) for chip in chips]


def _beast(frame, ticks):
    body = ticks.to_bytes(6, "big") + b"\x1a" + frame
    kind = b"\x32" if len(frame) == 7 else b"\x33"
    return b"\x1a" + kind + body.replace(b"\x1a", b"\x1a\x1a")


def test_generated_pair_reaches_existing_decoder_once_per_source(monkeypatch):
    original = modes.decode
    calls = []

    def observe(frame, now):
        calls.append((frame, now))
        return original(frame, now)

    monkeypatch.setattr(modes, "decode", observe)
    iq = iq_frames(_iq(FRAMES[0]) + _iq(FRAMES[1]), 2_000_000, 100.0)
    beast = beast_frames(_beast(FRAMES[0], 12_000_000) +
                         _beast(FRAMES[1], 24_000_000), 100.0)
    assert [item.status for item in iq + beast] == ["valid"] * 4
    assert [item.message.icao for item in iq + beast] == ["40621D"] * 4
    assert [item.frame_hex for item in iq] == [frame.hex().upper() for frame in FRAMES]
    assert [item.frame_hex for item in beast] == [frame.hex().upper() for frame in FRAMES]
    assert len(calls) == 4
    assert [item.timestamp_utc for item in beast] == [101.0, 102.0]
    assert iq[1].timestamp_utc > iq[0].timestamp_utc


def test_corruption_clipping_and_clock_wrap_are_distinct():
    bad = bytearray(FRAMES[0])
    bad[-1] ^= 1
    assert beast_frames(_beast(bad, 1), 0)[0].status == "corrupt"
    assert beast_frames(_beast(FRAMES[0], 1)[:-3], 0)[0].status == "clipped"
    assert iq_frames(_iq(FRAMES[0])[:-4], 2_000_000, 0)[0].status == "clipped"
    noisy = _iq(FRAMES[0])
    noisy[17] = 1j
    assert iq_frames(noisy, 2_000_000, 0)[0].status == "corrupt"
    assert beast_frames(b"\x1a\x33\x00\x1a\x32", 0)[0].status == "corrupt"
    wrapped = beast_frames(_beast(FRAMES[0], (1 << 48) - 12) +
                           _beast(FRAMES[1], 12), 0)
    assert [item.clock_quality for item in wrapped] == ["anchored", "wrapped"]
    assert wrapped[1].timestamp_utc > wrapped[0].timestamp_utc


def test_escaped_timestamp_and_short_reply():
    short = bytes.fromhex("5D4840D6F8740F")
    item, = beast_frames(_beast(short, 0x1A), 5.0)
    assert item.status == "valid"
    assert item.frame_hex == short.hex().upper()
    assert item.timestamp_utc == 5 + 26 / 12_000_000
