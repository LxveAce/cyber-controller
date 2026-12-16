import math

import pytest

from src.core.toolkit.broadcast_text import decode_multiplex

PI = 0xA123


def block(data, offset):
    check = 0
    for shift in reversed(range(16)):
        feedback = (check >> 9) ^ ((data >> shift) & 1)
        check = (check << 1) & 1023
        if feedback:
            check ^= 0x1B9
    return f"{data:016b}{check ^ offset:010b}"


def group(b, c, d, pi=PI):
    return (block(pi, 252) + block(b, 408)
            + block(c, 848 if b & 0x800 else 360) + block(d, 436))


def name(index, pair, pi=PI, version_b=False):
    return group(index | (0x800 if version_b else 0), pi if version_b else 0,
                 int.from_bytes(pair, "big"), pi)


def text(index, data, pi=PI, flag=0):
    b = 0x2000 | flag << 4 | index
    if len(data) == 2:
        return group(b | 0x800, pi, int.from_bytes(data, "big"), pi)
    return group(b, int.from_bytes(data[:2], "big"), int.from_bytes(data[2:], "big"), pi)


def corrupt(bits, position):
    return bits[:position] + str(1 - int(bits[position])) + bits[position + 1:]


def multiplex(bits, rate=228_000, delay=0):
    polarity = 1
    chips = []
    for bit in bits:
        if bit == "1":
            polarity *= -1
        chips.extend((polarity, -polarity))
    for n in range(delay + math.ceil(len(chips) * rate / 2375)):
        t = math.tau * n / rate
        audio = 0.45 * math.sin(740 * t) + 0.1 * math.cos(19_000 * t)
        chip = chips[(n - delay) * 2375 // rate] if n >= delay else 0
        yield audio + 0.04 * chip * math.sin(57_000 * t + 0.37)


def decode(*groups):
    return decode_multiplex(multiplex("101001" + "".join(groups)), 228_000)


@pytest.mark.parametrize("rate,delay", [(228_000, 0), (240_000, 73)])
def test_repeated_groups_give_one_station_and_complete_text(rate, delay):
    label = "".join(name(i, pair, version_b=i % 2) for i, pair in enumerate(
        [b"DA", b"Y ", b"FM", b"  "]
    ))
    bits = label * 2 + text(0, b"Live") + text(1, b" now") + text(2, b"\rxxx")
    result = decode_multiplex(multiplex(bits, rate, delay), rate)
    assert result.status == "available"
    assert result.station_id == PI
    assert result.station_name == "DAY FM"
    assert result.radio_text == "Live now"
    assert len(result.groups) == 11
    assert result.error_count == 0
    assert result.groups[0].words == (PI, 0, 0, 0x4441)


@pytest.mark.parametrize("position,failed", [(22, "A"), (43, "B"), (76, "C"), (101, "D")])
def test_bad_check_is_retained_and_breaks_assembly(position, failed):
    damaged = corrupt(text(1, b"bad!"), position)
    result = decode(text(0, b"old "), damaged, text(1, b"new\r"))
    assert result.radio_text is None
    assert len(result.groups) == 3
    assert result.error_count == 1
    assert result.groups[1].errors == (failed,)


def test_bad_first_group_does_not_start_a_station():
    result = decode(corrupt(text(0, b"bad\r"), 98))
    assert result.status == "unavailable"
    assert result.error_count == 1
    assert result.station_id is None
    assert result.radio_text is None


def test_damaged_version_bit_does_not_blame_a_valid_third_block():
    result = decode(corrupt(text(0, b"bad\r"), 30), text(0, b"ok\r "))
    assert result.groups[0].errors == ("B",)
    assert result.radio_text == "ok"


def test_multiple_failed_checks_count_once_and_next_label_can_recover():
    bad = corrupt(corrupt(name(1, b"XX"), 17), 102)
    result = decode(name(0, b"AB"), bad, name(0, b"Ne"), name(1, b"w "),
                    name(2, b"FM"), name(3, b"  "))
    assert result.groups[1].errors == ("A", "D")
    assert result.error_count == 1
    assert result.station_name == "New FM"


def test_incomplete_segments_and_truncated_group_never_fill_gaps():
    result = decode(name(0, b"AB"), name(2, b"EF"), name(3, b"GH"),
                    text(0, b"old "), text(2, b"end\r"), text(1, b"new\r")[:-12])
    assert result.station_name is None
    assert result.radio_text is None
    assert len(result.groups) == 5


def test_station_change_clears_complete_and_partial_fields():
    result = decode(name(0, b"AB"), name(1, b"CD"), name(2, b"EF"), name(3, b"GH"),
                    text(0, b"old "), text(1, b"end\r", pi=0x1234), name(3, b"XX", pi=0x1234))
    assert result.station_id == 0x1234
    assert result.station_name is None
    assert result.radio_text is None


def test_new_text_flag_and_format_change_each_start_fresh():
    assert decode(text(0, b"old "), text(1, b"new\r", flag=1)).radio_text is None
    assert decode(text(0, b"old "), text(1, b"x\r")).radio_text is None
    assert decode(text(0, b"old\r"), text(0, b"next", flag=1)).radio_text is None
    result = decode(text(0, b"old "), text(0, b"Hi", flag=1), text(1, b"!\r", flag=1))
    assert result.radio_text == "Hi!"


def test_repeated_segments_and_interleaved_groups_allow_full_length_text():
    groups = [text(i, bytes([65 + i]) * 2) for i in range(16)]
    result = decode(groups[0], groups[1], name(0, b"FM"), *groups[1:])
    assert result.radio_text == "AABBCCDDEEFFGGHHIIJJKKLLMMNNOOPP"


def test_version_b_requires_matching_station_in_third_block():
    result = decode(group(0x2800, 0x5555, 0x580D))
    assert result.groups[0].errors == ("PI",)
    assert result.radio_text is None


@pytest.mark.parametrize("rate", [48_000, 228_000])
def test_mono_is_unavailable_even_at_multiplex_rate(rate):
    samples = (math.sin(math.tau * 1200 * n / rate) for n in range(rate // 2))
    result = decode_multiplex(samples, rate)
    assert result.status == "unavailable"
    assert result.groups == ()
    assert result.station_name is result.radio_text is None


def test_invalid_sample_clock_and_nonfinite_input():
    with pytest.raises(ValueError, match="sample_rate"):
        decode_multiplex([], 0)
    with pytest.raises(ValueError, match="sample"):
        decode_multiplex([math.nan], 228_000)
