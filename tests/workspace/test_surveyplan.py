"""Operate > Survey previews, starts and stops one run of the scanner boards."""

import threading
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from src.core import safety
from src.core.qmnode import planner, run
from src.models.device import Device
from src.ui.web.workspace.handlers import survey_plan
from tests.test_qm_link import BOARD, CHILD, command_line, identity, marked
from tests.test_stop_all_app_work import settle
from tests.test_stop_before_the_body import Sender
from tests.test_stop_overtakes_scanners_and_aircraft import Known, pressed
from tests.test_web_send_gate import _creds  # noqa: F401
from tests.test_web_target_actions import safety_settings  # noqa: F401
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_scanner_nodes import make_hub, opened, rig  # noqa: F401

COMMANDS = ["survey.preview", "survey.start", "survey.state", "survey.stop"]
US = dict(country="US", bands=["2.4"], ble=False)
BLUETOOTH = {**US, "bands": [], "ble": True}
LOW = ", ".join(map(str, range(1, 12)))
RADIO_ONLY = "It takes the plan by radio. Start and Stop go by cable only."


def desk(rig):  # noqa: F811
    return Bench(rig.client, "survey")


def north(rig):  # noqa: F811
    board = opened(rig)
    rig.nodes.save(BOARD, name="North", ble=True, led=None)
    return board


def sent(rig, *names):  # noqa: F811
    return [line for line in rig.written if line[1:].partition("*")[0].split(",")[0] in names]


def silent_to(board, name):
    answer = board.answer
    board.answer = lambda line: [] if line.startswith("#" + name) else answer(line)


def west(rig):  # noqa: F811
    """A saved board behind the hub on COM7. It takes a plan by radio."""
    hub = make_hub(rig)
    rig.conns["COM7"].emit(hub.numbered("N", f"{CHILD},up,100,-60,1,0"))
    rig.conns["COM7"].emit(marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]))
    rig.nodes.save(CHILD, name="West", ble=False, led=None)
    answer = hub.answer

    def relayed(line):
        if line.startswith(f"#TO,{CHILD},PLAN,"):
            version = line.split(",")[3]
            return [hub.numbered("A", "TO,ok,"), marked(f"R,{CHILD},@A,2,PLAN,ok,{version}")]
        return answer(line)

    hub.answer = relayed
    return hub


@contextmanager
def viewer(rig):  # noqa: F811
    with patch.dict(rig.client.environ_base, HTTP_X_FORWARDED_FOR="192.0.2.1"):
        yield desk(rig)


def test_the_page_is_built_and_a_viewer_only_reads(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    assert "survey" not in page.boot["legacyPages"] and "survey" not in page.boot["disconnected"]
    snapshot = page.snapshot()
    listed = {item["id"]: item for item in snapshot["commands"] if item["page"] == "survey"}
    assert sorted(listed) == COMMANDS and not listed.keys() & snapshot["disabled"].keys()
    with viewer(rig) as other:
        assert other.boot["role"] == "viewer"
        assert other.send("survey.preview", **US).result["start"] is None
        assert other.send("survey.state").result["stop"] is None
        for name, fields in (("survey.start", US), ("survey.stop", {})):
            assert other.send(name, **fields).status == 403
    assert not sent(rig, "PLAN", "START", "STOP")


def test_the_preview_is_what_a_confirmed_start_sends(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    request = dict(country="GB", bands=["2.4", "5"], ble=True)
    seen = page.send("survey.preview", **request).result
    plans = rig.field.service("scanners").preview(request)
    assert [(row["id"], row["channels"], row["bluetooth"]) for row in seen["boards"]] == [
        (key, ", ".join(map(str, plan.channels)), plan.ble) for key, plan in plans.items()]
    assert seen["says"] == "1 board planned." and seen["start"]["fixed"] == request
    assert (seen["boards"][0]["board"], seen["boards"][0]["route"]) == ("North", "Cable on COM7")
    started = page.send(seen["start"])
    assert started.result == {"status": "Survey started. Sweeping: 1."}
    plan = plans[BOARD]
    assert sent(rig, "PLAN", "START") == [
        command_line("PLAN", "1", "GB", f"{plan.mask24:04X}", f"{plan.mask5:X}", "30", "80", "110", "1"),
        command_line("START")]
    state = page.send("survey.state")
    assert state.again == 2 and state.result["says"] == "Running. 1 of 1 boards sweeping."
    assert state.result["boards"] == [dict(id=BOARD, board="North", route="Cable on COM7",
                                           channels=seen["boards"][0]["channels"],
                                           plan="Plan 1 accepted", state="Sweeping")]
    done = page.send(state.result["stop"])
    assert done.result == {"says": "Survey stopped. 1 board confirmed.", "unconfirmed": []}
    assert not done.review
    after = page.send("survey.state")
    assert after.again is None and after.result["says"] == "Idle." and after.result["stop"] is None
    assert after.result["boards"][0]["state"] == "Idle"
    assert page.send("survey.stop").result["says"] == "No survey was running."


def test_a_start_after_a_stop_sends_what_its_own_preview_showed(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    assert page.send("survey.start", **US).result == {"status": "Survey started. Sweeping: 1."}
    page.send("survey.stop")
    rig.written.clear()
    again = dict(country="JP", bands=["5"], ble=False)
    plan = rig.field.service("scanners").preview(again)[BOARD]
    seen = page.send("survey.preview", **again).result
    assert page.send(seen["start"]).result == {"status": "Survey started. Sweeping: 1."}
    assert sent(rig, "PLAN", "START") == [
        command_line("PLAN", "2", "JP", f"{plan.mask24:04X}", f"{plan.mask5:X}", "30", "80", "110", "0"),
        command_line("START")]
    assert seen["boards"][0]["channels"] == ", ".join(map(str, plan.channels))
    assert page.send("survey.state").result["says"] == "Running. 1 of 1 boards sweeping."


def test_the_review_names_every_board_and_what_an_active_scan_does(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    review = page.send("survey.start", **US, confirm=False).review
    lines = review.split("\n\n", 1)[1].splitlines()
    assert lines == [
        "Country US. 2.4 GHz.",
        f"North ({BOARD}). Cable on COM7. Channels {LOW}. Bluetooth off.",
        "An active scan sends probe requests.",
        "A saved board that becomes ready later is planned and started too, until the survey is stopped."]
    assert not sent(rig, "PLAN", "START")


def test_a_start_with_no_board_says_that_it_waits(rig):  # noqa: F811
    page = desk(rig)
    seen = page.send("survey.preview", **US).result
    assert seen["says"] == "No saved board is ready. A survey started now waits for one."
    assert seen["boards"] == [] and not seen["start"]["blocked"]
    started = page.send(seen["start"])
    assert "No board is ready now." in started.review
    assert started.result["status"] == "Survey started. It waits for a saved board."
    assert page.send("survey.stop").result["says"] == "Survey stopped. No board confirmed."


def test_a_board_whose_plan_was_not_written_is_not_called_absent(rig):  # noqa: F811
    north(rig)
    with patch.object(rig.dm, "send_text", side_effect=ValueError("unwritten")):
        started = desk(rig).send("survey.start", **US)
    assert started.result["status"] == "Survey started. Not started: 1."


def test_a_start_follows_the_safety_switches(rig, safety_settings):  # noqa: F811
    north(rig)
    post, replies = rig.client.post, []

    def kept(*args, **kwargs):
        replies.append(post(*args, **kwargs))
        return replies[-1]

    with patch.object(rig.client, "post", kept):
        for suppress in (False, True):
            safety_settings(suppress=suppress, acknowledged=True)
            assert desk(rig).send("survey.start", **US, confirm=False).status == 428
    assert [reply.json.get("unasked", False) for reply in replies] == [False, True]


def test_a_board_that_joins_after_the_review_makes_it_stale(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    post = rig.client.post

    def exchange(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 428:
            rig.attach("COM8", CHILD)
            assert rig.links.open_port("COM8", "scanners")["ok"]
            rig.nodes.save(CHILD, name="West", ble=False, led=None)
        return response

    with patch.object(rig.client, "post", exchange):
        result = page.send("survey.start", **US)
    assert result.review and result.state == "refused"
    assert not sent(rig, "PLAN", "START")


@pytest.mark.parametrize("command", ["survey.preview", "survey.start"])
@pytest.mark.parametrize("change,field", [
    (dict(bands=[]), "bands"), (dict(country="UK"), "country"), (dict(bands=["6"]), "bands.0")])
def test_a_plan_that_scans_nothing_or_names_no_country_is_refused(rig, command, change, field):  # noqa: F811
    north(rig)
    result = desk(rig).send(command, **US | change)
    assert (result.state, result.code, result.field) == ("refused", "invalid", field)
    if not change.get("bands", True):
        assert result.reason == "Tick a band or Bluetooth LE. A plan with neither scans nothing."
    assert not sent(rig, "PLAN", "START")


def test_bluetooth_alone_is_a_plan(rig):  # noqa: F811
    north(rig)
    seen = desk(rig).send("survey.preview", country="US", bands=[], ble=True).result
    assert (seen["boards"][0]["channels"], seen["boards"][0]["bluetooth"]) == ("—", True)


def test_a_board_that_can_scan_nothing_chosen_is_left_out(rig):  # noqa: F811
    opened(rig)
    rig.nodes.save(BOARD, name="North", ble=False, led=None)
    page = desk(rig)
    seen = page.send("survey.preview", country="US", bands=[], ble=True).result
    assert seen["boards"] == []
    assert seen["says"] == "No ready board can scan this choice. A survey started now waits for one."
    started = page.send(seen["start"])
    assert "No ready board can scan this choice." in started.review
    assert started.result["status"] == "Survey started. It waits for a saved board."
    assert not sent(rig, "PLAN", "START")
    assert page.send("survey.state").result["boards"][0]["state"] == "—"


def test_the_countries_offered_are_the_ones_with_channels(rig):  # noqa: F811
    panel, = desk(rig).description()["panels"]
    form = next(item for item in panel["commands"] if item["id"] == "survey.preview")["request"]
    assert tuple(form[0]["choices"]) == planner.countries()
    assert form[0]["words"] == {"01": "01 · no country: 1 to 11 and 36 to 64"}


def test_a_second_start_is_refused_and_the_first_plan_stays(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    offer = page.send("survey.preview", **US).result["start"]
    assert page.send(offer).status == 200
    before = list(rig.written)
    other = dict(country="US", bands=["5"], ble=False)
    seen = page.send("survey.preview", **other).result
    assert seen["start"]["blocked"] == survey_plan.RUNNING
    for confirm in (False, True):
        again = page.send("survey.start", **other, confirm=confirm)
        assert (again.state, again.reason) == ("refused", survey_plan.RUNNING)
    assert rig.written == before
    assert page.send("survey.state").result["boards"][0]["channels"] == LOW


def test_a_run_that_began_after_the_review_is_not_taken_over(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    scan = rig.field.service("scanners")
    audit = rig.field.audit

    def begins(action, **facts):
        audit(action, **facts)
        if action == "workspace_started":
            assert scan.start(None, dict(country="US", bands=["5"]))["ok"]

    with patch.object(rig.field, "audit", begins):
        result = page.send("survey.start", **US)
    assert result.review and result.reason == survey_plan.RUNNING
    assert len(sent(rig, "PLAN")) == 1


def test_a_run_owned_elsewhere_is_shown_and_left_alone(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    scan = rig.field.service("scanners")
    assert scan.start("x", US)["ok"]
    assert page.send("survey.preview", **US).result["start"]["blocked"] == run.OWNED_ELSEWHERE
    state = page.send("survey.state")
    assert state.again == 2 and state.result["says"] == run.OWNED_ELSEWHERE
    assert state.result["stop"]["blocked"] == run.OWNED_ELSEWHERE
    for name, fields in (("survey.stop", {}), ("survey.start", US)):
        result = page.send(name, **fields)
        assert (result.state, result.reason) == ("refused", run.OWNED_ELSEWHERE)
    assert scan.running() and not sent(rig, "STOP")


def test_a_board_that_does_not_answer_stop_is_named(rig):  # noqa: F811
    board = north(rig)
    page = desk(rig)
    assert page.send("survey.start", **US).status == 200
    silent_to(board, "STOP")
    result = page.send("survey.stop")
    assert result.state == "done" and result.result == {
        "says": "Survey stopped. No board confirmed.",
        "unconfirmed": ["No answer from North. It may still be scanning. Stop it by USB on Scanner nodes."]}
    state = page.send("survey.state").result
    assert state["boards"][0]["state"] == "No answer"
    assert state["says"] == "Idle. No confirmed stop from North. Stop run asks again."


def test_a_board_that_refuses_its_plan_says_why(rig):  # noqa: F811
    north(rig).refuses["PLAN"] = "country"
    page = desk(rig)
    assert page.send("survey.start", **US).result["status"] == "Survey started. Idle: 1."
    row = page.send("survey.state").result["boards"][0]
    assert (row["plan"], row["state"]) == ("Plan 1 refused: country", "Idle")
    assert page.send("survey.stop").result == {
        "says": "Survey stopped. No board confirmed.", "unconfirmed": []}


def test_a_board_that_refuses_its_start_is_not_called_silent(rig):  # noqa: F811
    board = north(rig)
    board.refuses.update(START="busy", STOP="busy")
    page = desk(rig)
    page.send("survey.start", **US)
    assert page.send("survey.state").result["boards"][0]["state"] == "The board refused its start"
    assert page.send("survey.stop").result["unconfirmed"] == [
        "North answered with an error. It may still be scanning. Stop it by USB on Scanner nodes."]
    assert len(sent(rig, "STOP")) == 1


def test_a_board_that_refused_its_start_is_stopped_all_the_same(rig):  # noqa: F811
    north(rig).refuses["START"] = "busy"
    page = desk(rig)
    page.send("survey.start", **US)
    assert page.send("survey.stop").result == {
        "says": "Survey stopped. 1 board confirmed.", "unconfirmed": []}
    assert len(sent(rig, "STOP")) == 1


def replanned(rig, board, key=BOARD, name="North"):  # noqa: F811
    """Has *board* refuse the plan that follows a change to its saved settings."""
    board.refuses["PLAN"] = "busy"
    rig.nodes.save(key, name=name, ble=False, led=None)
    rig.field.service("scanners")._reconcile()


@pytest.mark.parametrize("silent", [False, True], ids=["answers", "silent"])
def test_a_running_board_that_refuses_its_next_plan_is_stopped_and_told_of(rig, silent):  # noqa: F811
    board = north(rig)
    page = desk(rig)
    page.send("survey.start", **BLUETOOTH)
    replanned(rig, board)
    row = page.send("survey.state").result["boards"][0]
    assert (row["plan"], row["state"]) == ("Plan 2 refused: busy", "Sweeping")
    if silent:
        silent_to(board, "STOP")
    assert page.send("survey.stop").result == ({
        "says": "Survey stopped. No board confirmed.",
        "unconfirmed": ["No answer from North. It may still be scanning. Stop it by USB on Scanner nodes."],
    } if silent else {"says": "Survey stopped. 1 board confirmed.", "unconfirmed": []})
    assert len(sent(rig, "STOP")) == 1


def test_a_board_behind_a_hub_that_refuses_its_next_plan_is_told_of(rig):  # noqa: F811
    hub = west(rig)
    page = desk(rig)
    page.send("survey.start", **US)
    rig.nodes.set_plan_state(CHILD, 1, "rejected:busy")
    assert page.send("survey.stop").result["unconfirmed"] == [
        "Stop cannot reach West through its hub. It may still be scanning. "
        "Stop it by USB on Scanner nodes."]
    assert hub and not sent(rig, "STOP")


def test_a_board_that_left_the_list_while_it_scanned_is_told_of(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    page.send("survey.start", **US)
    rig.nodes.remove(BOARD)
    rig.conns["COM7"].disconnect()
    rig.links.pump()
    assert BOARD not in [node.id for node in rig.nodes.snapshot()]
    # Each stop asks it again, and the page keeps its row until it answers.
    for count in (1, 2):
        with patch.object(rig.links, "send", wraps=rig.links.send) as asked:
            assert page.send("survey.stop").result["unconfirmed"] == [
                f"No answer from {BOARD}. It may still be scanning. Stop it by USB on Scanner nodes."]
        assert [call.args[:2] for call in asked.call_args_list] == [(BOARD, "STOP")]
        state = page.send("survey.state").result
        assert state["says"] == f"Idle. No confirmed stop from {BOARD}. Stop run asks again."
        assert state["boards"] == [dict(id=BOARD, board=BOARD, route="—", channels="—", plan="—",
                                        state="No answer")]
    rig.dm.add_device(Device(port="COM7", vid="303A", pid="1001"))
    assert rig.links.open_port("COM7", "scanners")["ok"]
    assert page.send("survey.stop").result == {
        "says": "Survey stopped. 1 board confirmed.", "unconfirmed": []}
    assert page.send("survey.state").result["says"] == "Idle."


def test_a_later_survey_still_shows_a_board_whose_stop_is_unconfirmed(rig):  # noqa: F811
    board = north(rig)
    page = desk(rig)
    page.send("survey.start", **US)
    silent_to(board, "STOP")
    page.send("survey.stop")
    rig.nodes.save(BOARD, name="North", ble=False, led=None)
    page.send("survey.start", **BLUETOOTH)
    state = page.send("survey.state").result
    assert state["says"] == ("Running. 0 of 0 boards sweeping. "
                             "No confirmed stop from North. Stop run asks again.")
    assert state["boards"][0]["state"] == "No answer"
    page.send("survey.stop")
    # The page's own stop leaves another's run alone, so it is not offered for the board then.
    assert rig.field.service("scanners").start("drive", BLUETOOTH)["ok"]
    assert page.send("survey.state").result["says"] == (
        f"{run.OWNED_ELSEWHERE} No confirmed stop from North.")


def test_a_second_stop_asks_a_silent_board_again(rig):  # noqa: F811
    board = north(rig)
    page = desk(rig)
    page.send("survey.start", **US)
    answer = board.answer
    silent_to(board, "STOP")
    assert page.send("survey.stop").result["unconfirmed"]
    board.answer = answer
    assert page.send("survey.stop").result == {
        "says": "Survey stopped. 1 board confirmed.", "unconfirmed": []}
    assert len(sent(rig, "STOP")) == 2
    assert page.send("survey.stop").result["says"] == "No survey was running."


def test_a_board_behind_a_hub_says_what_stop_cannot_reach(rig):  # noqa: F811
    west(rig)
    page = desk(rig)
    seen = page.send("survey.preview", **US).result
    row, = seen["boards"]
    assert row["id"] == CHILD and row["route"] == f"Radio through hub {BOARD}. {RADIO_ONLY}"
    started = page.send(seen["start"])
    assert f"West ({CHILD}). {row['route']} Channels" in started.review
    assert "Stop cannot reach West from here." in started.review
    assert started.result["status"] == "Survey started. Not started: 1."
    child = next(row for row in page.send("survey.state").result["boards"] if row["id"] == CHILD)
    assert (child["plan"], child["state"]) == ("Plan 1 accepted", f"Not started. {RADIO_ONLY}")
    stopped = page.send("survey.stop").result
    assert stopped["unconfirmed"] == [
        "Stop cannot reach West through its hub. It may still be scanning. "
        "Stop it by USB on Scanner nodes."]
    assert not sent(rig, "START", "STOP")


def test_stop_all_ends_the_run(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    assert page.send("survey.start", **US).status == 200
    receipt = rig.client.post(INVOKE, json={"id": "stop-all"}, headers={"X-CSRF-Token": page.csrf})
    assert "scanners" in receipt.json["field_stopped"], receipt.json
    settle(rig.field)
    assert not rig.field.service("scanners").running() and sent(rig, "STOP")


@pytest.mark.parametrize("sender", [Sender, Known])
def test_a_start_that_stop_all_overtook_sends_nothing(rig, sender):  # noqa: F811
    north(rig)
    page = desk(rig)
    path, event, headers = pressed(page, "survey.start", **US)
    answer = sender(rig.app, rig.client)(path, event, stopped=True, headers=headers)
    assert answer.status_code == 409
    assert answer.json["error"] == safety.STOPPED_FIRST.format("scanner run")
    assert not sent(rig, "PLAN", "START") and not rig.field.service("scanners").running()


def test_a_stop_during_the_start_is_not_reported_as_not_sent(rig):  # noqa: F811
    board = north(rig)
    page = desk(rig)
    scan = rig.field.service("scanners")
    answer = board.answer
    other = threading.Thread(target=scan.stop)

    def halted(line):
        if line.startswith("#PLAN"):
            other.start()
            assert scan._halt.wait(5)
        return answer(line)

    board.answer = halted
    result = page.send("survey.start", **US)
    other.join(5)
    assert result.state == "done" and result.result["status"] == run.STOPPED_STARTING


def test_stop_ends_a_round_that_still_waits_for_boards(rig):  # noqa: F811
    north(rig)
    page = desk(rig)
    scan = rig.field.service("scanners")
    assert page.send("survey.start", **US).status == 200
    held, told = threading.Event(), []

    def waiting():
        with scan._lock:
            held.set()
            told.append(scan._halt.wait(3))

    round_ = threading.Thread(target=waiting)
    round_.start()
    assert held.wait(3)
    assert page.send("survey.stop").result["says"] == "Survey stopped. 1 board confirmed."
    round_.join(5)
    assert told == [True]
