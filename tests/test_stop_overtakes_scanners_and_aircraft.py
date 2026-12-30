"""A STOP ALL overtakes a start that is still on its way to the scanner boards, the aircraft
receiver, the packet capture, the board feed or the Finder.

Each start goes through the app's own door with a body that asks for STOP ALL as it is first
read. The services are the app's own over stand-in ports, receivers and folders.
"""
from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("flask")


from concurrent.futures import ThreadPoolExecutor, wait

from src.core import safety, stop_gate
from src.core.aircraft import service as aircraft
from src.core.qmnode import link
from src.core.qmnode.run import ScannerRun
from src.core.stop_order import Admission
from src.ui.web.workspace.handlers import parity_aircraft_captures as recordings
from src.ui.web.workspace.kit import envelope
from tests.test_qm_link import BOARD, CHILD
from tests.test_qm_run import Links, Ticket, real_registry
from tests.test_stop_all_app_work import settle
from tests.test_stop_before_the_body import INTENT, WAIT, Sender, soon
from tests.test_web_locked_gate import gate, wrong, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace import bench, finder_rig
from tests.workspace import test_wire_capture as packets
from tests.workspace import test_wire_fleet as fleet_rig
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.finder_rig import TAG
from tests.workspace.scanner_shell import told
from tests.workspace.test_flight_source import document, drive, offline
from tests.workspace.test_parity_aircraft_captures import seed
from tests.workspace.test_parity_receiver_handoff import receiver
from tests.workspace.test_scanner_nodes import (  # noqa: F401
    fleet,
    make_hub,
    opened,
    page,
    radio,
    rig,
)


class Known(Sender):
    """Sends a request during whose body STOP ALL is made known, and nothing is told of it yet."""

    def _stop_all(self):
        with stop_gate.pressing():
            self.client.application.extensions["cc_field"]._order.ask()
        self.answers.append(None)


@dataclass
class Door:
    """One way a person starts a kind of work, on an app with everything the work needs."""
    client: Any
    noun: str
    #: The path, the body and the confirming headers of a fresh request for it.
    ask: Callable[[], tuple[str, dict, dict]]
    running: Callable[[], bool]
    #: What a start leaves behind: lines at a board, files, claims.
    left: Callable[[], object]
    #: Its name in STOP ALL's receipt.
    service: str
    #: The request that ends it, where a page has one.
    end: Callable[[], tuple[str, dict, dict]] | None = None
    #: Returns once work that was told to stop has ended.
    over: Callable[[], object] = lambda: None
    #: *Known* where STOP ALL also ends what the start needs, which refuses it sooner.
    sender: type[Sender] = Sender

    def request(self, asked, *, stopped=False):
        path, fields, headers = asked
        send = self.sender(self.client.application, self.client)
        return send(path, fields, stopped=stopped, headers=headers)

    def start(self, *, stopped):
        return self.request(self.ask(), stopped=stopped)

    def press(self):
        """STOP ALL from another window. Gives the names in its receipt."""
        send = Sender(self.client.application, self.client)
        send._stop_all()
        settle(self.client.application.extensions["cc_field"])
        self.over()
        return send.answers[0].get_json().get("field_stopped", [])

    def ended(self):
        """End the work as its page does, or by STOP ALL where no page has a way."""
        if self.end is None:
            return self.press()
        answer = self.request(self.end())
        self.over()
        return answer.status_code


def older(path, **fields):
    """The request an older page sends."""
    return lambda: (path, fields, {})


def pressed(desk: Bench, what, *, reviewed=True, **fields):
    """The request a page of the workspace sends for a command or an offer, its review
    confirmed when it has one."""
    name, fixed = (what, {}) if isinstance(what, str) else (what["$offer"], what["fixed"])
    snapshot = desk.snapshot()
    schema = next(row for row in snapshot["commands"] if row["id"] == name)["requestSchema"]
    event = dict(id=name, registryRevision=snapshot["revision"], documentId=desk.document,
                 revision=desk.boot["revision"], request=dict.fromkeys(schema) | fixed | fields)
    headers = {envelope.REQUEST_HEADER: secrets.token_hex(8)}
    if reviewed:
        asked = desk.client.post(INVOKE, json=event, headers=headers | {"X-CSRF-Token": desk.csrf})
        assert asked.status_code == 428, asked.json
        headers |= {"X-Workspace-Decision": asked.json["decision"], "X-Workspace-Confirm": "true"}
    return INVOKE, event, headers


def refused(answer, words):
    assert answer.status_code == 409, answer.json
    assert words in answer.json.values(), answer.json


DOORS = {}


def way(name):
    return lambda opener: DOORS.setdefault(name, contextmanager(opener))


# A scanner run.

FIRST, SECOND = "001122334455", "aabbccddeeff"


def sent(boards, *names):
    """The lines written to the boards that carry one of these commands."""
    return [line for line in boards.written if line[1:].partition("*")[0].split(",")[0] in names]


@way("scanner run")
def scanner_run(request):
    boards = request.getfixturevalue("rig")
    opened(boards)
    run = boards.field.service("scanners")
    yield Door(boards.client, "scanner run",
               older("/api/scanners/run", action="start", country="US"),
               run.running, lambda: sent(boards, "PLAN", "START"), "scanners",
               older("/api/scanners/run", action="stop"))


class Silent(Ticket):
    """The answer of a board that says nothing. The wait for it ends when the test lets it."""

    def __init__(self):
        super().__init__("unanswered")
        self.asked, self.over = threading.Event(), threading.Event()

    def wait(self, timeout):
        self.asked.set()
        assert self.over.wait(WAIT)
        return self.state


def test_a_stop_does_not_wait_for_the_boards_after_the_one_that_is_silent():
    silent = Silent()
    links = Links({(FIRST, "START"): silent})
    run = ScannerRun(links, real_registry(FIRST, SECOND, "0a0b0c0d0e0f", "0a0b0c0d0e10"), None)
    starting = threading.Thread(target=run.start, args=(None, {"country": "US"}))
    starting.start()
    assert silent.asked.wait(WAIT)
    stopping = threading.Thread(target=run.stop)
    stopping.start()
    told = run._halt.wait(5)
    silent.over.set()
    stopping.join(WAIT)
    starting.join(WAIT)

    assert told, "the stop waited for the round"
    assert [(name, command) for name, command, _, _ in links.calls] == [
        (FIRST, "PLAN"), (FIRST, "START"), (FIRST, "STOP")]
    assert not run.running() and run._worker is None


def test_a_run_stopped_before_its_worker_says_that_it_did_not_start():
    links = Links()
    run = ScannerRun(links, real_registry(FIRST), None)
    first_round = run._reconcile

    def round_then_stop():
        first_round()
        run.stop()
    run._reconcile = round_then_stop

    said = run.start(None, {"country": "US"})

    assert (said["ok"], said["reason"]) == (False, "Stopped while the boards were being started.")
    assert not said["running"] and run._worker is None
    assert [command for _, command, _, _ in links.calls] == ["PLAN", "START", "STOP"]


# A command for one scanner board or its hub.

OVERTAKEN = safety.STOPPED_FIRST.format("command")
CONTROL, HUB = f"/api/scanners/nodes/{BOARD}/control", "/api/scanners/hub"


def on_board(name):
    return lambda boards: pressed(page(boards), fleet(boards, BOARD)["detail"][name])


def light(boards):
    return pressed(page(boards), "scanners.light", id=BOARD, light="none")


def on_hub(name):
    return lambda boards: pressed(page(boards), radio(page(boards))[name])


def on_wired(name):
    return lambda boards: pressed(page(boards), radio(page(boards))["wired"][0][name])


def on_member(name):
    return lambda boards: pressed(page(boards), radio(page(boards))["members"][0][name])


def asked(path, **fields):
    return lambda boards: (path, fields, {})


def nothing(boards):
    pass


def request_to_join(boards):
    told(boards, "request")


def member(boards):
    told(boards, "duplicate")
    told(boards, "member")
    boards.devices["COM7"].refuses.clear()


#: Each command that begins something: what the hub hears first, the request, the line it writes.
BEGINS = {
    "identify": (nothing, asked(CONTROL, action="identify"), "IDENT"),
    "identify, page": (nothing, on_board("identify"), "IDENT"),
    "light": (nothing, asked(CONTROL, action="light", args={"kind": "none"}, confirm=True), "LED"),
    "light, page": (nothing, light, "LED"),
    "make": (nothing, asked(HUB, action="make", port="COM7", confirm=True), "HUB"),
    "make, page": (lambda boards: boards.field.service("qm_hub")._clear_hub(), on_wired("make"),
                   "HUB"),
    "pair": (nothing, asked(HUB, action="pair", seconds=60, confirm=True), "PAIR"),
    "pair, page": (nothing, on_hub("pair"), "PAIR"),
    "admit": (request_to_join, asked(HUB, action="admit", id=CHILD, confirm=True), "ADMIT"),
    "admit, page": (request_to_join, on_member("admit"), "ADMIT"),
    "check": (member, asked(HUB, action="hello", id=CHILD, confirm=True), "TO"),
    "check, page": (member, on_member("check"), "TO"),
}
#: Each command that ends something, or changes what runs already.
ENDS = {
    "stop": (nothing, asked(CONTROL, action="stop"), "STOP"),
    "stop, page": (nothing, lambda boards: pressed(page(boards), "scanners.stop", reviewed=False,
                                                   id=BOARD), "STOP"),
    "restart": (nothing, asked(CONTROL, action="restart", confirm=True), "REBOOT"),
    "restart, page": (nothing, on_board("restart"), "REBOOT"),
    "forget": (member, asked(HUB, action="forget", id=CHILD, confirm=True), "FORGET"),
    "forget, page": (member, on_member("forget"), "FORGET"),
    "unpair": (nothing, asked(HUB, action="unpair", id=BOARD, confirm=True), "UNPAIR"),
    "unpair, page": (nothing, on_wired("unpair"), "UNPAIR"),
    "close pairing": (nothing, asked(HUB, action="pair", seconds=0, confirm=True), "PAIR"),
    "close pairing, page": (nothing, on_hub("closePairing"), "PAIR"),
}


@pytest.fixture
def boards(rig):  # noqa: F811
    make_hub(rig)
    return rig


class BoardStop(Sender):
    """Sends a request during whose body a stop for one board is pressed."""
    port = "COM7"

    def _stop_all(self):
        self.answers.append(self.other.post(
            INTENT, json={"verb": "stop_all", "ports": [self.port]}, headers=self.headers))


def command(boards, row, *, stopped, sender=Sender):
    """Send the command of *row*. Gives its answer and the lines of its kind it wrote."""
    hears, request, line = row
    hears(boards)
    path, fields, headers = request(boards)
    before = len(sent(boards, line))
    answer = sender(boards.app, boards.client)(path, fields, stopped=stopped, headers=headers)
    return answer, sent(boards, line)[before:]


@pytest.mark.parametrize("row", BEGINS.values(), ids=BEGINS)
def test_a_command_whose_body_arrives_during_stop_all_is_not_written(boards, row):
    answer, lines = command(boards, row, stopped=True)

    refused(answer, OVERTAKEN)
    assert lines == []
    assert answer.json.get("state", "unsent") == "unsent"

    again, lines = command(boards, row, stopped=False)
    assert again.status_code == 200, again.json
    assert len(lines) == 1


@pytest.mark.parametrize("row", BEGINS.values(), ids=BEGINS)
def test_only_the_ask_before_the_write_holds_a_command_back(boards, row):
    with patch.object(Admission, "refusal", lambda self, port, what: ""):
        answer, lines = command(boards, row, stopped=True)

    assert answer.status_code == 200, answer.json
    assert len(lines) == 1


@pytest.mark.parametrize("row", ENDS.values(), ids=ENDS)
def test_a_command_that_ends_something_is_written_after_stop_all(boards, row):
    answer, lines = command(boards, row, stopped=True)

    assert answer.status_code == 200, answer.json
    assert len(lines) == 1


@pytest.mark.parametrize("name", ["identify", "check"])
def test_a_stop_for_the_port_holds_the_command_and_one_for_another_port_does_not(boards, name):
    boards.attach("COM8", "0a0b0c0d0e10")

    answer, lines = command(boards, BEGINS[name], stopped=True, sender=BoardStop)
    # The board behind the hub is reached by the hub's port.
    refused(answer, safety.STOPPED_BOARD.format("COM7", "command"))
    assert lines == []

    with patch.object(BoardStop, "port", "COM8"):
        answer, lines = command(boards, BEGINS[name], stopped=True, sender=BoardStop)
    assert answer.status_code == 200, answer.json
    assert len(lines) == 1


@pytest.mark.parametrize("name", ["pair", "pair, page"])
def test_a_command_that_waits_for_its_port_when_stop_all_comes_reads_unsent(boards, name):
    path, fields, headers = BEGINS[name][1](boards)
    held, free = threading.Event(), threading.Event()

    def run():
        with boards.dm.hold("COM7", boards.dm.bind("COM7")):
            held.set()
            assert free.wait(WAIT)

    with ThreadPoolExecutor(3) as pool:
        running = pool.submit(run)
        assert held.wait(WAIT)
        try:
            asking = pool.submit(Sender(boards.app, boards.client), path, fields, stopped=False,
                                 headers=headers)
            soon(lambda: boards.links._links["COM7"].waiting or asking.done())
            ticket, = boards.links._links["COM7"].waiting
            stopping = pool.submit(Sender(boards.app, boards.client)._stop_all)
            soon(lambda: ticket.done)
        finally:
            free.set()
        running.result(WAIT)
        stopping.result(WAIT)
        answer = asking.result(WAIT)

    refused(answer, OVERTAKEN)
    assert (ticket.state, ticket.detail) == ("unsent", OVERTAKEN)
    assert sent(boards, "PAIR") == [] and link.NOT_ANSWERED not in answer.get_data(as_text=True)


# A session with a partner's hub.

@way("partner session")
def partner_session(request):
    boards = request.getfixturevalue("rig")
    hub = boards.field.service("qm_hub")
    yield Door(boards.client, "partner session",
               lambda: pressed(page(boards), "partners.start", mode="Biscuit", label="East"),
               hub.running, lambda: (hub._partners.mode, hub._partners.label), "qm_hub",
               lambda: pressed(page(boards), "partners.stop", reviewed=False), sender=Known)


def asked_while(lock, field):
    """Whether STOP ALL told the field services while another thread holds *lock*."""
    with lock:
        asking = threading.Thread(target=field.ask_to_stop)
        asking.start()
        asking.join(5)
        told_at_once = not asking.is_alive()
    asking.join(WAIT)
    settle(field)
    return told_at_once


def test_stop_all_does_not_wait_for_the_hub_to_save(rig):  # noqa: F811
    hub = rig.field.service("qm_hub")

    assert asked_while(hub._lock, rig.field)


def test_stop_all_does_not_wait_for_the_capture_to_look_up_an_account():
    with packets.capture() as (_, _, service, field):
        assert asked_while(service.lock, field)


# Aircraft reception. The fresh local feed is made stale, so a start claims the receiver.

AIRCRAFT = "aircraft"


def listening(d):
    return (d.air._viewer, d.owner.owner_of(receiver(0).id), d.air._captures.list())


def flights(desk, command, **fields):
    return pressed(Bench(desk.client, AIRCRAFT), "aircraft." + command, reviewed=False, **fields)


def reception(d):
    path, fields, headers = flights(d, "reception", selected="")
    send = Sender(d.client.application, d.client)
    return send(path, fields, stopped=False, headers=headers).json["result"]


@contextmanager
def sky(request):
    with offline(request.getfixturevalue("tmp_path")) as d:
        document(d, 31)
        yield d


@way("aircraft source")
def aircraft_source(request):
    with sky(request) as d:
        yield Door(d.client, "aircraft source", older("/api/aircraft/viewer", source="auto"),
                   d.air.running, lambda: listening(d), "aircraft",
                   older("/api/aircraft/viewer/stop"))


@way("aircraft source, page")
def aircraft_source_page(request):
    with sky(request) as d:
        yield Door(d.client, "aircraft source", lambda: flights(d, "listen", source="auto"),
                   d.air.running, lambda: listening(d), "aircraft",
                   lambda: flights(d, "detachViewer", viewer=reception(d)["viewer"]))


@way("aircraft source, shared with a drive")
def aircraft_source_shared(request):
    with sky(request) as d:
        def share():
            if not d.drive.running():
                drive(d)
            return flights(d, "share", drive=reception(d)["drive"])
        yield Door(d.client, "aircraft source", share, lambda: d.air._viewer,
                   lambda: d.air._viewer, "aircraft",
                   lambda: flights(d, "detachViewer", viewer=reception(d)["viewer"]),
                   sender=Known)


# A recording of the aircraft heard.

def recording(d):
    return d.air._captures.status()["active"]


def files(d):
    return sorted(path.name for path in d.air._captures.root.glob("*"))


def record(d, *, joining=False):
    """The request of the Captures panel, for a viewer's feed or a drive's."""
    if joining and not d.drive.running():
        drive(d)
    if not joining and not d.air._viewer:
        assert d.air.start_viewer("auto")["ok"]
    # The panel offers a recording once the receiver is heard.
    soon(lambda: d.air.status()["listening"])
    desk = Bench(d.client, AIRCRAFT)
    session = desk.send(recordings.LIST, order="newest").result["input"]["session"]
    return pressed(desk, recordings.START, session=session)


def finish(d):
    desk = Bench(d.client, AIRCRAFT)
    key = desk.send(recordings.LIST, order="newest").result["progress"]["record"]
    return pressed(desk, recordings.FINISH, reviewed=False, record=key)


@way("aircraft capture")
def aircraft_capture(request):
    with sky(request) as d:
        def ask():
            if not d.air._viewer:
                assert d.air.start_viewer("auto")["ok"]
            return older("/api/aircraft/capture", on=True)()
        yield Door(d.client, "aircraft capture", ask, lambda: recording(d), lambda: files(d),
                   "aircraft", older("/api/aircraft/capture", on=False), sender=Known)


@way("aircraft capture, page")
def aircraft_capture_page(request):
    with sky(request) as d:
        yield Door(d.client, "aircraft capture", lambda: record(d), lambda: recording(d),
                   lambda: files(d), "aircraft", lambda: finish(d), sender=Known)


@pytest.fixture
def heard(request):
    with sky(request) as d:
        yield d


def test_a_recording_that_would_join_a_drive_after_stop_all_joins_nothing(heard):
    path, fields, headers = record(heard, joining=True)

    answer = Known(heard.client.application, heard.client)(path, fields, stopped=True,
                                                            headers=headers)

    refused(answer, safety.STOPPED_FIRST.format("aircraft source"))
    assert not heard.air._viewer and files(heard) == []


def test_a_join_is_undone_when_stop_all_comes_before_its_recording(heard):
    path, fields, headers = record(heard, joining=True)
    join = heard.air.start_viewer
    send = Known(heard.client.application, heard.client)

    def join_then_press(*args, **options):
        joined = join(*args, **options)
        assert joined["viewer"]
        send._stop_all()
        send.answers.clear()
        return joined

    with patch.object(heard.air, "start_viewer", join_then_press):
        answer = send(path, fields, stopped=False, headers=headers)

    refused(answer, safety.STOPPED_FIRST.format("aircraft capture"))
    assert not heard.air._viewer and heard.air._drive and files(heard) == []


def test_a_recording_asked_for_while_the_receiver_closes_leaves_no_file(heard):
    seed(heard.air._captures, 1735689600)
    kept = files(heard)
    closing, gone = threading.Event(), threading.Event()

    class Slow(aircraft.Feed):
        """A decoder that takes its time to end."""

        def run(self, source, receiver_id, driving):
            self.stop.wait()
            closing.set()
            assert gone.wait(WAIT)

    with patch.object(aircraft, "Feed", Slow):
        assert heard.air.start_viewer("auto")["ok"]
        ending = threading.Thread(target=heard.air.cancel_all)
        ending.start()
        assert closing.wait(WAIT)
        try:
            said = heard.air.capture(True)
            held = files(heard)
        finally:
            gone.set()
        ending.join(WAIT)

    assert (said["ok"], said["reason"]) == (False, "Aircraft reception is closing.")
    assert kept and held == files(heard) == kept


# A packet capture.

@way("packet capture")
def packet_capture(request):
    with packets.capture() as (client, _, service, _):
        def ask():
            desk = Bench(client, "capture-packets")
            listing = desk.send(packets.LIST).result
            adapter, = listing["interfaces"]
            return pressed(desk, packets.START, interface=adapter["id"], label=adapter["label"],
                           filter="udp", acknowledged=True, notice=listing["notice"],
                           destination=listing["destination"])
        yield Door(client, "packet capture", ask, service.running,
                   lambda: (service.source.opened.copy(), sorted(service.root.rglob("*"))),
                   "live_capture",
                   lambda: pressed(Bench(client, "capture-packets"), packets.STOP, reviewed=False,
                                   runId=service.latest.id),
                   over=lambda: service.latest and service.latest.thread.join(WAIT))


# The reports a board already gives, read by the page.

def board_feed(command, choose, page=lambda row: fleet_rig.HOME):
    def opener(request):
        with fleet_rig.desktop() as d:
            def ask():
                row = fleet_rig.post(d, fleet_rig.event_for(d)).json["result"]["devices"][0]
                event = fleet_rig.event_for(d, page(row))
                return INVOKE, event | dict(id=command, request=choose(row)), {}
            yield Door(d.client, "board feed", ask, d.source.running,
                       lambda: d.source.status()["running"], "boards")
    return opener


way("board feed")(board_feed("inventory.passiveSelection", lambda row: {"device": row["id"]}))
way("board feed, by its port")(board_feed(
    "inventory.passive", lambda row: {"mode": "passive", "port": row["port"]},
    lambda row: fleet_rig.HOME + "?pane=terminal&device=" + row["id"]))


def test_a_page_does_not_wait_for_another_start_to_take_the_board_feed():
    """A survey holds the gate as it waits for the feed's lock. A page that waited for the gate
    with that lock held would keep both for ever."""
    with fleet_rig.desktop() as d, ThreadPoolExecutor(1) as pool:
        event = fleet_rig.event_for(d)
        row = fleet_rig.post(d, event).json["result"]["devices"][0]
        event |= dict(id="inventory.passiveSelection", request={"device": row["id"]})
        with stop_gate.beginning(None):
            asking = pool.submit(fleet_rig.post, d, event)
            wait([asking], 5)
            at_once = asking.done()
        assert at_once and asking.result(WAIT).status_code == 200


@contextmanager
def boards_asked(point):
    """A page's start held up at *point*, and the calls that took the boards' reports."""
    with fleet_rig.desktop() as d, ThreadPoolExecutor(2) as pool:
        feed = d.field.ingestor.feed
        event = fleet_rig.event_for(d)
        row = fleet_rig.post(d, event).json["result"]["devices"][0]
        event |= dict(id="inventory.passiveSelection", request={"device": row["id"]})
        with patch.object(feed, "on", wraps=feed.on) as taken:
            stall = point(d.field)
            with stall.patch:
                asking = pool.submit(fleet_rig.post, d, event)
                assert stall.reached.wait(WAIT)
                try:
                    yield d, pool, asking, stall, taken, row
                finally:
                    stall.go.set()


def test_a_board_feed_overtaken_as_it_looks_for_its_board_never_listens():
    with boards_asked(looking) as (d, _, asking, stall, taken, _):
        named = d.field.ask_to_stop()
        stall.go.set()
        answer = asking.result(WAIT)

    refused(answer, safety.STOPPED_FIRST.format("board feed"))
    assert named == [] and not taken.called and d.source._run is None


def test_a_board_feed_that_stop_all_finds_as_it_begins_is_ended():
    with boards_asked(lambda field: Stall(field.ingestor.feed, "on")) as (
            d, _, asking, stall, _, _):
        named = d.field.ask_to_stop()
        stall.go.set()
        answer = asking.result(WAIT)
        settle(d.field)

        assert named == ["boards"] and answer.status_code == 200
        assert not d.source.running() and "drive road" not in [
            reader.name for reader in d.field.ingestor.feed._readers]


def test_a_board_feed_can_be_found_before_it_asks_for_stop_all():
    with fleet_rig.desktop() as d:
        found = []

        said = d.source.start(None, {}, stopped=lambda: found.append(d.source.running()))

        assert said["running"] and found == [True]
        d.source.stop()


def test_a_board_feed_that_cannot_listen_is_not_running():
    with fleet_rig.desktop() as d:
        d.source.start(None, {})
        d.source.stop()
        before = d.source._run

        with (patch.object(d.field.ingestor.feed, "on", side_effect=RuntimeError),
              pytest.raises(RuntimeError)):
            d.source.start(None, {})

        assert d.source._run is before and not d.source.running()


def test_a_survey_in_the_gate_and_a_page_with_the_feeds_lock_both_return():
    with boards_asked(looking) as (d, pool, asking, stall, _, row):
        entered = threading.Event()

        def survey():
            with stop_gate.beginning(None):
                entered.set()
                return d.source.start("survey", {"ports": [row["port"]]})
        surveying = pool.submit(survey)
        assert entered.wait(WAIT)
        stall.go.set()

        assert asking.result(WAIT).status_code == 200
        assert surveying.result(WAIT)["session_id"] is None


# A hunt.

@contextmanager
def hunting():
    with (finder_rig.simulated_radio(), finder_rig.nothing_opens(),
          bench.workspace_app() as app):
        services = app.extensions["cc_field"]
        finder_rig.seat(services)
        yield bench.signed_in(app, "evidence"), services._services["finder"]


@way("hunt")
def hunt(request):
    with hunting() as (desk, finder):
        yield Door(desk.client, "hunt", older("/api/alerts/finder", action="start", key=TAG),
                   finder.running, lambda: finder.key, "finder",
                   older("/api/alerts/finder", action="stop"))


@way("hunt, page")
def hunt_page(request):
    with hunting() as (desk, finder):
        yield Door(desk.client, "hunt",
                   lambda: pressed(desk, "finder.start", reviewed=False, kind="Bluetooth",
                                   address=TAG),
                   finder.running, lambda: finder.key, "finder",
                   lambda: pressed(desk, "finder.stop", reviewed=False))


def test_a_press_while_the_hunt_waits_for_its_lock_holds_it():
    with hunting() as (desk, finder):
        send = Known(desk.client.application, desk.client)
        lock = finder._lock

        class Pressed:
            def __enter__(self):
                if not send.answers:
                    send._stop_all()
                lock.acquire()

            def __exit__(self, *_):
                lock.release()

        path, fields, headers = pressed(desk, "finder.start", reviewed=False, kind="Bluetooth",
                                        address=TAG)
        with patch.object(finder, "_lock", Pressed()):
            answer = desk.client.post(path, json=fields, headers=headers | send.headers)

        refused(answer, safety.STOPPED_FIRST.format("hunt"))
        assert not finder.running()


# Every door above.

@pytest.fixture(params=DOORS)
def door(request):
    with DOORS[request.param](request) as made:
        yield made


def test_a_start_whose_body_arrives_during_stop_all_does_not_begin(door):
    before = door.left()

    answer = door.start(stopped=True)

    refused(answer, safety.STOPPED_FIRST.format(door.noun))
    door.over()
    assert not door.running() and door.left() == before


def test_a_start_let_in_first_is_named_by_stop_all_and_ends(door):
    assert door.start(stopped=False).status_code == 200
    assert door.running()

    assert door.service in door.press()

    assert not door.running()


def test_after_the_press_its_end_answers_and_the_same_start_begins(door):
    door.start(stopped=False)
    without = door.ended()
    door.press()

    answer = door.start(stopped=False)

    assert answer.status_code == 200, answer.json
    assert door.running()
    assert door.ended() == without
    assert not door.running()


def test_only_the_ask_at_the_start_holds_it_back(door):
    with patch.object(Admission, "__call__", lambda _: False):
        answer = door.start(stopped=True)

    assert answer.status_code == 200, answer.json


# A start whose device, lock or thread is slow while it begins.

class Stall:
    """Holds up the calls of *name* on *owner* that are *meant*, until it is let go."""

    def __init__(self, owner, name, meant=lambda *_: True):
        self.reached, self.go = threading.Event(), threading.Event()
        call = getattr(owner, name)

        def held(*args, **options):
            if meant(*args):
                self.reached.set()
                assert self.go.wait(WAIT)
            return call(*args, **options)
        self.patch = patch.object(owner, name, held)


def worker(name):
    return lambda field: Stall(threading.Thread, "start", lambda thread: thread.name == name)


def looking(field):
    """The feed's own look for its boards. The page looks too, without the feed's lock."""
    source = field.service("boards")
    return Stall(source, "connected", lambda *_: source._lock._is_owned())


#: The way in, where it stalls, and whether STOP ALL then finds the work begun. Otherwise the
#: start is refused.
STALLS = {
    "the link's listeners": (
        "scanner run", lambda field: Stall(field.service("scanners")._links, "on_record"), True),
    "the receiver's feed": (
        "aircraft source, page", lambda field: Stall(aircraft, "Feed"), False),
    "the receiver's thread": ("aircraft source", worker("aircraft"), True),
    "the capture's thread": ("packet capture", worker("local-capture"), True),
    "the boards' reports": (
        "board feed", lambda field: Stall(field.ingestor.feed, "on"), True),
    "the reports of one port": (
        "board feed, by its port", lambda field: Stall(field.ingestor.feed, "on"), True),
    "the boards connected": ("board feed", lambda field: looking(field), False),
    "whether one port is connected": (
        "board feed, by its port", lambda field: looking(field), False),
    "the older hunt's answer": (
        "hunt", lambda field: Stall(field.service("finder"), "read"), True),
    "the radios nearby": (
        "hunt, page", lambda field: Stall(field.service("finder"), "_row"), False),
    "the hunt's answer": (
        "hunt, page", lambda field: Stall(field.service("finder"), "look"), True),
}


@pytest.mark.parametrize(("name", "stalled", "begun"), STALLS.values(), ids=STALLS)
def test_a_start_that_stalls_holds_up_no_stop_and_does_not_outlive_it(
        request, name, stalled, begun):
    with DOORS[name](request) as door, ThreadPoolExecutor(1) as pool:
        field = door.client.application.extensions["cc_field"]
        send, asked = Sender(door.client.application, door.client), door.ask()
        stall = stalled(field)
        with stall.patch:
            starting = pool.submit(door.request, asked)
            assert stall.reached.wait(WAIT)
            try:
                if free := stop_gate._gate.acquire(timeout=5):
                    stop_gate._gate.release()
                    send._stop_all()
            finally:
                stall.go.set()
            answer = starting.result(WAIT)
        assert free, "the start kept STOP ALL waiting"
        settle(field)
        door.over()

        assert (door.service in send.answers[0].get_json().get("field_stopped", [])) == begun
        if not begun:
            refused(answer, safety.STOPPED_FIRST.format(door.noun))
        assert not door.running()


def test_a_receiver_told_to_stop_as_its_thread_starts_finds_the_stop(heard):
    stall = worker("aircraft")(None)
    with stall.patch, ThreadPoolExecutor(2) as pool:
        starting = pool.submit(heard.air.start_viewer, "auto")
        assert stall.reached.wait(WAIT)
        ending = pool.submit(heard.air.cancel_all)
        try:
            found = heard.air._stop.wait(5)
        finally:
            stall.go.set()
        starting.result(WAIT)
        ending.result(WAIT)

    assert found and not heard.air.running()


def test_a_capture_whose_thread_cannot_start_is_not_running():
    with packets.capture() as (_, _, service, _):
        with (patch.object(threading.Thread, "start", side_effect=RuntimeError),
              pytest.raises(RuntimeError)):
            service.start("owner", Mock(), "udp")

        assert not service.running() and service.latest is None


@pytest.mark.parametrize(("path", "starts", "stops"), [
    ("/api/scanners/run", {"action": "start"}, {"action": "stop"}),
    (f"/api/scanners/nodes/{BOARD}/control", {"action": "identify"}, {"action": "stop"}),
    ("/api/scanners/hub", {"action": "pair", "confirm": True}, None),
    ("/api/aircraft/viewer", {"source": "auto"}, None),
    ("/api/aircraft/capture", {"on": True}, {"on": False}),
    ("/api/alerts/finder", {"action": "start", "key": BOARD}, {"action": "stop"}),
])
def test_a_locked_gate_still_answers_first(ws, path, starts, stops):  # noqa: F811
    wrong()

    assert ws.post(path, starts).status_code == 423
    if stops is not None:
        assert ws.post(path, stops).status_code != 423
