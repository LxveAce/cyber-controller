from types import SimpleNamespace

from src.core.device_manager import Origin
from src.core.qmnode.run import ScannerRun


def node(ident, state="ready"):
    return {"id": ident, "saved": True, "link_state": state, "protocol": "1",
            "capabilities": ["wifi24"], "ble_enabled": False, "board": "c3",
            "role": "usb", "is_hub": False}


class Registry:
    def __init__(self, nodes):
        self.nodes = nodes

    def snapshot(self):
        return [SimpleNamespace(to_json=lambda row=row: row) for row in self.nodes]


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

    def send(self, ident, command, *args, origin):
        self.calls.append((ident, command, args, origin))
        return self.answers.get((ident, command), Ticket())


def test_plan_acceptance_rejection_and_stop():
    first, second = "001122334455", "aabbccddeeff"
    links = Links({(second, "PLAN"): Ticket("err", "country")})
    run = ScannerRun(links, Registry([node(first), node(second)]), None)
    result = run.start("drive", {"country": "US", "nodes": [first, second]})
    assert result["ok"]
    assert result["nodes"][first]["plan_state"] == "accepted"
    assert result["nodes"][second]["plan_state"] == "rejected:country"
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
