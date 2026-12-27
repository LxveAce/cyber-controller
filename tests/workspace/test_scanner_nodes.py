from unittest.mock import patch

import pytest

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
    for key in ("scanners.open", "scanners.close"):
        assert commands[key]["prerequisites"] == [
            dict(capability="local", equals=True, reason="Local access required.")]
    assert desk.send("scanners.open", port="COM7").status == 200
    with patch.dict(rig.client.environ_base, HTTP_X_FORWARDED_FOR="192.0.2.1"):
        viewer = page(rig)
        result = viewer.send("scanners.list", board=BOARD).result
        assert "Only an operator can open or change a board." in result["says"]
        assert not result["detail"]["waiting"]
        assert viewer.send("scanners.close", port="COM7").status == 403


def test_waiting_controls_cannot_write(rig):
    rig.attach()
    assert page(rig).send("scanners.open", port="COM7").status == 200
    desk = page(rig)
    before = list(rig.written)
    waiting = fleet(rig, BOARD)["detail"]["waiting"]
    assert len(waiting) == 11
    for row in waiting:
        control = row["control"]
        assert control["blocked"] == "Not available in this build. No installed handler."
        assert desk.send(control).state == "refused"
    assert rig.written == before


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
