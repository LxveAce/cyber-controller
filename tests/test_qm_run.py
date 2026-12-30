import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.core.device_manager import Origin, SendRefused
from src.core.qmnode import wire
from src.core.qmnode.registry import NodeRegistry
from src.core.qmnode.run import ScannerRun


def node(ident, state="ready"):
    return {"id": ident, "saved": True, "link_state": state, "protocol": "1",
            "capabilities": ["wifi24"], "ble_enabled": False, "board": "c3",
            "role": "usb", "is_hub": False,
            "health": {"plan_version": None, "plan_state": "none"}}


class Registry:
    def __init__(self, nodes):
        self.nodes = nodes

    def snapshot(self):
        return [SimpleNamespace(id=row["id"], health=SimpleNamespace(**row["health"]),
                                to_json=lambda row=row: row) for row in self.nodes]

    def set_plan_state(self, node_id, version, state):
        for row in self.nodes:
            if row["id"] == node_id and row["link_state"] == "ready":
                row["health"].update(plan_version=version, plan_state=state)


class Ticket:
    def __init__(self, state="ok", detail=""):
        self.state = state
        self.detail = detail

    def wait(self, timeout):
        return self.state


class Links:
    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []
        self.callback = None

    def on_record(self, callback):
        self.callback = callback
        return lambda: setattr(self, "callback", None)

    def reach(self, ident):
        return {"state": "ready"}

    def send(self, ident, command, *args, origin, before_write=None):
        try:
            wrote = before_write() if before_write is not None else None
        except SendRefused as refusal:
            return Ticket("unsent", str(refusal))
        self.calls.append((ident, command, args, origin))
        if wrote is not None:
            wrote()
        return self.answers.get((ident, command), Ticket())


def real_registry(*idents):
    saved = {}
    registry = NodeRegistry(lambda: saved, saved.update)
    for index, ident in enumerate(idents):
        port = f"COM{index + 1}"
        registry.apply(port, wire.Hello(1, ident, "1.3.0", "0.3", 4, 0,
                                        "c3", ("wifi24",), "US", 0, "idle"), time.time())
        registry.apply(port, wire.Ack(0, "HELLO", "ok", ""), time.time())
        registry.save(ident, name="Survey", ble=False, led=None)
    return registry


def test_plan_acceptance_rejection_and_stop():
    first, second = "001122334455", "aabbccddeeff"
    links = Links({(second, "PLAN"): Ticket("err", "country")})
    registry = real_registry(first, second)
    run = ScannerRun(links, registry, None)
    result = run.start("drive", {"country": "US", "nodes": [first, second]})
    assert result["ok"]
    health = {item.id: item.health for item in registry.snapshot()}
    assert health[first].plan_state == "accepted"
    assert health[second].plan_state == "rejected:country"
    assert [(ident, command) for ident, command, _, _ in links.calls] == [
        (first, "PLAN"), (first, "START"), (second, "PLAN")]
    assert all(origin is Origin.STEP for _, _, _, origin in links.calls)
    assert links.calls[0][2][2].isalnum()
    stopped = run.stop()
    assert stopped["nodes"][first]["run_state"] == "idle"
    assert links.calls[-1][1] == "STOP"


def test_late_ready_node_gets_plan_once():
    ident = "001122334455"
    registry = Registry([node(ident, "connecting")])
    links = Links()
    run = ScannerRun(links, registry, None)
    assert run.start(None, {})["nodes"] == {}
    registry.nodes[0]["link_state"] = "ready"
    run._reconcile()
    assert run.status()["nodes"][ident]["run_state"] == "run"
    run._reconcile()
    assert [call[1] for call in links.calls] == ["PLAN", "START"]
    run.stop()


def test_invalid_selection_does_not_start():
    run = ScannerRun(Links(), Registry([]), None)
    assert not run.start(None, {"nodes": "all"})["ok"]
    assert not run.status()["running"]


def test_stop_after_start_without_ack():
    ident = "001122334455"
    links = Links({(ident, "START"): Ticket("unanswered")})
    run = ScannerRun(links, Registry([node(ident)]), None)
    assert run.start(None, {})["nodes"][ident]["run_state"] == "starting"
    run.stop()
    assert [call[1] for call in links.calls] == ["PLAN", "START", "STOP"]


def test_sent_plan_is_visible_and_late_acceptance_starts():
    ident = "001122334455"
    registry = Registry([node(ident)])
    links = Links({(ident, "PLAN"): Ticket("waiting")})
    run = ScannerRun(links, registry, None)
    run.start(None, {})
    assert registry.snapshot()[0].health.plan_state == "sent"
    version = registry.snapshot()[0].health.plan_version
    registry.set_plan_state(ident, version, "accepted")
    run._reconcile()
    assert registry.snapshot()[0].health.plan_state == "accepted"
    assert [call[1] for call in links.calls] == ["PLAN", "START"]
    run.stop()


def test_real_registry_snapshot_shows_sent_plan():
    ident = "001122334455"
    registry = real_registry(ident)
    links = Links({(ident, "PLAN"): Ticket("waiting")})
    run = ScannerRun(links, registry, None)
    run.start(None, {})
    health = registry.snapshot()[0].health
    assert health.plan_state == "sent"
    assert health.plan_version is not None
    run.stop()


def test_channels_can_be_read_while_the_run_is_waiting():
    run = ScannerRun(None, None, None)
    run._plans["a"] = SimpleNamespace(channels=(1, 6))
    assert run.channels("a") is None
    run._running = True
    got = []
    with run._lock:
        reader = threading.Thread(target=lambda: got.append(run.channels("a")))
        reader.start()
        reader.join(1)
        assert got == [(1, 6)] and run.channels("b") is None


def test_a_stop_all_before_a_run_registers_sends_no_node_anything():
    links = Links()
    run = ScannerRun(links, real_registry("001122334455"), None)
    said = run.start("late", {"country": "US"}, stopped=lambda: True)
    assert (said["ok"], said["reason"]) == (False, (
        "STOP ALL was pressed before this scanner run could start. It was not started and sent nothing."))
    assert not run.running() and links.calls == [] and links.callback is None
    assert run.start("next", {"country": "US"}, stopped=lambda: False)["ok"]
    run.stop()


def test_a_stop_all_during_a_plan_sends_no_start_and_no_other_plan():
    first, second = "001122334455", "aabbccddeeff"
    pressed, tried = threading.Event(), []

    class Pressed(Links):
        def send(self, ident, command, *args, **options):
            tried.append((ident, command))
            said = super().send(ident, command, *args, **options)
            if command == "PLAN":
                pressed.set()
            return said

    links = Pressed()
    run = ScannerRun(links, real_registry(first, second), None)
    run.start("survey", {"country": "US"}, stopped=pressed.is_set)
    run._reconcile()
    assert [(ident, command) for ident, command, _, _ in links.calls] == [(first, "PLAN")]
    # The round over the nodes ends there, and does not wait for the port of the second.
    assert tried == [(first, "PLAN"), (first, "START")]
    run.stop()
    assert "START" not in [command for _, command, _, _ in links.calls]


def test_a_preview_is_what_the_next_round_sends():
    first, second, hidden = "001122334455", "aabbccddeeff", "0a0b0c0d0e0f"
    links = Links()
    links.reach = lambda ident: None if ident == hidden else {"state": "ready"}
    run = ScannerRun(links, real_registry(first, second, hidden), None)
    request = {"country": "GB", "bands": ["2.4"], "ble": False}
    plans = run.preview(request)
    assert list(plans) == [first, second] and links.calls == [] and not run.running()
    assert run.preview({**request, "nodes": [second]}).keys() == {second}
    run.start(None, request)
    sent = {ident: args for ident, command, args, _ in links.calls if command == "PLAN"}
    assert {ident: (plan.version, plan.country, f"{plan.mask24:04X}") for ident, plan in plans.items()} == {
        ident: args[:3] for ident, args in sent.items()}
    assert {ident: run.channels(ident) for ident in plans} == {
        ident: plan.channels for ident, plan in plans.items()}
    # A start made now would be a new one, so its plans are numbered above this run's.
    assert run.preview(request) == {
        ident: replace(plan, version=plan.version + 1) for ident, plan in plans.items()}
    run.stop()


def test_a_preview_does_not_wait_for_a_round():
    ident = "001122334455"
    run = ScannerRun(Links(), Registry([node(ident)]), None)
    got = []
    with run._lock:
        reader = threading.Thread(target=lambda: got.append(run.preview({"country": "US"})))
        reader.start()
        reader.join(1)
        assert [list(plans) for plans in got] == [[ident]]


@pytest.mark.parametrize("first, second, answer, left", [
    ("US", "US", Ticket(), "accepted"),
    ("US", "GB", Ticket(), "accepted"),
    ("US", "US", Ticket("waiting"), "sent"),
    ("US", "US", Ticket("err", "country"), "rejected:country"),
], ids=["same plan", "another country", "no answer", "refused"])
def test_a_start_after_a_stop_sends_the_plan_again(first, second, answer, left):
    ident = "001122334455"
    links = Links({(ident, "PLAN"): answer})
    registry = real_registry(ident)
    run = ScannerRun(links, registry, None)
    run.start(None, {"country": first})
    assert registry.snapshot()[0].health.plan_state == left
    run.stop()
    old = links.calls[0][2]
    links.calls.clear()
    links.answers.clear()
    said = run.start(None, {"country": second})
    run._reconcile()
    assert [command for _, command, _, _ in links.calls] == ["PLAN", "START"]
    new = links.calls[0][2]
    assert new[0] > old[0] and new[1] == second
    assert said["nodes"][ident]["run_state"] == "run"
    run.stop()


@pytest.mark.parametrize("choice", [{"bands": [], "ble": True}, {"bands": ["5"], "ble": False}],
                         ids=["Bluetooth alone", "5 GHz alone"])
def test_a_board_that_can_scan_nothing_chosen_is_sent_nothing(choice):
    links = Links()
    run = ScannerRun(links, real_registry("001122334455"), None)
    request = {"country": "US", **choice}
    assert run.preview(request) == {}
    assert run.start(None, request)["nodes"] == {}
    run._reconcile()
    assert links.calls == []
    run.stop()


def test_a_board_whose_last_choice_is_switched_off_is_told():
    board = {**node("001122334455"), "capabilities": ["wifi24", "ble"], "ble_enabled": True}
    links = Links()
    run = ScannerRun(links, Registry([board]), None)
    run.start(None, {"country": "US", "bands": [], "ble": True})
    board["ble_enabled"] = False
    run._reconcile()
    assert [args[-1] for _, command, args, _ in links.calls if command == "PLAN"] == [1, 0]
    run.stop()


def ble_board(ident="001122334455"):
    return {**node(ident), "capabilities": ["wifi24", "ble"], "ble_enabled": True}


BOTH = {"country": "US", "bands": ["2.4"], "ble": True}


@pytest.mark.parametrize("command, answer, state", [
    ("PLAN", Ticket("err", "busy"), "run"),
    ("PLAN", Ticket("unanswered"), "run"),
    ("START", Ticket("err", "busy"), "err"),
    ("START", Ticket("unsent"), "unsent"),
], ids=["plan refused", "plan unanswered", "start refused", "start not written"])
def test_a_running_board_is_stopped_whatever_became_of_its_next_plan(command, answer, state):
    board = ble_board()
    links = Links()
    run = ScannerRun(links, Registry([board]), None)
    run.start(None, BOTH)
    links.answers[board["id"], command] = answer
    board["ble_enabled"] = False
    run._reconcile()
    assert run.status()["nodes"][board["id"]]["run_state"] == state
    stopped = run.stop()
    assert [call[1] for call in links.calls].count("STOP") == 1
    assert stopped["nodes"][board["id"]]["run_state"] == "idle"
    assert stopped["confirmed"] == [board["id"]]


def test_a_later_plan_taken_late_is_still_started():
    board = ble_board()
    links = Links()
    registry = Registry([board])
    run = ScannerRun(links, registry, None)
    run.start(None, BOTH)
    links.answers[board["id"], "PLAN"] = Ticket("waiting")
    board["ble_enabled"] = False
    run._reconcile()
    registry.set_plan_state(board["id"], board["health"]["plan_version"], "accepted")
    run._reconcile()
    run._reconcile()
    assert [call[1] for call in links.calls] == ["PLAN", "START", "PLAN", "START"]
    run.stop()


def test_a_board_that_was_never_sent_a_start_is_idle_after_the_stop():
    ident = "001122334455"
    links = Links({(ident, "START"): Ticket("unsent")})
    run = ScannerRun(links, Registry([node(ident)]), None)
    assert run.start(None, {})["nodes"][ident]["run_state"] == "unsent"
    stopped = run.stop()
    assert "STOP" not in [call[1] for call in links.calls]
    assert stopped["nodes"][ident]["run_state"] == "idle"
    assert stopped["confirmed"] == stopped["unstopped"] == []


def test_a_board_behind_a_hub_that_took_a_plan_is_never_called_stopped():
    ident = "001122334455"
    links = Links({(ident, "START"): Ticket("unsent"), (ident, "STOP"): Ticket("unsent")})
    links.reach = lambda ident: {"state": "ready", "via": "aabbccddeeff"}
    run = ScannerRun(links, Registry([node(ident)]), None)
    run.start(None, {})
    stopped = run.stop()
    assert stopped["unstopped"] == [ident] and stopped["nodes"][ident]["run_state"] == "unsent"


def test_a_board_that_refused_its_only_plan_is_sent_no_stop():
    ident = "001122334455"
    links = Links({(ident, "PLAN"): Ticket("err", "country")})
    run = ScannerRun(links, Registry([node(ident)]), None)
    run.start(None, {})
    stopped = run.stop()
    assert [call[1] for call in links.calls] == ["PLAN"]
    assert stopped["confirmed"] == [] and stopped["nodes"][ident]["run_state"] == "idle"


def test_a_board_that_never_confirmed_its_stop_is_sent_the_next_one():
    ident = "001122334455"
    links = Links({(ident, "STOP"): Ticket("unanswered")})
    run = ScannerRun(links, Registry([node(ident)]), None)
    run.start(None, {})
    assert run.stop()["nodes"][ident]["run_state"] == "unanswered"
    # This run gives the board nothing, and its stop is the one that board hears.
    assert run.start(None, {"bands": [], "ble": True})["nodes"] == {}
    assert run.stop()["nodes"][ident]["run_state"] == "unanswered"
    links.answers.clear()
    links.calls.clear()
    run.cancel_all()
    run.cancel_all()
    assert [call[1] for call in links.calls] == ["STOP"]
    assert run.status()["nodes"][ident]["run_state"] == "idle"


def test_a_board_whose_stop_is_unconfirmed_is_not_called_idle_by_the_next_run():
    ident = "001122334455"
    links = Links({(ident, "STOP"): Ticket("unanswered")})
    run = ScannerRun(links, Registry([node(ident)]), None)
    run.start(None, {})
    run.stop()
    links.answers[ident, "PLAN"] = Ticket("err", "busy")
    assert run.start(None, {})["nodes"][ident]["run_state"] == "unanswered"
    run.stop()


def test_a_run_says_which_boards_have_not_confirmed_a_stop_since_their_start():
    ident = "001122334455"
    links = Links({(ident, "STOP"): Ticket("unanswered")})
    registry = Registry([node(ident)])
    run = ScannerRun(links, registry, None)
    assert run.status()["unstopped"] == []
    assert run.start(None, {})["unstopped"] == [ident]
    run.stop()
    # A board can leave the list and still scan.
    registry.nodes.clear()
    assert run.status()["unstopped"] == [ident]
    links.answers.clear()
    assert run.stop()["unstopped"] == run.status()["unstopped"] == []
