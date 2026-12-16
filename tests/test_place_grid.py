"""Saved measurements from synthetic visits on both sides of the date line."""

from dataclasses import replace
import json
import math

import pytest

from src.core.field.sdr import SpectrumBin
from src.core.geo.place_grid import GridReading, GridSelection
from src.core.geo.place_privacy import CoverageReview, MapAccess
from src.core.geo.place_record import Clock, Geometry, Handling, Links, Place, Position, Source
from src.core.toolkit.coverage_grid import CoverageSample, build_grid
from src.core.toolkit.survey_files import RECORDER_CSV, read_survey_csv
from src.core.toolkit.survey_log import SurveyLog


def box(west, east, south=10, north=10.1):
    return ((west, south), (east, south), (east, north), (west, north), (west, south))


AREA = Geometry(type="Polygon", coordinates=(box(179.8, -179.8),))
LAYER = GridSelection(area=AREA, visits=("first", "second"), band="2.4", channel=1, scale="dBm")
ACCESS = MapAccess(user="reader", session="local", document="map", revision=1,
                   audience="private", role="operator", local=True)


def record(n, visit="first", lon=179.923456, *, lat=10.034567, seconds=5,
           family="survey", channel=1, scale="dBm", dwell=None,
           handling=Handling(scope="shared"), contributors=()):
    position = (Position(role="receiver", state="no_fix") if lon is None else
                Position(role="receiver", state="placed", geometry=Geometry.point(lat=lat, lon=lon)))
    return Place(
        scope_key=b"test-grid", event=f"event-{n}",
        source=Source(family=family, revision="rev", stream="saved", receiver="rx", ordinal=n),
        links=Links(session=visit, contributors=contributors),
        time=Clock(basis="unknown") if seconds is None else
        Clock(basis="gps", observedUtcMs=seconds * 1000),
        position=position, handling=handling,
        seen=dict(kind="coverage", channel=channel, scale=scale, dwellMs=dwell),
    )


def survey(n, visit="first", lon=179.923456, *, signal=-60, band="2.4", **options):
    place = record(n, visit, lon, **options)
    cells = ("wifi", "02:00:00:00:00:01", "private-name", "", str(place.seen["channel"]), "",
             band, "" if signal is None else str(signal), str(options.get("seconds") or 5),
             "", "", "", "", "", "", "")
    row, = read_survey_csv(",".join(RECORDER_CSV) + "\n" + ",".join(cells) + "\n").rows
    return GridReading(place, band, row.observation)


def spectrum(n, visit, *, scale="dBFS", power=-14):
    saved = SpectrumBin.from_json(dict(freq_hz=2412000000, width_hz=1000, power_db=power))
    return GridReading(record(n, visit, family="spectrum", scale=scale), "2.4", saved)


def review(rows, **options):
    bands = {r.place.id: r.band for r in rows}
    return CoverageReview(**(dict(bands=bands, protected_zones=(), identifying=False) | options))


def test_compare_occupied_area_once_per_visit_and_keep_bucket_evidence():
    rows = [survey(1, signal=-70), replace(survey(2, seconds=7201), uncertainty=3),
            survey(3, lon=-179.95, signal=-83), survey(4, "second", lon=180),
            survey(5, "second", lon=-180), survey(6, "second", lon=0)]
    layer = replace(LAYER, visits=("first", "second", "absent"))
    result = layer.compare([*rows, rows[0]])
    expected = build_grid((
        CoverageSample("first", "survey", 5, 10.034567, 179.923456, 1, "dBm", -70),
        CoverageSample("first", "survey", 7201, 10.034567, 179.923456, 1, "dBm", -60, 3),
        CoverageSample("first", "survey", 5, 10.034567, -179.95, 1, "dBm", -83),
        CoverageSample("second", "survey", 5, 10.034567, 180, 1, "dBm", -60),
        CoverageSample("second", "survey", 5, 10.034567, -180, 1, "dBm", -60),
    ))
    assert result.cells == expected.cells
    assert [c.lon_index for c in result.cells] == [0, 3599]
    assert result.cells[1].visit_coverage[0].buckets == (0, 2)
    assert [v.samples for v in result.visits] == [3, 2, 0]
    assert [v.measured_fraction for v in result.visits] == pytest.approx([0.5, 0.25, 0])
    assert [v.unknown_fraction for v in result.visits] == pytest.approx([0.5, 0.75, 1])


def test_band_channel_and_scale_are_selected_before_aggregation_or_sharing():
    rows = [survey(1), survey(2, "second", band="6", signal=-40),
            survey(3, "second", channel=2, signal=-80), spectrum(4, "second")]
    for layer, expected in [(LAYER, -60), (replace(LAYER, band="6"), -40),
                            (replace(LAYER, channel=2), -80), (replace(LAYER, scale="dBFS"), -14)]:
        cell, = layer.compare(rows).cells
        assert (cell.samples, cell.mean_signal) == (1, expected)
        assert "cells" not in layer.share(rows, access=ACCESS, review=review(rows))
    calibrated = spectrum(5, "second", scale="dBm", power=-50)
    combined, = LAYER.compare([*rows, calibrated]).cells
    assert combined.sources == ("spectrum", "survey")
    assert (combined.samples, combined.mean_signal) == (2, -55)


def test_quiet_needs_positive_evidence_missing_and_downtime_never_fill_cells():
    log = SurveyLog()
    log.add_interval("rx", 1, 5, 7)
    log.add_interval("rx", 1, 7, 9, state="missing")
    dwell, down = SurveyLog.replay(log.lines()).intervals
    quiet = GridReading(record(1), "2.4", dwell, quiet=True)
    rows = [quiet, GridReading(record(2, lon=-179.93, seconds=7), "2.4", down),
            survey(3, lon=-179.82, signal=None),
            GridReading(record(4, lon=179.82), "2.4", dwell),
            GridReading(record(5, "second", dwell=200, family="spectrum"), "2.4", None, quiet=True),
            survey(6, lon=None), survey(7, seconds=None)]
    result = LAYER.compare(rows)
    cell, = result.cells
    assert (cell.samples, cell.quiet_samples, cell.mean_signal) == (2, 2, None)
    first, second = result.visits
    assert (first.downtime, first.missing_signal, first.unplaced, first.untimed) == (1, 2, 1, 1)
    assert first.quiet_samples == second.quiet_samples == 1
    assert first.measured_fraction == pytest.approx(0.25)
    assert second.unknown_fraction == pytest.approx(0.75)
    mixed, = LAYER.compare([*rows, survey(8, signal=0)]).cells
    assert mixed.mean_signal == 0 and mixed.quiet_samples == 2
    assert LAYER.share(rows, access=ACCESS, review=review(rows))["count"] == 2
    for item in (rows[1], rows[2], GridReading(record(9, dwell=0), "2.4", None)):
        with pytest.raises(ValueError, match="dwell"):
            replace(item, quiet=True)


def test_fraction_clips_partial_cells_and_excludes_a_hole_across_the_date_line():
    polygon = Geometry(type="Polygon", coordinates=(
        box(179.85, -179.85), box(179.95, -179.95, 10.025, 10.075)))
    layer = replace(LAYER, area=polygon)
    rows = [survey(1, lon=179.88), survey(2, lon=179.83), survey(3, lon=179.97),
            survey(4, "second", lon=-179.91), survey(5, "second", lon=-179.97)]
    first, second = layer.compare(rows).visits
    assert first.samples == second.samples == 1
    height = math.sin(math.radians(10.1)) - math.sin(math.radians(10))
    hole = math.sin(math.radians(10.075)) - math.sin(math.radians(10.025))
    total = 0.3 * height - 0.1 * hole
    assert first.measured_fraction == pytest.approx(0.05 * height / total)
    assert second.measured_fraction == pytest.approx((0.1 * height - 0.05 * hole) / total)


def test_equal_degree_cells_have_different_areas_at_high_latitudes():
    polygon = Geometry(type="Polygon", coordinates=(box(179, -180, 80, 82),))
    rows = [survey(1, lat=80.3), survey(2, "second", lat=81.3)]
    result = replace(LAYER, area=polygon).compare(rows, resolution_deg=1)
    first, second = result.visits
    assert first.measured_fraction > second.measured_fraction
    assert first.unknown_fraction == pytest.approx(second.measured_fraction)


def test_local_join_requires_both_sources_and_never_enters_a_shared_cell():
    original = record(3, lon=None)
    fix = record(4)
    joined = survey(2, "second", contributors=(original.id, fix.id))
    rows = [survey(1), joined]
    assert LAYER.compare(rows).visits[1].samples == 0
    assert LAYER.compare(rows, evidence=[original, fix]).visits[1].samples == 1
    blocked = LAYER.compare(rows, evidence=[original, fix], excluded={fix.id})
    assert blocked.visits[1].samples == 0
    assert "cells" not in LAYER.share(rows, access=ACCESS, review=review(rows))


@pytest.mark.parametrize("context", ["file", "picture"])
def test_sharing_rebins_fine_samples_and_rechecks_sparsity_after_filters(context):
    rows = [survey(1), survey(2, lon=179.93), survey(3, "second", lon=179.98),
            survey(4, lon=-179.93), survey(5, "second", lon=-179.93, signal=None)]
    assert len(LAYER.compare(rows, resolution_deg=0.01).cells) == 4
    policy = review(rows)
    shared = LAYER.share(rows, access=ACCESS, review=policy, context=context)
    cell, = shared["cells"]
    assert set(cell) == {"geometry", "visits", "samples"}
    assert (cell["visits"], cell["samples"]) == (2, 3)
    ring, = cell["geometry"]["coordinates"]
    assert ring[0] == pytest.approx([179.9, 10])
    assert ring[2] == pytest.approx([180, 10.1])
    text = json.dumps(shared)
    for private in ("179.923456", "10.034567", "private-name", "first", "second", "bucket",
                    "event-", "rx", "channel", "dBm", rows[0].place.id):
        assert private not in text
    smaller = Geometry(type="Polygon", coordinates=(box(179.8, 179.95),))
    for selection in (replace(LAYER, visits=("first",)), replace(LAYER, area=smaller)):
        assert "cells" not in selection.share(rows, access=ACCESS, review=policy)
    for key in ("second", rows[2].place.id):
        assert "cells" not in LAYER.share(rows, access=ACCESS, review=policy, excluded={key})
    assert "cells" not in LAYER.share(rows, access=ACCESS, review=policy, context="remote")


def test_review_withholds_protected_zones_identifying_routes_and_mismatched_bands():
    rows = [survey(1), survey(2, "second")]
    zone = ((10, 179.95, 11, -179.85),)
    for policy in (review(rows, identifying=True), review(rows, protected_zones=zone),
                   review(rows[:1]), review(rows, bands={r.place.id: "6" for r in rows})):
        assert "cells" not in LAYER.share(rows, access=ACCESS, review=policy)
    with pytest.raises(PermissionError):
        LAYER.share(rows, access=replace(ACCESS, local=False), review=review(rows))
    with pytest.raises(ValueError):
        LAYER.share(rows, access=ACCESS, review=review(rows), context="revealed")


@pytest.mark.parametrize("other", [
    survey(2), survey(2, "second", handling=Handling(scope="local")),
    survey(2, "second", handling=Handling(scope="shared", withheld=("signal",))),
    survey(2, "second", handling=Handling(scope="shared", credit="Unreviewed")),
    survey(2, "second", contributors=("missing",)), survey(2, "second", seconds=None),
    survey(2, "second", lon=None), survey(2, "second", signal=None),
])
def test_unusable_second_sample_does_not_unlock_shared_geometry(other):
    rows = [survey(1), other]
    assert "cells" not in LAYER.share(rows, access=ACCESS, review=review(rows))


def test_invalid_or_conflicting_evidence_is_not_silently_relabelled():
    row = survey(1)
    with pytest.raises(ValueError):
        replace(row, band="6")
    with pytest.raises(ValueError):
        replace(row, place=record(1, scale="dBFS"))
    with pytest.raises(ValueError):
        replace(row, reading=spectrum(2, "second").reading)
    with pytest.raises(ValueError):
        LAYER.compare([row, survey(1, signal=-45)])
    with pytest.raises(ValueError):
        replace(LAYER, visits=("first", "first"))
    with pytest.raises(ValueError):
        replace(LAYER, area=Geometry.point(lat=5, lon=0)).compare([])
