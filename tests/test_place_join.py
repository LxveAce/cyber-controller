"""Retrospective placement against synthetic, private map records."""

from dataclasses import replace
from random import Random

import pytest

from src.core.geo.place_join import JoinPolicy, join_places
from src.core.geo.place_record import Clock, Geometry, Handling, Links, Place, Position, Source
from src.core.toolkit.fix_quality import SurveySample, TimedFix, join_samples

LOCAL = Handling(scope="local")
LINKS = Links()
OBS = Source(family="board", revision="v1", receiver="r1", stream="samples", ordinal=0)
GPS = replace(OBS, family="gpsd", stream="fixes")
EMPTY = Position(role="receiver", state="no_fix")
GOOD = Position(role="receiver", state="placed", geometry=Geometry.point(lat=0, lon=12),
                quality="3d", sure=True, accuracyM=4, errorBasis="reported")
ZERO = JoinPolicy(offset_s=0)


def record(i, seconds, position=EMPTY, *, source=OBS, segment="a", **clock):
    return Place(
        scope_key=b"local-test", event=f"e{i}", source=source, links=LINKS,
        time=Clock(basis="gps", segment=segment, observedUtcMs=seconds * 1000, **clock),
        position=position, seen={"kind": "track" if source.stream == "fixes" else "event"},
        handling=LOCAL,
    )


def test_original_nearest_and_derived_earlier_have_separate_evidence():
    nearest = replace(GOOD, method="nearest", fixUtcMs=10100, ageMs=100)
    original = record(1, 10, nearest)
    before = original.to_json()
    fix = record(2, 9, replace(GOOD, geometry=Geometry.point(lat=10, lon=0),
                             fixUtcMs=8000), source=GPS)
    policy = JoinPolicy(offset_s=-1, max_age_s=1, max_gap_s=10, max_accuracy_m=4)
    result, = join_places([original], [fix], policy=policy).rows
    assert original.to_json() == before
    assert result.sample_id == original.id
    assert result.fix_id == fix.id
    assert result.policy == policy and policy.version == "earlier-v1"
    assert result.position == replace(fix.position, method="earlier", ageMs=1000)
    assert result.position.geometry.coordinates == (0, 10)
    assert "10.0" not in repr(result)


def test_generated_runs_match_full_scan_including_reasons_ages_and_ties():
    rng = Random(127)
    qualities = (
        GOOD, replace(GOOD, sure=False), replace(GOOD, accuracyM=11),
        replace(GOOD, accuracyM=None, errorBasis=None),
        Position(role="receiver", state="no_position", quality="none", sure=True),
    )
    reasons = set()
    for n in range(100):
        sample_times = [86398, 86399, 86400, 86400, 86401, 86407, 86430, 10, 20]
        fix_times = [86399, 86400, 86400, 86420, 10, 15]
        if n % 4 == 1:
            fix_times = fix_times[:4]
        if n % 4 == 2:
            sample_times = sample_times[:7]
        if n % 4 == 3:
            sample_times = [rng.randrange(30) for _ in range(16)]
            fix_times = [rng.randrange(30) for _ in range(12)]
        samples = tuple(SurveySample(t, rng.choice(("a", "a", "b"))) for t in sample_times)
        fixes = []
        tracks = []
        for i, t in enumerate(fix_times):
            p = rng.choice(qualities)
            segment = rng.choice(("a", "a", "b"))
            lon, lat = p.geometry.coordinates if p.geometry else (None, None)
            fixes.append(TimedFix(t, segment, lat, lon, str(i), p.quality, p.accuracyM, p.sure))
            tracks.append(record(i, t, p, segment=segment, source=GPS))
        observations = [record(i, s.time_s, segment=s.segment) for i, s in enumerate(samples)]
        options = dict(offset_s=rng.choice((-1.5, 0, 2)), max_age_s=5,
                       max_gap_s=10, max_accuracy_m=rng.choice((None, 10)))
        expected = join_samples(samples, tuple(fixes), **options)
        actual = join_places(observations, tracks, policy=JoinPolicy(**options))
        for row, sample, ref in zip(actual.rows, observations, expected, strict=True):
            reasons.add(ref.reason)
            assert row.sample_id == sample.id
            assert row.fix_id == (tracks[int(ref.fix.origin)].id if ref.fix else None)
            assert row.position.state == ref.reason
            assert row.position.ageMs == (None if ref.age_s is None else ref.age_s * 1000)
            if ref.reason == "placed":
                assert row.position.geometry.coordinates == (ref.lon, ref.lat)
            else:
                assert row.position.geometry is None
    assert reasons == {"no_fix", "future_fix", "placed", "stale", "gap",
                       "untrusted", "no_position", "poor_accuracy"}


def test_last_equal_fix_wins_and_only_the_first_later_fix_bounds_a_gap():
    fixes = [record(i, t, GOOD, source=GPS) for i, t in enumerate((1, 1, 3, 100))]
    samples = [record(i, t) for i, t in enumerate((1, 2, 3, 4))]
    rows = join_places(samples, fixes, policy=ZERO).rows
    assert [r.fix_id for r in rows] == [fixes[i].id for i in (1, 1, 2, 2)]
    assert [r.position.state for r in rows] == ["placed", "placed", "placed", "gap"]
    assert rows[-1].next_fix_id == fixes[-1].id


@pytest.mark.parametrize("boundary", [
    {"gapBefore": True}, {"breakReason": "pause"}, {"clockRun": "restart"}, {"segment": "b"},
])
def test_unpaired_boundary_cannot_reuse_a_fix(boundary):
    samples = [record(0, 1), record(1, 2, **boundary)]
    fixes = [record(0, 1, GOOD, source=GPS)]
    assert join_places(samples, fixes, policy=ZERO).rows[-1].position.state == "no_fix"
    fixes.append(record(1, 2, GOOD, source=GPS, **boundary))
    assert join_places(samples, fixes, policy=ZERO).rows[-1].fix_id == fixes[-1].id


def test_fix_only_pause_closes_the_last_fix_even_within_the_age_limit():
    fixes = [record(0, 1, GOOD, source=GPS),
             record(1, 3, GOOD, source=GPS, gapBefore=True, breakReason="pause")]
    samples = [record(i, t) for i, t in enumerate((1, 2, 3))]
    rows = join_places(samples, fixes, policy=ZERO).rows
    assert [r.position.state for r in rows] == ["placed", "gap", "gap"]
    assert [r.position.ageMs for r in rows] == [0, 1000, 2000]
    assert all(r.position.geometry is None for r in rows[1:])


def test_a_derived_position_cannot_be_reused_as_a_recorded_fix():
    derived = record(1, 1, replace(GOOD, method="earlier"), source=GPS)
    with pytest.raises(ValueError, match="original receiver track"):
        join_places([record(0, 2)], [derived], policy=ZERO)


def test_receiver_switch_and_return_do_not_bridge_a_missing_leg():
    samples = [record(0, 1), record(1, 2, source=replace(OBS, receiver="r2")), record(2, 3)]
    fixes = [record(0, 1, GOOD, source=GPS),
             record(1, 2, GOOD, source=replace(GPS, receiver="r2"))]
    rows = join_places(samples, fixes, policy=ZERO).rows
    assert [r.fix_id for r in rows] == [fixes[0].id, fixes[1].id, None]


def test_no_implicit_clock_receiver_or_permission():
    sample = record(0, 2)
    fix = record(1, 1, GOOD, source=GPS)
    unknown = Clock(basis="uptime", uptimeMs=1000, receivedUtcMs=2000, segment="a")
    hidden = Handling(scope="local", withheld=("position.geometry",))
    for change in (dict(time=unknown), dict(source=replace(OBS, receiver=None)),
                   dict(time=replace(sample.time, segment=None)), dict(handling=hidden),
                   dict(position=Position(role="receiver", state="withheld")),
                   dict(position=Position(role="reported_subject", state="no_fix"))):
        row = replace(sample, scope_key=b"local-test", **change)
        result, = join_places([row], [fix], policy=ZERO).rows
        assert result.position.geometry is result.fix_id is None
    withheld = record(2, 2, Position(role="receiver", state="withheld"), source=GPS)
    result, = join_places([sample], [fix, withheld], policy=ZERO).rows
    assert result.position.state == "withheld"
    assert result.position.geometry is None


def test_missing_side_and_limits():
    sample = record(0, 1)
    assert join_places([], [], policy=ZERO).rows == ()
    assert join_places([sample], [], policy=ZERO).rows[0].position.state == "no_fix"
    with pytest.raises(TypeError):
        JoinPolicy()
    for invalid in (dict(offset_s=float("nan")), dict(max_age_s=-1),
                    dict(max_gap_s=0), dict(max_accuracy_m=-1)):
        with pytest.raises(ValueError):
            join_places([], [], policy=JoinPolicy(**({"offset_s": 0} | invalid)))
    with pytest.raises(ValueError):
        join_places([sample] * 100_001, [], policy=ZERO)
    with pytest.raises(ValueError):
        join_places([], [record(0, 1, GOOD, source=GPS)] * 100_001, policy=ZERO)


def test_ordered_join_advances_once_per_fix_and_checks_at_most_two_per_sample():
    count = 100_000
    fixes = [record(i, i, GOOD, source=GPS) for i in range(count)]
    samples = [record(i, i + 0.25) for i in range(count)]
    result = join_places(samples, fixes, policy=ZERO)
    assert result.indexed == result.advances == len(result.rows) == count
    assert result.comparisons == result.policy_candidates == 2 * count - 1
    for row, fix in zip(result.rows, fixes, strict=True):
        assert row.fix_id == fix.id
        assert row.position.state == "placed"
        assert row.position.ageMs == 250
