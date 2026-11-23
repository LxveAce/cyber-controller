"""One intent to every connected board, each in its own commands: what is planned, what each board
is sent and what the account says. Boards are stand-ins on ports of the real device manager."""
from __future__ import annotations

import types

import pytest

from src.core import safety
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.protocols import PROTOCOLS, get_protocol_module
from tests.ports import PERSON
from tests.support.sim_gate import PROMPT
from tests.test_target_action_run import Bench, Board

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
    # every concrete command on a dangerous verb classifies dangerous (no silent safe)
    assert all(c.danger for c in plan.concrete)


def test_dispatch_unconfirmed_dangerous_sends_nothing(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    plan = eng.plan(BroadcastVerb.DEAUTH_ALL)
    res = eng.dispatch(plan, confirmed=False, origin=PERSON)
    assert len(res) == 1 and res[0].status == "needs-confirm"
    assert board.wire == []


def test_dispatch_sends_pre_then_command_in_order(bench):
    board = bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)
    assert board.wire == ["select -a all", "attack -t deauth"]


def test_dispatch_isolates_failed_device(bench):
    boards = plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    boards["COM1"].fails(1, OSError("port closed"))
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
    assert av[BroadcastVerb.FIND_APS] == 2     # both
    assert av[BroadcastVerb.SUBGHZ_SCAN] == 0  # neither


def test_dispatch_emits_bus_trail(bench):
    plugged(bench, ("COM1", "marauder"), ("COM2", "ghost-esp"))
    bus = _Bus()
    eng = BroadcastEngine(bench.dm, bus)
    eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)
    topics = [t for t, _ in bus.events]
    assert "broadcast.started" in topics and "broadcast.completed" in topics
    assert topics.count("action.executed") == 2  # one per device


# ── Bug-hunt fixes #18 (GhostESP STOP_ALL) + #19 (per-firmware terminator on the broadcast path) ───

def test_ghostesp_stop_all_uses_universal_stop(bench):
    # `stopscan` only halts a scan; STOP ALL must use `stop` (the universal kill) so an in-progress
    # deauth/beacon flood is actually stopped.
    bench.plug("COM1", "ghost-esp")
    eng = BroadcastEngine(bench.dm, _Bus())
    sent = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), confirmed=False, origin=PERSON)
    res = {r.port: r.command for r in sent}
    assert res == {"COM1": "stop"}


def test_dispatch_stamps_flipper_cr_terminator(bench):
    # A CR-only firmware (Flipper) must get its terminator stamped on the broadcast path or its shell
    # ignores the LF-terminated command.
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
    assert eng.plan_for_port("NOPE", BroadcastVerb.FIND_APS).concrete == []  # no such device


def test_supported_and_available_verbs_for(bench):
    bench.plug("COM1", "marauder")
    eng = BroadcastEngine(bench.dm, _Bus())
    sv = eng.supported_verbs("marauder")
    assert BroadcastVerb.FIND_APS in sv
    assert BroadcastVerb.SUBGHZ_SCAN not in sv  # marauder has no sub-GHz radio
    av = eng.available_verbs_for("COM1")
    assert av[BroadcastVerb.FIND_APS] == 1
    assert av[BroadcastVerb.SUBGHZ_SCAN] == 0
    assert eng.supported_verbs("") == []  # unknown firmware supports nothing


# ── one danger for a board's lines ────────────────────────────────────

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


# ── STOP ALL is never put behind a question ───────────────────────────

def test_every_firmware_s_stop_lines_read_safe_on_their_own():
    assert {"marauder", "ghost-esp", "bw16"} <= set(STOPS)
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
    assert board.wire == list(plan.concrete[0].lines)


def test_a_stop_whose_line_reads_dangerous_still_asks_nothing(bench, monkeypatch):
    board = bench.plug("COM1", "marauder")
    rows(monkeypatch, {BroadcastVerb.STOP_ALL: (("attack -t deauth",), "jam")})
    eng = BroadcastEngine(bench.dm, _Bus())

    plan = eng.plan(BroadcastVerb.STOP_ALL)
    results = eng.dispatch(plan, confirmed=False, origin=PERSON)

    assert [c.danger for c in plan.concrete] == [""] and plan.worst_danger == ""
    assert [r.status for r in results] == ["sent"]
    assert board.wire == ["attack -t deauth", "jam"]


# ── which boards a plan is for ────────────────────────────────────────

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


def test_a_plan_for_no_port_named_is_for_every_connected_board(bench):
    plugged(bench, ("COM3", "marauder"), ("COM4", "ghost-esp"))
    eng = BroadcastEngine(bench.dm, _Bus())

    assert [c.port for c in eng.plan(BroadcastVerb.FIND_APS).concrete] == ["COM3", "COM4"]
    assert eng.plan(BroadcastVerb.FIND_APS, ports=[]).concrete == []


# ── a board that must not be touched ──────────────────────────────────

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
    assert plan.skipped == [
        ("COM3", "marauder", "busy with a flash"),
        ("COM4", "marauder", "waiting at its Dead Man's Switch prompt"),
        ("COM5", "marauder", "no live connection"),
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
