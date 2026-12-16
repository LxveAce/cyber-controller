"""Exercise RAM-only image placement, protection and verification coverage."""

import pytest

from src.core.toolkit.image_ranges import ImageMap, ImageRange
from src.core.toolkit.memory_check import Span, rehearse_image


IMAGE = ImageMap("intel hex", (ImageRange(2, b"abcd"), ImageRange(8, b"xy")))


def test_complete_simulated_readback_preserves_protected_hole():
    before = bytes(b"............")
    result = rehearse_image(
        IMAGE, before, protected=(Span(4, 6),),
        readback=b"..ab.. ..xy..".replace(b" ", b""),
    )
    assert result.memory == b"..ab.. ..xy..".replace(b" ", b"")
    assert result.protected == (Span(4, 6),)
    assert result.written == (Span(2, 4), Span(8, 10))
    assert result.verified == result.written
    assert result.mismatched == result.not_written == result.uncertain == ()
    assert result.completion == "complete"
    assert result.verdict == "simulated_match"
    assert result.simulated is True and result.hardware_verified is False


def test_short_write_and_changed_readback_have_distinct_outcomes():
    before = bytes(b"............")
    short = rehearse_image(IMAGE, before, write_limit=2, readback=b"..ab........")
    changed = rehearse_image(IMAGE, before, readback=b"..aZcd..xy..")
    assert short.memory == b"..ab........"
    assert short.written == (Span(2, 4),)
    assert short.not_written == short.uncertain == (Span(4, 6), Span(8, 10))
    assert short.verdict == "simulated_incomplete" and short.completion == "short"
    assert changed.memory == b"..abcd..xy.."
    assert changed.mismatched == (Span(3, 4),)
    assert changed.verified == (Span(2, 3), Span(4, 6), Span(8, 10))
    assert changed.verdict == "simulated_mismatch" and changed.completion == "complete"
    assert not short.hardware_verified and not changed.hardware_verified


def test_no_readback_keeps_written_bytes_uncertain():
    result = rehearse_image(IMAGE, bytes(12))
    assert result.verdict == "simulated_unverified"
    assert result.uncertain == result.written == (Span(2, 6), Span(8, 10))
    assert result.verified == ()


def test_protection_does_not_consume_write_budget_or_count_as_verified():
    result = rehearse_image(
        IMAGE, bytes(12), protected=(Span(2, 6),), write_limit=1,
        readback=b"\0" * 8 + b"x" + b"\0" * 3,
    )
    assert result.memory == bytes(8) + b"x" + bytes(3)
    assert result.protected == (Span(2, 6),)
    assert result.written == result.verified == (Span(8, 9),)
    assert result.not_written == result.uncertain == (Span(9, 10),)
    assert result.verdict == "simulated_incomplete"

    all_protected = rehearse_image(
        IMAGE, bytes(12), protected=(Span(2, 6), Span(8, 10)), readback=bytes(12),
    )
    assert all_protected.written == all_protected.verified == ()
    assert all_protected.verdict == "simulated_unverified"


@pytest.mark.parametrize("kwargs", [
    {"protected": (Span(4, 6), Span(5, 7))},
    {"protected": (Span(11, 13),)},
    {"write_limit": -1},
    {"readback": b"short"},
    {"base": 3},
])
def test_invalid_window_inputs_fail_before_writing(kwargs):
    with pytest.raises(ValueError):
        rehearse_image(IMAGE, bytes(12), **kwargs)


def test_rejects_overlapping_or_out_of_window_maps():
    for parts in (
        (ImageRange(2, b"abcd"), ImageRange(4, b"x")),
        (ImageRange(12, b"x"),),
    ):
        with pytest.raises(ValueError):
            rehearse_image(ImageMap("uf2", parts), bytes(12))
