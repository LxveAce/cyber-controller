"""Compare the picture before a press with the stops that reach simulated wires."""
from __future__ import annotations

from contextlib import nullcontext
from unittest.mock import patch

import pytest

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import DeviceManager, Origin
from src.core.node_link import NodeLink
from src.models.device import Device
from src.protocols import PROTOCOL_DISPLAY_NAMES, PROTOCOLS
from tests.ports import identified
from tests.support.sim_devices import plug
from tests.support.sim_gate import Gate, Silent
from tests.test_broadcast import _Bus, joined_to_the_end  # noqa: F401
from tests.test_web_broadcast_intents import send, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

STOP = BroadcastVerb.STOP_ALL
PORT = "COM7"
LINK = "node:6"
INTENTS = "/api/broadcast/intents"
PLAN = INTENTS + "?view=stop_plan"


def connected(monkeypatch, firmware, *, flashing=False):
    dm = DeviceManager(identify_on_connect=lambda: False)
    conn = plug({PORT: Silent()}, monkeypatch.setattr)[PORT]
    conn.write_bytes = lambda data: conn.written.append(data.decode())
    conn.dtr_at_write = False
    dm.add_device(Device(port=PORT, firmware=firmware))
    dm.open_connection(PORT)
    monkeypatch.setattr(dm, "wait_for_answer", lambda bound: None)
    engine = BroadcastEngine(dm, _Bus(), busy=lambda port: flashing, answer_seconds=0)
    return dm, conn, engine


def attach(dm, conn, firmware):
    link = NodeLink(conn, b"k" * 32, 6)
    dm.attach_connection(Device(port=LINK, firmware=firmware, connected=True), link, owner="test")
    return link


def test_a_gateway_s_receipt_speaks_only_for_its_own_terminal(monkeypatch):
    dm, conn, engine = connected(monkeypatch, "lxvenode")
    link = attach(dm, conn, "marauder")
    plan = engine.plan(STOP)
    with patch.object(link, "write", wraps=link.write) as sent:
        engine.dispatch(plan, origin=Origin.PERSON)
    sent.assert_called_once_with("stopscan")
    assert len(conn.written) == 1
    assert "STOP ALL typed nothing into COM7 for a board behind it." in plan.skipped[0][2]


def test_the_view_gives_only_the_stop_plan(ws):  # noqa: F811
    ws.board(PORT)
    ws.start()
    response = ws.client.get(PLAN)
    assert response.status_code == 200
    view = response.get_json()
    assert isinstance(view, dict)
    assert view == {"stop_plan": [{
        "port": PORT, "firmware": "marauder", "kind": "try", "earlier": "none",
        "firmware_chosen": False, "firmware_unproven": False,
        "words": "COM7: STOP ALL would try the stop line of ESP32 Marauder.",
    }], "note": broadcast.STOP_PLAN_NOTE}


def test_an_earlier_stop_is_not_ready_for_another_press(
        ws, monkeypatch, joined_to_the_end):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0)
    board = ws.board(PORT)
    ws.start()
    with ws.dm.hold(PORT, ws.dm.bind(PORT)):
        assert send(ws, "stop_all").get_json()["owed"] == 1
        view = ws.client.get(PLAN).get_json()
        assert send(ws, "stop_all").get_json()["owed"] == 1
        assert not board.wire
    assert board.wire == ["stopscan\n"]
    row, = view["stop_plan"]
    assert (row["kind"], row["earlier"]) == ("owed", "owed")


LINES = {
    "marauder": ["stopscan"], "ghost-esp": ["stop"], "bw16": ["AT+STOP"],
    "flipper": ["\x03" * 3], "quartermaster-node": ["#STOP"],
    "lxveos": ["evilportal stop", "badble stop", "disarm"],
}
NO_TEXT = {"bluejammer", "csi-sensor", "drone-mesh", "esp32-div", "flock-you", "halehound",
           "meshtastic", "nrf-bluenullifier2"}
NODES = {"lxvenode", "LxveNode", "LXVENODE", "lxve-node", "lxve_node", "Lxve Node"}
NO_MODULE = {"csi-sensor", "esp32-div-serial", "node", "unregistered",
             "lxve-node", "lxve_node", "Lxve Node"}
NAMES = [*PROTOCOLS, "", "unregistered", "node", *sorted(NODES - PROTOCOLS.keys())]
RELAY = (": STOP ALL would not be sent to the board behind it. "
         "Use the board itself to stop it.")
NODE = (" is an LxveNode, which has nothing of its own to stop. "
        "STOP ALL would type nothing into it for a board behind it.")


def expected(port, firmware, case):
    name = PROTOCOL_DISPLAY_NAMES.get(firmware, firmware)
    nothing = " STOP ALL would send it nothing."
    if case == "flash":
        return "flashing", f"{port}: a flash holds this port." + nothing
    if case in ("gate", "doubt") and firmware in NODES:
        return "behind_node", port + RELAY
    if case == "gate":
        return "at_gate", f"{port} waits at its Dead Man's Switch prompt." + nothing
    if not firmware:
        return "firmware_unknown", (f"{port}: the app has no firmware name for this board."
                                    + nothing)
    if firmware in NO_MODULE:
        return "firmware_unknown", (f"{port}: the app does not know the firmware name {name}."
                                    + nothing)
    if firmware in NODES:
        return "behind_node", port + NODE
    if firmware not in LINES:
        return "unsupported", f"{port}: the app has no STOP ALL line for {name}." + nothing
    if case == "doubt":
        return "held", (f"{port}: the app cannot tell whether this board waits at its Dead Man's "
                        "Switch prompt." + nothing)
    count = "3 stop lines" if firmware == "lxveos" else "stop line"
    if case == "owed":
        return "owed", (f"{port}: an earlier STOP ALL still waits for this port. A new press would "
                        "send it nothing more. By the name the board has now, the earlier one "
                        f"would send only the {count} of {name} when the port is free.")
    if case == "sending":
        return "owed", (f"{port}: an earlier STOP ALL is going out to this board now. "
                        "A new press would send it nothing more.")
    return "try", f"{port}: STOP ALL would try the {count} of {name}."


def read_then_press(engine, dm, conn, case, firmware, port=PORT):
    plan = engine.plan(STOP, [port])
    before = dm.owed_stops()
    place = dm.stop_order.admit().place
    with patch.object(dm, "owed_stops", wraps=dm.owed_stops) as read:
        row, = engine.stop_rows(plan)
        read.assert_called_once_with()
    assert dm.stop_order.admit().place == place
    assert dm.owed_stops() == before
    assert not conn.written
    results = engine.dispatch(engine.plan(STOP, [port]), origin=Origin.PERSON)
    kind, words = expected(port, firmware, case)
    earlier = case if case in ("owed", "sending") else "none"
    if kind in ("try", "owed"):
        name = PROTOCOL_DISPLAY_NAMES[firmware]
        words += f" The app remembered {name}; the board has not proved it."
        assert results[0].status == ("sent" if kind == "try" and case != "busy" else "owed")
    elif kind == "held":
        assert results[0].status == "held"
    else:
        assert not results
        if earlier == "owed":
            words += " An earlier STOP ALL still waits for this port."
        if earlier == "sending":
            words += " An earlier STOP ALL is going out to it now."
    assert kind in broadcast.STOP_PLAN_KINDS
    assert (row.port, row.firmware, row.kind, row.earlier) == (port, firmware, kind, earlier)
    assert (row.firmware_chosen, row.firmware_unproven) == (False, True)
    assert row.words == words


@pytest.mark.parametrize("firmware", NAMES)
@pytest.mark.parametrize("case", ["free", "busy", "flash", "gate", "doubt"])
def test_direct_board(monkeypatch, joined_to_the_end, case, firmware):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0)
    dm, conn, engine = connected(monkeypatch, firmware, flashing=case == "flash")
    if case in ("gate", "doubt"):
        conn.board = Gate("unused")
        conn.power_on()
        if case == "doubt":
            dm.gate(PORT).doubt = ("a scan",)
    with dm.hold(PORT, dm.bind(PORT)) if case == "busy" else nullcontext():
        read_then_press(engine, dm, conn, case, firmware)
        if case == "busy":
            assert not conn.written
    lines = LINES.get(firmware, []) if case in ("free", "busy") else []
    assert [line.rstrip("\r\n") for line in conn.written] == lines
    assert not conn.listener_errors


def test_an_old_id_cannot_describe_a_replacement_stop(monkeypatch, joined_to_the_end):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0)
    dm, conn, engine = connected(monkeypatch, "marauder")
    with dm.hold(PORT, dm.bind(PORT)):
        engine.dispatch(engine.plan(STOP), origin=Origin.PERSON)
        plan = engine.plan(STOP)
        assert dm.withdraw_owed_stop(PORT, plan.pending[PORT])
        row, = engine.stop_rows(plan)
        assert (row.kind, row.earlier) == ("changed", "none")
        assert row.words == ("COM7: an earlier STOP ALL for it ended while the plan was read. "
                             "Read the plan again.")
        engine.dispatch(engine.plan(STOP), origin=Origin.PERSON)
        assert engine.stop_rows(plan) == (row,)
        assert not conn.written
    assert conn.written == ["stopscan\n"]


def test_a_pending_stop_precedes_doubt_and_survives_a_skipped_row(
        monkeypatch, joined_to_the_end):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0)
    dm, conn, engine = connected(monkeypatch, "marauder")
    with dm.hold(PORT, dm.bind(PORT)):
        engine.dispatch(engine.plan(STOP), origin=Origin.PERSON)
        conn.board = Gate("unused")
        conn.power_on()
        skipped, = engine.stop_rows(engine.plan(STOP))
        assert (skipped.kind, skipped.earlier) == ("at_gate", "owed")
        assert skipped.words.endswith(" An earlier STOP ALL still waits for this port.")
        dm.gate(PORT).doubt = ("a scan",)
        read_then_press(engine, dm, conn, "owed", "marauder")
    assert not conn.written


def test_only_stops_have_rows_and_a_port_only_appears_once(monkeypatch):
    dm, conn, engine = connected(monkeypatch, "marauder")
    other = engine.plan(BroadcastVerb.FIND_APS)
    assert other.would == {}
    with pytest.raises(ValueError):
        engine.stop_rows(other)
    assert dm.set_firmware(PORT, "marauder", forced=True)
    plan = engine.plan(STOP, ["gone", PORT, PORT, "gone"])
    row, gone = engine.stop_rows(plan)
    assert (gone.kind, gone.firmware, gone.earlier) == ("not_connected", "", "none")
    assert gone.words == "gone has no live connection. STOP ALL would send it nothing."
    assert row.firmware_chosen and row.firmware_unproven
    assert row.words.endswith(" You chose ESP32 Marauder; the board has not proved it.")
    identified(dm, PORT)
    chosen, = engine.stop_rows(engine.plan(STOP))
    assert chosen.firmware_chosen and not chosen.firmware_unproven
    assert chosen.words == ("COM7: STOP ALL would try the stop line of ESP32 Marauder. "
                            "You chose ESP32 Marauder.")
    assert not conn.written


def test_filtered_reads_leave_the_list_and_the_boards_alone(ws):  # noqa: F811
    board = ws.board(PORT)
    other = ws.board("COM8", "bruce")
    ws.start()
    before = ws.client.get(INTENTS).data
    with (patch.object(ws.dm.stop_order, "ask") as ask, patch.object(ws.dm, "hold") as hold,
          patch.object(ws.hub.broadcast, "plan", wraps=ws.hub.broadcast.plan) as plan):
        for _ in range(3):
            response = ws.client.get(PLAN + "&ports=COM8")
            assert response.status_code == 200
            row, = response.get_json()["stop_plan"]
            assert row["words"] == ("COM8: the app has no STOP ALL line for Bruce. "
                                    "STOP ALL would send it nothing.")
        assert plan.call_count == 3
        plan.assert_called_with(STOP, ["COM8"])
        ask.assert_not_called()
        hold.assert_not_called()
    assert not board.wire and not other.wire and not ws.dm.owed_stops()
    assert ws.client.get(INTENTS).data == before
    for query in ("ports=", "ports=COM8,COM8", "ports=absent"):
        invalid = ws.client.get(PLAN + "&" + query)
        assert invalid.status_code == 400
        assert invalid.data == ws.client.get(INTENTS + "?" + query).data


def test_the_view_needs_a_sign_in_and_rejects_other_views(ws):  # noqa: F811
    ws.start()
    assert ws.app.test_client().get(PLAN).status_code == 401
    assert ws.client.get(PLAN).get_json()["stop_plan"] == []
    for url in (INTENTS + "?view=", INTENTS + "?view=other", PLAN + "&view=other"):
        error = ws.client.get(url)
        assert (error.status_code, error.get_json()) == (400, {"error": "view must be stop_plan"})


def test_the_view_needs_the_device_layer(ws):  # noqa: F811
    ws.start(hub=False)
    response = ws.client.get(PLAN)
    assert response.status_code == 503
    assert response.data == ws.client.get(INTENTS).data


@pytest.mark.parametrize("firmware", NAMES)
@pytest.mark.parametrize("case", ["link", "gateway"])
def test_a_link_and_its_gateway(monkeypatch, joined_to_the_end, case, firmware):  # noqa: F811
    dm, conn, engine = connected(monkeypatch, "lxvenode")
    link = attach(dm, conn, firmware)
    lines = LINES.get(firmware, [])
    with patch.object(link, "_send_sealed", wraps=link._send_sealed) as sent:
        if case == "link":
            read_then_press(engine, dm, conn, case, firmware, LINK)
        else:
            dm.get_device(PORT).relayed_firmware = firmware
            plan = engine.plan(STOP)
            rows = engine.stop_rows(plan)
            assert not conn.written
            engine.dispatch(engine.plan(STOP), origin=Origin.PERSON)
            assert [row.port for row in rows] == ([LINK, PORT] if lines else [PORT, LINK])
            gateway = next(row for row in rows if row.port == PORT)
            words = PORT + NODE
            if lines:
                keys = "Ctrl+C Ctrl+C Ctrl+C" if firmware == "flipper" else ", then ".join(lines)
                words += f" To stop that board, type {keys} in COM7's terminal."
            assert (gateway.kind, gateway.words) == ("behind_node", words)
    assert [call.args[0].decode().rstrip("\r\n") for call in sent.call_args_list] == lines
    assert len(conn.written) == len(lines)
    assert all(line.rstrip("\r\n") not in lines for line in conn.written)


@pytest.mark.parametrize("firmware", NAMES)
@pytest.mark.parametrize("case", ["owed", "sending"])
def test_a_stop_under_an_earlier_name(monkeypatch, joined_to_the_end, case, firmware):  # noqa: F811
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0)
    dm, conn, engine = connected(monkeypatch, "marauder")
    observed = []

    def while_sending(stop):
        read_then_press(engine, dm, conn, case, firmware)
        assert not conn.written
        observed.append(stop["state"])
        return engine._send_owed_stop(stop)

    with dm.hold(PORT, dm.bind(PORT)):
        first, = engine.dispatch(engine.plan(STOP), origin=Origin.PERSON)
        assert first.status == "owed"
        assert dm.set_firmware(PORT, firmware)
        if case == "owed":
            read_then_press(engine, dm, conn, case, firmware)
        else:
            dm.set_owed_stop_sender(while_sending)
        assert not conn.written
    stop, = dm.owed_stops()
    if case == "sending":
        assert observed == ["sending"], stop["detail"]
    lines = [] if firmware in NO_TEXT | NODES else LINES.get(firmware, ["stopscan"])
    assert [line.rstrip("\r\n") for line in conn.written] == lines
