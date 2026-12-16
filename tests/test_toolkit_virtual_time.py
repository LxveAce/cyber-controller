from __future__ import annotations

from fractions import Fraction
from threading import enumerate as active_threads

import pytest

from src.core.toolkit.virtual_time import SessionSeek, VirtualTime


class FakeClock:
    def __init__(self, at=0):
        self.at = at

    def __call__(self):
        return self.at


def sources():
    return {
        "transcript": [(3, "reply"), (None, "undated"), (1, "request")],
        "samples": [(2, "wave"), (1, "sample")],
        "packets": [(3, "end"), (1, "start"), (1, "peer")],
    }


def test_merge_is_repeatable_with_source_and_ordinal_ties():
    expected = (
        ("packets", 1, "start"), ("packets", 2, "peer"),
        ("samples", 1, "sample"), ("transcript", 2, "request"),
        ("samples", 0, "wave"), ("packets", 0, "end"),
        ("transcript", 0, "reply"),
    )
    for _ in range(2):
        clock = FakeClock()
        playback = VirtualTime(sources(), clock=clock)
        assert [(row.source, row.ordinal, row.value) for row in playback.events] == list(expected)
        assert [(row.source, row.ordinal, row.at) for row in playback.unplaced] == [
            ("transcript", 1, None),
        ]
        playback.play()
        clock.at = 1
        assert [row.value for row in playback.advance()] == ["start", "peer", "sample", "request"]
        clock.at = 3
        assert [row.value for row in playback.advance()] == ["wave", "end", "reply"]
        assert playback.advance() == ()


def test_pause_step_seek_and_clock_reset():
    clock = FakeClock(10)
    playback = VirtualTime(sources(), clock=clock)
    assert playback.step().value == "start"
    assert playback.paused
    playback.play()
    clock.at = 11
    assert [row.value for row in playback.advance()] == ["peer", "sample", "request", "wave"]
    clock.at = 2
    assert playback.advance() == ()
    assert playback.clock_resets == 1
    assert playback.position == 2
    playback.seek(1)
    assert playback.index == 4
    clock.at = 3
    assert [row.value for row in playback.advance()] == ["wave"]
    assert playback.pause() == ()
    clock.at = 20
    assert playback.advance() == ()
    assert playback.step().value == "end"
    assert playback.position == 3
    assert playback.step().value == "reply"
    assert playback.step() is None
    playback.seek(Fraction(3, 2))
    assert playback.step().value == "wave"


def test_pause_returns_records_due_since_last_advance():
    clock = FakeClock()
    playback = VirtualTime({"saved": [(1, "first"), (2, "second")]}, clock=clock)
    playback.play()
    clock.at = 1
    playback.play()
    clock.at = 2
    assert [row.value for row in playback.pause()] == ["first", "second"]
    assert playback.paused
    assert playback.pause() == ()


def test_session_seek_rebuilds_checkpoint_state_like_linear_playback():
    clock = FakeClock()
    playback = VirtualTime(sources(), clock=clock)

    def apply(state, event):
        state.append((event.source, event.value))
        return state

    review = SessionSeek(playback, [], apply, checkpoint_every=2)
    for time in (0, 1, Fraction(3, 2), 2, 3, 10, 1, 3):
        linear = []
        for event in playback.events:
            if event.at <= time:
                linear = apply(linear, event)
        assert review.at(time) == linear
    first = review.at(3)
    first.append(("local", "change"))
    assert review.at(3)[-1] == ("transcript", "reply")


def test_cancel_has_no_worker_and_rejects_further_playback():
    before = set(active_threads())
    playback = VirtualTime(sources(), clock=FakeClock())
    playback.play()
    playback.cancel()
    playback.cancel()
    assert playback.cancelled and playback.paused
    assert set(active_threads()) == before
    with pytest.raises(RuntimeError, match="cancelled"):
        playback.advance()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "tomorrow"])
def test_invalid_times_are_rejected(bad):
    with pytest.raises(ValueError, match="finite"):
        VirtualTime({"packets": [(bad, "row")]}, clock=FakeClock())
    playback = VirtualTime({}, clock=FakeClock())
    with pytest.raises(ValueError, match="finite"):
        playback.seek(bad)
