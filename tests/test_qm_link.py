"""A link to a scanner node: the port is named by the board's own answer, the link is ready at
its first acknowledgment, and each command is answered with what the board said."""
from __future__ import annotations

import threading
import time
from functools import reduce
from operator import xor
from types import SimpleNamespace

from src.core.device_manager import Origin, SendRefused
from src.core.field.hub import FieldHub
from src.core.qmnode import feed, link, registry
from src.core.qmnode.controls import request_control
from src.core.qmnode.link import BAUD, IDLE_HELLO_S, SILENT_S, UNANSWERED_S, QmLinks
from src.core.serial_handler import PortInUse
from src.protocols.quartermaster_node import NAME, QuartermasterNodeProtocol, command_line

PORT, OTHER = "test-port", "test-port-2"
BOARD, CHILD = "a1b2c3d4e5f6", "0a0b0c0d0e0f"
KEY = "00112233445566778899aabbccddeeff"
NETWORK = "120,AA:BB:CC:DD:EE:FF,-61,6,2437,3,4,4,0002,436f66666565"


def marked(body: str) -> str:
    return f"@{body}*{reduce(xor, body.encode('ascii'), 0):02X}"


def identity(node_id: str = BOARD, state: str = "idle") -> str:
    return marked(f"H,1,{node_id},1.3.0,0.2,8,0,c5-8mb,wifi24+wifi5+ble+espnow,US,4,{state}")


class Connection:
    is_connected = True

    def __init__(self):
        self.listeners = []

    def on_line(self, cb):
        self.listeners.append(cb)

    def remove_line_callback(self, cb):
        self.listeners.remove(cb)


class Board:
    """A node as its port shows it: it numbers its lines, acknowledges what it is sent, and
    answers ``HELLO`` with its identity too."""

    def __init__(self, node_id=BOARD):
        self.node_id, self.seq, self.silent, self.refuses = node_id, 0, False, {}

    def numbered(self, kind: str, rest: str) -> str:
        self.seq += 1
        return marked(f"{kind},{self.seq - 1},{rest}")

    def answer(self, line: str) -> list[str]:
        name, *args = line[1:].partition("*")[0].split(",")
        if self.silent or name == "TO":
            return []
        word = self.refuses.get(name)
        result = f"err,{word}" if word else f"ok,{args[0] if name == 'IDENT' else ''}"
        said = [self.numbered("A", f"{name},{result}")]
        return said + [identity(self.node_id)] if name == "HELLO" else said


class Bench:
    """The device manager, the ingestor and the boards behind them, with no port anywhere."""

    def __init__(self, **ports):
        self.devices = {port: SimpleNamespace(port=port, firmware=firmware, vid="303A",
                                              pid="1001") for port, firmware in ports.items()}
        self.boards = {port: Board() for port in ports}
        self.connections, self.opened, self.released, self.sent = {}, [], [], []
        self.observers, self.gated = [], False
        self.parser = QuartermasterNodeProtocol()

    def get_device(self, port):
        return self.devices.get(port)

    def list_devices(self):
        return list(self.devices.values())

    def get_connection(self, port):
        return self.connections.get(port)

    def open_connection(self, port, baud, owner):
        self.opened.append((port, baud, owner))
        self.connections[port] = Connection()
        return self.connections[port]

    def close_connection(self, port, owner):
        self.released.append((port, owner))
        self.connections.pop(port, None)

    def set_firmware(self, port, firmware):
        self.devices[port].firmware = firmware
        return True

    def send_text(self, port, command, *, origin):
        if self.gated:
            raise SendRefused(f"{port} is at its gate. Nothing was sent.")
        if port not in self.connections:
            raise SendRefused(f"No active connection on {port}")
        self.sent.append((port, command, origin))
        for line in self.boards[port].answer(command):
            self.say(port, line)
        return True

    def add_event_observer(self, cb):
        self.observers.append(cb)

    def remove_event_observer(self, cb):
        self.observers.remove(cb)

    def say(self, port, line):
        """The board on *port* prints *line*: to the port's listeners, and through the node's
        parser once the port is named a node's."""
        from src.core.observe.bridge import OldView
        from src.core.observe.feed import Heard, Link

        for cb in list(self.connections[port].listeners):
            cb(line)
        event = self.parser.parse_line(line) if self.devices[port].firmware == NAME else None
        if event is not None:
            heard = Heard(session=1, seq=1, port=port, firmware=NAME, link=Link.WIRED,
                          at=0.0, wall=0.0)
            view = OldView(event, heard, line)
            for cb in list(self.observers):
                cb(view, port)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def linked(bench, **options):
    hub, audit, clock = FieldHub(), [], Clock()
    seen, events = [], []
    hub.subscribe("observation", seen.append)
    hub.subscribe("status", events.append)
    nodes = registry.NodeRegistry(lambda: {}, lambda patch: None)
    options.setdefault("tick_s", None)
    links = QmLinks(bench, bench, hub, lambda action, **details: audit.append((action, details)),
                    nodes, feed.NodeFeed(hub, None), clock=clock, **options)
    return SimpleNamespace(links=links, nodes=nodes, seen=seen, events=events, audit=audit,
                           clock=clock)


def test_a_port_is_named_by_its_answer_and_ready_at_its_acknowledgment():
    bench = Bench(**{PORT: ""})
    at = linked(bench)
    answer = at.links.open_port(PORT, "scanners")

    assert answer["ok"] and (answer["state"], answer["node_id"]) == ("ready", BOARD)
    assert bench.opened == [(PORT, BAUD, "scanners")]
    assert bench.devices[PORT].firmware == NAME
    assert bench.sent == [(PORT, command_line("HELLO"), Origin.PERSON)] * 2
    connection = bench.connections[PORT]
    assert len(connection.listeners) == 1
    (node,) = at.nodes.snapshot()
    assert (node.id, node.link_state, node.port) == (BOARD, "ready", PORT)
    assert [event["event"] for event in at.events] == ["opened", "ready"]
    assert at.links.open_port(PORT, "scanners")["ok"] and len(bench.opened) == 1
    assert at.links.candidates() == [
        {"port": PORT, "usb": "native", "named": True, "linked": True, "in_use": False}]
    assert at.links.close_port(PORT)["ok"]
    assert not connection.listeners


def test_a_held_port_reports_the_conflict_without_system_details(monkeypatch):
    bench = Bench(**{PORT: ""})

    def refused(port, baud, owner):
        raise PortInUse("private system detail")

    monkeypatch.setattr(bench, "open_connection", refused)
    answer = linked(bench).links.open_port(PORT, "scanners")

    assert answer == {"ok": False, "reason": PortInUse.message}
    assert bench.sent == []


def test_a_port_no_node_answers_on_is_released_and_a_gate_is_sent_nothing():
    bench = Bench(**{PORT: "", OTHER: "marauder"})
    bench.boards[PORT].silent = True
    at = linked(bench, hello_wait_s=0.01)

    answer = at.links.open_port(PORT, "scanners")
    assert not answer["ok"] and "No scanner node answered" in answer["reason"]
    assert bench.released == [(PORT, "scanners")] and bench.devices[PORT].firmware == ""
    assert at.links.links() == []

    assert "another firmware" in at.links.open_port(OTHER, "scanners")["reason"]
    assert len(bench.opened) == 1

    bench.gated, bench.sent = True, []
    answer = at.links.open_port(PORT, "scanners")
    assert not answer["ok"] and "gate" in answer["reason"]
    assert bench.sent == [] and PORT not in bench.connections


def test_sightings_before_the_first_acknowledgment_are_not_passed_on():
    bench = Bench(**{PORT: NAME})
    board = bench.boards[PORT]
    board.silent = True
    at = linked(bench, hello_wait_s=0.01)
    assert at.links.open_port(PORT, "scanners")["state"] == "connecting"

    bench.say(PORT, identity())
    bench.say(PORT, board.numbered("W", NETWORK))
    (link,) = at.links.links()
    assert (link["state"], link["held_back"], at.seen) == ("connecting", 1, [])
    # Its identity came with no acknowledgment, so it is greeted again without waiting.
    at.links.pump()
    assert [origin for _, _, origin in bench.sent] == [Origin.PERSON, Origin.STEP]

    bench.say(PORT, board.numbered("A", "HELLO,ok,"))
    bench.say(PORT, board.numbered("W", NETWORK))
    (sighting,) = at.seen
    assert (sighting.address, sighting.source.id) == ("AA:BB:CC:DD:EE:FF", BOARD)
    assert at.links.links()[0]["state"] == "ready"


def test_lost_lines_are_counted_and_a_restarted_board_is_greeted_again():
    bench = Bench(**{PORT: ""})
    board = bench.boards[PORT]
    at = linked(bench)
    at.links.open_port(PORT, "scanners")

    board.seq += 4
    bench.say(PORT, board.numbered("S", "60000,12,950,31,18,0,4,151000,run"))
    bench.say(PORT, marked("W,bad"))
    (link,) = at.links.links()
    assert (link["seq_lost"], link["damaged"], link["running"]) == (4, 1, True)

    board.seq, bench.sent = 0, []
    bench.say(PORT, board.numbered("L", "boot"))
    (link,) = at.links.links()
    assert (link["restarts"], link["state"], link["running"]) == (1, "connecting", False)
    assert at.events[-1]["event"] == "restarted" and at.events[-1]["node_id"] == BOARD

    at.links.pump()
    assert bench.sent == [(PORT, command_line("HELLO"), Origin.STEP)]
    assert at.links.links()[0]["state"] == "ready"


def test_a_control_reports_what_the_board_answered():
    bench = Bench(**{PORT: ""})
    board = bench.boards[PORT]
    at = linked(bench)
    at.links.open_port(PORT, "scanners")

    done = request_control(at.links, BOARD, "identify", {"seconds": 10}, user="ace",
                           confirmed=False)
    assert done["ok"] and (done["state"], done["detail"]) == ("ok", "10")
    assert bench.sent[-1] == (PORT, "#IDENT,10*7F", Origin.PERSON)
    assert at.audit[-1] == ("qm_node_control", {
        "node": BOARD, "control": "identify", "user": "ace", "result": "ok", "confirmed": False})

    board.refuses["LED"] = "gpio"
    refused = request_control(at.links, BOARD, "light", {"kind": "gpio", "gpio": 6},
                              user="ace", confirmed=False)
    assert not refused["ok"] and (refused["state"], refused["detail"]) == ("err", "gpio")
    assert "pin" in refused["outcome"] and bench.sent[-1][1] == command_line("LED", "gpio", "6")

    written = len(bench.sent)
    for action, args in (("erase", {}), ("identify", {"seconds": 0}), ("light", {"gpio": 3})):
        assert request_control(at.links, BOARD, action, args, user="ace",
                               confirmed=False)["state"] == "unsent"
    assert request_control(at.links, CHILD, "stop", {}, user="ace",
                           confirmed=False)["state"] == "unsent"
    assert len(bench.sent) == written

    bench.say(PORT, identity(state="run"))
    asked = request_control(at.links, BOARD, "restart", {}, user="ace", confirmed=False)
    assert asked["error"] == "confirm_required" and len(bench.sent) == written
    assert request_control(at.links, BOARD, "restart", {}, user="ace", confirmed=True)["ok"]
    assert bench.sent[-1][1] == command_line("REBOOT")


def test_a_quiet_board_is_greeted_and_a_silent_link_is_closed():
    bench = Bench(**{PORT: ""})
    at = linked(bench)
    at.links.open_port(PORT, "scanners")
    bench.sent, bench.boards[PORT].silent = [], True

    at.clock.now += IDLE_HELLO_S - 1
    at.links.pump()
    assert bench.sent == []
    at.clock.now += 1
    at.links.pump()
    assert bench.sent == [(PORT, command_line("HELLO"), Origin.STEP)]

    ticket = at.links.send(BOARD, "IDENT", 5, origin=Origin.PERSON)
    assert ticket.state == "waiting"
    at.clock.now += UNANSWERED_S
    at.links.pump()
    assert (ticket.state, at.links.links()[0]["waiting"]) == ("unanswered", 0)

    late = at.links.send(BOARD, "STOP", origin=Origin.STEP)
    at.clock.now += SILENT_S
    at.links.pump()
    assert at.links.links() == [] and late.state == "unanswered"
    assert bench.released == [(PORT, "scanners")]
    assert at.events[-1]["event"] == "closed" and "35 seconds" in at.events[-1]["reason"]
    assert at.nodes.snapshot() == []
    assert at.links.send(BOARD, "STOP", origin=Origin.PERSON).state == "unsent"


def test_a_second_port_of_the_same_board_is_not_kept():
    bench = Bench(**{PORT: "", OTHER: ""})
    at = linked(bench)
    assert at.links.open_port(PORT, "scanners")["ok"]
    answer = at.links.open_port(OTHER, "scanners")

    assert not answer["ok"] and "same board" in answer["reason"]
    assert [link["port"] for link in at.links.links()] == [PORT]
    assert at.nodes.snapshot()[0].port == PORT


def test_a_board_behind_a_hub_answers_for_itself_and_a_key_is_kept_nowhere():
    bench = Bench(**{PORT: ""})
    board = bench.boards[PORT]
    at = linked(bench)
    heard = []
    at.links.on_record(lambda port, source, record, received: heard.append(record))
    at.links.open_port(PORT, "scanners")
    bench.say(PORT, marked(f"R,{CHILD},@W,2,{NETWORK}"))
    assert at.links.reach(CHILD) == {"port": PORT, "via": BOARD, "state": "ready",
                                     "running": None}
    assert at.seen[-1].source.id == CHILD and at.seen[-1].source.via == BOARD

    ticket = at.links.send(CHILD, "IDENT", "5", origin=Origin.PERSON)
    assert bench.sent[-1][1] == command_line("TO", CHILD, "IDENT", "5")
    bench.say(PORT, board.numbered("A", "TO,ok,"))
    assert (ticket.state, ticket.passed_on) == ("waiting", True)
    bench.say(PORT, marked(f"R,{CHILD},@A,3,IDENT,err,seconds"))
    assert (ticket.state, ticket.detail, ticket.via) == ("err", "seconds", BOARD)
    assert at.links.send(CHILD, "STOP", origin=Origin.PERSON).state == "unsent"

    made = at.links.send(BOARD, "HUB", "6", KEY, origin=Origin.PERSON)
    assert made.wait(0) == "ok" and KEY in bench.sent[-1][1]
    kept = (made.to_json(), vars(made), at.links.links(), at.audit, at.events, heard)
    assert KEY not in repr(kept)

    at.links.close()
    assert at.links.links() == [] and bench.observers == []


def watchers():
    return [thread for thread in threading.enumerate() if thread.name == "qm-links"]


def test_the_watcher_runs_only_while_a_link_is_open():
    bench = Bench(**{PORT: ""})
    at = linked(bench, tick_s=0.01)
    assert not watchers()
    at.links.open_port(PORT, "scanners")
    assert len(watchers()) == 1

    bench.sent = []
    at.clock.now += IDLE_HELLO_S
    deadline = time.monotonic() + 5
    while not bench.sent and time.monotonic() < deadline:
        time.sleep(0.01)
    assert bench.sent[0] == (PORT, command_line("HELLO"), Origin.STEP)

    assert at.links.close_port(PORT) == {"ok": True, "port": PORT}
    while watchers() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not watchers()


def test_building_the_links_makes_no_registry_and_no_thread_until_a_port_is_opened():
    bench, hub, asked = Bench(**{PORT: ""}), FieldHub(), []
    made = {"node_registry": registry.NodeRegistry(lambda: {}, lambda patch: None),
            "node_feed": feed.NodeFeed(hub, None)}
    ctx = SimpleNamespace(device_manager=bench, ingestor=bench, hub=hub, audit=None,
                          service=lambda name: asked.append(name) or made[name])
    links = link.build(ctx)
    assert links.links() == [] and links.candidates() and links.reach(BOARD) is None
    assert asked == [] and bench.observers == [] and not watchers()

    assert links.open_port(PORT, "scanners")["state"] == "ready"
    assert asked == ["node_registry", "node_feed"]
    links.close()
    assert made["node_registry"].snapshot() == []


def test_lines_follow_the_board_and_the_relay_once():
    bench = Bench(**{PORT: NAME})
    at = linked(bench, hello_wait_s=0)
    board = bench.boards[PORT]
    board.silent = True
    at.links.open_port(PORT, "scanners")
    bench.say(PORT, "Booting")
    assert at.nodes.lines(PORT)["text"] == 1
    for line in ("@H,?", "@Z,oops*XX", marked("Z,ok"), marked("H,?"), identity(),
                 marked(f"R,{CHILD}," + identity(CHILD).split("*")[0]),
                 marked(f"R,{CHILD},@Z,no")):
        bench.say(PORT, line)
    stats = {}
    at.nodes.snapshot(stats=stats)
    assert stats[BOARD]["lines"] == dict(text=1, damaged=2, unknown=1, unusable=1, known=1)
    assert stats[CHILD]["lines"] == dict(text=0, damaged=0, unknown=0, unusable=1, known=1)
    assert (stats[BOARD]["bad_lines"], stats[CHILD]["bad_lines"]) == (2, 1)
    assert at.links.links()[0]["damaged"] == 3
    board.silent = False
    for board.node_id in (BOARD, CHILD):
        at.links.close_port(PORT)
        assert at.links.open_port(PORT, "scanners")["ok"]
        assert sum(at.nodes.lines(PORT).values()) == 2


def test_closings_keep_the_last_ten_and_first_reason():
    bench = Bench(**{PORT: ""})
    at = linked(bench, hello_wait_s=0)
    bench.boards[PORT].answer = lambda line: [marked(identity()[1:].split("*")[0].replace("H,1,", "H,2,"))]
    why = f"{PORT} is a scanner node with firmware this app cannot read. Update its firmware."
    assert at.links.open_port(PORT, "scanners")["reason"] == why
    assert at.links.closings()[0]["reason"] == why
    bench.boards[PORT] = Board()
    for _ in range(10):
        assert at.links.open_port(PORT, "scanners")["ok"]
        at.links.close_port(PORT)
    assert [c["reason"] for c in at.links.closings()] == ["Closed here."] * 10
    at.links.open_port(PORT, "scanners")
    close = bench.close_connection
    bench.close_connection = lambda *args: False
    at.clock.now += SILENT_S + 1
    at.links.pump()
    bench.close_connection = close
    at.links.close_port(PORT)
    assert at.links.closings()[-1]["reason"] == f"{PORT} sent nothing for 35 seconds."
