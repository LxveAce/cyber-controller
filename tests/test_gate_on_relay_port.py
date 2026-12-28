"""A node's port can print a far board's line or a line written by a nearby device."""
from __future__ import annotations

import pytest

from src.core import device_manager as dm_module
from src.core import handshake, serial_handler
from src.core.broadcast import BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.deadman_auth import GateWatch, RelayGateMemory
from src.core.device_manager import (
    DeviceManager,
    NotIdentified,
    Origin,
    PortGated,
    PortState,
    SendRefused,
    Stop,
)
from src.core.flash_engine import FlashEngine
from src.core.handshake import NAMES_TWO_TOOK_NEITHER, NODE_KEPT_ITS_NAME, HandshakeResult
from src.models.device import BoardType, Device, Protocol
from src.ui.web import app as webapp
from tests.ports import identified
from tests.support.sim_gate import PROMPT
from tests.test_identify_flipper import WORD, FlipperPort, Quiet, Recorder
from tests.test_port_identity import Board
from tests.test_web_send_gate import HDR
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401


@pytest.fixture
def relay(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9", firmware="lxvenode"))
    dm.open_connection("COM9")
    yield port, dm, hub, bus, hub.pool
    dm.close_connection("COM9")
    hub.close()


def printed(port, *lines):
    port.print("".join(line + "\n" for line in lines))
    assert port.wait_read_out(), "the reader did not finish the printed lines"


def rx(text, seq=1):
    return f"LXNODE/1 rx seq={seq} src=target payload={text.encode().hex()}"


def name_writes(port, line, place):
    rows = ["  user='alice' pass='hunter2'\n", "  user='bob' pass='hunter2'\n"]
    rows.insert(("first", "middle", "last").index(place),
                "  user='\n" + line + "\n' pass='hunter2'\n")
    port.print("".join(rows))
    assert port.wait_read_out(), "the reader did not finish the visitor's rows"


def test_a_forged_success_does_not_lift_a_relay_gate(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT)
    assert dm.gate("COM9") is not None

    printed(port, "BOOTGATE: unlocked", "SM_AUTH_OK", "ordinary output")

    assert dm.gate("COM9") is not None


@pytest.mark.parametrize("place", ["first", "middle", "last"])
@pytest.mark.parametrize("prefix", ["LXNODE", "LXVENODE"])
def test_a_prompt_inside_an_rx_payload_shuts_the_relay_port(relay, place, prefix):
    port, dm, _hub, _bus, _pool = relay
    parts = ["before", "after"]
    parts.insert(("first", "middle", "last").index(place), PROMPT)

    printed(port, prefix + "/1 rx payload=" + "\n".join(parts).encode().hex())

    assert dm.gate("COM9") is not None


@pytest.mark.parametrize("place", ["first", "middle", "last"])
@pytest.mark.parametrize("line", [
    PROMPT,
    "BOOTGATE: unlocked",
    "SM_AUTH_OK",
    "suicide-gate: wrong. attempts left: 1",
    "suicide-gate: `wipe` requires the password",
    "ordinary output",
])
def test_a_visitors_line_cannot_lower_the_guard_on_a_node_port(relay, line, place):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT)

    name_writes(port, line, place)

    gate = dm.gate("COM9")
    assert gate is not None
    assert gate.erase_asked is ("requires the password" in line)
    assert not any(event[0] == "write" for event in port.events)


@pytest.fixture
def page(relay):
    port, dm, hub, bus, pool = relay
    app, _socket = webapp.create_app(dm, FlashEngine(), bus, pool)
    app.config["cc_hub"] = hub
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = "admin"
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    yield port, dm, hub, client
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


@pytest.mark.parametrize("answer", ["BOOTGATE: unlocked",
                                    "suicide-gate: wrong. attempts left: 1",
                                    "ordinary output"])
def test_a_printed_answer_after_the_persons_unlock_is_not_proof(page, monkeypatch, answer):
    port, dm, _hub, client = page
    printed(port, PROMPT)
    original_write = port.write

    def answered(payload):
        written = original_write(payload)
        port.print(answer + "\n")
        return written

    monkeypatch.setattr(port, "write", answered)
    response = client.post("/api/device/gate-unlock",
                           json={"port": "COM9", "password": "hunter2",
                                 "reviewed": dm.gate_standing("COM9")}, headers=HDR)
    body = response.get_json()

    assert response.status_code == 200
    assert body["status"] == "not-sure" and body["unlocked"] is False
    assert body["gate"]["notice"] == answer
    assert body["gate"]["sure"] is False and body["gate"].get("relay") is True
    assert "Nothing was sent" not in body["gate"]["why"]
    assert "cannot be sure" in body["gate"]["why"]
    assert "disconnect the node and connect it again to clear this guard" in body["gate"]["why"]
    assert dm.gate("COM9") is not None
    assert client.post("/api/command", json={"port": "COM9", "command": "status"},
                       headers=HDR).status_code == 409
    assert sum(event[0] == "write" for event in port.events) == 1


def test_a_relay_gate_refuses_every_command_and_names_the_port(page):
    port, dm, _hub, _client = page
    printed(port, PROMPT)

    with pytest.raises(PortGated) as refused:
        dm.send_text("COM9", "status", origin=Origin.AUTOMATIC)

    assert "COM9" in str(refused.value)
    assert "board itself" in str(refused.value)
    assert not any(event[0] == "write" for event in port.events)


def test_an_erase_question_printed_on_a_node_port_blocks_an_unlock(page):
    port, dm, _hub, client = page
    printed(port, PROMPT, "suicide-gate: `wipe` requires the password")

    response = client.post("/api/device/gate-unlock",
                           json={"port": "COM9", "password": "hunter2",
                                 "reviewed": dm.gate_standing("COM9")}, headers=HDR)

    assert response.status_code == 409
    assert dm.gate("COM9").erase_asked is True
    assert "printed" in response.get_json()["error"]
    assert "cannot be sure" in response.get_json()["error"]
    assert not any(event[0] == "write" for event in port.events)


@pytest.mark.parametrize("place", ["first", "middle", "last"])
@pytest.mark.parametrize("line", [
    PROMPT,
    "BOOTGATE: unlocked",
    "SM_AUTH_OK",
    "suicide-gate: wrong. attempts left: 1",
    "suicide-gate: `wipe` requires the password",
    "ordinary output",
])
def test_a_line_from_a_visitor_before_the_port_is_named_a_node_cannot_lift_it_later(
        monkeypatch, line, place):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9", firmware="marauder"))
    try:
        dm.open_connection("COM9")
        name_writes(port, line, place)
        printed(port, PROMPT)
        assert dm.gate("COM9") is not None

        assert dm.set_firmware("COM9", "lxvenode", forced=False)
        assert dm.gate("COM9").relay is True
        name_writes(port, line, place)
        name_writes(port, "BOOTGATE: unlocked", "middle")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_a_port_renamed_plain_while_opening_uses_the_plain_gate_rule(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9", firmware="lxvenode"))

    class ChangedWhileOpening(dm_module.SerialConnection):
        def connect(self):
            dm.set_firmware("COM9", "marauder", forced=True)
            return super().connect()

    monkeypatch.setattr(dm_module, "SerialConnection", ChangedWhileOpening)
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT, "BOOTGATE: unlocked", "ordinary output")

        assert dm.gate("COM9") is None
        assert dm._wires["COM9"].watch.relay is False
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_replacing_a_live_record_with_a_node_keeps_an_earlier_guard(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9", firmware="marauder"))
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT)
        assert dm.gate("COM9") is not None

        dm.add_device(Device(port="COM9", firmware="lxvenode"))
        assert dm.gate("COM9").relay is True
        printed(port, "BOOTGATE: unlocked")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_a_node_record_replaced_while_opening_is_read_on_the_first_line(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9", firmware="marauder"))

    class ChangedWhileOpening(dm_module.SerialConnection):
        def connect(self):
            dm.add_device(Device(port="COM9", firmware="lxvenode"))
            super().connect()
            printed(port, PROMPT, "BOOTGATE: unlocked")

    monkeypatch.setattr(dm_module, "SerialConnection", ChangedWhileOpening)
    try:
        dm.open_connection("COM9")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_a_plain_port_still_lifts_its_guard_on_ordinary_output(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9", firmware="marauder"))
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT, "ordinary output")

        assert dm.gate("COM9") is None
        assert dm._wires["COM9"].watch.relay is False
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_a_lowercase_node_like_line_does_not_lift_a_plain_guard(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9", firmware="marauder"))
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT, "lxnode/1 link tier=lora")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is False
    finally:
        dm.close_connection("COM9")


def test_stop_all_holds_the_node_and_still_reaches_another_board(page, monkeypatch):
    port, dm, hub, _client = page
    other = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: other)
    dm.add_device(Device(port="COM8", firmware="marauder"))
    dm.open_connection("COM8")
    identified(dm, "COM8")
    try:
        printed(port, PROMPT)
        plan = hub.broadcast.plan(BroadcastVerb.STOP_ALL)

        assert [command.port for command in plan.concrete] == ["COM8"]
        assert plan.skipped[0][0] == "COM9"
        assert "may still be transmitting" in plan.skipped[0][2]
        assert "board itself" in plan.skipped[0][2]

        results = hub.broadcast.dispatch(plan, origin=Origin.BROADCAST)
        assert [(result.port, result.status) for result in results] == [("COM8", "sent")]
        assert not any(event[0] == "write" for event in port.events)
        assert any(event[0] == "write" for event in other.events)
    finally:
        dm.close_connection("COM8")


def test_a_new_connection_has_a_new_guard(monkeypatch, relay):
    _port, dm, _hub, _bus, _pool = relay
    printed(_port, PROMPT)
    assert dm.gate("COM9") is not None

    dm.close_connection("COM9", clear_gate=True)
    replacement = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
    dm.open_connection("COM9")

    assert dm.gate("COM9") is None


def test_a_persons_disconnect_keeps_the_live_guard_for_another_owner(relay):
    port, dm, _hub, _bus, _pool = relay
    dm.open_connection("COM9", owner="wardrive_multi")
    dm.open_connection("COM9", owner="web")
    printed(port, PROMPT)
    assert dm.gate("COM9") is not None

    dm.close_connection("COM9", owner="web", clear_gate=True)
    with pytest.raises(PortGated):
        dm.send_text("COM9", "status", origin=Origin.STEP)
    assert dm.gate("COM9") is not None
    assert not any(event[0] == "write" for event in port.events)


def test_a_persons_disconnect_with_another_owner_forgets_the_returned_guard(monkeypatch, relay):
    port, dm, _hub, _bus, _pool = relay
    dm.open_connection("COM9", owner="wardrive_multi")
    dm.open_connection("COM9", owner="web")
    printed(port, PROMPT)

    dm.close_connection("COM9", owner="web", clear_gate=True)
    assert dm.gate("COM9") is not None
    dm.close_connection("COM9", owner="wardrive_multi")
    replacement = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
    dm.open_connection("COM9", owner="web")

    assert dm.gate("COM9") is None


def test_a_persons_disconnect_with_no_other_owner_starts_clear(monkeypatch, relay):
    port, dm, _hub, _bus, _pool = relay
    dm.open_connection("COM9", owner="web")
    printed(port, PROMPT)

    dm.close_connection("COM9", owner="web", clear_gate=True)
    replacement = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
    dm.open_connection("COM9", owner="web")

    assert dm.gate("COM9") is None


@pytest.mark.parametrize("forged", [PROMPT, "suicide-gate: wrong. attempts left: 1"])
def test_a_printed_line_cannot_end_a_node_erase_question(relay, forged):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT, "suicide-gate: `wipe` requires the password")
    assert dm.gate("COM9").erase_asked is True

    printed(port, forged)

    assert dm.gate("COM9").erase_asked is True
    with pytest.raises(SendRefused):
        dm.unlock_gate("COM9", "hunter2", timeout=0.1, settle=0.0)
    assert not any(event[0] == "write" for event in port.events)


def test_an_rx_prompt_before_the_port_is_named_a_node_raises_a_guard(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 rx seq=1 src=target payload=" + PROMPT.encode().hex())
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_an_rx_prompt_raises_a_guard_even_when_record_names_marauder(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9", firmware="marauder"))
    try:
        dm.open_connection("COM9")
        printed(port, rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is False
        printed(port, "ordinary output")
        assert dm.gate("COM9") is None
    finally:
        dm.close_connection("COM9")


def test_persons_forced_marauder_name_is_refused_at_a_node_gate(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 node role=base fw=0.1.0", rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
        assert not dm.set_firmware("COM9", "marauder", forced=True)
        assert dm.get_device("COM9").firmware == ""
        assert not dm.get_device("COM9").firmware_forced
        printed(port, "BOOTGATE: unlocked")
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


NODE_LINE = "LXNODE/1 node role=base fw=0.1.0"


def unlock_printed(port, form):
    """``BOOTGATE: unlocked`` as the board's own line, cut out of a name by its line ends
    first, middle or last, or inside its row with no line end."""
    if form == "printed":
        printed(port, "BOOTGATE: unlocked")
    elif form == "in a row":
        printed(port, "  user='BOOTGATE: unlocked' pass='hunter2'")
    else:
        name_writes(port, "BOOTGATE: unlocked", form)


UNLOCK_FORMS = ["printed", "first", "middle", "last", "in a row"]


@pytest.mark.parametrize("form", ["printed", "first", "middle", "last"])
def test_an_unforced_marauder_name_is_not_taken_at_a_node_gate(monkeypatch, form):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, NODE_LINE, rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True

        assert not dm.set_firmware("COM9", "marauder", forced=False)
        assert dm.get_device("COM9").firmware == ""
        assert not dm.get_device("COM9").firmware_forced
        assert dm.gate("COM9").relay is True
        unlock_printed(port, form)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


def test_identify_answer_claimed_by_two_firmwares_keeps_the_relay_gate(monkeypatch):
    class NearNode(Recorder):
        def answer(self, payload):
            if payload.strip() == b"help":
                self.print("LXNODE/1 txack seq=1 state=delivered\n"
                           "ESP32 Marauder v1.4.0\nscanall\nsniffpmkid\n")

    port = NearNode()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 node role=base fw=0.1.0")
        result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)
        assert dm.get_device("COM9").firmware == ""
        assert dm.get_device("COM9").firmware != "marauder"
        assert result.note == NAMES_TWO_TOOK_NEITHER.format(
            port="COM9", first="ESP32 Marauder", second="lxvenode")
        printed(port, rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
        printed(port, "BOOTGATE: unlocked")
        assert dm.gate("COM9") is not None
    finally:
        dm.close_connection("COM9")


MARAUDER_HELP = "ESP32 Marauder v1.4.0\nscanall\nsniffpmkid\n"
NODE_FORMS = ["printed", "first", "middle", "last"]


class NameAnswers(Recorder):
    """A port where a nearby device's name answers ``help`` with *reply*."""

    def __init__(self, reply: str) -> None:
        super().__init__()
        self.reply = reply

    def answer(self, payload):
        if payload.strip() == b"help":
            self.print(self.reply)


def _node_port(monkeypatch, answer="scanall\n", owner=None, **device):
    port = NameAnswers(answer)
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9", **device))
    dm.open_connection("COM9", owner=owner)
    return port, dm


def node_line_printed(port, form):
    if form == "printed":
        printed(port, NODE_LINE)
    else:
        name_writes(port, NODE_LINE, form)


def identify_names_marauder(dm):
    """Identify can accept the reply on a port with no sign of a node."""
    result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)
    assert result.identified
    assert dm.get_device("COM9").firmware == "marauder"


def what_the_record_holds(dm):
    """What a taken answer would change in the port's record, beside its health."""
    dev = dm.get_device("COM9")
    return dev.firmware, dev.firmware_forced, dev.protocol, dev.fw_banner


def answer_not_taken(dm, result, before):
    """A reply naming another firmware proves the node is alive but cannot change its identity."""
    assert not result.identified
    assert result.firmware == "" and result.banner == ""
    assert result.alive and result.lines
    assert result.note == NODE_KEPT_ITS_NAME.format(port="COM9")
    assert what_the_record_holds(dm) == before
    assert dm.get_device("COM9").health == "alive"
    assert dm._wires["COM9"].proven_at is None


def identify_keeps_the_name(dm):
    before = what_the_record_holds(dm)
    result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)
    answer_not_taken(dm, result, before)
    return result


def _identify_keeps_the_name_and_the_gate_stays_a_relays(monkeypatch, answer, unlock,
                                                          remembered="", node="printed"):
    port, dm = _node_port(monkeypatch, answer, firmware=remembered)
    try:
        if node is not None:
            node_line_printed(port, node)
        before = what_the_record_holds(dm)
        result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)
        writes = port.written()
        printed(port, rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
        unlock_printed(port, unlock)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
        assert port.written() == writes
        # The relay mark alone could keep the gate closed even if Identify accepted the reply.
        answer_not_taken(dm, result, before)
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("node", NODE_FORMS)
@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
def test_three_marauder_lines_do_not_name_a_new_node_and_its_gate_stays_a_relays(
        monkeypatch, unlock, node):
    _identify_keeps_the_name_and_the_gate_stays_a_relays(
        monkeypatch, MARAUDER_HELP, unlock, node=node)


@pytest.mark.parametrize("node", NODE_FORMS)
@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
def test_scanall_does_not_name_a_new_node_and_its_gate_stays_a_relays(monkeypatch, unlock, node):
    _identify_keeps_the_name_and_the_gate_stays_a_relays(
        monkeypatch, "scanall\n", unlock, node=node)


@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
def test_three_marauder_lines_do_not_rename_a_remembered_node_and_its_gate_stays_a_relays(
        monkeypatch, unlock):
    _identify_keeps_the_name_and_the_gate_stays_a_relays(
        monkeypatch, MARAUDER_HELP, unlock, "lxvenode")


@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
def test_scanall_does_not_rename_a_remembered_node_and_its_gate_stays_a_relays(
        monkeypatch, unlock):
    _identify_keeps_the_name_and_the_gate_stays_a_relays(
        monkeypatch, "scanall\n", unlock, "lxvenode")


@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
def test_a_remembered_node_that_printed_no_line_of_its_own_keeps_a_relays_gate(
        monkeypatch, unlock):
    _identify_keeps_the_name_and_the_gate_stays_a_relays(
        monkeypatch, "scanall\n", unlock, "lxvenode", node=None)


def name_answers(form):
    """``scanall`` as the answer to ``help``, written by a name: cut out of it by its line ends
    first, middle or last, or inside its row with no line end."""
    if form == "in a row":
        return "  user='scanall' pass='hunter2'\n"
    rows = ["  user='alice' pass='hunter2'\n", "  user='bob' pass='hunter2'\n"]
    rows.insert(("first", "middle", "last").index(form),
                "  user='\nscanall\n' pass='hunter2'\n")
    return "".join(rows)


@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
@pytest.mark.parametrize("answer", ["first", "middle", "last", "in a row"])
def test_an_answer_a_name_writes_does_not_name_a_new_node(monkeypatch, answer, unlock):
    _identify_keeps_the_name_and_the_gate_stays_a_relays(
        monkeypatch, name_answers(answer), unlock)


def test_the_identify_button_says_why_a_node_kept_its_name(page):
    port, dm, _hub, client = page
    port.answer = lambda payload: port.print(
        "  user='\nscanall\n' pass='hunter2'\n" if payload.strip() == b"help" else "")

    response = client.post("/api/device/identify", json={"port": "COM9"}, headers=HDR)

    body = response.get_json()
    assert response.status_code == 200
    assert body["identified"] is False
    assert body["selected_firmware"] == "lxvenode"
    assert body["note"] == (
        "COM9 showed itself an LxveNode on this connection: it printed a node's own line, or "
        "printed while the app knew it as a node. Identify's answer looked like another "
        "firmware, and the app did not take it as the board's name, because a nearby device "
        "can write such an answer. The board is not identified. If you put other firmware on "
        "this board, choose that firmware for it, then disconnect and connect.")
    assert "scanall" not in body["note"] and "hunter2" not in body["note"]


def test_a_board_that_showed_no_node_is_named_by_identify_as_before(monkeypatch):
    for answer, banner, commands, lines in [
            (MARAUDER_HELP, "ESP32 Marauder v1.4.0", {"scanall", "sniffpmkid"},
             ("ESP32 Marauder v1.4.0", "scanall", "sniffpmkid")),
            ("scanall\n", "scanall", {"scanall"}, ("scanall",))]:
        port, dm = _node_port(monkeypatch, answer)
        try:
            result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)

            assert result == HandshakeResult(
                health="alive", banner=banner, live_commands=frozenset(commands), lines=lines,
                alive=True, identified=True, firmware="marauder", sent=2)
            assert what_the_record_holds(dm) == ("marauder", False, Protocol.MARAUDER, banner)
            assert dm.get_device("COM9").health == "alive"
            assert dm.port_state("COM9") is PortState.IDENTIFIED
            assert port.written() == b"help\nstatus\n"
        finally:
            dm.close_connection("COM9")


@pytest.mark.parametrize("remembered, before", [
    ("", ""), ("", NODE_LINE), ("lxvenode", ""), ("lxvenode", "scanall")])
def test_a_node_answer_names_the_port_a_node_as_before(monkeypatch, remembered, before):
    port, dm = _node_port(monkeypatch, NODE_LINE + "\n", firmware=remembered)
    try:
        if before:
            printed(port, before)
        result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)

        assert result.identified and result.firmware == "lxvenode" and result.note == ""
        assert dm.get_device("COM9").firmware == "lxvenode"
        assert dm.port_state("COM9") is PortState.IDENTIFIED
        assert dm._wires["COM9"].watch.showed_node is True
    finally:
        dm.close_connection("COM9")


def test_an_answer_not_taken_opens_no_send_of_the_apps_own(monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)
        identify_keeps_the_name(dm)

        assert dm.port_state("COM9") is PortState.UNKNOWN
        with pytest.raises(NotIdentified):
            dm.send_text("COM9", "scanall", origin=Origin.AUTOMATIC)
        assert port.written() == b"help\nstatus\n"
    finally:
        dm.close_connection("COM9")


def test_an_answer_not_taken_does_not_change_the_line_end(monkeypatch):
    port, dm = _node_port(monkeypatch, "AT version:1.2.0.0(Jul  1 2016 20:04:45)\n")
    try:
        printed(port, NODE_LINE)
        identify_keeps_the_name(dm)

        assert dm.get_connection("COM9").line_ending == "\n"
    finally:
        dm.close_connection("COM9")


def test_a_flippers_answer_on_a_port_that_showed_a_node_leaves_its_line_low(monkeypatch):
    port = FlipperPort()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    monkeypatch.setattr(handshake, "time", Quiet(port))
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM9", board_type=BoardType.FLIPPER_ZERO))
    conn = dm.open_connection("COM9")
    try:
        printed(port, NODE_LINE)
        before = what_the_record_holds(dm)
        result = dm.identify("COM9", origin=Origin.PERSON, timeout=60, settle=0)

        assert port.answered.is_set()
        assert not result.identified
        assert what_the_record_holds(dm) == before
        assert port.dtr is False
        assert conn.line_ending == "\n"
        assert dm._wires["COM9"].answered_on is None
        assert dm.port_state("COM9") is PortState.UNKNOWN
    finally:
        dm.close_connection("COM9")


def test_a_persons_choice_on_a_port_that_showed_a_node_is_not_proven_by_an_answer(monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)
        assert dm.set_firmware("COM9", "marauder", forced=True)

        identify_keeps_the_name(dm)

        assert what_the_record_holds(dm)[:2] == ("marauder", True)
        assert dm.port_state("COM9") is PortState.UNKNOWN
    finally:
        dm.close_connection("COM9")


def test_a_prompt_split_across_rx_frames_on_a_node_port_after_identify_raises_a_relays_gate(
        monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)
        identify_keeps_the_name(dm)
        printed(port, rx("suicide-gate: en"), rx("ter 'unlock <password>' to continue", 2))

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


def test_a_link_drop_does_not_end_what_the_connection_showed(monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)
        dm._wires["COM9"].watch.link_changed()
        identify_keeps_the_name(dm)
        printed(port, rx(PROMPT), "BOOTGATE: unlocked")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


def test_known_limit_a_node_named_before_it_printed_its_own_line_allows_a_forged_lift(
        monkeypatch):
    """A node that printed no line of its own on this connection, and that the app does not
    remember as one, gives the app no sign that it is a node. A nearby device's name can answer
    Identify as Marauder, and the node's own line read after that is taken for a name Marauder
    printed. The gate that then shows is read as a plain board's, and a forged unlock lifts it."""
    port, dm = _node_port(monkeypatch)
    try:
        identify_names_marauder(dm)
        printed(port, NODE_LINE, rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is False

        printed(port, "BOOTGATE: unlocked")
        assert dm.gate("COM9") is None
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("firmware, before, unlock", [
    ("", "", "BOOTGATE: unlocked"),
    ("", "", "ordinary output"),
    ("", "  user='LXNODE/1 node role=base' pass='hunter2'", "BOOTGATE: unlocked"),
    ("marauder", "", "BOOTGATE: unlocked"),
])
def test_a_board_that_showed_no_node_unlocks_as_before_after_identify(
        monkeypatch, firmware, before, unlock):
    port, dm = _node_port(monkeypatch, firmware=firmware)
    try:
        if before:
            printed(port, before)
        if not firmware:
            identify_names_marauder(dm)
        printed(port, PROMPT)
        assert dm.gate("COM9") is not None
        printed(port, unlock)

        assert dm.gate("COM9") is None
        assert dm._wires["COM9"].watch.relay is False
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("form", NODE_FORMS)
def test_a_node_line_on_a_port_named_marauder_does_not_mark_the_connection(monkeypatch, form):
    port, dm = _node_port(monkeypatch, firmware="marauder")
    try:
        node_line_printed(port, form)
        assert dm.set_firmware("COM9", "lxvenode", forced=False)
        assert dm.set_firmware("COM9", "marauder", forced=False)
        printed(port, PROMPT)
        assert dm.gate("COM9") is not None
        printed(port, "BOOTGATE: unlocked")

        assert dm.gate("COM9") is None
        assert dm._wires["COM9"].watch.relay is False
    finally:
        dm.close_connection("COM9")


def test_the_mark_is_read_and_only_a_line_read_sets_it():
    watch = GateWatch("COM9", relay_now=lambda: None)
    with pytest.raises(AttributeError):
        watch.showed_node = True
    watch.use_record(True)
    watch.use_record(False)
    watch.link_changed()
    watch.restore_relay_gate(RelayGateMemory(False, PROMPT, "", None))
    watch.forget()
    assert watch.showed_node is False

    watch.feed(NODE_LINE)

    assert watch.showed_node is True


def test_what_one_connection_showed_is_not_known_to_the_next():
    first = GateWatch("COM9", relay_now=lambda: None)
    first.feed(NODE_LINE)
    first.use_record(False)
    assert first.relay is True

    second = GateWatch("COM9", relay_now=lambda: None)
    second.use_record(True)
    second.use_record(False)

    assert second.relay is False


def _again(monkeypatch, dm, how, replacement=None):
    if how == "disconnect":
        dm.close_connection("COM9", owner="web", clear_gate=True)
    else:
        dm.close_connection("COM9")
    replacement = replacement or Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
    dm.open_connection("COM9", owner="web" if how == "disconnect" else None)
    return replacement


@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
@pytest.mark.parametrize("how", ["disconnect", "flash"])
def test_a_remembered_node_is_a_node_on_the_next_connection_after_identify(
        monkeypatch, how, unlock):
    port, dm = _node_port(monkeypatch, owner="web" if how == "disconnect" else None,
                          firmware="lxvenode")
    try:
        printed(port, NODE_LINE)
        identify_keeps_the_name(dm)
        replacement = _again(monkeypatch, dm, how)

        assert dm.get_device("COM9").firmware == "lxvenode"
        printed(replacement, PROMPT)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
        unlock_printed(replacement, unlock)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("how", ["disconnect", "flash"])
def test_known_limit_an_unnamed_node_is_read_plain_on_the_next_connection_until_its_own_line(
        monkeypatch, how):
    """Identify left the port unnamed: its answer was not taken, and a node's own line names no
    port. On the next connection the app has no sign that the port is a node until it prints a
    node's own line there, so a gate that shows before that is read as a plain board's."""
    port, dm = _node_port(monkeypatch, owner="web" if how == "disconnect" else None)
    try:
        printed(port, NODE_LINE)
        identify_keeps_the_name(dm)
        replacement = _again(monkeypatch, dm, how)

        assert dm.get_device("COM9").firmware == ""
        printed(replacement, PROMPT)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is False
        printed(replacement, "BOOTGATE: unlocked")
        assert dm.gate("COM9") is None
    finally:
        dm.close_connection("COM9")


def test_another_board_after_an_unplug_is_read_by_its_own_record(monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)
        identify_keeps_the_name(dm)
        dm.remove_device("COM9", gone=True)
        dm.add_device(Device(port="COM9", firmware="marauder", serial_number="other"))
        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
        dm.open_connection("COM9")
        printed(replacement, PROMPT)
        assert dm.gate("COM9") is not None
        printed(replacement, "BOOTGATE: unlocked")

        assert dm.gate("COM9") is None
        assert dm._wires["COM9"].watch.relay is False
    finally:
        dm.close_connection("COM9")


def choose(dm, firmware):
    """A person's firmware choice, as the workspace's choice route makes it."""
    return dm.set_firmware("COM9", firmware, forced=True, require_live=True, require_direct=True)


@pytest.mark.parametrize("unlock", UNLOCK_FORMS)
@pytest.mark.parametrize("node", NODE_FORMS + ["remembered"])
def test_a_persons_choice_names_a_port_that_showed_a_node_and_its_gate_stays_a_relays(
        monkeypatch, node, unlock):
    port, dm = _node_port(monkeypatch, firmware="lxvenode" if node == "remembered" else "")
    try:
        if node == "remembered":
            printed(port, "scanall")
        else:
            node_line_printed(port, node)

        assert choose(dm, "marauder")
        assert what_the_record_holds(dm)[:2] == ("marauder", True)
        printed(port, rx(PROMPT))
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
        unlock_printed(port, unlock)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("how", ["disconnect", "flash"])
def test_a_former_node_given_other_firmware_is_named_by_a_persons_choice_and_a_new_connection(
        monkeypatch, how):
    port, dm = _node_port(monkeypatch, owner="web" if how == "disconnect" else None,
                          firmware="lxvenode")
    try:
        printed(port, "scanall")
        identify_keeps_the_name(dm)
        assert choose(dm, "marauder")
        replacement = _again(monkeypatch, dm, how, NameAnswers("scanall\n"))

        assert what_the_record_holds(dm)[:2] == ("marauder", True)
        result = dm.identify("COM9", origin=Origin.PERSON, settle=0.0)
        assert result.identified and result.firmware == "marauder"
        assert dm.port_state("COM9") is PortState.IDENTIFIED
        printed(replacement, PROMPT)
        assert dm.gate("COM9").relay is False
        printed(replacement, "BOOTGATE: unlocked")
        assert dm.gate("COM9") is None
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("node", NODE_FORMS + ["remembered"])
def test_a_name_no_person_chose_does_not_rename_a_port_that_showed_a_node(monkeypatch, node):
    port, dm = _node_port(monkeypatch, firmware="lxvenode" if node == "remembered" else "")
    try:
        if node == "remembered":
            printed(port, "scanall")
        else:
            node_line_printed(port, node)
        before = what_the_record_holds(dm)
        transition = {}

        for firmware in ("marauder", "flipper", "esp_at", "Ghost ESP"):
            assert not dm.set_firmware("COM9", firmware, forced=False, transition=transition)

        assert what_the_record_holds(dm) == before
        assert transition == {}
        assert dm.get_connection("COM9").line_ending == "\n"
        assert port.dtr is False
        printed(port, rx(PROMPT))
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


def test_a_name_no_person_chose_is_taken_as_before_on_a_port_that_showed_no_node(monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, "scanall", "  user='LXNODE/1 node role=base' pass='hunter2'")

        assert dm.set_firmware("COM9", "marauder", forced=False)

        assert what_the_record_holds(dm)[:2] == ("marauder", False)
    finally:
        dm.close_connection("COM9")


def test_a_name_no_person_chose_that_names_no_other_firmware_is_taken_on_a_node(monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)

        assert dm.set_firmware("COM9", "lxvenode", forced=False)
        assert what_the_record_holds(dm)[:2] == ("lxvenode", False)
        assert dm.set_firmware("COM9", "", forced=False)
        assert what_the_record_holds(dm)[:2] == ("", False)
        assert choose(dm, "marauder")
        assert dm.set_firmware("COM9", "marauder", forced=False)
        assert what_the_record_holds(dm)[:2] == ("marauder", False)
    finally:
        dm.close_connection("COM9")


def test_a_persons_choice_on_a_port_that_showed_a_node_keeps_a_prompt_split_across_frames(
        monkeypatch):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE, rx("suicide-gate: en"))
        assert choose(dm, "marauder")
        printed(port, rx("ter 'unlock <password>' to continue", 2))

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("gateway", [False, True], ids=["on its own", "behind a node"])
def test_a_node_links_own_answer_names_the_board_behind_it(monkeypatch, gateway):
    port, dm = _node_port(monkeypatch)
    try:
        printed(port, NODE_LINE)
        link = Board(port="NODE1", answers={"help": ["scanall"]})
        if gateway:
            link.gateway_port = "COM9"
        link.connect()
        dm.attach_connection(Device(port="NODE1"), link)

        result = dm.identify("NODE1", origin=Origin.PERSON, timeout=0, settle=0)

        assert result.identified and result.firmware == "marauder" and result.note == ""
        assert dm.get_device("NODE1").firmware == "marauder"
        assert dm._wires["COM9"].watch.showed_node is True
    finally:
        dm.close_connection("NODE1")
        dm.close_connection("COM9")


def test_a_node_frame_latches_the_guard_before_identify(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 node role=base fw=0.1.0", PROMPT,
                "BOOTGATE: unlocked")
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_a_named_marauder_does_not_latch_a_node_frame_in_a_name(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9", firmware="marauder"))
    try:
        dm.open_connection("COM9")
        printed(port, "-50 Ch: 6 aa:bb:cc:11:22:33 ESSID:",
                "LXNODE/1 link tier=lora", PROMPT, "ordinary output")

        assert dm.gate("COM9") is None
        assert dm._wires["COM9"].watch.relay is False
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("firmware, relay, held", [
    ("marauder", True, True),
    ("lxvenode", True, True),
])
def test_a_named_record_does_not_undo_a_node_line_seen_on_the_connection(
        monkeypatch, firmware, relay, held):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 node role=base fw=0.1.0", PROMPT)
        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is True

        assert dm.set_firmware("COM9", firmware, forced=False) is (firmware == "lxvenode")
        assert dm.get_device("COM9").firmware == ("lxvenode" if firmware == "lxvenode" else "")
        assert dm._wires["COM9"].watch.relay is relay
        printed(port, "BOOTGATE: unlocked" if relay else "ordinary output")

        assert (dm.gate("COM9") is not None) is held
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("forged", ["SM_AUTH_REQ", "BOOTGATE: denied"])
def test_a_node_unlock_always_uses_the_unlock_word(relay, forged):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT, forged)

    dm.unlock_gate("COM9", "sm_hunter2", timeout=0.1, settle=0.0)

    assert [event for event in port.events if event[0] == "write"] == [
        ("write", b"unlock sm_hunter2\n")]


def test_a_node_hex_echo_of_unlock_is_not_the_boards_answer(relay, monkeypatch):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT)
    original_write = port.write

    def echoed(payload):
        written = original_write(payload)
        port.print(rx(payload.decode().strip()) + "\n")
        return written

    monkeypatch.setattr(port, "write", echoed)
    assert dm.unlock_gate("COM9", "hunter2", timeout=0.1, settle=0.0) is None
    assert port.wait_read_out()
    assert dm.gate("COM9") is not None
    assert dm._wires["COM9"].watch._answer is None


def test_an_unnamed_plain_alias_keeps_its_bare_unlock_after_a_node_looking_line(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        printed(port, "BOOTGATE: enter password", "LXNODE/1 node x",
                "LXNODE/1 link tier=lora")
        assert dm.gate("COM9") is not None
        dm.add_device(Device(port="COM9"))
        dm.unlock_gate("COM9", "sm_hunter2", timeout=0.1, settle=0.0)
        assert port.written() == b"sm_hunter2\n"
    finally:
        dm.close_connection("COM9")


def test_a_long_attempt_count_does_not_hide_the_next_rx_part(relay):
    port, dm, _hub, _bus, _pool = relay
    payload = ("suicide-gate: wrong. attempts left: " + "9" * 5000 + "\n"
               + "suicide-gate: `wipe` requires the password").encode().hex()

    printed(port, "LXNODE/1 rx seq=1 src=target payload=" + payload)

    assert dm.gate("COM9") is not None
    assert dm.gate("COM9").erase_asked is True


def test_a_prompt_split_across_two_rx_frames_raises_a_guard(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, "LXNODE/1 rx seq=1 src=target payload=" + "suicide-gate: en".encode().hex(),
            "LXNODE/1 rx seq=2 src=target payload=" +
            "ter 'unlock <password>' to continue".encode().hex())

    assert dm.gate("COM9") is not None


def test_a_split_prompt_after_an_ordinary_rx_part_still_raises_a_guard(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, rx("ordinary line"), rx("suicide-g", 2),
            rx("ate: enter 'unlock <password>'", 3))
    assert dm.gate("COM9") is not None


def test_known_limit_an_unrelated_rx_part_between_prompt_parts_hides_it(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, rx("suicide-g"), rx("unrelated output", 2),
            rx("ate: enter 'unlock <password>'", 3))
    assert dm.gate("COM9") is None


def test_an_unfinished_rx_part_cannot_hide_the_next_prompt(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, "LXNODE/1 rx seq=1 src=target payload=" + "ordinary output".encode().hex(),
            "LXNODE/1 rx seq=2 src=target payload=" + PROMPT.encode().hex())

    assert dm.gate("COM9") is not None


def test_an_rx_tail_is_bounded_on_a_node_port(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, "LXNODE/1 rx seq=1 src=target payload=" + ("x" * 5000).encode().hex())

    assert len(dm._wires["COM9"].watch._rx_tail) <= 256


def test_a_node_guard_and_erase_question_return_with_the_same_board(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    identity = {"port": "COM9", "firmware": "lxvenode", "vid": "1234",
                "pid": "5678", "serial_number": "same-node"}
    dm.add_device(Device(**identity))
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT, "suicide-gate: `wipe` requires the password")
        assert dm.gate("COM9").erase_asked is True

        dm.remove_device("COM9", gone=True)
        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
        dm.add_device(Device(**identity))
        dm.open_connection("COM9")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").erase_asked is True
        with pytest.raises(SendRefused):
            dm.unlock_gate("COM9", "hunter2", timeout=0.1, settle=0.0)
        assert not any(event[0] == "write" for event in replacement.events)
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_known_limit_guard_memory_does_not_follow_a_node_to_another_port_name(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9", firmware="lxvenode", serial_number="SN1"))
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT)
        assert dm.gate("COM9") is not None
        dm.remove_device("COM9", gone=True)

        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
        dm.add_device(Device(port="COM7", firmware="lxvenode", serial_number="SN1"))
        dm.open_connection("COM7")
        assert dm.gate("COM7") is None
    finally:
        dm.close_connection("COM7")


def test_known_limit_guard_memory_does_not_survive_an_app_restart(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM9", firmware="lxvenode", serial_number="SN1"))
    dm.open_connection("COM9")
    printed(port, PROMPT)
    assert dm.gate("COM9") is not None
    dm.shutdown()

    replacement = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
    restarted = DeviceManager(identify_on_connect=lambda: False)
    try:
        restarted.add_device(Device(port="COM9", firmware="lxvenode", serial_number="SN1"))
        restarted.open_connection("COM9")
        assert restarted.gate("COM9") is None
    finally:
        restarted.shutdown()


@pytest.mark.parametrize("firmware, relay, held", [
    ("", True, True),
    ("marauder", False, False),
    ("lxvenode", True, True),
])
def test_a_returned_guard_follows_the_current_firmware_record(monkeypatch, firmware, relay, held):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    identity = {"port": "COM9", "vid": "1234", "pid": "5678",
                "serial_number": "same-node"}
    dm.add_device(Device(**identity))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 node role=base fw=0.1.0", PROMPT)
        assert dm.gate("COM9") is not None
        dm.remove_device("COM9", gone=True)
        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
        dm.add_device(Device(**identity, firmware=firmware))
        dm.open_connection("COM9")

        assert dm.gate("COM9") is not None
        assert dm.gate("COM9").relay is relay
        printed(replacement, "ordinary output")
        assert (dm.gate("COM9") is not None) is held
    finally:
        dm.close_connection("COM9")


def test_a_named_plain_record_lifts_a_returned_guard_during_open(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    identity = {"port": "COM9", "vid": "1234", "pid": "5678",
                "serial_number": "same-node"}
    dm.add_device(Device(**identity))
    try:
        dm.open_connection("COM9")
        printed(port, "LXNODE/1 node role=base fw=0.1.0", PROMPT)
        assert dm.gate("COM9") is not None
        dm.remove_device("COM9", gone=True)

        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)

        class PrintedDuringOpen(dm_module.SerialConnection):
            def connect(self):
                super().connect()
                printed(replacement, "ordinary output")

        monkeypatch.setattr(dm_module, "SerialConnection", PrintedDuringOpen)
        dm.add_device(Device(**identity, firmware="marauder"))
        dm.open_connection("COM9")

        assert dm.gate("COM9") is None
    finally:
        dm.close_connection("COM9")


@pytest.mark.parametrize("node_frame", [False, True])
def test_stop_all_does_not_reach_a_port_with_no_firmware_named(monkeypatch, node_frame):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    dm.add_device(Device(port="COM9"))
    try:
        dm.open_connection("COM9")
        if node_frame:
            printed(port, "LXNODE/1 node role=base fw=0.1.0", PROMPT)
        plan = hub.broadcast.plan(BroadcastVerb.STOP_ALL)

        assert plan.concrete == []
        assert plan.skipped[0][0] == "COM9"
        assert not any(event[0] == "write" for event in port.events)
    finally:
        dm.close_connection("COM9")
        hub.close()


def test_a_node_guard_survives_an_unasked_connection_close(monkeypatch, relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT)
    dm.close_connection("COM9")
    replacement = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)

    dm.open_connection("COM9")

    assert dm.gate("COM9") is not None
    assert dm.gate("COM9").relay is True


def test_a_node_guard_survives_a_stale_connection_reopen(monkeypatch, relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT)
    dm.get_connection("COM9").disconnect()
    replacement = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)

    dm.open_connection("COM9")

    assert dm.gate("COM9") is not None
    assert dm.gate("COM9").relay is True


def test_a_different_board_does_not_inherit_a_node_guard(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    first = Device(port="COM9", firmware="lxvenode", vid="1234", pid="5678",
                   serial_number="first")
    dm.add_device(first)
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT)
        dm.remove_device("COM9", gone=True)
        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
        dm.add_device(Device(port="COM9", firmware="lxvenode", vid="1234", pid="5678",
                             serial_number="second"))
        dm.open_connection("COM9")

        assert dm.gate("COM9") is None
    finally:
        dm.close_connection("COM9")


def test_a_node_without_usb_serial_keeps_a_guard_when_its_port_returns(monkeypatch):
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    identity = {"port": "COM9", "firmware": "lxvenode", "vid": "1234", "pid": "5678"}
    dm.add_device(Device(**identity))
    try:
        dm.open_connection("COM9")
        printed(port, PROMPT)
        dm.remove_device("COM9", gone=True)
        replacement = Recorder()
        monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: replacement)
        dm.add_device(Device(**identity))
        dm.open_connection("COM9")

        assert dm.gate("COM9") is not None
    finally:
        dm.close_connection("COM9")


def test_an_unguarded_node_port_does_not_claim_the_far_gate_is_open(relay):
    _port, dm, _hub, _bus, _pool = relay

    with pytest.raises(SendRefused) as refusal:
        dm.unlock_gate("COM9", "hunter2", timeout=0.1, settle=0.0)

    assert "cannot tell" in str(refusal.value)
    assert "board behind" in str(refusal.value)


def test_node_unlock_words_name_the_old_gate_limit(page):
    port, _dm, _hub, client = page
    printed(port, PROMPT)

    body = client.get("/api/safety-state").get_json()
    why = body["gates"][0]["why"]

    assert "older gate" in why
    assert "unlock it at the board" in why


def test_node_guard_words_limit_memory_to_this_app_run_and_port(page):
    port, dm, hub, client = page
    printed(port, PROMPT)

    why = client.get("/api/safety-state").get_json()["gates"][0]["why"]
    stop = hub.broadcast.plan(BroadcastVerb.STOP_ALL).skipped[0][2]
    for words in (why, stop):
        assert "same port" in words
        assert "app runs" in words
        assert "restart" in words
    assert dm.gate("COM9") is not None


def test_broadcast_says_a_node_port_printed_a_gate_line(page):
    port, _dm, _hub, client = page
    printed(port, PROMPT)

    response = client.post("/api/broadcast", json={"ports": ["COM9"], "command": "status"},
                           headers=HDR)

    assert response.status_code == 409
    assert "printed" in response.get_json()["error"]
    assert "cannot be sure" in response.get_json()["error"]


def test_a_stop_held_at_send_time_warns_that_the_far_board_may_transmit(relay):
    port, dm, _hub, _bus, _pool = relay
    printed(port, PROMPT)

    with pytest.raises(PortGated) as refusal:
        dm.send_text("COM9", "stop", origin=Origin.BROADCAST, stop=Stop())

    assert "may still be transmitting" in str(refusal.value)
    assert "board itself" in str(refusal.value)
    assert not any(event[0] == "write" for event in port.events)
