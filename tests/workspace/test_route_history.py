"""List, open and save the logs of earlier surveys through the installed Evidence commands.

Run as a module it serves the signed-in page over pipes, for recon-history.test.cjs.
"""

import csv
import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

import pytest

from src.core.alerts.classify import classify_ble
from src.core.alerts.evidence_log import CSV_COLUMNS, CSV_HEAD, EvidenceLog, redacted
from src.core.alerts.recon import Plan, ReconMode
from src.ui.web import gate_api
from src.ui.web.workspace.handlers import recon_history
from tests import survey_rig
from tests.survey_rig import Context
from tests.test_evidence_log import entry
from tests.test_log_files import _a_link_to_a_folder
from tests.test_packet_workspace import FIND_MY_KINDS, away_frame, sighting
from tests.workspace import bench
from tests.workspace.test_dispatch import INVOKE, factory, sign_in

REFRESH, OPEN, EXPORT = "reconHistory.refresh", "reconHistory.open", "reconHistory.export"
FULL, SHORT = "recon_20261225-140211_full.jsonl", "recon_20261224-090000.jsonl"
BEGAN = 1_798_207_331
PRIVATE = ("02:00:00:00:00:01", "Name 1", "3.25", "-4.125", "Name matches", "Maker")


class Desk:
    def __init__(self, client, headers, field, ctx, folder):
        self.client, self.headers, self.field, self.ctx, self.folder = client, headers, field, ctx, folder
        self.bench = bench.Bench(client, "evidence")

    def write(self, name, alerts=(), why="person", mark=True):
        log = EvidenceLog(self.folder / name)
        if mark:
            log.mark("start", time_utc=BEGAN)
        else:
            self.folder.mkdir(parents=True, exist_ok=True)
            log.path.touch()
        with log.path.open("ab") as stream:
            for alert in alerts:
                stream.write((json.dumps(alert.to_json(), separators=(",", ":")) + "\n").encode())
        if why:
            log.mark("end", time_utc=BEGAN + 1736, why=why)
        return log

    def full(self, count=3):
        return self.write(FULL, (entry(number) for number in range(count)))

    def done(self, what, **fields):
        reply = self.bench.send(what, **fields)
        assert reply.state == "done", reply
        return reply.result

    def refused(self, what, **fields):
        reply = self.bench.send(what, **fields)
        assert reply.state == "refused", reply
        return reply.code, reply.reason

    def logs(self):
        return {row["file"]: row for row in self.done(REFRESH)["logs"]["rows"]}

    def open(self, name=FULL):
        return self.done(self.logs()[name]["open"])

    def save(self, name=FULL, addresses=False, csv=False):
        reply = self.bench.send(self.open(name)["export"], addresses=addresses, csv=csv)
        assert reply.state == "done", reply
        return reply.result, reply.review


@contextmanager
def opened(root, changes):
    changes.setenv("CC_ALERTS_DIR", str(root / "alerts"))
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError), factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        ctx = Context(changes)
        field = app.extensions["cc_field"]
        field._services["recon"] = engine = ReconMode(ctx)
        client, headers = sign_in(app)
        try:
            yield Desk(client, headers, field, ctx, root / "alerts" / "recon")
        finally:
            engine.close()
            ctx.close()


@pytest.fixture
def desk(tmp_path, monkeypatch):
    with opened(tmp_path, monkeypatch) as app:
        yield app


def test_the_panel_stands_in_its_place_with_its_two_page_files(desk):
    panel, = [p for p in desk.bench.description()["panels"] if p["name"] == "history"]
    assert panel["title"] == "Recon history"
    assert [command["id"] for command in panel["commands"]] == [REFRESH, EXPORT, OPEN]


def test_the_list_says_how_each_survey_ended(desk):
    assert desk.done(REFRESH)["logs"]["rows"] == []
    desk.full()
    desk.write(SHORT, [redacted(entry())], why="stop_all")
    desk.write("recon_20261223-080000-1.jsonl", [redacted(entry())], why="")
    desk.write("recon_20261222-070000.jsonl", [entry()], why="", mark=False)
    desk.write("survey_00112233445566778899aabb.jsonl", [redacted(entry())], why="", mark=False)
    rows = desk.logs()
    assert len(rows) == 5
    said = {name: (row["started"], row["ended"], row["kind"]) for name, row in rows.items()}
    began = "2026-12-25 14:02:11 UTC"
    assert said == {
        FULL: (began, "14:31:07 UTC, stopped by a person", "Full"),
        SHORT: (began, "14:31:07 UTC, stopped by STOP ALL", "Redacted"),
        "recon_20261223-080000-1.jsonl": (began, "No end was recorded", "Redacted"),
        "recon_20261222-070000.jsonl": ("2026-12-22 07:00:00 UTC", "No end was recorded", "Full"),
        "survey_00112233445566778899aabb.jsonl": ("", "No end was recorded", "Redacted"),
    }
    assert rows[FULL]["size"] == -(-(desk.folder / FULL).stat().st_size // 1024)
    storage = desk.done(REFRESH)["storage"]
    assert storage["folder"] == str(desk.folder) and storage["file"] is None


def test_the_newest_log_stands_first_and_a_word_narrows_the_list(desk):
    for number, name in enumerate((FULL, SHORT)):
        desk.write(name, [entry()])
        os.utime(desk.folder / name, (BEGAN + number, BEGAN + number))
    assert list(desk.logs()) == [SHORT, FULL]
    with patch.object(recon_history, "listed", wraps=recon_history.listed) as listed:
        desk.done(REFRESH, sift={"sort": "started", "down": True, "find": "full"})
    assert listed.call_args.args[1].find == "full"


def test_a_log_that_just_began_is_not_taken_for_an_older_whole_one(desk):
    desk.write(SHORT, why="", mark=False)
    state = desk.field._services["recon"].state() | {"id": SHORT.removesuffix(".jsonl"), "state": "running"}
    with patch.object(ReconMode, "state", return_value=state):
        row, = desk.logs().values()
    assert (row["ended"], row["kind"]) == ("Running", "Redacted")


def test_a_survey_that_runs_reads_running_and_grows_under_newest(desk):
    engine = desk.field._services["recon"]
    desk.ctx.attach()
    assert engine.start(Plan(boards=("COM7",)))["ok"]
    try:
        # The survey runs a moment before the first line of its log is written.
        row, = survey_rig.until(desk.logs, every=0.1).values()
        assert row["ended"] == "Running" and row["kind"] == "Redacted"
        page = desk.done(row["open"])
        assert page["entries"]["rows"] == []
        desk.ctx.hear(1, name="Bodyworn")
        survey_rig.until(lambda: engine.state()["logged"] == 1)
        shown, = desk.done(page["newest"])["entries"]["rows"]
        assert (shown["address"], shown["name"], shown["maker"], shown["reasons"]) == ("Redacted",) * 4
    finally:
        engine.stop()
    assert next(iter(desk.logs().values()))["ended"].endswith("stopped by a person")


@pytest.mark.parametrize("point", ["middle", "stop"])
def test_the_log_of_a_killed_app_opens_and_has_no_end(desk, point):
    child = subprocess.Popen([sys.executable, "-m", survey_rig.__name__, str(desk.folder.parent), point],
                             stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[2])
    try:
        assert child.stdout.readline().strip() == "ready"
    finally:
        child.kill()
        child.wait(20)
        child.stdout.close()
    row, = desk.logs().values()
    assert row["ended"] == "No end was recorded" and row["started"]
    path = desk.folder / row["file"]
    path.write_bytes(path.read_bytes() + b'{"id":"alert')
    page = desk.done(row["open"])
    assert page["entries"]["total"] == len(page["entries"]["rows"]) == 3


def test_pages_go_back_to_the_oldest_entry_and_lose_none(desk):
    log = desk.full(1203)
    page = desk.open()
    assert page["says"] == f"{FULL}, entries 1203 to 704 of 1203, newest first."
    first = page["entries"]
    assert (len(first["rows"]), first["total"]) == (500, 1203)
    log.append(entry(9999))
    found = [row["name"] for row in first["rows"]]
    while first["next"]:
        page = desk.done(first["next"])
        first = page["entries"]
        found += [row["name"] for row in first["rows"]]
    assert found == [f"Name {number}" for number in range(1202, -1, -1)]
    assert page["says"] == f"{FULL}, entries 203 to 1 of 1204, newest first."
    assert len({row["id"] for row in first["rows"]}) == 203
    assert desk.done(page["newest"])["entries"]["rows"][0]["name"] == "Name 9999"


def test_an_entry_shows_what_the_log_holds(desk):
    desk.write(FULL, [entry(1), entry(2, transport="dragon", key="COM9:camera", confidence="high")])
    detector, shown = desk.open()["entries"]["rows"]
    assert shown == dict(
        id="1", time="2027-01-15 08:00:01 UTC", grade="medium", category="Camera", label="Camera",
        transport="Bluetooth", address="02:00:00:00:00:01", name="Name 1", maker="Maker", best=-50,
        count=1, reasons="Name matches")
    assert detector["address"] is None and "COM9" not in json.dumps(detector)
    assert (detector["transport"], detector["grade"]) == ("Detector", "high")


def test_drone_detector_input_is_never_an_address(desk):
    key = "private-board:drone"
    desk.write(FULL, [entry(1, transport="drone-mesh", key=key, category="drone",
                            name="", vendor="", receiver=None, label="Drone")])
    row, = desk.open()["entries"]["rows"]
    assert row["transport"] == "Drone detector" and row["address"] is None
    assert key not in json.dumps(row)
    for csv_format in (False, True):
        copy, _ = desk.save(csv=csv_format)
        text = copy["file"]["text"]
        assert "drone-mesh" in text and "private-board" not in text


def test_a_locked_gate_opens_a_full_log_without_what_identifies(desk, monkeypatch):
    desk.write(FULL, [entry(1), entry(2, transport="dragon", key="COM9:camera", name="Name 1")])
    assert "Name 1" in json.dumps(desk.open())
    with monkeypatch.context() as locked:
        locked.setattr(gate_api, "state", lambda: {"locked": True})
        locked_desk = bench.Bench(desk.client, "evidence")
        listed = locked_desk.send(REFRESH).result
        assert listed["storage"]["folder"] is None
        assert json.dumps(str(desk.folder.parent))[1:-1] not in json.dumps(listed)
        row, = listed["logs"]["rows"]
        reply = locked_desk.send(row["open"])
        detector, shown = reply.result["entries"]["rows"]
        assert (shown["address"], shown["name"], shown["maker"], shown["reasons"]) == ("Redacted",) * 4
        assert detector["address"] is None and detector["name"] == "Redacted"
        assert (shown["category"], shown["best"], shown["count"]) == ("Camera", -50, 1)
        assert not any(word in json.dumps(reply.result) for word in (*PRIVATE, "COM9"))
        saved = locked_desk.send(reply.result["export"], addresses=True, csv=False)
        assert saved.state == "refused" and not saved.review
    assert "Name 1" in json.dumps(desk.open())


def test_a_name_or_place_that_is_not_there_is_refused(desk, tmp_path):
    desk.full()
    offer = desk.logs()[FULL]["open"]
    older = desk.done(offer)["export"]

    def page(value):
        return desk.refused({**offer, "fixed": {"page": value}})

    assert page(SHORT) == ("missing", "This log is no longer there. Refresh history.")
    for at in (0, 7, 10**9):
        assert page(f"{FULL}:{at}") == ("missing", "This log changed. Open it again.")
    for name in ("../recon/" + FULL, "..\\" + FULL, FULL + ":x", "a/b.jsonl", "", "C:" + FULL):
        assert page(name)[0] == "invalid"
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes((desk.folder / FULL).read_bytes())
    os.link(outside, desk.folder / "recon_linked.jsonl")
    _a_link_to_a_folder(desk.folder / "folder.jsonl", tmp_path / "elsewhere")
    assert list(desk.logs()) == [FULL]
    assert page("recon_linked.jsonl")[0] == page("folder.jsonl")[0] == "missing"
    (desk.folder / FULL).unlink()
    assert desk.refused(older, addresses=False, csv=False)[0] == "missing"


def test_storage_faults_are_told_and_the_list_stays(desk, caplog):
    desk.full()
    desk.write(SHORT, [entry()])
    page = desk.open()
    words = ("unavailable", "This log could not be read. The app's log has the cause.")
    with patch.object(EvidenceLog, "_piece", side_effect=PermissionError("denied")):
        assert desk.refused(page["newest"]) == words
        assert desk.refused(page["export"], addresses=False, csv=False) == words
        assert set(desk.logs()) == {FULL, SHORT}
    assert "denied" in caplog.text
    with patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
        assert desk.refused(REFRESH) == words
    damaged = desk.folder / SHORT
    for mark in ('{"mark":"end"}', '{"mark":"end","time_utc":1e99,"why":"person"}',
                 '{"mark":"end","time_utc":1,"why":"other"}', '{"mark":"end","time_utc":"x","why":"person"}'):
        damaged.write_text(mark + "\n", encoding="utf-8")
        assert desk.logs()[SHORT]["ended"] == "No end was recorded"
        assert desk.logs()[FULL]["ended"].endswith("stopped by a person")


def test_history_and_its_copy_name_the_kind_a_find_my_frame_states(desk):
    heard = [classify_ble(sighting(away_frame(status)))[0] for status, _, _ in FIND_MY_KINDS]
    names = [label for _, label, _ in FIND_MY_KINDS]
    desk.write(SHORT, (entry(number, category=hit.category, label=hit.label, confidence=hit.confidence)
                       for number, hit in enumerate(heard)))
    rows = desk.open(SHORT)["entries"]["rows"]
    assert [row["label"] for row in reversed(rows)] == names
    assert {row["category"] for row in rows} == {"AirTag / Find My"}
    copy, _ = desk.save(SHORT)
    assert [json.loads(line)["label"] for line in copy["file"]["text"].splitlines()] == names


def test_a_label_the_app_did_not_give_stays_out_of_history_and_its_copy(desk):
    given = "private-label"
    desk.write(FULL, [entry(0, category="airtag", label=given), entry(1, label=given)])
    page = desk.open()
    assert [row["label"] for row in page["entries"]["rows"]] == ["Camera", "AirTag / Find My"]
    for as_csv in (False, True):
        copy, _ = desk.save(csv=as_csv)
        assert given not in json.dumps([page, copy])
        assert "AirTag / Find My" in copy["file"]["text"]
        whole, _ = desk.save(addresses=True, csv=as_csv)
        assert whole["file"]["text"].count(given) == 2


def test_a_saved_full_log_holds_private_facts_only_with_the_tick(desk):
    desk.full()
    whole, review = desk.save(addresses=True)
    assert "Addresses, names, makers, places and evidence go into the file." in review
    assert f"Saves a copy of {FULL} as JSON lines." in review and "It holds 3 entries." in review
    assert "up to 16 MiB" in review
    assert whole["says"] == "3 entries saved."
    assert (whole["file"]["name"], whole["file"]["type"]) == (FULL, "application/x-ndjson")
    rows = [json.loads(line) for line in whole["file"]["text"].splitlines()]
    assert rows == [json.loads(json.dumps(entry(number).to_json())) for number in range(3)]

    cut, review = desk.save()
    assert "Addresses, names, makers, places and evidence are left out." in review
    assert cut["file"]["name"] == FULL.replace("_full", "")
    assert not any(word in cut["file"]["text"] for word in PRIVATE)
    assert len(cut["file"]["text"].splitlines()) == 3


def test_a_saved_csv_has_its_head_and_the_same_rule(desk):
    desk.full()
    whole, review = desk.save(addresses=True, csv=True)
    assert "as CSV." in review
    assert (whole["file"]["name"], whole["file"]["type"]) == (FULL.replace("jsonl", "csv"), "text/csv")
    rows = list(csv.DictReader(io.StringIO(whole["file"]["text"])))
    assert [row["name"] for row in rows] == ["Name 0", "Name 1", "Name 2"]
    assert tuple(rows[1]) == CSV_COLUMNS and all(word in str(rows[1]) for word in PRIVATE)
    cut, _ = desk.save(csv=True)
    assert cut["file"]["text"].startswith(CSV_HEAD + "\n")
    assert not any(word in cut["file"]["text"] for word in PRIVATE)


def test_a_redacted_log_says_that_the_tick_adds_nothing(desk):
    desk.write(SHORT, [redacted(entry(1))])
    saved, review = desk.save(SHORT, addresses=True)
    assert "This log is redacted. Including addresses and private details adds nothing." in review
    assert saved["says"] == "1 entry saved." and saved["file"]["name"] == SHORT
    assert not any(word in saved["file"]["text"] for word in PRIVATE)
    assert saved["file"]["text"] == desk.save(SHORT)[0]["file"]["text"]


@pytest.mark.parametrize("as_csv", [False, True])
def test_a_long_log_is_cut_at_the_ceiling_and_keeps_its_newest(desk, monkeypatch, as_csv):
    log = desk.full(1300)
    monkeypatch.setattr(recon_history, "CEILING", 120_000)
    saved, _ = desk.save(addresses=True, csv=as_csv)
    text = saved["file"]["text"]
    assert 119_000 < len(text.encode()) <= 120_000
    rows = text.splitlines()[as_csv:]
    left = 1300 - len(rows)
    assert saved["says"] == (f"{len(rows)} entries saved. {left} older ones did not fit in 16 MiB. "
                             f"The whole log is in {desk.folder}.")
    assert len(rows) + left == log.count()
    assert "Name 1299" in rows[-1] and f"Name {left}" in rows[0]
    # One byte more would still hold the same entries.
    monkeypatch.setattr(recon_history, "CEILING", len(text.encode()))
    assert desk.save(addresses=True, csv=as_csv)[0]["file"]["text"] == text


def test_a_log_over_sixteen_mebibytes(desk):
    size = len(json.dumps(entry().to_json(), separators=(",", ":"))) + 1
    log = desk.full(17 * 1024 * 1024 // size)
    offer = desk.open()["export"]
    began = time()
    reply = desk.bench.send(offer, addresses=True, csv=False)
    took = time() - began
    text = reply.result["file"]["text"]
    assert 16 * 1024 * 1024 - 1000 < len(text.encode()) <= 16 * 1024 * 1024
    saved, left = (int(word) for word in reply.result["says"].split() if word.isdigit() and word != "16")
    assert saved + left == log.count() and saved == text.count("\n")
    print(f"export: {took:.1f} s with its review, {len(json.dumps(reply.result))} bytes")


def test_who_may_ask_and_from_where(desk):
    desk.full()
    page = desk.open()
    event = dict(id=REFRESH, documentId=desk.bench.document, revision=desk.bench.boot["revision"],
                 registryRevision=desk.bench.snapshot()["revision"], request={"sift": None})
    headers = {"X-CSRF-Token": desk.bench.csrf}
    assert desk.client.application.test_client().post(INVOKE, json=event).status_code == 401
    assert desk.client.post(INVOKE, json=event).status_code == 403
    for ask in (event, dict(event, id=OPEN, request=page["newest"]["fixed"]),
                dict(event, id=EXPORT, request=page["export"]["fixed"] | {"addresses": True, "csv": False})):
        far = desk.client.post(INVOKE, json=ask, headers=headers | {"Forwarded": "for=192.0.2.1"})
        assert far.status_code == 403 and FULL.encode() not in far.data
    reply = desk.client.post(INVOKE, json=event, headers=headers)
    assert reply.status_code == 200 and reply.cache_control.no_store
    roles = {item["id"]: item["roles"] for item in desk.bench.snapshot()["commands"]}
    assert roles[REFRESH] == roles[OPEN] == ["operator", "viewer"] and roles[EXPORT] == ["operator"]


def test_a_missing_engine_is_told_and_logs_still_open(desk):
    desk.full()
    page = desk.open()
    desk.field._services["recon"] = None
    assert desk.refused(REFRESH) == ("unavailable", "Recon is unavailable. Reopen Evidence.")
    assert len(desk.done(page["newest"])["entries"]["rows"]) == 3


def tell(desk, action):
    """Change a log for the browser test."""
    name, _, value = action.partition(" ")
    if name == "grow":
        for number in range(int(value)):
            EvidenceLog(desk.folder / FULL).append(entry(5000 + number))
    else:
        raise ValueError(action)
    return True


def serve():
    with TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as changes:
        with opened(Path(folder), changes) as desk:
            desk.full(600)
            desk.write(SHORT, [redacted(entry(1))])
            os.utime(desk.folder / SHORT, (BEGAN, BEGAN))
            for line in sys.stdin:
                message = json.loads(line)
                if "tell" in message:
                    answer = tell(desk, message["tell"])
                else:
                    method = desk.client.post if message["method"] == "POST" else desk.client.get
                    body = {"data": message["body"]} if message["method"] == "POST" else {}
                    with method(message["path"], headers=message["headers"], **body) as response:
                        answer = dict(status=response.status_code, contentType=response.content_type,
                                      body=response.get_data(as_text=True))
                print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
