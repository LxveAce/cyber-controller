"""Synthetic offline coverage and coarse sharing checks."""

import pytest

from src.core.toolkit.coverage_grid import CoverageSample, build_grid


def sample(visit, time_s, lon, *, lat=10.02, channel=6, scale="dBm",
           signal=-80, uncertainty=5, source="survey"):
    return CoverageSample(visit, source, time_s, lat, lon, channel, scale,
                          signal, uncertainty)


def test_repeat_visits_date_line_and_missing_time_are_distinct():
    rows = (
        sample("first", 0, 179.96, signal=-70),
        sample("second", 7200, 179.97, signal=None),
        sample("first", 0, -179.96, signal=-90),
        sample("second", 7200, -179.97, signal=None),
    )
    grid = build_grid(rows, bucket_s=3600)
    assert len(grid.cells) == 2
    assert {cell.lon_index for cell in grid.cells} == {0, 3599}
    for cell in grid.cells:
        assert (cell.visits, cell.samples, cell.quiet_samples) == (2, 2, 1)
        assert (cell.first_bucket, cell.last_bucket, cell.covered_buckets) == (0, 2, 2)
        assert cell.mean_signal in {-70, -90}
        assert [(visit.visit, visit.buckets, visit.quiet_samples) for visit in cell.visit_coverage] == [
            ("first", (0,), 0), ("second", (2,), 1)]
    shared = grid.geojson()
    assert len(shared["features"]) == 2
    assert all(feature["geometry"]["type"] == "Polygon" for feature in shared["features"])
    assert all("visit_ids" not in feature["properties"] and
               "first" not in feature["properties"].values() and
               "second" not in feature["properties"].values()
               for feature in shared["features"])


def test_quiet_dwell_is_coverage_but_no_sample_is_not():
    grid = build_grid((sample("a", 0, 0.01, signal=None),
                       sample("b", 3600, 0.02, signal=None)))
    cell, = grid.cells
    assert (cell.samples, cell.quiet_samples, cell.mean_signal) == (2, 2, None)
    assert cell.covered_buckets == 2
    assert len(grid.geojson()["features"]) == 1
    assert build_grid(()).cells == ()


def test_scales_channels_and_uncertainty_stay_separate():
    grid = build_grid((sample("a", 0, 0.01, signal=-70),
                       sample("b", 0, 0.01, signal=-80, uncertainty=9),
                       sample("a", 0, 0.01, scale="dBFS", signal=-20,
                              source="spectrum"),
                       sample("b", 0, 0.01, scale="dBFS", signal=-30,
                              source="spectrum"),
                       sample("a", 0, 0.01, channel=11, signal=-50)))
    assert len(grid.cells) == 3
    by_key = {(cell.channel, cell.scale): cell for cell in grid.cells}
    assert by_key[6, "dBm"].mean_signal == -75
    assert by_key[6, "dBm"].max_uncertainty == 9
    assert by_key[6, "dBFS"].mean_signal == -25
    assert len(grid.geojson()["features"]) == 2


def test_share_suppresses_sparse_cells_and_rejects_fine_grid():
    grid = build_grid((sample("one", 0, 0.01), sample("one", 1, 0.02),
                       sample("two", 0, 1.01)))
    assert grid.geojson()["features"] == []
    with pytest.raises(ValueError, match="resolution"):
        build_grid((sample("a", 0, 0.01),), resolution_deg=0.01).geojson()


@pytest.mark.parametrize("changes", [
    {"lat": None}, {"lat": 91}, {"lon": float("nan")},
    {"signal": float("inf")}, {"uncertainty": -1},
    {"scale": "unknown"}, {"channel": 0},
])
def test_invalid_measurement_rejected(changes):
    values = dict(visit="v", source="survey", time_s=0, lat=0, lon=0,
                  channel=1, scale="dBm", signal=None)
    values.update(changes)
    with pytest.raises(ValueError):
        CoverageSample(**values)
