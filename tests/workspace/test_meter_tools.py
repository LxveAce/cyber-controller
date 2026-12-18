"""Local Evidence route and recording-clock checks for the beacon meter."""

import json
import sys

import pytest

from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_frames import offline

PAGE = "/work/analyze/evidence"
COMMAND = "evidence.readMeter"
DEFAULT = dict(sample=0, second=36, resetAt=0, scale=0, volume=30, muted=True)


@pytest.fixture
def submit():
    with offline() as (client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        snapshot = client.get(COMMANDS).json
        descriptor, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
        assert descriptor["dangerClass"] == ["READ"] and descriptor["confirmation"] == "none"
        assert COMMAND not in snapshot["disabled"] and "fixture" not in boot["capabilities"]

        def post(*, extra=None, event=None, **changes):
            data = dict(id=COMMAND, registryRevision=snapshot["revision"],
                        documentId=boot["documentId"], revision=boot["revision"],
                        request=DEFAULT | changes)
            return client.post(INVOKE, headers=headers | (extra or {}), json=data | (event or {}))

        yield post


def test_grade_and_calibrated_range(submit):
    early = submit(second=2).json["result"]
    assert early["grade"] == "Decoded" and early["range_m"] is None
    full = submit().json["result"]
    assert full["fields"] == dict(uuid="00000000-0000-4000-8000-000000000001",
                                  major=7, minor=3, tx_power=-59)
    assert full["grade"] == "Corroborated"
    assert full["range_m"] == pytest.approx(10 ** ((-59 - full["current"]["smooth"]) / 20), abs=0.1)
    assert submit(second=15).json["result"]["range_m"] < full["range_m"]
    assert submit(scale=-15).json["result"]["range_m"] == full["range_m"]


def test_history_and_freshness(submit):
    waiting = submit(second=0).json["result"]
    assert waiting["age"] is waiting["fields"] is waiting["peak"] is None
    recent = submit(second=38).json["result"]
    assert recent["age"] == 2 and recent["state"] == "Recent"
    assert [row["second"] for row in recent["replay"]["history"]] == list(range(9, 37))
    assert submit(second=16).json["result"]["trend"] == "Rising"
    assert submit(second=32).json["result"]["trend"] == "Steady"
    assert submit(second=36).json["result"]["trend"] == "Falling"
    for t, state in [(0, "Waiting"), (39, "Stale"), (48, "Stale"), (49, "Lost"), (70, "Lost")]:
        view = submit(second=t, muted=False).json["result"]
        assert view["state"] == state and view["trend"] == "Unknown"
        assert not view["audible"]
        assert all(view[key] is None for key in ("current", "level", "range_m", "frequency"))
        if t == 70:
            assert view["replay"]["history"] == []


def test_fusion_ambiguity_and_errors(submit):
    first = submit(second=2).json["result"]
    assert first["replay"]["history"] == [
        dict(second=1, raw=-93, smooth=-93), dict(second=2, raw=-90, smooth=-91.8)]
    assert first["replay"]["inputs"][2]["status"] == "Idle"
    a, b, c = [submit(sample=index, second=40).json["result"] for index in range(3)]
    assert a["age"] == 4 and a["state"] == "Stale"
    assert a["fields"] == b["fields"] == c["fields"]
    assert [v["address"] for v in (a, b, c)] == ["A", "B", "C"]
    assert b["current"]["raw"] == -85 and c["current"]["raw"] == -49
    assert b["grade"] == c["grade"] == "Ambiguous" and b["range_m"] is c["range_m"] is None
    left, right, aux = b["replay"]["inputs"]
    assert left == dict(name="Left", rate=0.8, age=0, status="Active")
    assert right == dict(name="Right", rate=0, age=None, status="Idle")
    assert aux["status"] == "Failed" and "Incomplete frame" in aux["error"]


def test_levels_scale_and_silence(submit):
    frames = [submit(second=t, muted=False).json["result"] for t in range(1, 17)]
    assert {view["level"] for view in frames} == set(range(1, 8))
    assert len({view["frequency"] for view in frames}) == 7
    assert all(view["audible"] for view in frames)
    assert not submit().json["result"]["audible"]
    assert not submit(volume=0, muted=False).json["result"]["audible"]
    low = submit(scale=-20).json["result"]
    high = submit(scale=20).json["result"]
    assert high["level"] > low["level"] and high["current"] == low["current"]


def test_reset_keeps_recording(submit):
    before = submit().json["result"]
    reset = submit(resetAt=36).json["result"]
    assert reset["peak"] == reset["current"]["smooth"] < before["peak"]
    assert reset["replay"]["history"] == [before["replay"]["history"][-1]]
    assert len(before["replay"]["history"]) == 30
    assert reset["recorded"] == before["recorded"] == 36
    assert submit().json["result"] == before


def test_refusal_keeps_recording(submit):
    before = submit().json["result"]
    for changes in [dict(sample=3), dict(second=71), dict(second=-1), dict(resetAt=37),
                    dict(resetAt=-1), dict(scale=21), dict(volume=101)]:
        assert submit(**changes).status_code == 400
    for changes in [dict(muted=1), dict(sample=True), dict(address="other"),
                    dict(samples=[]), dict(live=True), dict(event={"revision": -1}),
                    dict(event={"registryRevision": "expired"})]:
        assert submit(**changes).status_code == 409
    assert submit(extra={"X-CSRF-Token": "invalid"}).status_code == 403
    assert submit(extra={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
    assert submit().json["result"] == before


def serve():
    with offline() as (client, _):
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            with client.open(**message) as response:
                print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                      body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    serve()
