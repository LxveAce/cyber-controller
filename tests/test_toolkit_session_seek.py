"""Offline session seeks preserve decoder results across mixed saved sources."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

import pytest

from src.core.toolkit.session_seek import CheckpointInvalidated, SessionSeek
from src.core.toolkit.virtual_time import SavedRecord, VirtualTime


@dataclass
class DecoderState:
    record_ids: list[str] = field(default_factory=list)
    gap_totals: dict[str, int] = field(default_factory=dict)
    last_sequence: dict[str, int] = field(default_factory=dict)


def decode(state: DecoderState, record: SavedRecord) -> DecoderState:
    sequence, record_id = record.value
    prior = state.last_sequence.get(record.source)
    if prior is not None and sequence > prior + 1:
        state.gap_totals[record.source] = state.gap_totals.get(record.source, 0) + sequence - prior - 1
    state.last_sequence[record.source] = sequence
    state.record_ids.append(record_id)
    return state


def mixed_session():
    sources = {
        "alpha": [(1, [1, "a1"]), (3, (4, "a4")), (5, (5, "a5"))],
        "beta": [(1, (7, "b7")), (2, (9, "b9")), (5, (12, "b12"))],
        "gamma": [(2, (1, "g1")), (4, (3, "g3"))],
    }
    return VirtualTime(sources, clock=lambda: 0), {name: name + "-digest" for name in sources}


def test_seek_matches_linear_decoder_at_every_observation():
    playback, digests = mixed_session()
    review = SessionSeek(playback, DecoderState(), decode, source_digests=digests,
                         checkpoint_every=3)
    for at in (0, 1, 2, 3, 4, 5, 8, Fraction(5, 2), 1, 5):
        linear = DecoderState()
        for record in playback.events:
            if record.at <= at:
                decode(linear, record)
        position = review.seek(at, source_digests=digests)
        assert position.state.record_ids == linear.record_ids
        assert position.state.gap_totals == linear.gap_totals
        assert position.record_count == len(linear.record_ids)
    assert review.seek(5, source_digests=digests).state.gap_totals == {
        "alpha": 2, "beta": 3, "gamma": 1,
    }


def test_state_and_saved_records_cannot_be_changed_through_results():
    playback, digests = mixed_session()
    review = SessionSeek(playback, DecoderState(), decode, source_digests=digests,
                         checkpoint_every=2)
    first = review.seek(5, source_digests=digests)
    first.state.record_ids.clear()
    playback.events[0].value[1] = "changed outside review"
    assert review.seek(5, source_digests=digests).state.record_ids
    assert review.seek(1, source_digests=digests).state.record_ids == ["a1", "b7"]


def test_changed_missing_or_added_digest_invalidates_checkpoints():
    playback, digests = mixed_session()
    review = SessionSeek(playback, DecoderState(), decode, source_digests=digests)
    changed = {**digests, "beta": "different"}
    assert review.invalidated_by(changed) == ("beta",)
    with pytest.raises(CheckpointInvalidated, match="beta") as error:
        review.seek(5, source_digests=changed)
    assert error.value.sources == ("beta",)
    assert review.invalidated_by({"alpha": digests["alpha"]}) == ("beta", "gamma")
    assert review.invalidated_by({**digests, "delta": "new"}) == ("delta",)
    empty_source = {**digests, "empty": "empty-digest"}
    with_empty = SessionSeek(playback, DecoderState(), decode, source_digests=empty_source)
    assert with_empty.invalidated_by({**empty_source, "empty": "changed"}) == ("empty",)


def test_review_has_no_transport_and_rejects_incomplete_provenance():
    playback, digests = mixed_session()
    with pytest.raises(ValueError, match="every saved source"):
        SessionSeek(playback, DecoderState(), decode, source_digests={"alpha": "only"})
    review = SessionSeek(playback, DecoderState(), decode, source_digests=digests)
    assert review.seek(5, source_digests=digests).record_count == len(playback.events)
