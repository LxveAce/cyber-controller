from src.core.field.survey_area import Area, Bounds
from src.core.field.survey_keep import CheckResult, Difference
from src.core.geo.layers import KINDS, WORLD

from . import Comparison, homes


def _tight(bounds: Bounds) -> Bounds:
    south, west, north, east = bounds.south, bounds.west, bounds.north, bounds.east
    if south == north:
        south, north = max(-90, south - 0.001), min(90, north + 0.001)
    if west == east:
        west, east = max(-180, west - 0.001), min(180, east + 0.001)
    return Bounds(south, west, north, east)


def check(pair: Comparison) -> CheckResult:
    folder, staged = homes(pair)
    session = pair.staged.session
    before = folder.revision(session), staged.revision(session)
    difference = CheckResult((Difference("map", "folder", None, None, None),))
    world = Bounds(*WORLD)
    expected = folder.area(world, session=session)
    if expected != staged.area(world, session=session):
        return difference
    if expected.bounds:
        box = _tight(expected.bounds)
        # A merged cell can hide a layer behind its first point.
        possible = KINDS if expected.merged else {point.layer for point in expected.points}
        # The tight box still contains every point. Only a crowded grid needs another walk.
        if expected.total > 4:
            expected = folder.area(box, session=session, limit=4)
        if expected != staged.area(box, session=session, limit=4):
            return difference
        for kind in KINDS:
            layers = frozenset({kind})
            if kind not in possible:
                filtered = Area((), 0, 0, None)
            elif len(possible) == 1:
                filtered = expected
            else:
                filtered = folder.area(box, layers=layers, session=session, limit=4)
            if filtered != staged.area(box, layers=layers, session=session, limit=4):
                return difference
    if before != (folder.revision(session), staged.revision(session)):
        return difference
    return CheckResult(())
