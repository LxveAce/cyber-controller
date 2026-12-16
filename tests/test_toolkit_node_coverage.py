"""Offline sensor fleet coverage with planned, missing and unreliable windows."""

import pytest

from src.core.toolkit.node_coverage import (
    ChannelAssignment, ObservationWindow, ReceiverDowntime, compare_node_coverage,
)


def test_overlapping_sensors_do_not_duplicate_channel_coverage():
    planned = (
        ChannelAssignment("a", "perimeter", 6, 0, 30),
        ChannelAssignment("b", "perimeter", 6, 10, 40),
    )
    seen = (
        ObservationWindow("a", 6, 0, 20),
        ObservationWindow("b", 6, 10, 30),
    )
    rows = compare_node_coverage(planned, seen)
    assert [(r.start_s, r.end_s, r.assigned_sensors, r.observed_sensors,
             r.state, r.reason) for r in rows] == [
        (0, 10, ("a",), ("a",), "covered", "observed"),
        (10, 20, ("a", "b"), ("a", "b"), "covered", "observed"),
        (20, 30, ("a", "b"), ("b",), "covered", "observed"),
        (30, 40, ("b",), (), "unknown", "unobserved"),
    ]


def test_missing_reset_and_receiver_outage_have_distinct_reasons():
    planned = (ChannelAssignment("a", "survey", 11, 0, 40),)
    seen = (
        ObservationWindow("a", 11, 0, 10),
        ObservationWindow("a", 11, 20, 30, clock_consistent=False),
    )
    rows = compare_node_coverage(planned, seen, (ReceiverDowntime("a", 30, 40),))
    assert [(r.start_s, r.end_s, r.state, r.reason) for r in rows] == [
        (0, 10, "covered", "observed"),
        (10, 20, "unknown", "unobserved"),
        (20, 30, "unknown", "clock_reset"),
        (30, 40, "unknown", "receiver_down"),
    ]


def test_one_receiver_down_does_not_hide_another_sensor_gap():
    planned = (ChannelAssignment("a", "survey", 1, 0, 10),
               ChannelAssignment("b", "survey", 1, 0, 10))
    rows = compare_node_coverage(planned, (), (ReceiverDowntime("a", 0, 10),))
    assert len(rows) == 1
    assert rows[0].reason == "unobserved"
    assert rows[0].assigned_sensors == ("a", "b")


def test_clock_reset_disqualifies_the_same_sensor_but_not_its_peer():
    planned = (ChannelAssignment("a", "survey", 1, 0, 10),
               ChannelAssignment("b", "survey", 1, 0, 10))
    seen = (ObservationWindow("a", 1, 0, 10),
            ObservationWindow("a", 1, 0, 10, clock_consistent=False))
    first, = compare_node_coverage(planned, seen)
    assert (first.state, first.reason, first.observed_sensors) == (
        "unknown", "clock_reset", ())
    second, = compare_node_coverage(planned, (*seen, ObservationWindow("b", 1, 0, 10)))
    assert (second.state, second.observed_sensors) == ("covered", ("b",))


def test_other_channel_and_role_do_not_claim_coverage():
    planned = (ChannelAssignment("a", "survey", 1, 0, 10),
               ChannelAssignment("b", "gateway", 1, 0, 10),
               ChannelAssignment("a", "survey", 2, 0, 10))
    rows = compare_node_coverage(planned, (ObservationWindow("a", 2, 0, 10),))
    assert [(r.channel, r.role, r.state) for r in rows] == [
        (1, "gateway", "unknown"), (1, "survey", "unknown"),
        (2, "survey", "covered"),
    ]


@pytest.mark.parametrize("record", [
    lambda: ChannelAssignment("a", "sensor", 1, 10, 10),
    lambda: ObservationWindow("a", 1, 0, float("nan")),
    lambda: ReceiverDowntime("", 0, 1),
    lambda: ObservationWindow("a", 1, 0, 1, clock_consistent=1),
])
def test_invalid_windows_and_identity_are_rejected(record):
    with pytest.raises(ValueError):
        record()
