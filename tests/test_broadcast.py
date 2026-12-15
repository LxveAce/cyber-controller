"""One intent to every connected board, each in its own commands: what is planned, what each board
is sent and what the account says. Boards are stand-ins on ports of the real device manager."""
from __future__ import annotations

import dataclasses
import threading
import types

import pytest

from src.core import action_resolver, broadcast, safety
from src.core.action_resolver import ActionResolver, execute_action
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import GATE_SETTLE_SECONDS, PortGated, SendRefused, presses_in
from src.protocols import PROTOCOLS, get_protocol_module
from tests.ports import PERSON
from tests.support.sim_gate import PROMPT, Gate
from tests.test_target_action_run import Bench, Board, GateBoard, flush_failed, not_written

#: Every firmware whose broadcast row has a STOP ALL, and that row.
STOPS = {name: module.BROADCAST_CAPABILITIES[BroadcastVerb.STOP_ALL]
         for name in PROTOCOLS
         if (module := get_protocol_module(name)) is not None
         and BroadcastVerb.STOP_ALL in getattr(module, "BROADCAST_CAPABILITIES", {})}


class _Bus:
    def __init__(self):
        self.events = []

    def publish(self, topic, payload):
        self.events.append((topic, payload))


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def plugged(bench, *boards: tuple[str, str]) -> dict[str, Board]:
    """Connect a board running each (port, firmware) and give each one by its port."""
    return {port: bench.plug(port, firmware) for port, firmware in boards}


def rows(monkeypatch, table: dict) -> None:
    """Every firmware answers with *table* as its broadcast row."""
    module = types.SimpleNamespace(BROADCAST_CAPABILITIES=table)
    monkeypatch.setattr("src.protocols.get_protocol_module", lambda name: module)


def test_plan_find_aps_translates_and_skips_unsupported(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "bw16"), ("COM3", "ghost-esp"),
            ("COM4", "flipper"))
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS)
    assert {c.port: c.command for c in plan.concrete} == {
        "COM1": "scanall", "COM2": "AT+SCAN", "COM3": "scanap"}  # marauder scan = scanall on v1.12.3
    assert plan.skipped == [("COM4", "flipper", "unsupported by this firmware")]


def test_plan_deauth_all_is_lab_only(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "bw16"))
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL)
    assert plan.worst_danger == "lab-only"
    assert all(c.danger for c in plan.concrete)


def test_dispatch_unconfirmed_dangerous_sends_nothing(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.DEAUTH_ALL)
    res = eng.dispatch(plan, confirmed=False, origin=PERSON)
    assert len(res) == 1 and res[0].status == "needs-confirm"
    assert (res[0].written, res[0].of) == (0, 0)
    assert board.wire == []


@pytest.mark.parametrize("said", ["false", "no", 1])
def test_only_a_literal_true_confirms_a_dangerous_broadcast(bench, said):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())

    res = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=said, origin=PERSON)

    assert [(r.status, r.detail) for r in res] == [("needs-confirm", "lab-only")]
    assert board.wire == []


def test_dispatch_sends_pre_then_command_in_order(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)
    assert board.wire == ["select -a all", "attack -t deauth"]


def test_dispatch_isolates_failed_device(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    boards["COM1"].fails(1, not_written("scanall"))
    eng = BroadcastEngine(bench.dm, _Bus())
    sent = eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)
    res = {r.port: r.status for r in sent}
    assert res["COM1"] == "failed" and res["COM2"] == "sent"
    assert boards["COM2"].wire == ["scanap"]


def test_stop_all_is_safe_and_dispatches_without_confirm(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "bw16"))
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.STOP_ALL)
    assert plan.worst_danger == ""
    res = {r.port: r.command for r in eng.dispatch(plan, confirmed=False, origin=PERSON)}
    assert res == {"COM1": "stopscan", "COM2": "AT+STOP"}


def test_unknown_firmware_is_skipped(bench):
    bench.plug("COM1", "totally-unknown-fw")
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS)
    assert plan.concrete == []
    assert plan.skipped and plan.skipped[0][2] == "firmware unknown"


def test_available_verbs_counts_supporting_devices(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "bw16"))
    av = BroadcastEngine(bench.dm, _Bus()).available_verbs()
    assert av[BroadcastVerb.FIND_APS] == 2
    assert av[BroadcastVerb.SUBGHZ_SCAN] == 0


def test_dispatch_emits_bus_trail(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)
    eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)
    topics = [t for t, _ in bus.events]
    assert "broadcast.started" in topics and "broadcast.completed" in topics
    assert topics.count("action.executed") == 2


def test_ghostesp_stop_all_uses_universal_stop(bench):
    # A scan-only stop leaves other activity running, so STOP ALL needs the universal stop.
    bench.plug("COM1", "ghost-esp")
    eng = BroadcastEngine(bench.dm, _Bus())
    sent = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), confirmed=False, origin=PERSON)
    res = {r.port: r.command for r in sent}
    assert res == {"COM1": "stop"}


def test_dispatch_stamps_flipper_cr_terminator(bench):
    # Flipper ignores lines with the wrong terminator.
    board = bench.plug("COM1", "flipper")
    eng = BroadcastEngine(bench.dm, _Bus())
    eng.dispatch(eng.plan(BroadcastVerb.SUBGHZ_SCAN), confirmed=True, origin=PERSON)
    assert board.line_ending == "\r" and board.wire == ["subghz rx"]


def test_plan_for_port_single_device(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "flipper"))
    eng = BroadcastEngine(bench.dm, _Bus())
    p = eng.plan_for_port("COM1", BroadcastVerb.FIND_APS)
    assert len(p.concrete) == 1 and p.concrete[0].port == "COM1"
    assert p.skipped == []
    p2 = eng.plan_for_port("COM2", BroadcastVerb.FIND_APS)  # flipper: no wifi AP scan
    assert p2.concrete == []
    assert p2.skipped == [("COM2", "flipper", "unsupported by this firmware")]
    assert eng.plan_for_port("NOPE", BroadcastVerb.FIND_APS).concrete == []


def test_supported_and_available_verbs_for(bench):
    bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    sv = eng.supported_verbs("marauder")
    assert BroadcastVerb.FIND_APS in sv
    assert BroadcastVerb.SUBGHZ_SCAN not in sv  # marauder has no sub-GHz radio
    av = eng.available_verbs_for("COM1")
    assert av[BroadcastVerb.FIND_APS] == 1
    assert av[BroadcastVerb.SUBGHZ_SCAN] == 0
    assert eng.supported_verbs("") == []


def test_a_row_whose_pre_command_is_dangerous_plans_dangerous(bench, monkeypatch):
    bench.plug("COM1", "marauder")
    rows(monkeypatch, {BroadcastVerb.FIND_APS: (("attack -t deauth",), "scanall")})

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS)

    assert [c.danger for c in plan.concrete] == ["lab-only"]
    assert plan.worst_danger == "lab-only"
    assert [c.lines for c in plan.concrete] == [("attack -t deauth", "scanall")]


def test_each_line_is_read_by_the_board_s_own_firmware(bench, monkeypatch):
    # BlueStress's START is illegal by its own catalog. No word of it says so.
    bench.plug("COM1", "bluestress")
    rows(monkeypatch, {BroadcastVerb.FIND_APS: (("START",), "scanall")})

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS)

    assert [c.danger for c in plan.concrete] == ["illegal-tx"]


def test_an_attack_plans_at_least_lab_only_whatever_its_lines_read(bench, monkeypatch):
    bench.plug("COM1", "marauder")
    rows(monkeypatch, {BroadcastVerb.DEAUTH_ALL: ((), "scanall")})

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL)

    assert [c.danger for c in plan.concrete] == ["lab-only"]


def test_a_scan_whose_lines_read_safe_plans_safe(bench):
    bench.plug("COM1", "marauder")

    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS)

    assert [c.danger for c in plan.concrete] == [""]


def test_a_raw_command_is_judged_with_its_pre_commands(bench):
    bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())

    dangerous = eng.plan_raw("COM1", "scanall", pre_commands=("attack -t deauth",))
    illegal = eng.plan_raw("COM1", "scanall", pre_commands=("jam",))

    assert [c.danger for c in dangerous.concrete] == ["lab-only"]
    assert [c.danger for c in illegal.concrete] == ["illegal-tx"]


def test_every_firmware_s_stop_lines_read_safe_on_their_own():
    assert {"marauder", "ghost-esp", "bw16", "lxveos"} <= set(STOPS)
    for firmware, (pre, command) in STOPS.items():
        for line in (*pre, command):
            assert safety.command_danger(line, firmware) == "", (firmware, line)


@pytest.mark.parametrize("firmware", sorted(STOPS))
def test_stop_all_asks_nothing_of_any_firmware_and_is_sent(bench, firmware):
    board = bench.plug("COM1", firmware)
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [c.danger for c in plan.concrete] == [""] and plan.worst_danger == ""
    assert [r.status for r in results] == ["sent"]
    # A line of presses goes as its bytes, in one write.
    assert board.wire == [line.encode() if presses_in(line) else line
                          for line in plan.concrete[0].lines]


def test_a_stop_whose_line_reads_dangerous_still_asks_nothing(bench, monkeypatch):
    board = bench.plug("COM1", "marauder")
    rows(monkeypatch, {BroadcastVerb.STOP_ALL: (("attack -t deauth",), "jam")})
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [c.danger for c in plan.concrete] == [""] and plan.worst_danger == ""
    assert [r.status for r in results] == ["sent"]
    assert board.wire == ["attack -t deauth", "jam"]


def test_a_plan_for_named_ports_plans_only_those(bench):
    boards = plugged(bench, ("COM3", "marauder"), ("COM4", "ghost-esp"), ("COM5", "bw16"))
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.FIND_APS, ports=["COM4"])
    eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(c.port, c.command) for c in plan.concrete] == [("COM4", "scanap")]
    assert plan.skipped == []
    assert boards["COM4"].wire == ["scanap"]
    assert boards["COM3"].wire == [] and boards["COM5"].wire == []


def test_a_named_port_that_is_not_connected_is_skipped_in_words(bench):
    bench.plug("COM3", "marauder")
    gone = bench.plug("COM4", "ghost-esp")
    bench.dm.close_connection("COM4")

    plan = BroadcastEngine(bench.dm, _Bus()).plan(
        BroadcastVerb.FIND_APS, ports=["COM3", "COM4", "COM9"])

    assert [c.port for c in plan.concrete] == ["COM3"]
    assert plan.skipped == [("COM4", "ghost-esp", "not connected"),
                            ("COM9", "(unknown)", "not connected")]
    assert gone.wire == []


def test_a_single_port_name_given_for_the_ports_is_refused(bench):
    bench.plug("COM4", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())

    # Read as letters, "COM40" would take in COM4 and leave out C, O, M, 4 and 0.
    with pytest.raises(TypeError):
        eng.plan(BroadcastVerb.FIND_APS, ports="COM40")


def test_a_port_named_twice_is_planned_or_left_out_once(bench):
    bench.plug("COM4", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.FIND_APS, ports=["COM4", "COM9", "COM4", "COM9"])

    assert [c.port for c in plan.concrete] == ["COM4"]
    assert plan.skipped == [("COM9", "(unknown)", "not connected")]


def test_a_plan_for_no_port_named_is_for_every_connected_board(bench):
    plugged(bench, ("COM3", "marauder"), ("COM4", "ghost-esp"))
    eng = BroadcastEngine(bench.dm, _Bus())

    assert [c.port for c in eng.plan(BroadcastVerb.FIND_APS).concrete] == ["COM3", "COM4"]
    assert eng.plan(BroadcastVerb.FIND_APS, ports=[]).concrete == []


@pytest.mark.parametrize("verb", [BroadcastVerb.FIND_APS, BroadcastVerb.STOP_ALL])
def test_a_flashing_a_gated_and_an_unlinked_board_are_skipped_and_get_nothing(bench, verb):
    boards = plugged(bench, ("COM3", "marauder"), ("COM4", "marauder"), ("COM5", "marauder"),
                     ("COM6", "marauder"))
    boards["COM4"].prints(PROMPT)
    boards["COM5"].disconnect()
    asked: list[str] = []

    def busy(port: str) -> bool:
        asked.append(port)
        return port == "COM3"

    eng = BroadcastEngine(bench.dm, _Bus(), busy=busy)
    plan = eng.plan(verb)
    eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [c.port for c in plan.concrete] == ["COM6"]
    warning = (". STOP ALL sent this board nothing. The board may still be transmitting."
               if verb is BroadcastVerb.STOP_ALL else "")
    assert plan.skipped == [
        ("COM3", "marauder", "busy with a flash" + warning),
        ("COM4", "marauder", "waiting at its Dead Man's Switch prompt" + warning),
        ("COM5", "marauder", "no live connection" + warning),
    ]
    assert asked == ["COM3", "COM4", "COM5", "COM6"]
    assert boards["COM3"].wire == boards["COM4"].wire == boards["COM5"].wire == []
    assert boards["COM6"].wire == list(plan.concrete[0].lines)


def test_a_board_at_its_gate_is_left_out_before_anything_is_sent(bench):
    boards = plugged(bench, ("COM3", "marauder"), ("COM4", "marauder"))
    boards["COM3"].prints(PROMPT)
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.FIND_APS)
    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert plan.skipped == [("COM3", "marauder", "waiting at its Dead Man's Switch prompt")]
    assert [(r.port, r.status) for r in results] == [("COM4", "sent")]
    assert boards["COM3"].wire == [] and boards["COM4"].wire == ["scanall"]


def test_a_board_is_skipped_for_a_flash_before_its_gate_or_its_firmware(bench):
    boards = plugged(bench, ("COM3", "marauder"), ("COM4", "flipper"), ("COM5", "flipper"))
    boards["COM3"].prints(PROMPT)
    boards["COM4"].prints(PROMPT)
    boards["COM5"].disconnect()

    plan = BroadcastEngine(bench.dm, _Bus(), busy=lambda port: port == "COM3").plan(
        BroadcastVerb.FIND_APS)

    # Each says the first thing that keeps it out, and the flipper does not run this verb.
    assert plan.skipped == [
        ("COM3", "marauder", "busy with a flash"),
        ("COM4", "flipper", "waiting at its Dead Man's Switch prompt"),
        ("COM5", "flipper", "no live connection"),
    ]


def test_a_board_with_no_firmware_is_named_when_it_is_skipped_for_its_port(bench):
    bench.plug("COM3", "")

    plan = BroadcastEngine(bench.dm, _Bus(), busy=lambda port: True).plan(BroadcastVerb.FIND_APS)

    assert plan.skipped == [("COM3", "(unknown)", "busy with a flash")]


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """How long each wait for a gate to show asked for. Nothing shows, and no time passes."""
    asked: list[float] = []

    def wait_for_prompt(watch, timeout: float) -> bool:
        asked.append(timeout)
        return False

    monkeypatch.setattr(GateWatch, "wait_for_prompt", wait_for_prompt)
    return asked


def test_a_board_replaced_after_its_pre_command_does_not_get_the_command(bench):
    board = bench.plug("COM1", "marauder")
    replacement = bench.swap_after_first_line(board)
    eng = BroadcastEngine(bench.dm, _Bus())

    results = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)

    assert replacement.wire == []
    assert board.wire == ["select -a all"]
    assert [(r.status, r.written, r.of) for r in results] == [("failed", 1, 2)]
    assert results[0].detail == (
        "1 of 2 commands went to COM1. The next was not sent: COM1 is not the connection this "
        "was started on. The rest were not sent.")


def test_a_board_replaced_before_its_run_began_gets_nothing(bench, monkeypatch):
    board = bench.plug("COM1", "marauder")
    replacement = Board("COM1")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.FIND_APS)

    class StartsLate(threading.Thread):
        def start(self) -> None:
            # Another board is plugged in on the port before the run's thread starts.
            bench.replace(board, replacement)
            super().start()

    monkeypatch.setattr(threading, "Thread", StartsLate)
    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert replacement.wire == [] and board.wire == []
    assert [(r.status, r.written, r.of) for r in results] == [("failed", 0, 1)]
    assert results[0].detail == (
        "COM1 is not the connection this was planned on. Nothing was sent.")


def test_a_board_whose_link_went_after_the_plan_fails_and_gets_nothing(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.DEAUTH_ALL)
    board.disconnect()

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.status, r.detail, r.written, r.of) for r in results] == [
        ("failed", "COM1 is not the connection this was planned on. Nothing was sent.", 0, 2)]
    assert board.wire == []


class Relinking(Board):
    """A board whose serial link drops and comes back on the same connection, as a cable that
    browned out does."""

    def on_state_change(self, cb) -> None:
        self.changed = cb

    def drops_and_returns(self) -> None:
        self.is_connected = False
        self.changed("disconnected")
        self.is_connected = True
        self.changed("connected")


def test_a_board_swapped_between_the_plan_and_the_send_gets_nothing(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.DEAUTH_ALL)
    # While the question is open, the board is unplugged and another is plugged in its port.
    replacement = Board("COM1")
    bench.replace(board, replacement)

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.port, r.status, r.detail, r.written, r.of) for r in results] == [
        ("COM1", "failed", "COM1 is not the connection this was planned on. Nothing was sent.",
         0, 2)]
    assert replacement.wire == [] and board.wire == []


def test_a_board_whose_link_dropped_and_came_back_since_the_plan_gets_nothing(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    relinked = bench.plug("COM3", "marauder", board=Relinking("COM3"))
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.FIND_APS)
    relinked.drops_and_returns()

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.port, r.status, r.detail) for r in results] == [
        ("COM1", "sent", ""), ("COM2", "sent", ""),
        ("COM3", "failed", "COM3 is not the connection this was planned on. Nothing was sent.")]
    assert relinked.wire == []
    assert boards["COM1"].wire == ["scanall"] and boards["COM2"].wire == ["scanap"]


def test_a_raw_command_is_sent_only_on_the_connection_it_was_planned_on(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan_raw("COM1", "scanall")
    replacement = Board("COM1")
    bench.replace(board, replacement)

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.status, r.detail) for r in results] == [
        ("failed", "COM1 is not the connection this was planned on. Nothing was sent.")]
    assert replacement.wire == [] and board.wire == []


def test_a_raw_command_planned_with_no_live_connection_fails_and_gets_nothing(bench):
    board = bench.plug("COM1", "marauder")
    bench.dm.close_connection("COM1")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan_raw("COM1", "scanall", pre_commands=("stopscan",))
    # The board comes back before the send: it is still not what the command was planned on.
    bench.plug("COM1", "marauder", board=board)

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.status, r.detail, r.written, r.of) for r in results] == [
        ("failed", "no live connection", 0, 2)]
    assert board.wire == []


def test_a_gate_that_shows_after_the_plan_stops_that_board_in_its_words(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.DEAUTH_ALL)
    boards["COM1"].prints(PROMPT)

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.port, r.status, r.written, r.of) for r in results] == [
        ("COM1", "failed", 0, 2), ("COM2", "sent", 2, 2)]
    assert results[0].detail == str(PortGated("COM1"))
    assert boards["COM1"].wire == []


def test_a_write_the_board_may_have_taken_is_not_known(bench):
    board = bench.plug("COM1", "marauder")
    board.fails(2, flush_failed("attack -t deauth"))
    eng = BroadcastEngine(bench.dm, _Bus())

    results = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)

    assert [(r.status, r.written, r.of) for r in results] == [("unknown", 1, 2)]
    assert results[0].detail == (
        "The app cannot tell whether command 2 of 2 reached COM1: Serial write did not complete "
        "(serial_flush_error). Nothing after it was sent.")


def test_a_board_whose_wait_between_lines_fails_says_so_with_the_lines_that_went(
        bench, monkeypatch):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "bw16"))

    def wait_for_answer(_bound) -> None:
        raise RuntimeError("x")

    monkeypatch.setattr(bench.dm, "wait_for_answer", wait_for_answer)
    eng = BroadcastEngine(bench.dm, _Bus())

    results = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)

    assert [(r.port, r.status, r.written, r.of) for r in results] == [
        ("COM1", "unknown", 1, 2), ("COM2", "sent", 1, 1)]
    assert results[0].detail == (
        "The app cannot tell whether command 2 of 2 reached COM1: x. Nothing after it was sent.")
    assert boards["COM1"].wire == ["select -a all"]
    assert boards["COM2"].wire == ["AT+DEAUTHIDX=ALL"]


def test_a_board_whose_part_fails_in_the_app_while_sending_is_not_known_at_once(
        bench, monkeypatch):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    real = action_resolver.send_held

    def send_held(dm, port, *args, **kwargs):
        if port == "COM1":
            raise LookupError("the app went wrong.")
        return real(dm, port, *args, **kwargs)

    monkeypatch.setattr(action_resolver, "send_held", send_held)
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)

    results = eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)

    assert [(r.port, r.status, r.detail, r.written, r.of) for r in results] == [
        ("COM1", "unknown", "The app failed while sending to COM1: the app went wrong. It cannot "
                            "tell which commands reached the board.", 0, 1),
        ("COM2", "sent", "", 1, 1)]
    assert completed(bus)[0]["unknown"] == 1
    assert boards["COM2"].wire == ["scanap"]


def test_a_board_whose_part_fails_in_the_app_before_sending_failed_and_got_nothing(
        bench, monkeypatch):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.FIND_APS)
    real = bench.dm.bind

    def bind(port):
        if port == "COM1":
            raise LookupError("the app went wrong.")
        return real(port)

    monkeypatch.setattr(bench.dm, "bind", bind)

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)

    assert [(r.port, r.status, r.detail, r.written, r.of) for r in results] == [
        ("COM1", "failed", "The app failed before sending to COM1: the app went wrong. Nothing "
                           "was sent.", 0, 1),
        ("COM2", "sent", "", 1, 1)]
    assert boards["COM1"].wire == [] and boards["COM2"].wire == ["scanap"]


def test_a_broadcast_to_a_port_another_run_holds_skips_that_board(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)
    second: list = []

    def heard(_port: str, command: str) -> None:
        if command == "select -a all" and not second:
            second.append(eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True,
                                       origin=PERSON))

    bench.dm.on_command_sent(heard)

    first = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL, ports=["COM1"]), confirmed=True,
                         origin=PERSON)

    assert [(r.status, r.written) for r in first] == [("sent", 2)]
    assert [(r.port, r.status, r.detail, r.written) for r in second[0]] == [
        ("COM1", "skipped", "running another action", 0), ("COM2", "sent", "", 1)]
    # The second broadcast gave its account first, while the first one held COM1.
    assert completed(bus)[0] == {"verb": "find_aps", "label": "Find APs",
                                 "sent": 1, "held": 0, "failed": 0, "unknown": 0, "skipped": 1}
    # Nothing came between the select and its attack.
    assert boards["COM1"].wire == ["select -a all", "attack -t deauth"]
    assert boards["COM2"].wire == ["scanap"]


@pytest.fixture
def joined_to_the_end(monkeypatch) -> None:
    """A broadcast's wait for a board lasts until the board's thread has ended, whatever its
    limit: what the thread decided is in the account, and no clock decides it."""

    class ToTheEnd(threading.Thread):
        def join(self, timeout=None) -> None:
            super().join()

    monkeypatch.setattr(threading, "Thread", ToTheEnd)


class Released(threading.Condition):
    """Record port wait limits and release notifications. Signal when a waiter arrives
    and bound the wait.
    """

    def __init__(self, lock) -> None:
        super().__init__(lock)
        self.asked: list = []
        self.waiting = threading.Event()
        self.told = 0

    def wait(self, timeout=None):
        self.asked.append(timeout)
        if timeout is None:
            raise AssertionError("a run waited for a held port without end")
        self.waiting.set()
        return super().wait(timeout)

    def notify_all(self) -> None:
        self.told += 1
        super().notify_all()


@pytest.fixture
def released(bench) -> Released:
    bench.dm._released = watched = Released(bench.dm._lock)
    return watched


def test_no_run_but_stop_all_waits_for_a_port_another_run_holds(bench, released):
    board = bench.plug("COM3", "marauder")
    target = bench.found()
    deauth = next(action for action in ActionResolver(bench.dm).resolve(target)["COM3"]
                  if action.name == "Deauth AP")
    eng = BroadcastEngine(bench.dm, _Bus())
    tried: list = []

    def others_while_held(_port: str, command: str) -> None:
        if command == "select -a all" and not tried:
            tried.append(bench.run(target=target).outcome)
            try:
                execute_action(deauth, "COM3", bench.dm, origin=PERSON)
            except SendRefused as refusal:
                tried.append(str(refusal))
            tried.append([(r.status, r.detail) for r in eng.dispatch(
                eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)])

    bench.dm.on_command_sent(others_while_held)

    eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)

    assert tried == ["busy", "COM3 is running another action. Nothing was sent.",
                     [("skipped", "running another action")]]
    # Each was refused at once, without a wait for the port.
    assert released.asked == [0.0, 0.0, 0.0]
    # The run told whoever might wait that it let go, once.
    assert released.told == 1
    assert board.wire == ["select -a all", "attack -t deauth"]


def test_stop_all_waits_for_a_port_another_run_holds_and_goes_after_its_last_line(
        bench, monkeypatch, released):
    board = bench.plug("COM1", "marauder")
    # The limit is handed in, and it is never reached here: the stop waits for the run.
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 3600.0)
    eng = BroadcastEngine(bench.dm, _Bus())
    stops: list = []

    def stop_all() -> None:
        try:
            stops.append(eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON))
        finally:
            released.waiting.set()

    stopping = threading.Thread(target=stop_all)

    def stop_pressed_after_the_select() -> None:
        # The run goes on once the stop waits for the port, or has given its account.
        stopping.start()
        released.waiting.wait()

    board.on_write = stop_pressed_after_the_select

    first = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)
    stopping.join()

    assert [(r.status, r.written) for r in first] == [("sent", 2)]
    assert [(r.port, r.status, r.detail, r.written, r.of) for r in stops[0]] == [
        ("COM1", "sent", "", 1, 1)]
    # The stop came after the attack it stops, and nothing of the run came after it.
    assert board.wire == ["select -a all", "attack -t deauth", "stopscan"]


def test_a_stop_all_that_another_run_holds_the_port_from_for_the_whole_wait_did_not_go(
        bench, monkeypatch, joined_to_the_end):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)
    stops: list = []

    def heard(_port: str, command: str) -> None:
        if command == "select -a all" and not stops:
            stops.append(eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON))

    bench.dm.on_command_sent(heard)

    eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL, ports=["COM1"]), confirmed=True,
                 origin=PERSON)

    assert [(r.port, r.status, r.detail, r.written, r.of) for r in stops[0]] == [
        ("COM1", "owed", broadcast.OWED_STOP.format(port="COM1"), 0, 1),
        ("COM2", "sent", "", 1, 1)]
    assert completed(bus)[0] == {"verb": "stop_all", "label": "STOP ALL",
                                 "sent": 1, "held": 0, "failed": 0, "owed": 1,
                                 "unknown": 0, "skipped": 0}
    assert boards["COM1"].wire == ["select -a all", "attack -t deauth", "stopscan"]
    assert boards["COM2"].wire == ["stop"]


@pytest.mark.parametrize("ending", ["sent", "gate", "firmware", "withdrawn", "disconnected", "closed"])
def test_owed_stop_ends_once_when_the_holder_releases(bench, monkeypatch, joined_to_the_end,
                                                       ending):
    board = bench.plug("COM1", "marauder")
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    engine = BroadcastEngine(bench.dm, _Bus())
    binding = bench.dm.bind("COM1")

    with bench.dm.hold("COM1", binding):
        [answer] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
        assert (answer.status, answer.kind, answer.written) == ("owed", "owed", 0)
        assert board.wire == []
        assert len(bench.dm.owed_stops()) == 1
        [second] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
        assert second.status == "owed"
        assert second.detail == "STOP ALL is already owed for COM1. Nothing was sent for this press."
        assert len(bench.dm.owed_stops()) == 1
        board.prints("unrelated line")
        assert bench.dm.owed_stops()[0]["state"] == "owed"
        if ending == "gate":
            board.prints(PROMPT)
        elif ending == "firmware":
            bench.dm.get_device("COM1").firmware = "ghost-esp"
        elif ending == "withdrawn":
            assert bench.dm.withdraw_owed_stop("COM1")["state"] == "withdrawn"
        elif ending == "disconnected":
            bench.dm.close_connection("COM1")
        elif ending == "closed":
            bench.dm.shutdown()

    [stop] = bench.dm.owed_stops()
    if ending == "sent":
        assert (stop["state"], stop["written"], board.wire) == ("sent", 1, ["stopscan"])
    else:
        assert stop["state"] in ("withdrawn", "not_sent")
        assert board.wire == []
        if ending == "firmware":
            assert "firmware changed" in stop["detail"].lower()
        if ending == "gate":
            assert "gate" in stop["detail"].lower() or "prompt" in stop["detail"].lower()
        if ending == "closed":
            assert "app closed" in stop["detail"].lower()


def test_a_gate_that_appears_while_a_port_is_held_creates_no_owed_stop(
        bench, monkeypatch, joined_to_the_end):
    board = bench.plug("COM1", "marauder")
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    with bench.dm.hold("COM1", bench.dm.bind("COM1")):
        board.prints(PROMPT)
        [answer] = engine.dispatch(plan, origin=PERSON)
        assert (answer.status, answer.kind) == ("held", broadcast.KIND_AT_GATE)
        assert bench.dm.owed_stops() == []

    assert board.wire == []


def test_a_board_the_app_has_not_identified_gets_each_line_after_the_settle_time(bench, waits):
    unknown = bench.plug("COM1", "marauder", known=False)
    known = bench.plug("COM2", "ghost-esp")
    eng = BroadcastEngine(bench.dm, _Bus())

    results = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)

    assert [(r.port, r.status) for r in results] == [("COM1", "sent"), ("COM2", "sent")]
    assert waits == [GATE_SETTLE_SECONDS]
    assert unknown.wire == ["select -a all", "attack -t deauth"]
    assert known.wire == ["select -a all", "attack -d"]


def test_a_silent_gate_answers_a_broadcast_s_first_line_before_its_second_is_written(bench):
    # The gate printed its prompt before the port opened, and has two attempts left.
    board = GateBoard("COM1", Gate("hunter2", max_attempts=5, attempts_before=3))
    bench.plug("COM1", "marauder", board=board, known=False)
    eng = BroadcastEngine(bench.dm, _Bus())

    try:
        results = eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True,
                               origin=PERSON)
    finally:
        board.close()

    # The gate took the select for a wrong password. The attack would have been its last.
    assert [(r.status, r.written, r.of) for r in results] == [("failed", 1, 2)]
    assert results[0].detail == (
        "1 of 2 commands went to COM1. The next was not sent: COM1 is waiting at its Dead Man's "
        "Switch prompt. Unlock the board first. The rest were not sent.")
    assert board.wire == ["select -a all"]
    assert board.gate.attempts_spent == 1 and not board.gate.erased


class StuckBoard(Board):
    """A board whose port does not take a line until the test lets it."""

    def __init__(self, port: str) -> None:
        super().__init__(port)
        self.let_go = threading.Event()

    def write(self, text: str) -> None:
        self.let_go.wait()
        super().write(text)


def completed(bus: _Bus) -> list[dict]:
    return [payload for topic, payload in bus.events if topic == "broadcast.completed"]


def test_the_summary_counts_each_board_by_what_became_of_it(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"), ("COM3", "bw16"),
                     ("COM4", "flipper"))
    boards["COM2"].fails(1, not_written("scanap"))
    boards["COM3"].fails(1, flush_failed("AT+SCAN"))
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)

    results = eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)

    assert [(r.port, r.status) for r in results] == [
        ("COM1", "sent"), ("COM2", "failed"), ("COM3", "unknown")]
    assert completed(bus) == [{"verb": "find_aps", "label": "Find APs",
                               "sent": 1, "held": 0, "failed": 1, "unknown": 1, "skipped": 1}]


def test_each_board_s_event_says_what_became_of_its_own_lines(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"), ("COM3", "bw16"),
                     ("COM4", "flipper"))
    boards["COM2"].fails(1, not_written("scanap"))
    boards["COM3"].fails(1, flush_failed("AT+SCAN"))
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)

    eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)

    assert [payload for topic, payload in bus.events if topic == "broadcast.started"] == [
        {"verb": "find_aps", "label": "Find APs", "count": 3,
         "skipped": [{"port": "COM4", "firmware": "flipper",
                      "reason": "unsupported by this firmware"}]}]
    told = sorted((payload for topic, payload in bus.events if topic == "action.executed"),
                  key=lambda payload: payload["port"])
    assert told == [
        {"port": "COM1", "firmware": "marauder", "command": "scanall", "status": "sent",
         "detail": "", "source": "broadcast"},
        {"port": "COM2", "firmware": "ghost-esp", "command": "scanap", "status": "failed",
         "detail": "Serial write did not complete (serial_zero_write)", "source": "broadcast"},
        {"port": "COM3", "firmware": "bw16", "command": "AT+SCAN", "status": "unknown",
         "detail": "The app cannot tell whether command 1 of 1 reached COM3: Serial write did "
                   "not complete (serial_flush_error). Nothing after it was sent.",
         "source": "broadcast"},
    ]


@pytest.fixture
def started(monkeypatch) -> list[threading.Thread]:
    """Every thread started from here on, so that a test joins the ones it left running."""
    kept: list[threading.Thread] = []

    class Kept(threading.Thread):
        def start(self) -> None:
            kept.append(self)
            super().start()

    monkeypatch.setattr(threading, "Thread", Kept)
    return kept


def test_a_board_still_writing_at_the_limit_is_not_known_and_its_late_end_says_nothing(
        bench, monkeypatch, started):
    stuck = bench.plug("COM1", "marauder", board=StuckBoard("COM1"))
    # The limit is handed in: the board is past it as soon as its thread is started.
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)

    try:
        results = eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)
    finally:
        stuck.let_go.set()
    for thread in started:
        thread.join()

    assert [(r.port, r.status, r.written, r.of) for r in results] == [("COM1", "unknown", 0, 1)]
    assert results[0].detail == (
        "the write had not finished after 0 s and may still reach the board")
    assert completed(bus) == [{"verb": "find_aps", "label": "Find APs",
                               "sent": 0, "held": 0, "failed": 0, "unknown": 1, "skipped": 0}]
    # The board got the line after the account was given, and nothing more was said.
    assert stuck.wire == ["scanall"]
    assert [topic for topic, _ in bus.events] == ["broadcast.started", "broadcast.completed"]
    # A board's write that never ends does not keep the app from closing.
    assert [thread.daemon for thread in started] == [True]


def test_no_board_s_event_comes_after_the_summary_that_counts_it(bench, monkeypatch, started):
    bench.plug("COM1", "marauder")
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    published = threading.Event()
    go_on = threading.Event()
    topics: list[str] = []

    class Bus:
        def publish(self, topic: str, payload: dict) -> None:
            if topic == "action.executed":
                # The board's event is on its way, and goes on once the account has either
                # been given or has to wait for it.
                published.set()
                go_on.wait()
            topics.append(topic)
            if topic == "broadcast.completed":
                go_on.set()

    class Lock:
        """The broadcast's own lock. The account takes it only once the board's event is on its
        way, and says when it has to wait for the board to let it go."""

        def __init__(self) -> None:
            self._lock = threading.Lock()
            self._account = threading.current_thread()

        def __enter__(self) -> None:
            if threading.current_thread() is self._account:
                published.wait()
                if self._lock.acquire(blocking=False):
                    return
                go_on.set()
            self._lock.acquire()

        def __exit__(self, *_exc) -> None:
            self._lock.release()

    eng = BroadcastEngine(bench.dm, Bus())
    plan = eng.plan(BroadcastVerb.FIND_APS)
    monkeypatch.setattr(broadcast, "threading",
                        types.SimpleNamespace(Lock=Lock, Thread=threading.Thread))

    results = eng.dispatch(plan, confirmed=True, origin=PERSON)
    for thread in started:
        thread.join()

    assert [r.status for r in results] == ["sent"]
    assert topics == ["broadcast.started", "action.executed", "broadcast.completed"]


def test_a_broadcast_waits_ten_seconds_for_its_boards():
    assert broadcast.WAIT_SECONDS == 10.0


def joins_given(bench, monkeypatch, verb: BroadcastVerb, limit: float) -> list:
    """How long a broadcast of *verb* to a Marauder and a GhostESP board waited for each, with
    *limit* handed in and a clock that reads 100 s when the deadline is taken and 103 s after."""
    plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    readings = iter([100.0])
    monkeypatch.setattr(broadcast, "time",
                        types.SimpleNamespace(monotonic=lambda: next(readings, 103.0)))
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", limit)
    given: list = []
    started: list[threading.Thread] = []

    class Counted(threading.Thread):
        def start(self) -> None:
            started.append(self)
            super().start()

        def join(self, timeout=None) -> None:
            given.append(timeout)
            super().join(timeout)

    monkeypatch.setattr(threading, "Thread", Counted)
    eng = BroadcastEngine(bench.dm, _Bus())

    eng.dispatch(eng.plan(verb), confirmed=True, origin=PERSON)
    waited = list(given)
    for thread in started:
        thread.join()
    return waited


@pytest.mark.parametrize(("limit", "waits"), [(5.0, [2.0, 2.0]), (2.0, [0.0, 0.0])])
def test_every_board_is_waited_for_until_one_deadline_the_limit_after_the_start(
        bench, monkeypatch, limit, waits):
    assert joins_given(bench, monkeypatch, BroadcastVerb.FIND_APS, limit) == waits


def test_stop_all_waits_for_its_boards_as_long_again_for_a_port_another_run_holds(
        bench, monkeypatch):
    assert joins_given(bench, monkeypatch, BroadcastVerb.STOP_ALL, 5.0) == [7.0, 7.0]


def test_a_stop_still_writing_at_the_deadline_is_said_after_the_whole_time_waited(
        bench, monkeypatch, started):
    stuck = bench.plug("COM1", "marauder", board=StuckBoard("COM1"))
    # The clock is handed in: the deadline is past as soon as it is taken.
    readings = iter([100.0])
    monkeypatch.setattr(broadcast, "time",
                        types.SimpleNamespace(monotonic=lambda: next(readings, 200.0)))
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 5.0)
    eng = BroadcastEngine(bench.dm, _Bus())

    try:
        results = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
    finally:
        stuck.let_go.set()
    for thread in started:
        thread.join()

    assert [(r.status, r.detail) for r in results] == [
        ("unknown", "the write had not finished after 10 s and may still reach the board")]


def test_a_plan_is_shown_with_every_board_s_lines_and_the_ones_left_out(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"), ("COM4", "flipper"))

    shown = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS).to_dict()

    assert shown == {
        "verb": "find_aps", "label": "Find APs", "category": "scan", "danger": "", "words": "",
        "boards": [
            {"port": "COM1", "firmware": "marauder", "lines": ["scanall"], "danger": ""},
            {"port": "COM2", "firmware": "ghost-esp", "lines": ["scanap"], "danger": ""},
        ],
        "skipped": [
            {"port": "COM4", "firmware": "flipper", "reason": "unsupported by this firmware"},
        ],
    }


def test_a_dangerous_plan_is_asked_about_in_words_that_name_every_board_s_lines(bench):
    plugged(bench, ("COM2", "bw16"), ("COM3", "ghost-esp"))

    shown = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL).to_dict()

    assert (shown["category"], shown["danger"]) == ("attack", "lab-only")
    assert [(b["port"], b["lines"], b["danger"]) for b in shown["boards"]] == [
        ("COM2", ["AT+DEAUTHIDX=ALL"], "lab-only"),
        ("COM3", ["select -a all", "attack -d"], "lab-only")]
    assert shown["words"] == safety.lab_only_warning_text(
        "Deauth All\n"
        "COM2 (bw16): AT+DEAUTHIDX=ALL\n"
        "COM3 (ghost-esp): select -a all ; attack -d", "lab-only")


def test_each_board_is_shown_with_its_own_danger(bench, monkeypatch):
    # The same line, read by two firmware: Marauder has no START, BlueStress's is illegal.
    plugged(bench, ("COM1", "marauder"), ("COM2", "bluestress"))
    rows(monkeypatch, {BroadcastVerb.FIND_APS: ((), "START")})

    shown = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS).to_dict()

    assert shown["danger"] == "illegal-tx"
    assert [(b["port"], b["danger"]) for b in shown["boards"]] == [
        ("COM1", ""), ("COM2", "illegal-tx")]


def test_an_illegal_board_is_asked_about_in_the_words_for_it(bench, monkeypatch):
    bench.plug("COM1", "bluestress")
    rows(monkeypatch, {BroadcastVerb.FIND_APS: ((), "START")})

    shown = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS).to_dict()

    assert shown["danger"] == "illegal-tx"
    assert shown["words"].startswith("ILLEGAL TRANSMISSION WARNING")


def test_the_same_boards_and_lines_give_the_same_signature(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.FIND_APS)
    again = eng.plan(BroadcastVerb.FIND_APS)
    in_another_order = broadcast.BroadcastPlan(plan.action, list(reversed(plan.concrete)))

    assert len(plan.signature) == 64 and int(plan.signature, 16) >= 0
    assert again.signature == plan.signature == in_another_order.signature


def test_another_board_another_line_or_another_intent_gives_another_signature(
        bench, monkeypatch):
    bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.FIND_APS)
    # Marauder scans for stations with the same line as for access points.
    stations = eng.plan(BroadcastVerb.SCAN_STATIONS)
    bench.plug("COM2", "ghost-esp")
    more = eng.plan(BroadcastVerb.FIND_APS)
    rows(monkeypatch, {BroadcastVerb.FIND_APS: ((), "scanap")})
    other_line = eng.plan(BroadcastVerb.FIND_APS, ports=["COM1"])
    board = plan.concrete[0]
    other_firmware = broadcast.BroadcastPlan(plan.action, [dataclasses.replace(
        board, firmware="ghost-esp")])
    other_port = broadcast.BroadcastPlan(plan.action, [dataclasses.replace(board, port="COM9")])

    assert stations.concrete[0].lines == board.lines
    signatures = {p.signature for p in (plan, stations, more, other_line, other_firmware,
                                        other_port)}
    assert len(signatures) == 6


def test_a_board_swapped_or_relinked_since_a_plan_gives_another_signature(bench):
    board = bench.plug("COM1", "marauder")
    relinked = bench.plug("COM2", "marauder", board=Relinking("COM2"))
    eng = BroadcastEngine(bench.dm, _Bus())
    first = eng.plan(BroadcastVerb.FIND_APS)
    bench.replace(board, Board("COM1"))
    swapped = eng.plan(BroadcastVerb.FIND_APS)
    relinked.drops_and_returns()
    dropped = eng.plan(BroadcastVerb.FIND_APS)

    assert first.to_dict() == swapped.to_dict() == dropped.to_dict()
    assert len({first.signature, swapped.signature, dropped.signature}) == 3
    assert eng.plan(BroadcastVerb.FIND_APS).signature == dropped.signature


SELECT_ALL_SWITCHES = (
    "Marauder's select -a all switches the mark of every network. Networks marked before are "
    "unmarked, and the attack goes to the others.")


def test_deauth_all_on_marauder_says_that_select_all_switches_every_mark(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "Marauder"), ("COM3", "bw16"))

    words = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL).to_dict()["words"]

    assert words == safety.lab_only_warning_text(
        "Deauth All\n"
        "COM1 (marauder): select -a all ; attack -t deauth\n"
        "COM2 (Marauder): select -a all ; attack -t deauth\n"
        "COM3 (bw16): AT+DEAUTHIDX=ALL\n"
        "\n" + SELECT_ALL_SWITCHES, "lab-only")


def test_a_marauder_is_known_by_its_firmware_whatever_its_name_s_letters(bench):
    plugged(bench, ("COM2", "Marauder"), ("COM3", "bw16"))

    words = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL).to_dict()["words"]

    assert SELECT_ALL_SWITCHES in words


def test_no_other_board_is_said_to_switch_its_marks(bench):
    # GhostESP sends select -a all too. What its select does was not read.
    plugged(bench, ("COM1", "ghost-esp"), ("COM2", "bw16"))

    words = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL).to_dict()["words"]

    assert words and "switches the mark" not in words


def test_a_marauder_attack_that_sends_no_select_says_nothing_of_marks(bench):
    bench.plug("COM1", "marauder")

    words = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.BEACON_SPAM).to_dict()["words"]

    assert words and "switches the mark" not in words


@pytest.mark.parametrize(("verb", "lines"), [
    (BroadcastVerb.FIND_APS, ("bridge on", "scan")),
    (BroadcastVerb.SCAN_STATIONS, ("bridge on", "stations")),
    (BroadcastVerb.BLE_SCAN, ("bridge on", "blescan")),
    (BroadcastVerb.CAPTURE_HANDSHAKES, ("bridge on", "capture")),
])
def test_an_lxveos_board_scans_with_its_event_lines_turned_on(bench, verb, lines):
    # lxveos_cli.c prints what a scan found for the app only with the bridge on.
    board = bench.plug("COM1", "lxveos")
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(verb)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [(c.lines, c.danger) for c in plan.concrete] == [(lines, "")]
    assert [(r.status, r.written, r.of) for r in results] == [("sent", 2, 2)]
    assert board.wire == list(lines)


def test_stop_all_ends_an_lxveos_portal_and_keyboard_then_disarms_and_asks_nothing(bench):
    board = bench.plug("COM1", "lxveos")
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [c.lines for c in plan.concrete] == [("evilportal stop", "badble stop", "disarm")]
    assert plan.worst_danger == ""
    assert [(r.status, r.written, r.of) for r in results] == [("sent", 3, 3)]
    assert board.wire == ["evilportal stop", "badble stop", "disarm"]


@pytest.mark.parametrize("verb", [BroadcastVerb.DEAUTH_ALL, BroadcastVerb.BEACON_SPAM,
                                  BroadcastVerb.BLE_SPAM, BroadcastVerb.SUBGHZ_SCAN])
def test_no_attack_is_broadcast_to_an_lxveos_board(bench, verb):
    board = bench.plug("COM1", "lxveos")

    plan = BroadcastEngine(bench.dm, _Bus()).plan(verb)

    assert plan.concrete == []
    assert plan.skipped == [("COM1", "lxveos", "unsupported by this firmware")]
    assert board.wire == []
