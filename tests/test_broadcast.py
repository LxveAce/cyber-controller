"""Unified Action Broadcast engine — pure logic, no hardware. Fakes a DeviceManager + EventBus."""
from __future__ import annotations

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.drivers import driver_for
from tests.ports import PERSON


class _Dev:
    def __init__(self, port: str, firmware: str):
        self.port = port
        self.firmware = firmware
        self.name = firmware


class _Conn:
    def __init__(self, fail: bool = False):
        self.writes: list[str] = []
        self.fail = fail

    def write(self, s: str) -> None:
        if self.fail:
            raise OSError("port closed")
        self.writes.append(s)


class _DM:
    def __init__(self, devices, conns=None):
        self._devices = devices
        self._conns = conns or {d.port: _Conn() for d in devices}
        self.origins: list = []

    def list_connected(self):
        return self._devices

    def get_connection(self, port):
        return self._conns.get(port)

    def get_device(self, port):
        return next((d for d in self._devices if d.port == port), None)

    def send_text(self, port, command, *, origin):
        # What the real manager does once a send is admitted: the driver stamps the terminator.
        self.origins.append(origin)
        dev = self.get_device(port)
        driver_for(dev).deliver_text(self._conns[port], dev, command)


class _Bus:
    def __init__(self):
        self.events = []

    def publish(self, topic, payload):
        self.events.append((topic, payload))


def test_plan_find_aps_translates_and_skips_unsupported():
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "bw16"),
              _Dev("COM3", "ghost-esp"), _Dev("COM4", "flipper")])
    plan = BroadcastEngine(dm, _Bus()).plan(BroadcastVerb.FIND_APS)
    assert {c.port: c.command for c in plan.concrete} == {
        "COM1": "scanall", "COM2": "AT+SCAN", "COM3": "scanap"}  # marauder scan = scanall on v1.12.3
    assert plan.skipped == [("COM4", "flipper", "unsupported by this firmware")]


def test_plan_deauth_all_is_lab_only():
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "bw16")])
    plan = BroadcastEngine(dm, _Bus()).plan(BroadcastVerb.DEAUTH_ALL)
    assert plan.worst_danger == "lab-only"
    # every concrete command on a dangerous verb classifies dangerous (no silent safe)
    assert all(c.danger for c in plan.concrete)


def test_dispatch_unconfirmed_dangerous_sends_nothing():
    dm = _DM([_Dev("COM1", "marauder")])
    eng = BroadcastEngine(dm, _Bus())
    plan = eng.plan(BroadcastVerb.DEAUTH_ALL)
    res = eng.dispatch(plan, confirmed=False, origin=PERSON)
    assert len(res) == 1 and res[0].status == "needs-confirm"
    assert dm.get_connection("COM1").writes == []


def test_dispatch_sends_pre_then_command_in_order():
    dm = _DM([_Dev("COM1", "marauder")])
    eng = BroadcastEngine(dm, _Bus())
    eng.dispatch(eng.plan(BroadcastVerb.DEAUTH_ALL), confirmed=True, origin=PERSON)
    assert dm.get_connection("COM1").writes == ["select -a all", "attack -t deauth"]


def test_dispatch_isolates_failed_device():
    conns = {"COM1": _Conn(fail=True), "COM2": _Conn()}
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "ghost-esp")], conns)
    eng = BroadcastEngine(dm, _Bus())
    sent = eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)
    res = {r.port: r.status for r in sent}
    assert res["COM1"] == "failed" and res["COM2"] == "sent"
    assert conns["COM2"].writes == ["scanap"]


def test_stop_all_is_safe_and_dispatches_without_confirm():
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "bw16")])
    eng = BroadcastEngine(dm, _Bus())
    plan = eng.plan(BroadcastVerb.STOP_ALL)
    assert plan.worst_danger == ""
    res = {r.port: r.command for r in eng.dispatch(plan, confirmed=False, origin=PERSON)}
    assert res == {"COM1": "stopscan", "COM2": "AT+STOP"}


def test_unknown_firmware_is_skipped():
    dm = _DM([_Dev("COM1", "totally-unknown-fw")])
    plan = BroadcastEngine(dm, _Bus()).plan(BroadcastVerb.FIND_APS)
    assert plan.concrete == []
    assert plan.skipped and plan.skipped[0][2] == "firmware unknown"


def test_available_verbs_counts_supporting_devices():
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "bw16")])
    av = BroadcastEngine(dm, _Bus()).available_verbs()
    assert av[BroadcastVerb.FIND_APS] == 2     # both
    assert av[BroadcastVerb.SUBGHZ_SCAN] == 0  # neither


def test_dispatch_emits_bus_trail():
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "ghost-esp")])
    bus = _Bus()
    eng = BroadcastEngine(dm, bus)
    eng.dispatch(eng.plan(BroadcastVerb.FIND_APS), confirmed=True, origin=PERSON)
    topics = [t for t, _ in bus.events]
    assert "broadcast.started" in topics and "broadcast.completed" in topics
    assert topics.count("action.executed") == 2  # one per device


# ── Bug-hunt fixes #18 (GhostESP STOP_ALL) + #19 (per-firmware terminator on the broadcast path) ───

def test_ghostesp_stop_all_uses_universal_stop():
    # `stopscan` only halts a scan; STOP ALL must use `stop` (the universal kill) so an in-progress
    # deauth/beacon flood is actually stopped.
    dm = _DM([_Dev("COM1", "ghost-esp")])
    eng = BroadcastEngine(dm, _Bus())
    sent = eng.dispatch(eng.plan(BroadcastVerb.STOP_ALL), confirmed=False, origin=PERSON)
    res = {r.port: r.command for r in sent}
    assert res == {"COM1": "stop"}


def test_dispatch_stamps_flipper_cr_terminator():
    # A CR-only firmware (Flipper) must get its terminator stamped on the broadcast path or its shell
    # ignores the LF-terminated command.
    conn = _Conn()
    dm = _DM([_Dev("COM1", "flipper")], {"COM1": conn})
    eng = BroadcastEngine(dm, _Bus())
    eng.dispatch(eng.plan(BroadcastVerb.SUBGHZ_SCAN), confirmed=True, origin=PERSON)
    assert conn.line_ending == "\r" and conn.writes == ["subghz rx"]


def test_plan_for_port_single_device():
    dm = _DM([_Dev("COM1", "marauder"), _Dev("COM2", "flipper")])
    eng = BroadcastEngine(dm, _Bus())
    p = eng.plan_for_port("COM1", BroadcastVerb.FIND_APS)
    assert len(p.concrete) == 1 and p.concrete[0].port == "COM1"
    assert p.skipped == []
    p2 = eng.plan_for_port("COM2", BroadcastVerb.FIND_APS)  # flipper: no wifi AP scan
    assert p2.concrete == []
    assert p2.skipped == [("COM2", "flipper", "unsupported by this firmware")]
    assert eng.plan_for_port("NOPE", BroadcastVerb.FIND_APS).concrete == []  # no such device


def test_supported_and_available_verbs_for():
    eng = BroadcastEngine(_DM([_Dev("COM1", "marauder")]), _Bus())
    sv = eng.supported_verbs("marauder")
    assert BroadcastVerb.FIND_APS in sv
    assert BroadcastVerb.SUBGHZ_SCAN not in sv  # marauder has no sub-GHz radio
    av = eng.available_verbs_for("COM1")
    assert av[BroadcastVerb.FIND_APS] == 1
    assert av[BroadcastVerb.SUBGHZ_SCAN] == 0
    assert eng.supported_verbs("") == []  # unknown firmware supports nothing
