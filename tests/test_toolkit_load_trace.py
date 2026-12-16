import shutil

import psutil
import pytest

from src.core.toolkit.load_trace import MAX_WINDOWS, Level, LossCount, align_load


def test_aligned_bursts_at_different_cadences_use_only_recorded_data(monkeypatch):
    def unexpected_poll(*args, **kwargs):
        pytest.fail("Attempted to sample the host")

    monkeypatch.setattr(psutil, "cpu_percent", unexpected_poll)
    monkeypatch.setattr(psutil, "disk_usage", unexpected_poll)
    monkeypatch.setattr(shutil, "disk_usage", unexpected_poll)

    records = [
        Level("a", "cpu_percent", 0, 1250, 20),
        Level("a", "cpu_percent", 1250, 3000, 100),
        Level("a", "queue_depth", 0, 1000, 1),
        Level("a", "queue_depth", 1000, 1500, 12),
        Level("a", "queue_depth", 1500, 3000, 8),
        Level("a", "storage_percent", 0, 2000, 91),
        Level("a", "storage_percent", 2000, 3000, 92),
    ]
    totals = [40, 40, 41, 41, 41, 41, 47, 49, 49, 49, 49, 49, 49]
    records.extend(LossCount("a", i * 250, total) for i, total in enumerate(totals))
    windows = align_load(reversed(records), start_ms=0, window_ms=1000,
                         window_count=3, max_counter_gap_ms=250)

    assert [(w.start_ms, w.end_ms) for w in windows] == [(0, 1000), (1000, 2000), (2000, 3000)]
    assert [w.cpu_percent for w in windows] == [20, 80, 100]
    assert [w.queue_depth for w in windows] == [1, 10, 8]
    assert [w.storage_percent for w in windows] == [91, 91, 92]
    assert [w.reader_loss for w in windows] == [1, 8, 0]
    assert all(not w.gaps and not w.counter_reset for w in windows)
    assert [w.loss_overlap(cpu_percent=80, queue_depth=8, storage_percent=90)
            for w in windows] == [False, True, False]


def test_reset_inside_window_and_at_boundary_discard_only_affected_deltas():
    records = [Level("a", "cpu_percent", 0, 30, 95),
               LossCount("a", 0, 100), LossCount("a", 4, 0), LossCount("a", 10, 105),
               LossCount("a", 20, 2), LossCount("a", 30, 5)]
    windows = align_load(records, start_ms=0, window_ms=10, window_count=3, max_counter_gap_ms=10)
    assert [w.counter_reset for w in windows] == [True, True, False]
    assert [w.reader_loss for w in windows] == [None, None, 3]
    assert [w.loss_overlap(cpu_percent=90) for w in windows] == [None, None, True]


def test_missing_storage_and_partial_cpu_coverage_leave_queue_comparable():
    records = [Level("a", "cpu_percent", 0, 14, 100), Level("a", "cpu_percent", 15, 25, 100),
               Level("a", "queue_depth", 5, 25, 9),
               LossCount("a", 5, 0), LossCount("a", 15, 1), LossCount("a", 25, 2)]
    partial, full, silent = align_load(records, start_ms=5, window_ms=10, window_count=3,
                                       max_counter_gap_ms=10)
    assert partial.gaps == ("cpu_percent", "storage_percent")
    assert partial.loss_overlap(cpu_percent=80, queue_depth=5) is None
    assert partial.loss_overlap(queue_depth=9) is True
    assert full.gaps == ("storage_percent",)
    assert full.loss_overlap(cpu_percent=80, queue_depth=9) is True
    assert full.loss_overlap(cpu_percent=80, storage_percent=0) is None
    assert silent.gaps == ("cpu_percent", "queue_depth", "storage_percent", "reader_loss")


def test_no_apportionment_across_boundaries_or_overlong_counter_gaps():
    records = [Level("a", "cpu_percent", 0, 40, 100),
               LossCount("a", 0, 10), LossCount("a", 8, 11), LossCount("a", 12, 15),
               LossCount("a", 20, 17), LossCount("a", 30, 18),
               LossCount("a", 35, 19), LossCount("a", 40, 20)]
    windows = align_load(records, start_ms=0, window_ms=10, window_count=4, max_counter_gap_ms=8)
    assert [w.reader_loss for w in windows] == [None, None, None, 2]
    assert [w.loss_overlap(cpu_percent=90) for w in windows] == [None, None, None, True]
    assert not any(w.counter_reset for w in windows)


def test_sources_never_share_levels_or_baselines():
    records = [LossCount("b", 0, 99), LossCount("a", 10, 103),
               Level("b", "storage_percent", 0, 10, 0), LossCount("b", 10, 100)]
    a, b = align_load(records, start_ms=0, window_ms=10, window_count=1, max_counter_gap_ms=10)
    assert (a.source, a.reader_loss, a.storage_percent) == ("a", None, None)
    assert (b.source, b.reader_loss, b.storage_percent) == ("b", 1, 0)
    assert b.loss_overlap(storage_percent=0) is True
    assert b.loss_overlap(storage_percent=1) is False
    with pytest.raises(ValueError):
        b.loss_overlap(cpu_percent=float("nan"))
    with pytest.raises(ValueError):
        b.loss_overlap()


@pytest.mark.parametrize("records", [
    [Level("a", "cpu_percent", 0, 8, 90), Level("a", "cpu_percent", 7, 10, 10)],
    [LossCount("a", 0, 1), LossCount("a", 0, 2)],
    [LossCount(" ", 0, 0)],
])
def test_ambiguous_records_are_rejected(records):
    with pytest.raises(ValueError):
        align_load(records, start_ms=0, window_ms=10, window_count=1, max_counter_gap_ms=10)


def test_invalid_measurements_and_unbounded_output_are_rejected():
    for metric, value in [("cpu_percent", float("nan")), ("storage_percent", 101),
                          ("queue_depth", 1.5), ("queue_depth", -1), ("cpu_percent", True)]:
        with pytest.raises(ValueError):
            Level("a", metric, 0, 10, value)
    with pytest.raises(ValueError):
        Level("a", "queue_depth", 10, 10, 0)
    with pytest.raises(ValueError):
        LossCount("a", 0, -1)
    with pytest.raises(ValueError):
        align_load([], start_ms=0, window_ms=0, window_count=1, max_counter_gap_ms=1)
    with pytest.raises(ValueError):
        align_load([LossCount("a", 0, 0), LossCount("b", 0, 0)], start_ms=0,
                   window_ms=10, window_count=MAX_WINDOWS, max_counter_gap_ms=1)
