import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.qmnode import wire
from tests.test_qm_link import BOARD, CHILD, NAME
from tests.test_web_send_gate import _creds  # noqa: F401
from tests.test_web_target_actions import safety_settings  # noqa: F401
from tests.workspace.bench import Bench
from tests.workspace.scanner_shell import ScannerBoards


@pytest.fixture
def rig(monkeypatch, safety_settings):  # noqa: F811
    apps = []
    rig = ScannerBoards(monkeypatch, apps)
    try:
        rig.start()
        yield rig
    finally:
        if rig.hub:
            rig.hub.close()
        for app in apps:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()


def page(rig):
    return Bench(rig.client, "scanner-nodes")


def fleet(rig, board=None):
    read = page(rig).send("scanners.list", board=board)
    assert read.status == 200 and (read.again, read.expires) == (2, 6), read
    return read.result


def test_read_only_loads_links_and_registry(rig):
    desk = page(rig)
    with patch.object(rig.field, "service", wraps=rig.field.service) as service:
        result = desk.send("scanners.list")
        assert result.status == 200, result
        assert {c.args[0] for c in service.call_args_list} == {"node_registry", "qm_links"}
    assert result.result["firmware"] == "/work/devices/firmware?pane=jobs"
    assert not rig.conns


def test_open_details_close_and_stale_page(rig):
    rig.attach()
    desk = page(rig)
    opened = desk.send("scanners.open", port="COM7")
    assert opened.status == 200, opened
    assert "Opens COM7 and sends one line" in opened.review
    stale = desk.send("scanners.close", port="COM7")
    assert stale.reason == "The document changed."
    row = fleet(rig, BOARD)
    assert row["says"] == "1 of 1 ports open. 1 of 1 boards ready."
    assert row["ports"][0]["state"] == "Ready"
    assert row["detail"]["sweeps"] is None
    assert rig.client.get("/api/scanners/state").json["nodes"][0]["id"] == BOARD
    assert page(rig).send(row["ports"][0]["act"]).status == 200
    gone = fleet(rig, BOARD)
    assert gone["detail"] is None and "That board is no longer listed." in gone["says"]
    assert gone["closed"][0]["reason"] == "Closed here."


def test_flash_missing_and_unavailable(rig):
    assert page(rig).send("scanners.open", port="COM9").reason == "COM9 is no longer connected."
    rig.attach()
    with patch.object(rig.hub, "_busy", lambda port: True):
        assert page(rig).send("scanners.open", port="COM7").reason == (
            "Port COM7 is busy with a flash operation or another job.")
    with patch.object(rig.hub, "_busy", None):
        assert page(rig).send("scanners.open", port="COM7").reason == "Scanner service unavailable."
    assert not rig.conns


def test_twin_silence_and_unplug(rig):
    rig.attach()
    rig.attach("COM8")
    rig.attach("COM9", CHILD, NAME).silent = True
    assert page(rig).send("scanners.open", port="COM7").status == 200
    twin = "COM8 is the same board as COM7. The link on COM7 is kept."
    assert page(rig).send("scanners.open", port="COM8").reason == twin
    assert page(rig).send("scanners.open", port="COM9").status == 200
    assert fleet(rig)["ports"][-1]["state"] == "Connecting"
    rig.clock.now += 36
    rig.conns["COM7"].disconnect()
    rig.links.pump()
    assert {r["reason"] for r in fleet(rig)["closed"]} == {
        twin, "COM7 was closed or unplugged.", "COM9 sent nothing for 35 seconds."}


def test_another_board_during_review_is_not_opened(rig):
    rig.attach()
    desk = page(rig)
    post = rig.client.post

    def exchange(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 428:
            rig.attach(key=CHILD)
        return response

    with patch.object(rig.client, "post", exchange):
        result = desk.send("scanners.open", port="COM7")
    assert result.review and result.state == "refused"
    assert not rig.conns and not rig.written


def test_viewer_and_local_requirement(rig):
    rig.attach()
    desk = page(rig)
    commands = {c["id"]: c for c in desk.snapshot()["commands"]}
    for key in ("scanners.open", "scanners.close", "scanners.folder"):
        assert commands[key]["prerequisites"] == [
            dict(capability="local", equals=True, reason="Local access required.")]
    assert desk.send("scanners.open", port="COM7").status == 200
    with patch.dict(rig.client.environ_base, HTTP_X_FORWARDED_FOR="192.0.2.1"):
        viewer = page(rig)
        result = viewer.send("scanners.list", board=BOARD).result
        assert "Only an operator can open or change a board." in result["says"]
        assert not result["detail"]["identify"]
        assert not viewer.send("scanners.hub").result["wired"][0]["make"]
        assert viewer.send("scanners.stop", id=BOARD).status == 403
        assert viewer.send("scanners.make", id=BOARD, port="COM7").status == 403
        assert viewer.send("scanners.close", port="COM7").status == 403


def test_board_controls_use_the_selected_board_and_its_answer(rig):
    board = opened(rig)
    desk = page(rig)
    before = list(rig.written)
    detail = fleet(rig, BOARD)["detail"]
    review = desk.send(detail["identify"], confirm=False)
    assert review.status == 428 and BOARD in review.review and "COM7" in review.review
    assert rig.written == before
    assert "blinks" in desk.send(detail["identify"]).result["status"]
    stop = desk.send(detail["stop"])
    assert stop.status == 200 and not stop.review and "stopped" in stop.result["status"]
    result = desk.send(detail["restart"])
    assert "sweep" in result.review and "restarting" in result.result["status"]
    board.refuses["IDENT"] = "busy"
    assert "busy" in desk.send(detail["identify"]).reason
    board.silent = True
    with patch("src.core.qmnode.controls.ANSWER_S", 0):
        assert desk.send(detail["restart"]).state == "unknown"
    assert len(rig.written) == len(before) + 5


def test_board_controls_recheck_the_route_but_stop_on_a_stale_page(rig):
    from tests.test_qm_link import command_line, identity, marked

    old = page(rig)
    opened(rig)
    stopped = old.send("scanners.stop", id=BOARD)
    assert stopped.status == 200 and not stopped.review
    assert rig.written[-1] == command_line("STOP")
    rig.conns["COM7"].emit(marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]))
    desk = page(rig)
    before = list(rig.written)
    assert "cannot relay" in desk.send("scanners.stop", id=CHILD).reason
    assert "cannot relay" in fleet(rig, CHILD)["detail"]["stop"]["blocked"]
    assert BOARD in desk.send("scanners.restart", id=CHILD, confirm=False).review
    with patch.object(rig.links, "reach", return_value=None):
        assert desk.send("scanners.identify", id=BOARD).reason == "No open link reaches that board."
    assert rig.written == before


def radio(desk):
    read = desk.send("scanners.hub")
    assert read.status == 200 and (read.again, read.expires) == (2, 6), read
    return read.result


def make_hub(rig):
    board = opened(rig)
    desk = page(rig)
    choice = radio(desk)["wired"][0]["make"]
    assert desk.send(choice, confirm=False).status == 428
    assert not rig.vault.data
    result = desk.send(choice)
    assert BOARD in result.review and "COM7" in result.review and result.status == 200
    key = rig.vault.data["qm_hub_keys"][BOARD]
    assert key not in repr((result, radio(desk), desk.unseen()))
    return board


def report(rig, record, age=0):
    hub = rig.field.service("qm_hub")
    hub._on_record("COM7", SimpleNamespace(id=BOARD), record, time.time() - age)


def during_review(rig, desk, offer, change):
    post = rig.client.post

    def exchange(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 428:
            change()
        return response

    with patch.object(rig.client, "post", exchange):
        result = desk.send(offer)
    assert result.review
    return result


@pytest.mark.parametrize("change", ["replug", "restart"])
def test_same_board_on_the_same_port_needs_a_new_review(rig, change):
    from tests.test_qm_link import command_line

    board = opened(rig)
    desk = page(rig)
    choice = fleet(rig, BOARD)["detail"]["identify"]
    before, = rig.links.links()
    route = rig.links.reach(BOARD)
    sent = len(rig.written)

    def replace_link():
        if change == "replug":
            assert rig.links.close_port("COM7")["ok"]
            with patch.object(rig.links, "_wall", return_value=before["opened_at"] + 1):
                assert rig.links.open_port("COM7", "scanners")["ok"]
        else:
            board.seq = 0
            rig.conns["COM7"].emit(board.numbered("L", "boot"))
            rig.links.pump()

    result = during_review(rig, desk, choice, replace_link)
    after, = rig.links.links()
    assert rig.links.reach(BOARD) == route
    assert after["opened_at"] == before["opened_at"] + (change == "replug")
    assert after["restarts"] == before["restarts"] + (change == "restart")
    assert result.status == 403 and result.reason == "Decision expired or changed."
    assert rig.written[sent:] == [command_line("HELLO")]


def test_radio_hub_save_failure_after_ack_is_uncertain(rig):
    from src.ui.web.workspace.handlers import scanner_boards

    opened(rig)
    desk = page(rig)
    choice = radio(desk)["wired"][0]["make"]
    before = len(rig.written)
    # The dispatcher also returns 503 for a plain uncaught exception.
    with (patch.object(rig.nodes, "set_hub", side_effect=ValueError("not saved")) as save,
          patch.object(scanner_boards, "Uncertain", wraps=scanner_boards.Uncertain) as uncertain):
        result = desk.send(choice)
    save.assert_called_once_with(BOARD)
    uncertain.assert_called_once()
    assert result.status == 503 and result.state == "unknown"
    assert len(rig.written) == before + 1 and rig.written[-1].startswith("#HUB,")
    assert not radio(desk)["pair"]
    assert rig.vault.data["qm_hub_keys"][BOARD] not in repr((result, desk.unseen()))


@pytest.mark.parametrize(("attribute", "different"), [("_hub_id", CHILD), ("_port", "COM8")])
def test_radio_hub_checks_the_live_identity_even_after_a_clean_report(rig, attribute, different):
    make_hub(rig)
    desk = page(rig)
    service = rig.field.service("qm_hub")
    pair = radio(desk)["pair"]
    before = len(rig.written)
    with (patch.object(service, "discrepancies", return_value=[]),
          patch.object(service, attribute, different)):
        assert not radio(desk)["pair"]
        assert desk.send(pair).state == "refused"
    assert len(rig.written) == before


def test_radio_hub_rechecks_the_choice_after_dispatch_accepts_it(rig):
    make_hub(rig)
    desk = page(rig)
    pair = radio(desk)["pair"]
    before = len(rig.written)
    audit = rig.field.audit

    def rename(action, **facts):
        audit(action, **facts)
        if action == "workspace_started":
            rig.nodes.save(BOARD, name="Changed", ble=False, led=None)

    with patch.object(rig.field, "audit", rename):
        result = desk.send(pair)
    assert result.review and result.code == "stale"
    assert len(rig.written) == before


def test_radio_hub_can_be_made_again_after_unpair(rig):
    make_hub(rig)
    desk = page(rig)
    wired = radio(desk)["wired"][0]
    assert not wired["make"]
    assert desk.send(wired["unpair"]).status == 200
    hub = radio(desk)
    assert rig.nodes.last_hub() == BOARD and not hub["pair"]
    row = hub["wired"][0]
    assert row["make"] and row["unpair"]
    made = desk.send(row["make"])
    assert made.status == 200 and "replaces" not in made.review
    assert radio(desk)["pair"]


@pytest.mark.parametrize("action", ["admit", "forget"])
def test_radio_hub_repeated_request_keeps_the_same_review(rig, action):
    from tests.test_qm_link import command_line

    board = make_hub(rig)
    desk = page(rig)

    def request():
        rig.conns["COM7"].emit(board.numbered("J", f"{CHILD},-60,1.3.0,c5"))

    with patch.object(rig.links, "_wall", return_value=time.time() - 10):
        request()
    choice = radio(desk)["members"][0][action]
    before = len(rig.written)
    result = during_review(rig, desk, choice, request)
    assert result.status == 200, result
    assert rig.written[before:] == [command_line(action.upper(), CHILD)]


def test_radio_hub_changed_foreign_mark_requires_a_new_review(rig):
    make_hub(rig)
    desk = page(rig)
    report(rig, wire.Candidate(1, CHILD, -60, "1.3.0", "c5"))
    choice = radio(desk)["members"][0]["admit"]
    before = len(rig.written)
    foreign = wire.Candidate(2, CHILD, -60, "jcmk", "c5")
    result = during_review(rig, desk, choice, lambda: report(rig, foreign))
    assert result.status == 403 and result.reason == "Decision expired or changed."
    assert len(rig.written) == before


@pytest.mark.parametrize(("detail", "reason"), [
    ("busy", "The hub is busy. Try again."),
    ("node", "The hub does not know that board."),
])
def test_radio_hub_check_names_the_relay_refusal(rig, detail, reason):
    from tests.test_qm_link import identity, marked

    board = make_hub(rig)
    desk = page(rig)
    rig.conns["COM7"].emit(board.numbered("N", f"{CHILD},up,100,-60,1,0"))
    rig.conns["COM7"].emit(marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]))
    rig.nodes.save(CHILD, name="East", ble=False, led=None)
    offer = radio(desk)["members"][0]["check"]
    board.refuses["TO"] = detail
    result = desk.send(offer)
    assert result.state == "refused"
    assert result.reason == "The hub did not pass it on. " + reason


def test_radio_hub_from_pairing_to_forgetting_and_unpairing(rig):
    from tests.test_qm_link import command_line, identity, marked

    make_hub(rig)
    desk = page(rig)
    hub = radio(desk)
    for key, seconds in (("pair", 60), ("closePairing", 0)):
        result = desk.send(hub[key])
        assert BOARD in result.review and result.status == 200
        assert rig.written[-1] == command_line("PAIR", str(seconds))
    report(rig, wire.Candidate(1, CHILD, -60, "1.3.0", "c5"))
    row = radio(desk)["members"][0]
    assert not row["check"]
    result = desk.send(row["admit"])
    assert result.status == 200 and CHILD in result.review and BOARD in result.review
    report(rig, wire.Member(2, CHILD, "up", 100, -60, 1, 0, None, 1))
    rig.conns["COM7"].emit(marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]))
    member = radio(desk)["members"][0]
    assert not member["admit"]
    assert desk.send(member["check"]).status == 200
    assert rig.written[-1] == command_line("TO", CHILD, "HELLO")
    assert desk.send(member["forget"]).status == 200
    assert "not reported" in radio(desk)["members"][0]["state"].lower()
    assert desk.send(hub["wired"][0]["unpair"]).status == 200
    assert not radio(desk)["pair"] and rig.nodes.last_hub() == BOARD


def test_radio_hub_requires_a_live_matching_target(rig):
    opened(rig)
    rig.nodes.set_hub(BOARD)
    desk = page(rig)
    status = radio(desk)
    assert not status["pair"] and "not reported" in status["status"]
    assert status["wired"][0]["make"] and status["wired"][0]["unpair"]
    before = list(rig.written)
    for choice, args in (("pair", dict(hub=BOARD, seconds=60)),
                         ("make", dict(id=CHILD, port="COM7")),
                         ("make", dict(id=BOARD, port="COM8")),
                         ("forget", dict(hub=BOARD, id=CHILD))):
        assert desk.send("scanners." + choice, **args).state == "refused"
    assert rig.written == before


def test_radio_hub_check_save_space_again_at_confirmation(rig):
    opened(rig)
    desk = page(rig)
    before = list(rig.written)
    post = rig.client.post

    def fill(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 428:
            for i in range(8):
                rig.nodes.save(f"{i:012x}", name="", ble=False, led=None)
        return response

    with patch.object(rig.client, "post", fill):
        result = desk.send("scanners.make", id=BOARD, port="COM7")
    assert result.review and result.state == "refused" and "no room" in result.reason
    assert not rig.vault.data and rig.written == before


def test_radio_hub_unavailable_does_not_block_board_controls(rig):
    opened(rig)
    desk = page(rig)
    before = list(rig.written)
    with patch.dict(rig.field._services, qm_hub=None):
        assert desk.send("scanners.hub").code == "unavailable"
        assert desk.send("scanners.make", id=BOARD, port="COM7").code == "unavailable"
        assert rig.written == before
        assert desk.send("scanners.stop", id=BOARD).status == 200


def test_radio_hub_rejects_a_board_still_saved_as_wireless(rig):
    from tests.test_qm_link import identity, marked

    opened(rig)
    rig.conns["COM7"].emit(marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]))
    rig.nodes.save(CHILD, name="", ble=False, led=None)
    rig.attach("COM8", CHILD)
    assert page(rig).send("scanners.open", port="COM8").status == 200
    before = list(rig.written)
    result = page(rig).send("scanners.make", id=CHILD, port="COM8")
    assert "saved as wireless" in result.reason
    assert not rig.vault.data and rig.written == before


def test_radio_hub_stale_request_is_not_admitted(rig):
    make_hub(rig)
    desk = page(rig)
    before = list(rig.written)
    candidate = wire.Candidate(1, CHILD, -60, "1.3.0", "c5")
    report(rig, candidate, age=31)
    assert not radio(desk)["members"][0]["admit"]
    assert desk.send("scanners.admit", id=CHILD, hub=BOARD).state == "refused"
    assert desk.send("scanners.pair", hub=BOARD, seconds=600).state == "refused"
    assert desk.send("scanners.close-pairing", hub=BOARD, seconds=60).state == "refused"
    assert desk.send("scanners.pair", hub=CHILD, seconds=60).state == "refused"
    report(rig, candidate)
    choice = radio(desk)["members"][0]["admit"]
    result = during_review(rig, desk, choice, lambda: report(rig, candidate, age=31))
    assert result.state == "refused" and result.code == "stale"
    assert rig.written == before


@pytest.mark.parametrize("off", [dict(suppress=True), dict(confirm=False)])
def test_a_saved_hub_member_or_light_still_asks_with_the_warnings_off(
        rig, safety_settings, off):  # noqa: F811
    safety_settings(**off, acknowledged=True)
    replies = []
    post = rig.client.post

    def kept(*args, **kwargs):
        replies.append(post(*args, **kwargs))
        return replies[-1]

    def unasked(what, **fields):
        before = list(rig.written)
        replies.clear()
        with patch.object(rig.client, "post", kept):
            answer = page(rig).send(what, confirm=False, **fields)
        assert answer.status == 428 and answer.review, answer
        assert rig.written == before
        return replies[0].json.get("unasked", False)

    opened(rig)
    assert not unasked("scanners.make", id=BOARD, port="COM7")
    assert not unasked("scanners.light", id=BOARD, light="gpio,28")
    assert page(rig).send("scanners.make", id=BOARD, port="COM7").status == 200
    report(rig, wire.Candidate(1, CHILD, -60, "1.3.0", "c5"))
    assert not unasked("scanners.admit", id=CHILD, hub=BOARD)
    assert unasked("scanners.pair", hub=BOARD, seconds=60)


def test_radio_hub_refused_and_lost_answers(rig):
    board = make_hub(rig)
    desk = page(rig)
    pair = radio(desk)["pair"]
    with patch.object(rig.dm, "send_text", side_effect=ValueError("unwritten")):
        assert desk.send(pair).reason == "The line was not written."
    board.refuses["PAIR"] = "role"
    assert desk.send(pair).state == "refused"
    board.silent = True
    before = len(rig.written)
    with patch("src.core.qmnode.hub.ANSWER_S", 0):
        result = desk.send(pair)
    assert result.state == "unknown"
    desk.send(pair, request_id=result.request_id)
    assert len(rig.written) == before + 1


def test_folder_uses_local_check_without_returning_paths(rig, tmp_path):
    desk = page(rig)
    folder = str(tmp_path)
    data = dict(version="1.2", first=[dict(chip="c5", path=folder)],
                verification="Checked.", update=dict(why="No matching board."))
    with patch("src.ui.web.scanners_api.firmware.read_manifest", return_value=data) as read:
        assert desk.send("scanners.folder", folder="../outside").state == "refused"
        with patch.dict(rig.client.environ_base, HTTP_X_FORWARDED_FOR="192.0.2.1"):
            assert page(rig).send("scanners.folder", folder=folder).status == 403
        read.assert_not_called()
        result = desk.send("scanners.folder", folder=folder)
        read.assert_called_once_with(folder)
    assert result.status == 200 and result.result["version"] == "1.2"
    assert "c5" in result.result["builds"] and "No matching board." in result.result["update"]
    assert folder not in str(result.result) and tmp_path.name not in repr(desk.unseen())


def test_silent_unnamed_board_is_released(rig):
    rig.attach().silent = True
    reason = "No scanner node answered on COM7."
    assert page(rig).send("scanners.open", port="COM7").reason == reason
    assert not rig.dm.get_connection("COM7")
    assert fleet(rig)["closed"][0]["reason"] == reason


def test_retry_registry_after_service_failure(rig):
    field = rig.field
    failure = "The board settings failed. Try again in 30 seconds."
    with patch.dict(field._failed, node_registry=(0, failure)):
        with patch.dict(field._services, node_registry=None):
            failed = page(rig).send("scanners.list")
            assert (failed.code, failed.reason) == ("unavailable", failure)
    assert fleet(rig)["ports"] == []


def test_review_identifies_port_subject(rig):
    from src.ui.web.workspace.kit.dispatch import Invocation

    rig.attach()
    observed = []
    decision_key = Invocation.decision_key

    def key(call, revision):
        observed.append(call.subjects)
        return decision_key(call, revision)

    with patch.object(Invocation, "decision_key", key):
        assert page(rig).send("scanners.open", port="COM7", confirm=False).status == 428
    assert len(observed) == 1 and len(observed[0]) == 1


def test_unreadable_named_port_and_running_close_review(rig):
    from tests.test_qm_link import identity, marked

    rig.attach(firmware=NAME).silent = True
    assert page(rig).send("scanners.open", port="COM7").status == 200
    conn = rig.conns["COM7"]
    for line in ("Starting", "@Z,?", marked("Z,new"), marked("H,?")):
        conn.emit(line)
    port = fleet(rig)["ports"][0]
    assert (port["state"], port["rejected"], port["otherText"]) == ("Connecting", 3, 1)
    conn.emit(identity(state="run"))
    words = page(rig).send("scanners.close", port="COM7").review
    assert "A scan is running on this board. Its reports stop. The scan itself goes on." in words


def test_port_held_elsewhere_and_unavailable_hub(rig):
    rig.attach()
    with patch.dict(rig.app.config, cc_hub=None):
        assert page(rig).send("scanners.open", port="COM7").reason == "Scanner service unavailable."
    assert not rig.conns
    rig.dm.open_connection("COM7", owner="web")
    try:
        assert fleet(rig)["ports"][0]["state"] == "Port in use."
        result = page(rig).send("scanners.open", port="COM7")
        assert result.state == "refused" and not rig.written
        assert rig.dm.get_connection("COM7") is rig.conns["COM7"]
    finally:
        rig.dm.close_connection("COM7", "web")


def test_closing_application_does_not_open_a_link(rig):
    from contextlib import nullcontext

    rig.attach()
    desk = page(rig)
    with patch.object(rig.field, "starting", lambda: nullcontext(False)):
        assert desk.send("scanners.open", port="COM7").reason == "The application is closing."
    assert not rig.conns


def test_all_board_commands_are_present(rig):
    ids = {c["id"] for c in page(rig).snapshot()["commands"]}
    names = ("open close save remove identify light stop restart make admit pair close-pairing "
             "check unpair forget folder list restore bluetooth").split()
    assert {"scanners." + name for name in names} <= ids
    assert "scanners.flash" not in ids


def opened(rig):
    board = rig.attach()
    assert page(rig).send("scanners.open", port="COM7").status == 200
    return board


def test_unknown_id_and_long_name(rig):
    desk = page(rig)
    assert desk.send("scanners.save", id=BOARD, name="A").reason == "That board is no longer listed."
    opened(rig)
    assert page(rig).send("scanners.save", id=BOARD, name="a" * 17).state == "refused"
    assert not rig.nodes.saved()


def test_save_rename_bluetooth_and_old_view_undo(rig):
    opened(rig)
    desk = page(rig)
    rig.nodes.save(CHILD, name="West", ble=False, led=None)
    out = desk.send("scanners.save", id=BOARD, name="  West ")
    assert out.status == 200 and f"Another board has this name: {CHILD}." in out.review
    assert "Saved 1 of 20. Wired 1 of 8. Wireless 0 of 17." in out.review
    assert desk.send("scanners.bluetooth", id=BOARD, state="on").status == 200
    assert desk.send("scanners.save", id=BOARD, name=None).status == 200
    saved = rig.nodes.saved()[-1]
    assert saved.ble_enabled and saved.name == BOARD[-4:].upper()
    assert rig.client.delete("/api/scanners/nodes/" + BOARD, headers=rig.headers).status_code == 200
    assert desk.send(fleet(rig)["undo"]).status == 200
    assert rig.nodes.saved()[-1] == saved


def test_light_acknowledged_before_saving(rig, monkeypatch):
    from src.core.qmnode import controls
    from tests.test_qm_link import command_line

    board = opened(rig)
    desk = page(rig)
    before = list(rig.written)
    assert desk.send("scanners.light", id=BOARD, light="gpio,8,1").reason == (
        "This board does not support that light")
    assert rig.written == before
    unsaved = desk.send("scanners.light", id=BOARD, light="gpio,28")
    assert unsaved.status == 200 and "It is kept on the board alone." in unsaved.review
    assert rig.written[-1] == command_line("LED", "gpio", "28") and not rig.nodes.saved()
    assert desk.send("scanners.save", id=BOARD, name="Test").status == 200
    assert desk.send("scanners.light", id=BOARD, light="gpio,27,1").status == 200
    assert rig.nodes.saved()[0].led["gpio"] == 27
    board.refuses["LED"] = "gpio"
    refused = desk.send("scanners.light", id=BOARD, light="none")
    assert refused.reason == "The board cannot use that pin for a light."
    assert rig.nodes.saved()[0].led["gpio"] == 27
    board.silent = True
    monkeypatch.setattr(controls, "ANSWER_S", 0)
    count = len(rig.written)
    unknown = desk.send("scanners.light", id=BOARD, light="none")
    assert unknown.state == "unknown" and len(rig.written) == count + 1
    assert rig.nodes.saved()[0].led["gpio"] == 27


def test_two_sessions_share_undo(rig):
    opened(rig)
    other = rig.app.test_client()
    with rig.client.session_transaction() as first, other.session_transaction() as second:
        second.update(first)
    a, b = page(rig), Bench(other, "scanner-nodes")
    rig.nodes.save(CHILD, name="Child", ble=False, led=None)
    assert a.send("scanners.save", id=BOARD, name="One").status == 200
    assert a.send("scanners.remove", id=BOARD).status == 200
    undo = fleet(rig)["undo"]
    assert b.send("scanners.list").result["undo"] == undo
    assert b.send("scanners.save", id=BOARD, name="Two").status == 200
    assert a.send(undo).reason == "That board is saved again. Nothing was restored."
    assert a.send("scanners.remove", id=BOARD).status == 200
    undo = fleet(rig)["undo"]
    assert b.send("scanners.remove", id=CHILD).status == 200
    assert a.send(undo).reason == "Another board was removed since. Nothing was restored."
    assert b.send(fleet(rig)["undo"]).status == 200
    assert rig.nodes.saved()[0].name == "Child"


def test_relayed_light_goes_to_its_board(rig):
    from tests.test_qm_link import command_line, identity, marked

    hub = opened(rig)
    rig.conns["COM7"].emit(marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]))

    def answer(text):
        return [hub.numbered("A", "TO,ok,"), marked(f"R,{CHILD},@A,1,LED,ok,")]

    hub.answer = answer
    result = page(rig).send("scanners.light", id=CHILD, light="gpio,28")
    assert result.status == 200, result
    assert f"by radio through hub {BOARD}" in result.review
    assert rig.written[-1] == command_line("TO", CHILD, "LED", "gpio", "28")
    assert not rig.nodes.saved()


def test_restart_on_same_settings_only_loads_saved_boards(rig):
    from src.core.qmnode.registry import NodeRegistry

    opened(rig)
    desk = page(rig)
    assert desk.send("scanners.save", id=BOARD, name="West").status == 200
    rig.nodes.save(CHILD, name="East", ble=False, led=None)
    rig.nodes.remove(CHILD)
    undo = fleet(rig)["undo"]
    before = list(rig.written)
    rig.links.close()
    rig.hub.close()
    rig.nodes = NodeRegistry(lambda: rig.settings, rig.settings.update)
    rig.start()
    result = fleet(rig)
    assert result["ports"][0]["state"] == "Closed"
    assert result["boards"][0]["name"] == "West"
    assert result["boards"][0]["group"] == "Offline"
    assert not result["undo"] and not result["closed"] and rig.written == before
    assert page(rig).send(undo).reason == "Nothing to undo."


def test_full_slots_disabled_controls_and_new_hub_review(rig):
    opened(rig)
    desk = page(rig)
    nodes = rig.nodes
    assert desk.send("scanners.bluetooth", id=BOARD, state="on").reason == "Save this board first."
    for i in range(8):
        nodes.save(f"{i:012x}", name="", ble=False, led=None)
    assert desk.send("scanners.save", id=BOARD, name="Last").reason == "At most 8 wired nodes can be saved"
    nodes.set_hub("000000000000")
    nodes.remove("000000000000")
    nodes.set_hub("000000000001")
    result = desk.send(fleet(rig)["undo"])
    assert result.status == 200 and "000000000001 stays the hub." in result.review
    assert nodes.last_hub() == "000000000001"


def test_offline_board_light_is_disabled_and_no_bluetooth(rig):
    from tests.test_qm_link import identity, marked

    opened(rig)
    rig.conns["COM7"].emit(marked(identity()[1:].split("*")[0].replace("+ble", "")))
    desk = page(rig)
    assert desk.send("scanners.save", id=BOARD, name="West").status == 200
    assert fleet(rig, BOARD)["detail"]["bluetooth"]["blocked"] == "This board reports no Bluetooth."
    assert desk.send("scanners.close", port="COM7").status == 200
    rows = fleet(rig, BOARD)["detail"]["lights"]
    assert rows and all(r["light"]["blocked"] == "Wait for the board to be ready." for r in rows)


def test_changed_preferences_need_another_review(rig):
    opened(rig)
    desk = page(rig)
    assert desk.send("scanners.save", id=BOARD, name="One").status == 200
    post = rig.client.post

    def renamed(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 428:
            rig.nodes.save(BOARD, name="Two", ble=True, led=None)
        return response

    with patch.object(rig.client, "post", renamed):
        result = desk.send("scanners.remove", id=BOARD)
    assert result.review and result.state == "refused"
    assert rig.nodes.saved()[0].name == "Two"


def test_light_unsent_and_pair_button_warning(rig):
    from tests.test_qm_link import identity, marked

    opened(rig)
    rig.conns["COM7"].emit(marked(identity()[1:].split("*")[0].replace("c5-8mb", "stamp-c5")))
    desk = page(rig)
    assert desk.send("scanners.save", id=BOARD, name="West").status == 200
    before = list(rig.written)
    with patch.object(rig.links, "reach", return_value=None):
        missing = desk.send("scanners.light", id=BOARD, light="gpio,28")
        assert missing.reason == "No open link reaches that board."
    with patch.object(rig.dm, "send_text", side_effect=ValueError("unwritten")):
        failed = desk.send("scanners.light", id=BOARD, light="gpio,28")
        assert "GPIO 28 is the pairing button" in failed.review
        assert failed.reason == "The line was not written."
    assert rig.written == before and rig.nodes.saved()[0].led is None


def test_twenty_saved_boards_block_another_save(rig):
    opened(rig)
    rig.settings.update(scanners={"nodes": [
        dict(id=f"{i:012x}", wireless=i >= 7) for i in range(20)]})
    result = page(rig).send("scanners.save", id=BOARD, name="One more")
    assert result.reason == "At most 20 nodes can be saved"
    assert len(rig.nodes.saved()) == 20
