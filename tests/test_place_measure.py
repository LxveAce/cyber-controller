"""Ground estimates and private plan geometry, using synthetic positions."""

import json
import math

import pytest

from src.core.geo.place_measure import MAX_VERTICES, measure, validate_plan_geometry
from src.core.geo.place_record import Geometry
from src.core.map_tiles import lonlat_to_tile_frac


RADIUS = 6_371_008.8
SHELL = [[178, -2], [-178, -2], [-178, 2], [178, 2], [178, -2]]
HOLE = [[179, -1], [-179, -1], [-179, 1], [179, 1], [179, -1]]


def line(*points):
    return {"type": "LineString", "coordinates": list(points)}


def polygon(*rings):
    return {"type": "Polygon", "coordinates": list(rings)}


def test_equator_distance_and_initial_true_bearing():
    leg = measure(line((0, 0), (1, 0)))
    assert leg.length_m == pytest.approx(111_195.08, abs=0.01)
    assert leg.initial_bearing_deg == pytest.approx(90)
    route = measure(line((0, 0), (0, 1), (1, 1)))
    assert route.initial_bearing_deg == pytest.approx(0)
    assert route.length_m == pytest.approx(222_373.22, abs=0.1)


def test_short_arc_across_the_date_line_in_both_directions():
    a, b = (179.9, 0), (-179.9, 0)
    east = measure(line(a, b))
    west = measure(line(b, a))
    assert east.length_m == pytest.approx(22_239.016, abs=0.01)
    assert west.length_m == pytest.approx(east.length_m)
    assert east.initial_bearing_deg == pytest.approx(90)
    assert west.initial_bearing_deg == pytest.approx(270)


def test_polar_leg_is_not_clipped_to_the_display():
    across = measure(line((0, 89), (180, 89)))
    assert across.length_m == pytest.approx(2 * math.pi * RADIUS / 180)
    assert across.initial_bearing_deg == pytest.approx(0)
    assert measure(line((0, 90), (90, 89))).initial_bearing_deg is None
    assert measure(line((43, 89), (-74, 90))).initial_bearing_deg == 0
    assert measure(line((180, 20), (-180, 21))).initial_bearing_deg == 0


def test_opposite_intersections_of_great_circles_are_disjoint():
    route = line((-10, 0), (10, 0), (180, -10), (180, 10))
    assert measure(route).length_m > math.pi * RADIUS


def test_great_circle_curves_north_into_a_crossing():
    with pytest.raises(ValueError, match="crosses"):
        measure(line((-60, 60), (60, 60), (0, 70), (0, 80)))


def test_zoom_changes_tile_span_and_preserves_ground_measurements():
    a, b = (12, 60), (13, 60)
    route = validate_plan_geometry(line(a, b))
    plan = validate_plan_geometry(polygon(SHELL, HOLE))

    def at_zoom(zoom):
        span = math.dist(*(lonlat_to_tile_frac(lat, lon, zoom) for lon, lat in (a, b)))
        return span, measure(route), measure(plan)

    small, leg, area = at_zoom(2)
    large, zoomed_leg, zoomed_area = at_zoom(18)
    assert large == pytest.approx(small * 2**16)
    assert zoomed_leg == leg
    assert zoomed_area == area
    assert leg.length_m == pytest.approx(55_597.01, abs=0.1)
    assert leg.initial_bearing_deg == pytest.approx(89.56698, abs=0.0001)


def test_one_eighth_of_the_sphere():
    octant = polygon([[0, 0], [90, 0], [0, 90], [0, 0]])
    result = measure(octant)
    assert result.area_m2 == pytest.approx(math.pi * RADIUS**2 / 2)
    assert result.perimeter_m == pytest.approx(3 * math.pi * RADIUS / 2)


def test_quarter_sphere_with_opposite_corners_has_no_preferred_first_vertex():
    corners = [(0, 0), (90, 0), (180, 0), (0, 90)]
    for i in range(len(corners)):
        ring = corners[i:] + corners[:i + 1]
        assert measure(polygon(ring)).area_m2 == pytest.approx(math.pi * RADIUS**2)


def test_metre_scale_area_away_from_the_equator():
    step = math.degrees(1 / RADIUS)
    ring = [(37, 60), (37 + 2 * step, 60), (37 + 2 * step, 60 + step),
            (37, 60 + step), (37, 60)]
    assert measure(polygon(ring)).area_m2 == pytest.approx(1, abs=1e-6)


def test_round_trip_preserves_date_line_hole_and_order_without_aliasing():
    original = polygon(SHELL, HOLE)
    wire = json.loads(json.dumps(original))
    shape = validate_plan_geometry(wire)
    wire["coordinates"][0][0][0] = 0
    assert shape.to_json() == original
    assert validate_plan_geometry(json.loads(json.dumps(shape.to_json()))) == shape
    assert "178" not in repr(shape)
    result = measure(shape)
    outer = measure(polygon(SHELL))
    assert result.area_m2 == pytest.approx(outer.area_m2 - measure(polygon(HOLE)).area_m2)
    assert result.perimeter_m == outer.perimeter_m
    assert measure(polygon(SHELL[::-1], HOLE)).area_m2 == pytest.approx(result.area_m2)
    assert measure(polygon(SHELL, HOLE[::-1])).area_m2 == pytest.approx(result.area_m2)


def test_polar_cap_with_two_disjoint_holes():
    cap = [(-135, 85), (-45, 85), (45, 85), (135, 85), (-135, 85)]
    first = [(0, 88), (1, 88), (1, 89), (0, 88)]
    second = [(90, 88), (91, 88), (91, 89), (90, 88)]
    area = measure(polygon(cap, first, second)).area_m2
    expected = measure(polygon(cap)).area_m2 - 2 * measure(polygon(first)).area_m2
    assert area == pytest.approx(expected)


def test_valid_concave_ring_with_a_straight_through_vertex():
    ring = [(0, 0), (1, 0), (2, 0), (1, 1), (2, 2), (0, 2), (0, 0)]
    assert measure(polygon(ring)).area_m2 > 0


def test_waypoint_preserves_zero_coordinates():
    point = Geometry.point(lat=0, lon=0)
    assert validate_plan_geometry(point.to_json()) == point
    with pytest.raises(ValueError):
        measure(point)


@pytest.mark.parametrize("shape", [
    line((0, 0), (180, 0)),
    line((0, 40), (179.999999, -40)),
    line((180, 5), (-180, 5)),
    line((0, 90), (42, 90)),
    line((0, 0), (1, 0), (0.5, 0)),
    line((0, 0), (2, 2), (2, 0), (0, 2)),
    polygon([(0, 0), (1, 0), (2, 0), (0, 0)]),
    polygon([(0, 0), (120, 0), (-120, 0), (0, 0)]),
    polygon([(0, 0), (2, 2), (2, 0), (0, 2), (0, 0)]),
    polygon([(179, 0), (-179, 2), (-179, 0), (179, 2), (179, 0)]),
    polygon([(0, 0), (2, 0), (2, 2), (1, 0), (0, 2), (0, 0)]),
    polygon([(0, 0), (2, 0), (2, 2), (1, 1), (2, 0), (0, 0)]),
    polygon([(0, 0), (180, 0), (90, 20), (0, 0)]),
    polygon(SHELL, [(0, 0), (1, 0), (1, 1), (0, 0)]),
    polygon(SHELL, [(178, 0), (179, 0), (179, 1), (178, 0)]),
    polygon(SHELL, [(177, 0), (179, 0), (179, 1), (177, 0)]),
    polygon(SHELL, HOLE, [(179.5, 0), (180, 0), (180, 0.5), (179.5, 0)]),
    polygon(SHELL, HOLE, [(178.5, 0), (180, 0), (180, 0.5), (178.5, 0)]),
    polygon(SHELL, HOLE, HOLE),
])
def test_invalid_topology_is_neither_measured_nor_accepted_as_a_plan(shape):
    for operation in (measure, validate_plan_geometry):
        with pytest.raises(ValueError):
            operation(shape)


@pytest.mark.parametrize("shape", [
    line((1, 2)), line((0, 0), (5,)), line((0, 0), (5, 6, 7)),
    line((0, 0), (False, 1)), line((0, 0), (1, "1")),
    line((0, 0), (181, 5)), line((0, 0), (5, -91)),
    line((0, 0), (math.nan, 0)), line((0, 0), (0, math.inf)),
    polygon(SHELL[:-1]), polygon(SHELL, HOLE[:-1]),
    dict(polygon(SHELL), crs="EPSG:3857"),
    {"type": "MultiPoint", "coordinates": [[0, 0], [1, 1]]},
])
def test_plan_reuses_coordinate_and_structure_checks(shape):
    with pytest.raises(ValueError):
        validate_plan_geometry(shape)


def test_vertex_budget_applies_across_rings_before_pairwise_checks():
    for shape in (line(*[(0, 0)] * (MAX_VERTICES + 1)),
                  polygon(*[SHELL] * (MAX_VERTICES // len(SHELL) + 1))):
        with pytest.raises(ValueError, match="Too many plan vertices"):
            validate_plan_geometry(shape)


def test_invalid_geometry_does_not_disclose_coordinates():
    with pytest.raises(ValueError) as error:
        validate_plan_geometry(line((12.34567, 1), (12.34567, 1)))
    assert "12.34567" not in str(error.value)
