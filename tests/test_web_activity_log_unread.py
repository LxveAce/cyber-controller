"""The activity log's answers count the records this version of the app cannot read, as those a
later version wrote, and the check does not call the log broken for them."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from src.security import audit_trail
from tests.support.gate_home import GateHome
from tests.test_web_activity_log import HDR, app_for


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


@pytest.fixture
def rig(home, monkeypatch):
    made = app_for(home, monkeypatch)
    yield made
    made.app.extensions["cc_begin_close"]()


def later(line: bytes) -> bytes:
    """*line* as a later version would write its record: with a field this version does not
    know."""
    row = json.loads(line)
    row["source"] = "a later version"
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def test_both_answers_count_the_records_a_later_version_wrote(home, rig):
    for number in range(3):
        rig.trail.record("flash", {"n": number})
    path = home.root / "audit-trail.jsonl"
    first, *rest = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(first + b"".join(later(line) for line in rest))
    rig.trail.record("app_start")

    shown = rig.log()
    checked = rig.client.post("/api/activity-log/check", headers=HDR).get_json()

    assert shown["unread"] == 2
    assert [record["action"] for record in shown["records"]] == ["app_start", "flash"]
    assert checked == {"whole": True, "first_bad": -1, "records": 4, "unread": 2,
                       "unchecked": 0}


def test_a_log_of_this_version_s_records_counts_none(rig):
    rig.trail.record("flash")

    assert rig.log()["unread"] == 0
    checked = rig.client.post("/api/activity-log/check", headers=HDR).get_json()
    assert (checked["unread"], checked["unchecked"]) == (0, 0)


def test_a_log_kept_in_memory_counts_none(home, monkeypatch):
    rig = app_for(home, monkeypatch, audit=audit_trail.AuditTrail())
    try:
        rig.trail.record("flash")

        assert rig.log()["unread"] == 0
        checked = rig.client.post("/api/activity-log/check", headers=HDR).get_json()
        assert (checked["unread"], checked["unchecked"]) == (0, 0)
    finally:
        rig.app.extensions["cc_begin_close"]()


def test_the_check_says_how_many_records_it_could_not_check(home, rig):
    for number in range(3):
        rig.trail.record("flash", {"n": number})
    path = home.root / "audit-trail.jsonl"
    first, second, third = path.read_bytes().splitlines(keepends=True)
    row = json.loads(later(second))
    row["details"] = {"n": 7}       # changed, or hashed another way: it cannot be told
    path.write_bytes(first + json.dumps(row).encode() + b"\n" + third)

    checked = rig.client.post("/api/activity-log/check", headers=HDR).get_json()

    assert checked == {"whole": True, "first_bad": -1, "records": 3, "unread": 1,
                       "unchecked": 1}
