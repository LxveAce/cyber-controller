"""Disclosure checks on the complete JSON a map consumer receives."""

import json
from dataclasses import replace

import pytest

from src.core.geo.place_privacy import CoverageReview, MapAccess, MapProjection
from src.core.geo.place_record import Clock, Geometry, Handling, Links, Place, Position, Source
from src.core.toolkit.survey_log import PacketLocator

ACCESS = MapAccess(user="canary-user", session="canary-login", document="canary-document",
                   revision=17, audience="canary-audience", role="operator", local=True)
POINT = Geometry.point(lat=12.3456789, lon=-23.4567891)
WHEN = 1797457175123
CREDIT = "Example survey contributors"


def place(n=1, **changes):
    fields = dict(
        scope_key=b"canary-key", event=f"canary-event-{n}",
        source=Source(family="survey", revision="canary-version", stream="canary-stream",
                      ordinal=n, file="canary-file", device="canary-device"),
        links=Links(session=f"canary-visit-{n}", subject="canary-name",
                    packet=PacketLocator("canary-capture", 0, 1, n, None)),
        time=Clock(basis="gps", observedUtcMs=WHEN, segment="canary-segment",
                   breakReason="canary-error"),
        position=Position(role="receiver", state="placed", geometry=POINT,
                          method="canary-method", fixUtcMs=WHEN),
        seen={"kind": "mesh", "network": "canary-network", "reportUtcMs": WHEN},
        handling=Handling(scope="shared"),
    )
    return Place(**(fields | changes))


def safe(result, *places):
    wire = json.dumps(result, allow_nan=False)
    for value in ("canary", str(WHEN), "12.3456789", "-23.4567891", *(p.id for p in places)):
        assert value not in wire


def test_masked_aliases_are_local_to_one_document_and_keep_selection_stable():
    rows = [place(), place(2), place(3, links=Links(subject="canary-other"))]
    view = MapProjection(ACCESS, rows)
    masked = view.project(ACCESS)
    safe(masked, *rows)
    assert masked["context"] == "masked" and masked["warning"]
    first, second, third = masked["rows"]
    assert set(first) == {"id", "alias", "role", "state", "kind"}
    assert first["alias"] == second["alias"] != third["alias"]
    assert first["id"] != second["id"]
    assert masked == view.project(ACCESS)
    other = replace(ACCESS, document="other")
    fresh = MapProjection(other, rows).project(other)["rows"][0]
    assert fresh["id"] != first["id"] and fresh["alias"] != first["alias"]


@pytest.mark.parametrize("context", ["remote", "picture", "file"])
def test_safe_output_rebuilt_after_reveal_without_shape_or_joins(context):
    shape = Geometry(type="LineString", coordinates=[POINT.coordinates, (1, 2)])
    position = Position(role="reference", state="placed", geometry=shape)
    rows = [place(), place(2), place(3, position=position, links=Links(query="canary-query"))]
    view = MapProjection(ACCESS, rows)
    view.reveal(ACCESS, confirmed=True)
    assert view.project(ACCESS, "revealed")["rows"][2]["geometry"] == shape.to_json()
    result = view.project(ACCESS, context)
    safe(result, *rows)
    assert set(result) == {"context", "count", "credits", "warning"}
    assert result["count"] == 3 and result["warning"]
    with pytest.raises(PermissionError):
        view.project(ACCESS, "revealed")


def test_reveal_is_explicit_local_and_expires_even_at_the_boundary():
    now = [100.0]
    p = place(handling=Handling(scope="local"))
    view = MapProjection(ACCESS, [p], clock=lambda: now[0])
    for answer in (False, 1, "yes"):
        with pytest.raises(PermissionError):
            view.reveal(ACCESS, confirmed=answer)
    with pytest.raises(PermissionError):
        view.project(ACCESS, "revealed")
    view.reveal(ACCESS, confirmed=True)
    now[0] += 59
    row, = view.project(ACCESS, "revealed")["rows"]
    assert row["geometry"] == POINT.to_json()
    assert row["observedUtcMs"] == WHEN
    assert "canary" not in json.dumps(row)
    now[0] += 1
    with pytest.raises(PermissionError):
        view.project(ACCESS, "revealed")
    safe(view.project(ACCESS), p)


def test_expiry_while_building_the_response_discards_the_result():
    ticks = iter((0, 59, 60))
    view = MapProjection(ACCESS, [place()], clock=lambda: next(ticks))
    view.reveal(ACCESS, confirmed=True)
    with pytest.raises(PermissionError):
        view.project(ACCESS, "revealed")


@pytest.mark.parametrize("change", [
    {"user": "canary-foreign"}, {"document": "other"}, {"revision": 18},
    {"audience": "other"}, {"session": "new"}, {"role": "viewer"}, {"local": False},
])
def test_changed_access_revokes_exact_even_after_return(change):
    view = MapProjection(ACCESS, [place()])
    view.reveal(ACCESS, confirmed=True)
    with pytest.raises(PermissionError) as error:
        view.project(replace(ACCESS, **change), "revealed")
    safe(str(error.value))
    with pytest.raises(PermissionError):
        view.project(ACCESS, "revealed")


def test_close_and_unknown_context_never_echo_input():
    view = MapProjection(ACCESS, [place()])
    with pytest.raises(PermissionError) as error:
        view.project(ACCESS, "canary-12.3456789")
    safe(str(error.value))
    view.reveal(ACCESS, confirmed=True)
    view.close()
    with pytest.raises(PermissionError):
        view.project(ACCESS, "revealed")
    with pytest.raises(PermissionError):
        view.reveal(ACCESS, confirmed=True)


@pytest.mark.parametrize("changes", [{"local": False}, {"role": "viewer"}])
def test_only_summary_for_remote_or_viewer(changes):
    access = replace(ACCESS, **changes)
    view = MapProjection(access, [place(), place(2), place(3, handling=Handling(scope="local"))])
    assert view.project(access, "remote")["count"] == 2
    for context in ("masked", "file", "picture", "revealed"):
        with pytest.raises(PermissionError):
            view.project(access, context)
    with pytest.raises(PermissionError):
        view.reveal(access, confirmed=True)


@pytest.mark.parametrize("context", ["private_file", "private_picture"])
def test_private_outputs_need_their_own_single_use_decision(context):
    view = MapProjection(ACCESS, [place()])
    view.reveal(ACCESS, confirmed=True)
    with pytest.raises(PermissionError):
        view.project(ACCESS, context)
    view.reveal(ACCESS, context=context, confirmed=True)
    row, = view.project(ACCESS, context)["rows"]
    assert row["geometry"] == POINT.to_json()
    assert "alias" not in row and "id" not in row
    with pytest.raises(PermissionError):
        view.project(ACCESS, context)


def test_source_restrictions_apply_even_in_private_review():
    ignored = place(2, links=Links(subject="ignore"))
    derived = place(3, links=Links(contributors=(ignored.id,)))
    rows = [
        place(), ignored, derived, place(4, handling=Handling(scope="unknown")),
        place(5, handling=Handling(scope="local", withheld=("time.observedUtcMs",))),
        place(6, handling=Handling(scope="local", credit="canary-path")),
        place(7, handling=Handling(scope="local", credit=CREDIT)),
        place(8, position=Position(role="reported_subject", state="withheld"),
              handling=Handling(scope="local", withheld=("geometry", "operator"))),
        place(9, links=Links(query="canary-unresolved")),
    ]
    view = MapProjection(ACCESS, rows, excluded={"ignore"}, credits={CREDIT})
    masked = view.project(ACCESS)
    safe(masked, *rows)
    assert masked["credits"] == [CREDIT]
    view.reveal(ACCESS, confirmed=True)
    exact = view.project(ACCESS, "revealed")
    assert exact["credits"] == [CREDIT]
    assert [r["state"] for r in exact["rows"]] == ["placed", "placed", "withheld"]
    safe(exact["rows"][-1], *rows)
    assert "geometry" not in exact["rows"][-1]


def test_conflicting_copies_and_unresolved_shapes_cannot_restore_a_withheld_place():
    original = place()
    restricted = place(handling=Handling(scope="shared", withheld=("seen.network",)))
    assert original.id == restricted.id
    derived = place(2, links=Links(contributors=(original.id,)))
    query = place(3, links=Links(query="canary-unknown"))
    for pair in ([original, restricted], [restricted, original]):
        view = MapProjection(ACCESS, [*pair, derived, query])
        view.reveal(ACCESS, confirmed=True)
        assert view.project(ACCESS, "revealed")["rows"] == []


def test_two_roles_for_one_event_do_not_make_a_group():
    report = place(2, event=place().event, position=Position(
        role="reported_subject", state="placed", geometry=POINT))
    view = MapProjection(ACCESS, [place(), report])
    assert view.project(ACCESS, "remote")["count"] == 0


def dwell(n, *, visit=None, point=POINT, channel=6, scale="dBm", **changes):
    return place(n, links=Links(session=visit or f"canary-visit-{n}"),
                 position=Position(role="receiver", state="placed", geometry=point),
                 seen={"kind": "coverage", "channel": channel, "scale": scale},
                 **changes)


def review(rows, **changes):
    return CoverageReview(**(dict(bands={p.id: "canary-band" for p in rows},
                                  protected_zones=(), identifying=False) | changes))


@pytest.mark.parametrize("context", ["file", "picture"])
def test_only_reviewed_coarse_coverage_survives(context):
    rows = [dwell(1, handling=Handling(scope="shared", credit=CREDIT)), dwell(2),
            dwell(3, point=Geometry.point(lat=55.123456, lon=65.123456))]
    view = MapProjection(ACCESS, rows, coverage=review(rows), credits={CREDIT})
    result = view.project(ACCESS, context)
    safe(result, *rows)
    assert result["credits"] == [CREDIT] and result["warning"]
    cell, = result["cells"]
    assert set(cell) == {"geometry", "visits", "samples"}
    assert cell["visits"] == cell["samples"] == 2
    assert cell["geometry"]["type"] == "Polygon"
    ring, = cell["geometry"]["coordinates"]
    assert ring[0] == pytest.approx([-23.5, 12.3])
    assert ring[2] == pytest.approx([-23.4, 12.4])
    assert "cells" not in view.project(ACCESS, "remote")


@pytest.mark.parametrize("second", [
    dwell(1), dwell(2, visit="canary-visit-1"), dwell(2, channel=7), dwell(2, scale="dBFS"),
    dwell(2, handling=Handling(scope="local")),
    dwell(2, handling=Handling(scope="shared", withheld=("links.session",))),
    dwell(2, handling=Handling(scope="shared", credit="canary-credit")),
])
def test_sparse_after_filtering_or_partitioning_has_no_geometry(second):
    rows = [dwell(1), second]
    result = MapProjection(ACCESS, rows, coverage=review(rows)).project(ACCESS, "file")
    safe(result, *rows)
    assert "cells" not in result


def test_coverage_fails_closed_on_unreviewed_area_protected_zone_or_identifying_journey():
    rows = [dwell(1), dwell(2)]
    for policy in (None, review(rows, identifying=True),
                   review(rows, protected_zones=((12.31, -23.49, 12.32, -23.48),)),
                   review(rows, bands={rows[0].id: "one", rows[1].id: "two"})):
        result = MapProjection(ACCESS, rows, coverage=policy).project(ACCESS, "picture")
        assert "cells" not in result
        safe(result, *rows)
    view = MapProjection(ACCESS, rows, coverage=review(rows), excluded={rows[1].id})
    for context in ("picture", "file", "remote"):
        result = view.project(ACCESS, context)
        assert "cells" not in result and result["count"] == 0
        assert result["credits"] == []


def test_coverage_review_is_pinned_and_handles_zones_across_the_date_line():
    rows = [dwell(1, point=Geometry.point(lat=1.05, lon=180)),
            dwell(2, point=Geometry.point(lat=1.05, lon=-179.96))]
    zone = ((1, 179.95, 1.1, -179.95),)
    protected = MapProjection(ACCESS, rows, coverage=review(rows, protected_zones=zone))
    assert "cells" not in protected.project(ACCESS, "file")
    assert "cells" in MapProjection(ACCESS, rows, coverage=review(rows)).project(ACCESS, "file")
    bands = {rows[0].id: "band"}
    pinned = MapProjection(ACCESS, rows, coverage=review(rows, bands=bands))
    bands[rows[1].id] = "band"
    assert "cells" not in pinned.project(ACCESS, "file")
