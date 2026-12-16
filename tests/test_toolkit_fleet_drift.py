from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.core.toolkit.fleet_drift import (
    BoardComparison,
    BuildSnapshot,
    Difference,
    ExpectedBoard,
    ObservedBoard,
    compare_fleet,
)


NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
AGE = timedelta(minutes=5)
MAIN = BuildSnapshot("main", "controller", "3", frozenset({"display", "logging"}))
RADIO = BuildSnapshot("radio", "receiver", "7", frozenset({"scan"}))


def report(name, board_id, *, port="COM4", builds=(MAIN, RADIO), **changes):
    values = dict(
        report_id=name, board_id=board_id, captured_at=NOW - timedelta(minutes=1),
        role="sensor", builds=builds, identity_verified=True, port=port,
    )
    values.update(changes)
    return ObservedBoard(**values)


def test_reused_port_stale_clock_duplicate_and_radio_change():
    expected = (
        ExpectedBoard("node-a", "sensor", (MAIN, RADIO)),
        ExpectedBoard("node-b", "sensor", (MAIN, RADIO)),
        ExpectedBoard("node-c", "sensor", (MAIN, RADIO)),
        ExpectedBoard("node-d", "sensor", (MAIN, RADIO)),
    )
    changed_radio = replace(RADIO, firmware="receiver-next")
    rows = (
        report("a", "node-a", port="COM4"),
        report("b", "node-b", port="COM4", clock_consistent=False),
        report("c", "node-c", port="COM8", builds=(MAIN, changed_radio)),
        report("c", "node-c", port="COM8", builds=(MAIN, changed_radio)),
        report("unverified", None, port="COM4", builds=(MAIN, changed_radio)),
    )
    result = compare_fleet(expected, rows, as_of=NOW, max_age=AGE)
    assert result == (
        BoardComparison("node-a", "compared", "a", timedelta(minutes=1)),
        BoardComparison("node-b", "unresolved", "b", timedelta(minutes=1)),
        BoardComparison("node-c", "compared", "c", timedelta(minutes=1),
                        (Difference("radio.firmware", "receiver", "receiver-next"),)),
        BoardComparison("node-d", "missing", None, None),
    )
    assert sum(len(row.differences) for row in result) == 1


def test_conflicting_reports_and_unverified_identity_are_unresolved():
    board = (ExpectedBoard("one", "display", (MAIN,)),)
    one = report("first", "one", role="display", builds=(MAIN,))
    two = report("second", "one", role="other", builds=(MAIN,))
    assert compare_fleet(board, (one, two), as_of=NOW, max_age=AGE)[0].state == "unresolved"
    assert compare_fleet(board, (replace(one, identity_verified=False),),
                         as_of=NOW, max_age=AGE)[0].differences == ()
    assert compare_fleet(board, (replace(one, captured_at=NOW - timedelta(hours=1)),),
                         as_of=NOW, max_age=AGE)[0].state == "unresolved"


def test_fields_and_processors_remain_distinct_when_partial():
    board = (ExpectedBoard("one", "display", (MAIN, RADIO)),)
    partial = report("one", "one", role=None, builds=(replace(MAIN, revision="4"),))
    result, = compare_fleet(board, (partial,), as_of=NOW, max_age=AGE)
    assert result.differences == (Difference("main.revision", "3", "4"),)
    assert result.unknown_fields == (
        "role", "radio.firmware", "radio.revision", "radio.capabilities",
    )


def test_role_revision_and_capabilities_are_compared_per_processor():
    board = (ExpectedBoard("one", "sensor", (MAIN, RADIO)),)
    changed = report(
        "one", "one", role="gateway",
        builds=(replace(MAIN, capabilities=frozenset({"display"})),
                replace(RADIO, revision="8")),
    )
    result, = compare_fleet(board, (changed,), as_of=NOW, max_age=AGE)
    assert result.differences == (
        Difference("role", "sensor", "gateway"),
        Difference("main.capabilities", frozenset({"display", "logging"}),
                   frozenset({"display"})),
        Difference("radio.revision", "7", "8"),
    )


def test_invalid_processor_and_duplicate_builds_are_rejected():
    with pytest.raises(ValueError):
        BuildSnapshot("aux")
    with pytest.raises(ValueError):
        ExpectedBoard("one", "sensor", (MAIN, MAIN))
