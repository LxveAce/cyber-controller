"""STOP ALL against each start of a survey: the work is there when the press is known, or it
never begins."""

import threading
import time

import pytest

from src.core import stop_gate
from src.core.alerts import recon as engine
from src.core.alerts.recon import Plan
from src.core.device_manager import Origin, SendRefused
from src.core.qmnode.run import ScannerRun
from tests.survey_rig import NODE, until
from tests.test_qm_link import BOARD as LINKED
from tests.test_qm_link import PORT, Bench, linked
from tests.test_qm_run import Links, real_registry
from tests.test_recon_mode import BOARD, ctx, recon  # noqa: F401
from tests.test_stop_all_app_work import context


class Press:
    """STOP ALL, pressed by a person right after a start was told that none came."""

    def __init__(self, begun, asks=1):
        self.begun, self.asks = begun, asks
        self.known = False
        self.found = None
        self.thread = threading.Thread(target=self._press, daemon=True)

    def _press(self):
        with stop_gate.pressing():
            self.known = True
            self.found = self.begun()

    def __call__(self):
        said = self.known
        self.asks -= 1
        if not self.asks:
            self.thread.start()
            self.thread.join(0.2)
        return said

    def found_it_begun(self):
        self.thread.join(5)
        assert self.found is not None, "The press was never made"
        return self.found


@pytest.fixture
def surveyed(ctx, recon):  # noqa: F811
    ctx.nodes(NODE)
    return recon


def test_a_press_finds_the_survey_it_came_after(surveyed):
    press = Press(surveyed.running)
    assert surveyed.admit(BOARD, press)["ok"]
    assert press.found_it_begun()
    until(lambda: not surveyed.running())
    assert surveyed.state()["started"] is None


def test_a_press_finds_the_board_feed_it_came_after(ctx):  # noqa: F811
    feed = ctx.services["boards"]
    press = Press(feed.running)
    engine._Boards(ctx, "survey", ("COM7",)).start(press)
    assert press.found_it_begun()


@pytest.mark.parametrize("asked, radio, asks", [
    # Bluetooth is asked for once more before its turn, where a press still finds nothing.
    ({"wifi": True, "ble": False}, "hostradio", 1), ({"wifi": False, "ble": True}, "host_ble", 2)])
def test_a_press_finds_the_radio_it_came_after(ctx, asked, radio, asks):  # noqa: F811
    press = Press(ctx.services[radio].running, asks)
    ctx.services["hostradio"].start("survey", asked, stopped=press)
    assert press.found_it_begun()


def test_a_press_finds_the_node_run_it_came_after(surveyed, ctx):  # noqa: F811
    run = ctx.services["scanners"]
    press = Press(run.running)
    run.start("survey", {"country": "US"}, stopped=press)
    assert press.found_it_begun()


def test_a_press_finds_the_deep_scan_it_came_after(ctx):  # noqa: F811
    scan = ctx.services["deepscan"]
    press = Press(scan.running)
    scan.start("balanced", ctx.radios.adapters, stopped=press)
    assert press.found_it_begun()


def test_a_deep_scan_that_was_still_checking_its_tools_does_not_begin(ctx, monkeypatch):  # noqa: F811
    from src.core.hostradio import deepscan
    monkeypatch.setattr(deepscan, "_privilege",
                        lambda *tools: setattr(ctx, "stops", ctx.stops + 1) or "")
    said = ctx.services["hostradio"].start(
        "survey", {"wifi": False, "ble": False, "deep_scan": True}, stopped=ctx.admit())
    assert (said["ok"], said["reason"]) == (False, (
        "STOP ALL was pressed before this deep scan could start. It was not started and sent nothing."))
    assert not ctx.radios.captures and not ctx.services["deepscan"].running()


class Port(Links):
    """Links whose port can hold a line back, as a busy one does."""

    def __init__(self, while_it_waits=lambda: None, while_it_writes=lambda: None):
        super().__init__()
        self.while_it_waits, self.while_it_writes = while_it_waits, while_it_writes

    def send(self, ident, command, *args, origin, before_write=None):
        if command == "START":
            self.while_it_waits()

        def asked():
            wrote = before_write()
            if command == "START":
                self.while_it_writes()
            return wrote

        return super().send(ident, command, *args, origin=origin,
                            before_write=before_write and asked)


def test_a_start_that_waited_for_its_port_is_not_written_after_a_press():
    pressed = threading.Event()
    links = Port(while_it_waits=pressed.set)
    run = ScannerRun(links, real_registry("001122334455"), None)
    run.start("survey", {"country": "US"}, stopped=pressed.is_set)
    run.stop()
    assert [command for _, command, _, _ in links.calls] == ["PLAN"]


def test_a_press_passes_the_write_but_the_run_stops_after_start(monkeypatch):
    monkeypatch.setattr(stop_gate, "WAIT_SECONDS", 60)

    def while_writing():
        press.thread.start()
        assert press.found_it_begun()
        assert [command for _, command, _, _ in links.calls] == ["PLAN"]

    links = Port(while_it_writes=while_writing)
    run = ScannerRun(links, real_registry("001122334455"), None)
    press = Press(run.running, asks=0)
    try:
        run.start("survey", {"country": "US"}, stopped=press)
    finally:
        run.stop()
    assert [command for _, command, _, _ in links.calls] == ["PLAN", "START", "STOP"]


def test_a_link_asks_right_before_it_writes():
    class Asked(Bench):
        def send_text(self, port, command, *, origin, before_write=None):
            if before_write is not None:
                before_write()
            return super().send_text(port, command, origin=origin)

    def refuse():
        raise SendRefused("STOP ALL was pressed.")

    bench = Asked(**{PORT: ""})
    links = linked(bench).links
    assert links.open_port(PORT, "scanners")["ok"]
    written = len(bench.sent)
    said = links.send(LINKED, "START", origin=Origin.STEP, before_write=refuse)
    assert (said.state, said.detail) == ("unsent", "STOP ALL was pressed.")
    assert len(bench.sent) == written
    links.send(LINKED, "START", origin=Origin.STEP, before_write=lambda: None)
    assert len(bench.sent) == written + 1


def test_a_survey_does_not_begin_after_a_press(ctx, surveyed, monkeypatch):  # noqa: F811
    # A detector is only listened to, so no service of its own can refuse the start.
    look = engine._Detectors.look
    monkeypatch.setattr(engine, "detector_ports", lambda ctx: ("COM7",))

    def pressed(source):
        ctx.stops += 1
        return look(source)

    monkeypatch.setattr(engine._Detectors, "look", pressed)
    surveyed.start(Plan(detectors=("COM7",)))
    until(lambda: not surveyed.running())
    state = surveyed.state()
    assert (state["started"], state["why"]) == (None, "stop_all")


def test_stop_all_of_the_app_waits_for_a_start_that_is_half_begun():
    field = context()
    stopped = field.admit()
    with stop_gate.beginning(stopped) as late:
        press = threading.Thread(target=field.ask_to_stop, daemon=True)
        press.start()
        press.join(0.2)
        assert not late and press.is_alive() and not stopped()
    press.join(5)
    assert stopped()
    with stop_gate.beginning(stopped) as late:
        assert late


def test_a_start_that_hangs_does_not_hold_stop_all(monkeypatch):
    monkeypatch.setattr(stop_gate, "WAIT_SECONDS", 0.1)
    field, hangs, over = context(), threading.Event(), threading.Event()
    stopped = field.admit()

    def start():
        with stop_gate.beginning(stopped):
            hangs.set()
            over.wait(10)

    threading.Thread(target=start, daemon=True).start()
    assert hangs.wait(5)
    began = time.monotonic()
    try:
        assert field.ask_to_stop() == []
        assert stopped() and time.monotonic() - began < 2
    finally:
        over.set()
