from src.core.field.survey_area import Bounds
from src.core.field.survey_keep import CheckResult, Difference
from src.core.geo.layers import WORLD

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
        # The tight box still contains every point. Only a crowded grid needs another walk.
        if expected.total > 4:
            expected = folder.area(box, session=session, limit=4)
        if expected != staged.area(box, session=session, limit=4):
            return difference
        alerts = frozenset({"alert"})
        expected = folder.area(box, layers=alerts, session=session, limit=1)
        if expected != staged.area(box, layers=alerts, session=session, limit=1):
            return difference
    if before != (folder.revision(session), staged.revision(session)):
        return difference
    return CheckResult(())
