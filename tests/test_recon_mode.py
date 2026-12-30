"""One survey from its start to its last released input, over the real sources."""

import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.alerts import recon as engine
from src.core.alerts.classify import Verdict
from src.core.alerts.evidence_log import EvidenceLog
from src.core.alerts.recon import Plan, ReconMode
from src.core.field.observation import FrameEvent
from src.core.field.source import SourceRef
from src.core.hostradio.service import radio_control
from src.protocols.dragon_detector import NAME as DETECTOR
from src.protocols.dragon_detector import DragonDetectorProtocol
from tests import survey_rig
from tests.survey_rig import NODE, OTHER_NODE, Context, considered, sighting, until

BOARD = Plan(boards=("COM7",))
RADIOS = {"wifi": True, "ble": False, "deep_scan": False}
HIT = Verdict("camera", "Camera", "high", "Camera signature")


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_ALERTS_DIR", str(tmp_path))
    monkeypatch.setattr(engine, "LOOK_SECONDS", 0.05)
    ctx = Context(monkeypatch)
    ctx.attach()
    ctx.folder = tmp_path / "recon"
    yield ctx
    ctx.close()


@pytest.fixture
def recon(ctx):
    mode = ReconMode(ctx)
    ctx.services["recon"] = mode
    yield mode
    ctx.radios.lookup.set()
    mode.close()


def lines(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


def logs(ctx):
    return sorted(ctx.folder.glob("*.jsonl"))


def held(recon):
    return {row["id"]: row for row in recon.state()["inputs"]}


def reaches(recon, input, state):
    return until(lambda: (row := held(recon).get(input)) and row["state"] == state and row)


def quick(ask):
    """The answer of *ask* and that nothing held it up."""
    began = time.monotonic()
    answer = ask()
    assert time.monotonic() - began < 0.1
    return answer


def timed_stop(recon):
    done = []
    thread = threading.Thread(target=lambda: done.append(recon.stop()))
    thread.start()
    return thread, done


def frame(address, heard_at, id="usb1"):
    return FrameEvent.from_json(dict(
        rule="deauth", address=address, bssid=None, count=1, detail={}, heard_at=heard_at, rssi=-40,
        channel=None, frequency_mhz=None, source=SourceRef("deepscan", id).to_json()))


def test_running_drive_refuses_without_starting_source(ctx, recon):
    ctx.services["drive"] = SimpleNamespace(state=lambda: {"state": "running"})

    result = recon.start(Plan(hostradio=RADIOS))

    assert result == {"ok": False, "reason": "Stop and save the drive before starting Recon.", "id": ""}
    assert ctx.radios.lookups == 0
    assert not ctx.services["hostradio"].running()


def test_alert_evidence_and_source_ownership(ctx, recon):
    ctx.radios.networks = 1
    assert recon.start(Plan(hostradio=RADIOS))["ok"]
    assert ctx.services["hostradio"].status()["session_id"] == recon.state()["id"]
    ctx.hub.publish("observation", sighting(1, "host_wifi", "wifi0", name="Bodyworn"))
    recon.stop()

    state = recon.state()
    assert state["flagged"] == state["alerts"] == 1
    flagged, = recon.devices()
    assert flagged["category"] == "axon"
    assert len(ctx.alerts) == 1
    assert [path.name for path in logs(ctx)] == [state["id"] + ".jsonl"]
    assert not ctx.services["hostradio"].running()


def test_device_limit_prefers_retiring_unflagged(ctx, recon):
    recon.start(BOARD)
    survey = recon._survey
    recon._consider(survey, considered(0, [HIT]))
    for index in range(1, 3001):
        recon._consider(survey, considered(index))
    recon.stop()

    assert recon.state()["devices"] == 3000
    assert recon.state()["retired"] == 1
    assert recon.detail("ble:public:AA:BB:CC:00:00:00")["flagged"]


def test_co_travel_stays_tentative(ctx, recon):
    recon.start(BOARD)
    survey = recon._survey
    start = time.time()
    for seconds, lat in ((0, 40.0), (300, 40.004), (700, 40.009)):
        recon._consider(survey, considered(1, [HIT], start + seconds, {"lat": lat, "lon": -74.0}))
    recon.stop()

    assert recon.detail("ble:public:AA:BB:CC:00:00:01")["follow"] is True
    assert recon.state()["alerts"] == 2
    assert "Possible co-travel" in recon.state()["history"][0]["evidence"][1]


# The faults of the engine that this replaced, one test for each.


def test_each_source_gets_its_own_options(ctx, recon):
    ctx.nodes(NODE, OTHER_NODE)
    plan = Plan(hostradio=RADIOS, boards=("COM7",), nodes=(NODE,), scan={"country": "DE"})

    assert recon.start(plan)["ok"]

    until(lambda: all(row["state"] == "running" for row in recon.state()["inputs"]))
    assert list(held(recon)) == ["board:COM7", "wifi", f"node:{NODE}"]
    assert ctx.services["boards"].status()["ports"] == ("COM7",)
    sent = [(ident, args[1]) for ident, command, args, _ in ctx.links.calls if command == "PLAN"]
    assert sent == [(NODE, "DE")]


def test_refused_start_keeps_the_last_survey(ctx, recon):
    recon.start(BOARD)
    ctx.hear(1, name="Bodyworn")
    until(lambda: recon.state()["alerts"] == 1)
    recon.stop()
    before, rows = recon.state(), recon.devices("all")
    ctx.radios.adapters = []

    answer = recon.start(Plan(hostradio=RADIOS))

    assert answer == {"ok": False, "reason": "No Wi-Fi adapter found.", "id": ""}
    after = recon.state()
    refused = after.pop("refused")
    assert before.pop("refused") is None
    assert after == before and recon.devices("all") == rows
    assert refused["inputs"] == [{"input": "Wi-Fi", "reason": "No Wi-Fi adapter found."}]
    assert abs(refused["at"] - time.time()) < 5
    assert len(logs(ctx)) == 1
    recon.start(BOARD)
    assert recon.state()["refused"] is None


def test_a_source_that_raises_does_not_end_the_others(ctx, recon, monkeypatch):
    def broken(*args, stopped=None):
        raise OSError("private words")

    monkeypatch.setattr(ctx.services["boards"], "start", broken)

    assert recon.start(Plan(hostradio=RADIOS, boards=("COM7",)))["ok"]

    assert reaches(recon, "wifi", "running")
    assert held(recon)["board:COM7"]["state"] == "refused"
    assert held(recon)["board:COM7"]["reason"] == "This input could not start."


def test_the_state_answers_while_a_source_starts_or_stops(ctx, recon):
    ctx.radios.lookup.clear()
    starting = threading.Thread(target=recon.start, args=(Plan(hostradio=RADIOS),))
    starting.start()
    until(lambda: ctx.radios.lookups)

    assert quick(recon.state)["state"] == "starting"
    assert quick(recon.running)

    stopping, answers = timed_stop(recon)
    until(lambda: recon.state()["state"] == "stopping")
    ctx.stops += 1
    second = quick(recon.stop)
    assert second["state"] == "stopping"
    assert quick(recon.state)["state"] == "stopping"
    time.sleep(0.3)
    ctx.radios.lookup.set()
    stopping.join(20)
    starting.join(20)
    assert answers[0]["state"] == "ended"
    assert not ctx.services["hostradio"].running()
    assert recon.state()["why"] == "person"


def test_a_source_that_raises_in_its_stop_leaves_the_others_released(ctx, recon, monkeypatch):
    recon.start(Plan(hostradio=RADIOS, boards=("COM7",)))
    reaches(recon, "wifi", "running")
    boards = ctx.services["boards"]
    stop = boards.stop

    def broken():
        raise OSError("private words")

    monkeypatch.setattr(boards, "stop", broken)

    answer = recon.stop()

    assert answer["state"] == "ended"
    assert {row["input"]: row["state"] for row in answer["inputs"]} == {
        "COM7": "unconfirmed", "Wi-Fi": "released"}
    assert not ctx.services["hostradio"].running()
    monkeypatch.setattr(boards, "stop", stop)
    ended = recon.state()["ended"]
    again = recon.stop()
    assert [row["state"] for row in again["inputs"]] == ["released", "released"]
    assert recon.state()["ended"] == ended and recon.state()["why"] == "person"
    assert recon.stop() == {"id": "", "state": "ended", "inputs": []}


def test_a_drive_can_start_right_after_a_survey(ctx, recon, tmp_path):
    from src.core.drive.service import DriveService

    ctx.health = lambda: {}
    ctx.services["drive_store"] = SimpleNamespace(root=tmp_path / "drives")
    drive = DriveService(ctx)
    words = "Stop Recon before starting a drive."
    recon.start(BOARD)
    ctx.hear(1)
    until(lambda: recon.state()["observations"])
    assert words in drive.preflight({"boards": {}})["reasons"]
    recon.stop()

    assert words not in drive.preflight({"boards": {}})["reasons"]


def test_co_travel_reaches_the_boards_of_this_computer(ctx, recon):
    recon.start(BOARD)
    survey = recon._survey
    start = time.time()
    for seconds, lat in ((0, 40.0), (300, 40.004), (700, 40.009)):
        at = start + seconds
        ctx.position.fix = SimpleNamespace(quality="3d", lat=lat, lon=-74.0, sure=True, time_utc=at)
        recon._process(survey, "observation", sighting(1, name="Bodyworn", heard_at=at))
    ctx.position.fix.time_utc = start
    recon._process(survey, "observation", sighting(2, name="Bodyworn", heard_at=start + 700))

    followed, unplaced = sorted(recon.devices(), key=lambda row: row["address"])
    assert followed["follow"] and followed["receiver"] == {"lat": 40.009, "lon": -74.0}
    assert unplaced["receiver"] is None


def test_a_frame_keeps_what_a_listing_said(ctx, recon):
    recon.start(Plan(hostradio=dict(RADIOS, wifi=False, deep_scan=True)))
    now = time.time()
    seen = sighting(1, "deepscan", "usb1", kind="wifi", name="Lab", auth="WPA2", band="5", channel=36,
                    frequency_mhz=5180)
    ctx.hub.publish("observation", seen)
    ctx.hub.publish("frame", frame(seen.address, now))
    until(lambda: recon.state()["observations"] == 2)

    row, = recon.devices("all")
    assert (row["count"], row["security"], row["band"], row["channel"], row["frequency_mhz"]) == (
        2, "WPA2", "5", 36, 5180)


def test_lost_and_unreadable_reports_are_counted(ctx, recon, monkeypatch, caplog):
    recon.start(BOARD)
    hold, entered = threading.Event(), threading.Event()

    def unreadable(sight):
        entered.set()
        assert hold.wait(20)
        raise ValueError("private words")

    monkeypatch.setattr(engine, "classify_ble", unreadable)
    ctx.hub.publish("observation", sighting(1))
    assert entered.wait(20)
    for number in range(4100):
        ctx.hub.publish("observation", sighting(number))
    assert recon.state()["lost"] == 4
    hold.set()
    until(lambda: recon.state()["unread"] == 4097)
    assert recon.state()["observations"] == 4097
    assert sum("could not be read" in record.message for record in caplog.records) == 1


def test_reports_without_an_address_are_counted(ctx, recon):
    recon.start(BOARD)
    ctx.hub.publish("observation", sighting(1))
    from dataclasses import replace
    ctx.hub.publish("observation", replace(sighting(2), address=None, label="tag"))
    until(lambda: recon.state()["observations"] == 2)
    recon.stop()

    state = recon.state()
    assert (state["unaddressed"], state["devices"]) == (1, 1)
    assert sum(row["reports"] for row in state["inputs"]) == state["observations"]


# What an end is, and what comes back.


def test_stop_during_a_start_that_blocks(ctx, recon):
    ctx.radios.lookup.clear()
    said = []
    starting = threading.Thread(target=lambda: said.append(recon.start(Plan(hostradio=RADIOS, boards=()))))
    starting.start()
    until(lambda: ctx.radios.lookups)
    began = time.monotonic()
    stopping, answers = timed_stop(recon)
    until(lambda: recon.state()["state"] == "stopping")
    while time.monotonic() - began < 3:
        assert quick(recon.state)["state"] == "stopping"
        assert quick(recon.stop)["state"] == "stopping"
        time.sleep(0.2)
    ctx.radios.lookup.set()
    stopping.join(20)
    starting.join(20)
    assert answers[0]["state"] == "ended"
    assert recon.state()["started"] is None
    assert logs(ctx) == []


def test_the_time_limit_ends_a_survey(ctx, recon, monkeypatch):
    recon.start(Plan(boards=("COM7",), minutes=1))
    state = recon.state()
    assert state["ends"] == state["started"] + 60
    recon._survey.limit = time.monotonic()
    until(lambda: not recon.running())
    assert recon.state()["why"] == "limit"
    assert lines(logs(ctx)[0])[-1]["why"] == "limit"
    assert not ctx.services["boards"].running()


def test_two_starts_in_one_second_have_two_logs(ctx, recon, monkeypatch):
    class Clock(engine.datetime):
        @classmethod
        def now(cls, zone):
            return cls(2026, 12, 25, 14, 2, 11, tzinfo=zone)

    monkeypatch.setattr(engine, "datetime", Clock)
    ids = []
    for full in (False, False, True):
        ids.append(recon.start(Plan(boards=("COM7",), full_log=full))["id"])
        recon.stop()
    stem = "recon_20261225-140211"
    assert ids == [stem, stem + "-1", stem + "-2_full"]
    assert {path.stem for path in logs(ctx)} == set(ids)


def test_a_lost_input_goes_on_when_it_is_back(ctx, recon):
    ctx.attach("COM8")
    recon.start(Plan(boards=("COM7", "COM8")))
    until(lambda: all(row["state"] == "running" for row in recon.state()["inputs"]))
    ctx.detach("COM7")
    lost = reaches(recon, "board:COM7", "lost")
    assert lost["reason"] == "COM7 is not connected." and lost["lost_at"] and lost["back_at"] is None
    ctx.hear(1, "COM8")
    until(lambda: held(recon)["board:COM8"]["reports"] == 1)
    assert held(recon)["board:COM8"]["state"] == "running"
    ctx.detach("COM8")
    reaches(recon, "board:COM8", "lost")
    assert recon.running()
    ctx.attach("COM7")
    back = reaches(recon, "board:COM7", "running")
    assert back["lost_at"] == lost["lost_at"] and back["back_at"] >= back["lost_at"]
    ctx.hear(2, "COM7")
    until(lambda: held(recon)["board:COM7"]["reports"] == 1)


def test_a_dead_radio_ends_a_survey_that_has_no_other_input(ctx, recon):
    recon.start(Plan(hostradio=dict(RADIOS, wifi=False, deep_scan=True)))
    reaches(recon, "deep_scan", "running")
    assert held(recon)["deep_scan"]["about"] == "usb1, balanced plan"
    ctx.radios.capture_died.set()
    until(lambda: not recon.running())
    assert recon.state()["why"] == "no_input"


def test_stop_all_is_named_even_when_a_source_was_told_first(ctx, recon):
    recon.start(Plan(hostradio=RADIOS))
    reaches(recon, "wifi", "running")
    ctx.stops += 1
    ctx.services["hostradio"].cancel_all()
    until(lambda: not recon.running())
    assert recon.state()["why"] == "stop_all"

    recon.start(BOARD)
    recon.cancel_all()
    assert not recon.running() and recon.state()["why"] == "stop_all"


def test_a_second_start_leaves_the_survey_that_runs(ctx, recon):
    first = recon.start(BOARD)["id"]
    assert recon.start(Plan(hostradio=RADIOS)) == {
        "ok": False, "reason": "A survey is running or stopping.", "id": ""}
    assert recon.state()["id"] == first and recon.running() and not ctx.radios.lookups


def test_a_stop_all_before_the_admission_refuses_the_start(ctx, recon):
    stopped = ctx.admit()
    ctx.stops += 1

    answer = recon.admit(BOARD, stopped)

    assert answer == {"ok": False, "id": "", "reason": (
        "STOP ALL was pressed before this survey could start. It was not started and sent nothing.")}
    assert recon.state()["id"] == "" and not recon.running()
    assert not ctx.services["boards"].running()


def test_a_stop_all_while_the_survey_is_made_refuses_the_start(ctx, recon, monkeypatch):
    build = engine._Boards

    def pressed(*args):
        ctx.stops += 1
        return build(*args)

    monkeypatch.setattr(engine, "_Boards", pressed)

    assert recon.start(BOARD)["reason"].startswith("STOP ALL was pressed")
    assert not recon.running() and not ctx.services["boards"].running()


def test_a_stop_all_between_two_sources_starts_no_more(ctx, recon, monkeypatch):
    begin = engine._Boards.start

    def pressed(source, stopped):
        looks = begin(source, stopped)
        # The count goes up first. Each service, this one too, is told only after that.
        ctx.stops += 1
        return looks

    monkeypatch.setattr(engine._Boards, "start", pressed)

    recon.start(Plan(hostradio=RADIOS, boards=("COM7",)))

    until(lambda: not recon.running())
    state = recon.state()
    assert state["why"] == "stop_all"
    assert ctx.radios.lookups == 0 and not ctx.services["hostradio"].running()
    assert not ctx.services["boards"].running()
    wifi = held(recon)["wifi"]
    assert (wifi["state"], wifi["reason"]) == ("released", "It was not started.")


@pytest.mark.parametrize("name, plan", [
    ("boards", BOARD), ("hostradio", Plan(hostradio=RADIOS)),
    ("scanners", Plan(nodes=(NODE,), scan={"country": "US"}))])
def test_a_stop_all_right_before_a_source_starts_leaves_it_off(ctx, recon, monkeypatch, name, plan):
    ctx.nodes(NODE)
    service = ctx.service

    def pressed(asked):
        if asked == name and threading.current_thread().name == "recon-survey":
            ctx.stops += 1
        return service(asked)

    monkeypatch.setattr(ctx, "service", pressed)
    answer = recon.start(plan)

    assert answer["ok"] is False and answer["reason"].startswith("STOP ALL was pressed before this ")
    until(lambda: not recon.running())
    assert not ctx.links.calls and not ctx.services["hostradio"]._workers
    assert ctx.services["boards"]._run is None
    row, = recon.state()["refused"]["inputs"]
    assert row["reason"] == answer["reason"]


def test_a_stop_all_that_reaches_no_service_ends_the_survey(ctx, recon):
    # A second STOP ALL passes over a service that is still busy with the first one.
    recon.start(BOARD)
    ctx.stops += 1

    until(lambda: not recon.running())
    assert recon.state()["why"] == "stop_all" and not ctx.services["boards"].running()


def test_a_stop_all_while_the_radios_wait_their_turn_leaves_them_off(ctx):
    radios, stopped, said = ctx.services["hostradio"], ctx.admit(), []
    start = threading.Thread(target=lambda: said.append(radios.start(
        "late", {"wifi": True, "ble": True, "deep_scan": True}, stopped=stopped)))
    with radio_control:
        start.start()
        ctx.stops += 1
    start.join(5)

    assert said == [{"ok": False, "reason": (
        "STOP ALL was pressed before this radio scan could start. It was not started and sent nothing.")}]
    assert not radios.running() and not ctx.services["host_ble"].running() and not ctx.radios.captures


def test_a_stop_all_while_the_adapters_are_listed_leaves_the_radios_off(ctx):
    radios, stopped, said = ctx.services["hostradio"], ctx.admit(), []
    ctx.radios.lookup.clear()
    start = threading.Thread(target=lambda: said.append(radios.start("late", RADIOS, stopped=stopped)))
    start.start()
    until(lambda: ctx.radios.lookups)
    ctx.stops += 1
    ctx.radios.lookup.set()
    start.join(5)

    assert said[0]["ok"] is False and said[0]["reason"].startswith("STOP ALL was pressed")
    assert not radios.running() and not radios._workers


def test_a_stop_all_between_two_radios_ends_the_first(ctx, monkeypatch):
    radios, bluetooth, stopped = ctx.services["hostradio"], ctx.services["host_ble"], ctx.admit()
    begin = bluetooth.start

    def pressed(*, stopped=None):
        said = begin(stopped=stopped)
        ctx.stops += 1
        return said

    monkeypatch.setattr(bluetooth, "start", pressed)
    said = radios.start("late", {"wifi": True, "ble": True, "deep_scan": True}, stopped=stopped)

    assert said == {"ok": False, "reason": (
        "STOP ALL was pressed while the radios started. They were told to stop.")}
    assert not radios.running() and not bluetooth.running() and not ctx.radios.captures


def test_a_closed_engine_starts_nothing(ctx, recon):
    recon.start(BOARD)
    recon.close()
    assert recon.state()["why"] == "closed"
    assert recon.start(BOARD)["reason"] == "The application is closing."


def test_an_error_in_the_worker_releases_the_inputs(ctx, recon, monkeypatch):
    recon.start(BOARD)

    def broken(survey):
        raise RuntimeError("private words")

    monkeypatch.setattr(recon, "_hopeless", broken)
    until(lambda: not recon.running())
    assert recon.state()["why"] == "itself"
    assert held(recon)["board:COM7"]["state"] == "released"
    assert not ctx.services["boards"].running()
    monkeypatch.undo()


def test_an_unplugged_node_is_lost_though_its_run_goes_on(ctx, recon):
    ctx.nodes(NODE)
    recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    ctx.links.unplugged.add(NODE)
    lost = reaches(recon, f"node:{NODE}", "lost")
    assert lost["reason"] == "The node is not connected."
    assert ctx.services["scanners"].status()["nodes"][NODE]["run_state"] == "run"
    ctx.links.unplugged.clear()
    reaches(recon, f"node:{NODE}", "running")
    ctx.hub.publish("observation", sighting(1, "qm_node", NODE))
    ctx.hub.publish("observation", sighting(2, "qm_node", OTHER_NODE))
    until(lambda: held(recon)[f"node:{NODE}"]["reports"] == 1)
    assert recon.state()["observations"] == 1


def test_a_node_that_rejects_its_plan_is_refused_beside_one_that_runs(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers[OTHER_NODE, "PLAN"] = Ticket("err", "country")
    ctx.nodes(NODE, OTHER_NODE)
    recon.start(Plan(nodes=(NODE, OTHER_NODE), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    refused = reaches(recon, f"node:{OTHER_NODE}", "refused")
    assert refused["reason"] == "The node refused its plan: country."


@pytest.mark.parametrize("answer, reason", [
    ("err", "The node refused its start."), ("unsent", "The start was not sent to the node.")])
def test_a_node_whose_start_fails_is_refused_beside_one_that_runs(ctx, recon, answer, reason):
    from tests.test_qm_run import Ticket
    ctx.links.answers[OTHER_NODE, "START"] = Ticket(answer, "busy")
    ctx.nodes(NODE, OTHER_NODE)
    recon.start(Plan(nodes=(NODE, OTHER_NODE), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    assert reaches(recon, f"node:{OTHER_NODE}", "refused")["reason"] == reason


def test_a_refused_node_that_takes_a_later_plan_runs(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers[OTHER_NODE, "PLAN"] = Ticket("err", "country")
    ctx.nodes(NODE, OTHER_NODE)
    recon.start(Plan(nodes=(NODE, OTHER_NODE), scan={"country": "US"}))
    reaches(recon, f"node:{OTHER_NODE}", "refused")
    ctx.links.unplugged.add(OTHER_NODE)
    looked(recon)
    assert held(recon)[f"node:{OTHER_NODE}"]["state"] == "refused"
    del ctx.links.answers[OTHER_NODE, "PLAN"]
    ctx.links.unplugged.clear()
    ctx.services["node_registry"].set_plan_state(OTHER_NODE, 0, "accepted")
    reaches(recon, f"node:{OTHER_NODE}", "running")


def test_a_node_that_does_not_confirm_is_asked_again(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers[NODE, "STOP"] = Ticket("unanswered")
    ctx.nodes(NODE)
    recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    first, = recon.stop()["inputs"]
    assert first["state"] == "unconfirmed"
    # Its health still reads idle from its HELLO, which says nothing of this stop.
    second, = recon.stop()["inputs"]
    assert second["state"] == "unconfirmed"
    ctx.links.answers.clear()
    third, = recon.stop()["inputs"]
    assert third["state"] == "released"
    assert [call[1] for call in ctx.links.calls].count("STOP") == 3


def test_a_second_stop_of_a_survey_leaves_a_later_scan_alone(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers[NODE, "STOP"] = Ticket("unanswered")
    ctx.nodes(NODE)
    recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    recon.stop()
    run = ctx.services["scanners"]
    assert run.start(None, {"country": "US"})["ok"]
    recon.stop()
    assert run.running() and [call[1] for call in ctx.links.calls].count("STOP") == 1


def test_the_detector_link_is_left_alone(ctx, recon):
    ctx.attach("COM9", DETECTOR, DragonDetectorProtocol())
    recon.start(Plan(boards=("COM7",), detectors=("COM9",)))
    reaches(recon, "detector:COM9", "running")
    ctx.detach("COM9")
    reaches(recon, "detector:COM9", "lost")
    assert held(recon)["board:COM7"]["state"] == "running"
    ctx.attach("COM9", DETECTOR, DragonDetectorProtocol())
    reaches(recon, "detector:COM9", "running")
    assert {row["state"] for row in recon.stop()["inputs"]} == {"released"}
    assert "COM9" in ctx.devices


def test_two_radios_of_which_one_does_not_confirm_its_stop(ctx, recon):
    ctx.radios.restores = False
    recon.start(Plan(hostradio={"wifi": True, "ble": True, "deep_scan": True}))
    until(lambda: all(row["state"] == "running" for row in recon.state()["inputs"]))
    assert {row["input"]: row["state"] for row in recon.stop()["inputs"]} == {
        "Wi-Fi": "released", "Bluetooth": "released", "Deep scan": "unconfirmed"}


def test_one_refused_radio_takes_the_other_two_with_it(ctx, recon):
    ctx.radios.bluetooth = False
    recon.start(Plan(hostradio={"wifi": True, "ble": True, "deep_scan": False}, boards=("COM7",)))
    until(lambda: held(recon)["ble"]["state"] == "refused")
    rows = held(recon)
    assert rows["wifi"]["state"] == "refused"
    assert rows["wifi"]["reason"] == rows["ble"]["reason"] == "Bluetooth LE is switched off."
    assert rows["board:COM7"]["state"] == "running"


def looked(recon):
    """Wait for two whole looks at the inputs."""
    survey, looks = recon._survey, []
    settle = recon._settle
    recon._settle = lambda *args: (settle(*args), looks.append(args))
    until(lambda: len(looks) > 2 * len(survey.sources))
    recon._settle = settle


def test_an_input_that_refused_is_never_lost(ctx, recon):
    ctx.radios.bluetooth = False
    recon.start(Plan(hostradio={"wifi": True, "ble": True, "deep_scan": False}, boards=("COM7",),
                     detectors=("COM9",)))
    reaches(recon, "wifi", "refused")
    looked(recon)
    rows = held(recon)
    for id, reason in (("wifi", "Bluetooth LE is switched off."), ("ble", "Bluetooth LE is switched off."),
                       ("detector:COM9", "COM9 is not connected as a detector.")):
        assert (rows[id]["state"], rows[id]["reason"], rows[id]["lost_at"]) == ("refused", reason, None)


def test_a_refused_radio_does_not_take_the_reports_of_another_session(ctx, recon):
    assert ctx.services["hostradio"].start("drive", {"wifi": False, "ble": True})["ok"]
    recon.start(Plan(hostradio={"wifi": False, "ble": True, "deep_scan": False}, boards=("COM7",)))
    assert reaches(recon, "ble", "refused")["reason"] == "Host radio is in use."
    looked(recon)
    ctx.hub.publish("observation", sighting(1, "host_ble", "default"))
    ctx.hub.publish("observation", sighting(2, "board", "COM7"))
    until(lambda: held(recon)["board:COM7"]["reports"] == 1)
    assert (held(recon)["ble"]["state"], held(recon)["ble"]["reports"]) == ("refused", 0)


def test_a_transport_stays_when_its_last_device_leaves_the_list(ctx, recon, monkeypatch):
    table = engine.BoundedTable
    monkeypatch.setattr(engine, "BoundedTable", lambda size, first: table(2, first))
    recon.start(BOARD)
    survey = recon._survey
    recon._consider(survey, considered(0))
    for number in (1, 2):
        recon._consider(survey, replace(considered(number), transport="wifi"))

    state = recon.state()
    assert state["retired"] == 1 and state["distinct"] == {"ble": 1, "wifi": 2}
    assert state["transports"] == {"ble": {"listed": 0, "flagged": 0}, "wifi": {"listed": 2, "flagged": 0}}


def test_a_report_from_an_input_not_chosen_is_not_counted(ctx, recon):
    ctx.attach("COM8")
    recon.start(BOARD)
    for id in ("COM8", "COM7"):
        ctx.hub.publish("observation", sighting(1, "board", id))
    ctx.hub.publish("observation", sighting(2, "host_ble", "default"))
    ctx.hub.publish("frame", frame("02:00:00:00:00:09", time.time()))
    recon.stop()
    assert recon.state()["observations"] == 1


def test_a_failed_write_is_told_without_its_path(ctx, recon, monkeypatch):
    from src.core.alerts import evidence_log
    recon.start(BOARD)

    def full(path, rows):
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr(evidence_log, "append_private_lines", full)
    ctx.hear(1, name="Bodyworn")
    until(lambda: recon.state()["log_errors"])
    state = recon.state()
    assert state["log_error"] == "No space left on device"
    assert (state["logged"], state["alerts"]) == (0, 1)


def test_low_space_is_counted_apart(ctx, recon, monkeypatch):
    from src.core.alerts import evidence_log
    recon.start(BOARD)
    monkeypatch.setattr(evidence_log, "free_bytes", lambda folder: 1024)
    ctx.hear(1, name="Bodyworn")
    until(lambda: recon.state()["low_space"])
    assert recon.state()["log_errors"] == 0


@pytest.mark.parametrize("full", [False, True])
def test_the_log_holds_two_marks_and_an_address_only_when_asked(ctx, recon, full):
    recon.start(Plan(boards=("COM7",), full_log=full))
    ctx.hear(1, name="Bodyworn")
    until(lambda: recon.state()["logged"])
    recon.stop()
    path, = logs(ctx)
    start, entry, end = lines(path)
    state = recon.state()
    assert start == {"mark": "start", "time_utc": state["started"]}
    assert end["mark"] == "end" and end["why"] == "person"
    assert state["logged"] == 1
    assert ("02:00:00:00:00:01" in path.read_text()) is full
    assert ("Bodyworn" in path.read_text()) is full
    assert bool(entry["sources"]) is full
    assert path.stem.endswith("_full") is full
    assert len(list(EvidenceLog(path).entries())) == 1


def test_distinct_addresses_stop_at_the_limit_and_leave_no_hash(ctx, recon, monkeypatch):
    monkeypatch.setattr(engine, "DISTINCT_LIMIT", 20)
    recon.start(BOARD)
    for number in [*range(30), *range(30)]:
        ctx.hub.publish("observation", sighting(number))
    until(lambda: recon.state()["observations"] == 60)
    assert recon.state()["distinct"] == {"ble": 20}
    recon.stop()
    assert recon.state()["distinct"] == {"ble": 20}
    assert recon._survey.seen == {} and recon._survey.salt == b""


def test_a_minute_waits_for_a_few_seconds(ctx, recon, monkeypatch):
    recon.start(BOARD)
    ctx.hub.publish("observation", sighting(1))
    until(lambda: recon.state()["observations"])
    monkeypatch.setattr(engine, "LOOK_SECONDS", 5)
    assert held(recon)["board:COM7"]["a_minute"] is None
    recon._survey.inputs[0].since -= 30
    assert held(recon)["board:COM7"]["a_minute"] == pytest.approx(2, abs=0.3)
    recon.stop()
    assert held(recon)["board:COM7"]["a_minute"] is None


@pytest.mark.parametrize("point", ["start", "middle", "stop"])
def test_an_app_that_was_killed_leaves_no_end(tmp_path, monkeypatch, point):
    child = subprocess.Popen([sys.executable, "-m", survey_rig.__name__, str(tmp_path), point],
                             stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1])
    try:
        assert child.stdout.readline().strip() == "ready"
    finally:
        child.kill()
        child.wait(20)
        child.stdout.close()
    monkeypatch.setenv("CC_ALERTS_DIR", str(tmp_path))
    ctx = Context(monkeypatch)
    try:
        state = ReconMode(ctx).state()
        assert (state["state"], state["id"]) == ("idle", "")
        found = list((tmp_path / "recon").glob("*")) if (tmp_path / "recon").exists() else []
        if point == "start":
            assert found == []
        else:
            rows = lines(*found)
            assert rows[0]["mark"] == "start"
            assert len(rows) == 4 and not any("mark" in row for row in rows[1:])
    finally:
        ctx.close()


FIVE = {"country": "US", "bands": ["5"], "ble": False}


def test_a_survey_whose_only_node_can_scan_nothing_chosen_is_refused(ctx, recon):
    ctx.nodes(NODE)
    answer = recon.start(Plan(nodes=(NODE,), scan=FIVE, minutes=1))
    assert (answer["ok"], answer["reason"]) == (False, "This node can scan nothing that was chosen.")
    until(lambda: not recon.running())
    assert not ctx.links.calls and not ctx.services["scanners"].running()


def test_a_node_that_can_scan_nothing_chosen_is_refused_beside_a_board(ctx, recon):
    ctx.nodes(NODE)
    recon.start(Plan(boards=("COM7",), nodes=(NODE,), scan=FIVE, minutes=1))
    refused = reaches(recon, f"node:{NODE}", "refused")
    assert refused["reason"] == "This node can scan nothing that was chosen."
    assert recon.state()["ends"] and held(recon)["board:COM7"]["state"] == "running"


def test_a_node_whose_plan_could_not_be_written_still_waits(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers[NODE, "PLAN"] = Ticket("unsent")
    ctx.nodes(NODE)
    recon.start(Plan(boards=("COM7",), nodes=(NODE,), scan={"country": "US"}))
    looked(recon)
    assert held(recon)[f"node:{NODE}"]["state"] == "starting"


@pytest.mark.parametrize("answer, state", [("ok", "refused"), ("unanswered", "unconfirmed")])
def test_a_node_that_ran_and_refused_a_later_plan_is_stopped(ctx, recon, answer, state):
    from tests.test_qm_run import Ticket
    ctx.nodes(NODE)
    recon.start(Plan(boards=("COM7",), nodes=(NODE,), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    ctx.links.answers[NODE, "STOP"] = Ticket(answer)
    ctx.services["node_registry"].set_plan_state(NODE, 1, "rejected:busy")
    reaches(recon, f"node:{NODE}", "refused")
    recon.stop()
    assert ctx.links.calls[-1][:2] == (NODE, "STOP")
    assert held(recon)[f"node:{NODE}"]["state"] == state


def leaves(ctx):
    """The node is taken off the list, and its cable is pulled."""
    registry = ctx.services["node_registry"]
    registry.remove(NODE)
    registry.disconnect("COM1")
    ctx.links.unplugged.add(NODE)
    assert NODE not in [node.id for node in registry.snapshot()]


@pytest.mark.parametrize("gone", [False, True], ids=["listed", "gone"])
def test_a_node_that_answered_neither_start_nor_stop_is_never_called_released(ctx, recon, gone):
    from tests.test_qm_run import Ticket
    ctx.links.answers.update({(NODE, "START"): Ticket("unanswered"), (NODE, "STOP"): Ticket("unanswered")})
    ctx.nodes(NODE)
    assert recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))["ok"]
    if gone:
        leaves(ctx)
    for _ in range(2):
        row, = recon.stop()["inputs"]
        assert row["state"] == "unconfirmed"
    ctx.links.answers.clear()
    row, = recon.stop()["inputs"]
    assert row["state"] == "released"


def test_a_node_that_another_scan_started_since_is_not_called_released(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers[NODE, "STOP"] = Ticket("unanswered")
    ctx.nodes(NODE)
    recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))
    reaches(recon, f"node:{NODE}", "running")
    recon.stop()
    assert ctx.services["scanners"].start(None, {"country": "US"})["ok"]
    row, = recon.stop()["inputs"]
    assert row["state"] == "unconfirmed"


def test_a_refused_start_whose_stop_is_not_answered_keeps_its_survey(ctx, recon):
    from tests.test_qm_run import Ticket
    ctx.links.answers.update({(NODE, "START"): Ticket("err", "busy"), (NODE, "STOP"): Ticket("unanswered")})
    ctx.nodes(NODE)
    said = recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))
    words = "The node refused its start. The node did not answer the stop."
    assert (said["ok"], said["reason"]) == (False, words)
    row = held(recon)[f"node:{NODE}"]
    assert (row["state"], row["reason"]) == ("unconfirmed", words)
    ctx.links.answers.clear()
    row, = recon.stop()["inputs"]
    assert row["state"] == "released"


def test_a_survey_refused_because_another_scan_runs_says_nothing_of_its_boards(ctx, recon):
    ctx.nodes(NODE)
    assert ctx.services["scanners"].start(None, {"country": "US"})["ok"]
    said = recon.start(Plan(nodes=(NODE,), scan={"country": "US"}))
    assert said["reason"] == "Another scan uses the scanner nodes."
    assert ctx.services["scanners"].running() and recon.state()["id"] == ""
