"""A receiver, a listener or a recording asked for before STOP ALL does not begin after it."""

import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.core import stop_gate
from src.core.hostradio import deepscan
from src.core.sdr import calibration, discovery, recordings, runner, spectrum
from src.core.sdr import owner as receivers
from src.ui.web import hostradio_api, sdr_listen_api
from tests.survey_rig import Radios
from tests.test_sdr_api import STICK, radio  # noqa: F401
from tests.test_stop_all_app_work import WAIT, context, settle
from tests.test_stop_gate import Press
from tests.workspace import test_audio_files as logged_audio
from tests.workspace import test_parity_audio_recording as session_audio
from tests.workspace import test_parity_hardware_changes as changes
from tests.workspace import test_receiver_checks as checks
from tests.workspace import test_wire_listen_live as listening
from tests.workspace import test_wire_spectrum_live as sweeps
from tests.workspace.bench import Bench

TONE = struct.pack("<hh", 900, 1100) * 240
LISTEN = "/api/sdr/listen"
RECEIVER = "/api/sdr/receivers/" + STICK.id
#: What a person calls each start of the older radio pages, its request, and the program it runs.
STARTS = {
    "sensor decoder": ("/api/sdr/jobs", dict(decoder="rtl_433", receiver_id=STICK.id), "rtl_433"),
    "listening session": (LISTEN, dict(receiver_id=STICK.id, freq_hz=100_000_000, mode="wfm",
                                       acknowledged=True), "rtl_fm"),
    "spectrum sweep": ("/api/sdr/spectrum", dict(receiver_id=STICK.id, start_hz=88_000_000,
                                                 stop_hz=108_000_000, bin_hz=200_000), "rtl_power"),
    "receiver check": (RECEIVER + "/check", None, "check"),
    "clock measurement": (RECEIVER + "/calibrate", None, "measure"),
}


def sentence(what):
    return (f"STOP ALL was pressed before this {what} could start. "
            "It was not started and sent nothing.")


def press(ctx):
    ctx.ask_to_stop()
    settle(ctx)


@pytest.fixture
def desk():
    owner = receivers.ReceiverOwner()
    return owner, context(receiver_owner=owner)


def test_a_claim_asked_for_before_stop_all_is_refused(desk):
    owner, ctx = desk
    before = ctx.admit()
    press(ctx)
    with pytest.raises(receivers.Overtaken) as refused:
        owner.claim(STICK.id, "late", stopped=before, what="receiver check")
    assert str(refused.value) == sentence("receiver check")
    assert not owner.leases() and owner.owner_of(STICK.id) is None

    claim = owner.claim(STICK.id, "after", stopped=ctx.admit())
    with pytest.raises(receivers.Overtaken):
        owner.claim(STICK.id, "late", stopped=before)
    with pytest.raises(receivers.Busy, match="in use"):
        owner.claim(STICK.id, "another", stopped=ctx.admit())
    owner.claim("hackrf:1", "unasked")
    press(ctx)
    assert claim.cancel.is_set()

    owner.close()
    with pytest.raises(receivers.Busy, match="closed"):
        owner.claim("other:1", "late", stopped=before)


@pytest.mark.parametrize("let_in", [False, True])
def test_a_press_never_waits_for_a_claim_and_one_of_them_sees_the_other(desk, let_in):
    owner, ctx = desk
    admission = ctx.admit()
    asked, go = Event(), Event()

    def stopped():
        early = admission()
        asked.set()
        assert go.wait(WAIT)
        return early if let_in else admission()

    with ThreadPoolExecutor(2) as pool:
        claim = pool.submit(owner.claim, STICK.id, "job", stopped=stopped)
        try:
            assert asked.wait(WAIT)
            pool.submit(ctx.ask_to_stop).result(WAIT)
            stop, = ctx._stopping["receiver_owner"]
            assert stop.name == "stop-receiver_owner" and stop.is_alive()
        finally:
            go.set()
        if let_in:
            held = claim.result(WAIT)
            settle(ctx)
            assert held.cancel.is_set()
        else:
            with pytest.raises(receivers.Overtaken):
                claim.result(WAIT)
            settle(ctx)
            assert not owner.leases()


@pytest.fixture
def web(radio, monkeypatch, tmp_path):  # noqa: F811
    """The routes of the older radio pages. STOP ALL lands in a request hook, once the address
    was matched and before the view runs, when *land* says so."""
    client, ctx, owner, store = radio
    app = client.application
    sdr_listen_api.register(app, ctx)
    hostradio_api.register(app, ctx)
    ran, landing = Queue(), []
    rig = SimpleNamespace(client=client, ctx=ctx, owner=owner, ran=ran, files=tmp_path,
                          land=lambda: landing.append(lambda: press(ctx)))

    @app.before_request
    def stop_all_lands():
        if landing:
            landing.pop()()

    def run(argv, *, should_cancel, on_bytes, on_line):
        if argv[0] == "rtl_fm":
            rig.feed = on_bytes
            on_bytes(TONE)
            ran.put(argv[0])
            next(iter(owner._claims[STICK.id])).cancel.wait()
        else:
            ran.put(argv[0])
        return runner.EndInfo(0, True, False, "", 0)

    def report(program):
        ran.put(program)
        return dict(ok=True, detail="Stable.", readings=6, ppm_applied=0, ppm_pending=None)

    def idle():
        assert ran.empty() and not owner.leases() and not store.create.called
        assert not ctx.service("listen").running() and not ctx.service("sdr").jobs()
        assert not client.get("/api/sdr/state").json["operations"]
        assert set(threading.enumerate()) <= before
        assert not [path for path in tmp_path.rglob("*") if path.is_file()]
        return True

    rig.idle = idle
    ctx.work_dispatch.side_effect = lambda *work: ran.put("rtl_433")
    monkeypatch.setattr(runner, "run_program", run)
    monkeypatch.setattr(calibration, "select_receiver", lambda key: STICK)
    monkeypatch.setattr(discovery, "check", lambda device: report("check"))
    monkeypatch.setattr(calibration, "measure", lambda key, **kw: report("measure"))
    before = set(threading.enumerate())
    try:
        yield rig
    finally:
        ctx.close_all()


@pytest.mark.parametrize("what", STARTS)
def test_a_radio_page_start_is_refused_after_stop_all_and_goes_when_sent_again(web, what):
    path, body, program = STARTS[what]
    web.land()
    late = web.client.post(path, json=body)
    says = {"message": sentence(what)} | ({} if path == LISTEN else {"error": "stopped"})
    assert (late.status_code, late.json) == (409, says) and web.idle()
    web.ctx.audit.assert_not_called()

    again = web.client.post(path, json=body)
    assert again.status_code in (200, 202), again.json
    assert web.ran.get(timeout=WAIT) == program


def test_a_decoder_start_asks_before_it_looks_for_receivers_and_again_at_the_claim(
        web, monkeypatch):
    path, body, _ = STARTS["sensor decoder"]
    looked = []
    monkeypatch.setattr(discovery, "list_receivers", lambda: looked.append(1) or [STICK])
    web.land()
    assert web.client.post(path, json=body).status_code == 409 and not looked

    def press_while_looking():
        press(web.ctx)
        return [STICK]

    monkeypatch.setattr(discovery, "list_receivers", press_while_looking)
    late = web.client.post(path, json=body)
    assert (late.status_code, late.json["message"]) == (409, sentence("sensor decoder"))
    assert web.idle()


def by_name(web, path, body):
    """The answer of the view at *path*, entered by its name without the request's place."""
    app = web.client.application
    with app.test_request_context(path, method="POST", json=body, base_url="http://localhost",
                                  environ_base=web.client.environ_base) as entered:
        view = app.view_functions[entered.request.endpoint]
        return app.make_response(view(**entered.request.view_args))


@pytest.mark.parametrize("what", STARTS)
def test_a_start_entered_by_name_without_its_place_is_refused(web, what):
    path, body, _ = STARTS[what]
    late = by_name(web, path, body)
    assert (late.status_code, late.json["message"]) == (409, sentence(what)) and web.idle()


@pytest.mark.parametrize("what", ["sensor decoder", "listening session"])
def test_a_stop_on_a_radio_page_answers_after_stop_all(web, what):
    path, body, _ = STARTS[what]
    job = web.client.post(path, json=body).json["id"]
    web.ran.get(timeout=WAIT)
    web.land()
    stopped = web.client.post(f"{path}/{job}/stop")
    assert stopped.status_code == 200
    if path == LISTEN:
        assert stopped.json == {"ok": True, "file": None}
    else:
        assert stopped.json["state"] == "stopping"


@pytest.fixture
def host(web, monkeypatch):
    """This computer's radios behind the same routes, with no adapter and no tool."""
    radios = Radios(monkeypatch)
    opened = AsyncMock()
    monkeypatch.setattr("bleak.BleakScanner.start", opened)
    web.ctx._services.update(radios.services(web.ctx))
    web.ctx._attempted.update(web.ctx._services)
    web.ctx.service("hostradio").adapters(refresh=True)
    return web, radios, opened


def test_host_bluetooth_is_refused_after_stop_all_and_goes_when_sent_again(host):
    web, _, opened = host
    bluetooth = web.ctx.service("host_ble")
    web.land()
    late = web.client.post("/api/hostradio/ble", json={"action": "on"})
    assert (late.status_code, late.json["reason"]) == (409, sentence("Bluetooth scan"))
    bluetooth._thread.join(WAIT)
    assert not bluetooth.running() and not opened.called

    assert web.client.post("/api/hostradio/ble", json={"action": "on"}).status_code == 200
    assert bluetooth.running()
    web.land()
    assert web.client.post("/api/hostradio/ble", json={"action": "off"}).status_code == 200


def test_a_host_radio_entered_by_name_without_its_place_is_refused(host):
    web, radios, opened = host
    for path, body, what in (("ble", {"action": "on"}, "Bluetooth scan"),
                             ("deepscan", {"action": "start"}, "deep scan")):
        late = by_name(web, "/api/hostradio/" + path, body)
        assert (late.status_code, late.json["reason"]) == (409, sentence(what))
    web.ctx.service("host_ble")._thread.join(WAIT)
    assert not opened.called and not radios.captures


def test_deep_scan_is_refused_after_stop_all_and_goes_when_sent_again(host, monkeypatch):
    web, radios, _ = host
    scan, start = web.ctx.service("deepscan"), {"action": "start", "adapter": "auto"}
    probes = []

    def privilege(iw, tshark):
        probes.append(iw)
        # The view holds the radios here, so their stop ends only after it answered.
        if len(probes) == 1:
            web.ctx.ask_to_stop()
        return ""

    monkeypatch.setattr(deepscan, "_privilege", privilege)
    for probed in (0, 1):
        if not probed:
            web.land()
        late = web.client.post("/api/hostradio/deepscan", json=start)
        settle(web.ctx)
        assert (late.status_code, late.json["reason"]) == (409, sentence("deep scan"))
        assert len(probes) == probed, "The adapter was looked at before the refusal"
        assert not scan.running() and not scan.readers() and not radios.captures

    again = web.client.post("/api/hostradio/deepscan", json=start)
    assert again.status_code == 200 and scan.running() and radios.captures == 1, again.json
    web.land()
    assert web.client.post("/api/hostradio/deepscan", json={"action": "stop"}).status_code == 200


def test_a_deep_scan_that_waited_for_the_radios_asks_before_it_looks_at_them(host, monkeypatch):
    web, radios, _ = host
    looked, control = [], hostradio_api.radio_control

    class Busy:
        """Another start has the radios until STOP ALL was pressed."""

        def __enter__(self):
            press(web.ctx)
            control.acquire()

        def __exit__(self, *error):
            control.release()

    monkeypatch.setattr(deepscan, "_tshark", lambda ctx: looked.append(1) or ("tshark", ""))
    monkeypatch.setattr(hostradio_api, "radio_control", Busy())
    late = web.client.post("/api/hostradio/deepscan", json={"action": "start", "adapter": "auto"})
    assert (late.status_code, late.json["reason"]) == (409, sentence("deep scan"))
    assert not looked and not radios.captures


@pytest.fixture
def session(web):
    """A listening session that hears audio, and the address its recording is asked for at."""
    web.job = web.client.post(LISTEN, json=STARTS["listening session"][1]).json["id"]
    web.ran.get(timeout=WAIT)
    web.record = lambda **body: web.client.post(f"{LISTEN}/{web.job}/record", json=body)
    web.library = web.files / "recordings"
    return web


def deaf(ctx):
    """The services have not heard of the press yet, so the session still runs."""
    return patch.multiple(ctx.service("listen"), cancel_overtaken=lambda: None), patch.object(
        ctx.service("receiver_owner"), "cancel_overtaken")


@pytest.mark.parametrize("told", [True, False])
def test_a_recording_is_refused_after_stop_all(session, told):
    on = dict(on=True, acknowledged=True)
    listen, owner = deaf(session.ctx)
    session.land()
    with nullcontext() if told else listen, nullcontext() if told else owner:
        late = session.record(**on)
    assert (late.status_code, late.json) == (409, {"message": sentence("recording")})
    snapshot = session.ctx.service("listen").snapshot(session.job)
    assert snapshot.record is None and snapshot.last_file is None and not session.library.exists()
    if told:
        return

    session.feed(TONE)
    record = session.record(**on).json["record"]
    session.land()
    with listen, owner:
        assert session.record(**on).json == {"ok": True, "record": record}
    session.land()
    ended = session.record(on=False)
    assert (ended.status_code, ended.json) == (200, {"ok": True})


def test_a_recording_entered_by_name_without_its_place_is_refused(session):
    session.feed(TONE)
    late = by_name(session, f"{LISTEN}/{session.job}/record", dict(on=True, acknowledged=True))
    assert (late.status_code, late.json) == (409, {"message": sentence("recording")})
    assert session.ctx.service("listen").snapshot(session.job).record is None


@pytest.mark.parametrize("told", [True, False])
def test_a_recording_that_meets_stop_all_at_its_writer_leaves_no_file(session, monkeypatch, told):
    listen, service = session.ctx.service("listen"), session.ctx
    make, made = recordings.Writer, []

    def writer(*args):
        made.append(make(*args))
        ignored = deaf(service)
        with nullcontext() if told else ignored[0], nullcontext() if told else ignored[1]:
            press(service)
        return made[0]

    monkeypatch.setattr(recordings, "Writer", writer)
    session.feed(TONE)
    with pytest.raises(receivers.Overtaken, match="this recording could start"):
        listen.record(session.job, True, stopped=service.admit())
    assert made[0]._thread.ident is None and listen.snapshot(session.job).record is None
    assert list(session.library.iterdir()) == []


@contextmanager
def overtaken(field, *, told=True):
    """STOP ALL is pressed right after the place of each request is taken. Without *told*, the
    services have not heard of it when the request goes on."""
    admit = field.admit

    def then_press():
        place = admit()
        press(field)
        return place

    listen, owner = (nullcontext(), nullcontext()) if told else deaf(field)
    with patch.object(field, "admit", then_press), listen, owner:
        yield


def confirmed(send, command, request):
    review = send(command, request)
    assert review.status_code == 428, review.json
    return send(command, request, review.json["decision"])


@pytest.mark.parametrize("mode,hz,what", [("wfm", 99_500_000, "listening session"),
                                          ("rtl_433", 433_920_000, "sensor decoder")])
def test_listen_refuses_a_start_after_stop_all(tmp_path, mode, hz, what):
    with listening.desktop() as desk, listening.receivers(desk, tmp_path) as ready:
        receiver, = desk.send("listen.discover").json["result"]["receivers"]
        request = dict(receiver=receiver["key"], mode=mode, freq_hz=hz
                       ) | listening.acknowledged(hz, mode)
        with overtaken(desk.field):
            late = confirmed(desk.send, "listen.start", request)
        assert (late.status_code, late.json.get("error")) == (409, sentence(what))
        assert not ready.is_set() and not desk.owner.leases()
        assert not desk.audio.running() and not desk.decoder.jobs()
        assert confirmed(desk.send, "listen.start", request).status_code == 200
        assert ready.wait(WAIT)


def test_spectrum_refuses_a_sweep_after_stop_all(tmp_path):
    with patch.object(spectrum.install, "sdr_dir", return_value=tmp_path), sweeps.desktop() as desk:
        request = sweeps.plan(desk)
        desk.run.return_value = runner.EndInfo(0, True, False, "", 0)
        with overtaken(desk.client.application.extensions["cc_field"]):
            late = confirmed(desk.post, "measure", request)
        assert (late.status_code, late.json.get("error")) == (409, sentence("spectrum sweep"))
        desk.run.assert_not_called()
        assert not desk.owner.leases() and not list(tmp_path.iterdir())
        assert confirmed(desk.post, "measure", request).status_code == 200
        desk.run.assert_called_once()


@pytest.mark.parametrize("at_claim", [False, True])
@pytest.mark.parametrize("check,what", [("health", "receiver check"),
                                        ("clock", "clock measurement")])
def test_receivers_refuses_a_check_after_stop_all(tmp_path, check, what, at_claim):
    with checks.desktop(tmp_path) as (client, _, samples, owner):
        field, bench = client.application.extensions["cc_field"], Bench(client, "receivers")
        options = bench.send(checks.PREFIX + "find").result
        request = dict(ticket=options["ticket"], receiver=options["devices"][0]["key"], check=check)
        claim = owner.claim

        def press_first(*args, **kwargs):
            press(field)
            return claim(*args, **kwargs)

        with patch.object(owner, "claim", press_first) if at_claim else overtaken(field):
            late = bench.send(checks.PREFIX + "start", **request)
        assert (late.status, late.reason) == (409, sentence(what))
        assert not samples.started and not owner.leases()

        row = bench.send(checks.PREFIX + "start", **request).result
        while row["state"] == "running":
            row = bench.send(checks.PREFIX + "progress", ticket=request["ticket"],
                             after=row["readings"]).result
        assert row["state"] == "released" and row[check]["ok"] and samples.started


def test_a_receiver_checked_again_after_a_change_is_refused_after_stop_all():
    with changes.desktop() as desk:
        bench = Bench(desk.client, "receivers")
        first = bench.send(changes.COMMAND, receiver="").result["devices"][0]["key"]
        desk.devices.reset_mock()
        with overtaken(desk.client.application.extensions["cc_field"]):
            late = bench.send(changes.COMMAND, receiver=first)
            assert (late.status, late.reason) == (409, sentence("receiver check"))
            assert not desk.devices.called, "The receivers were looked for before the refusal"
            assert bench.send(changes.COMMAND, receiver="").state == "done"

        def press_while_looking():
            press(desk.client.application.extensions["cc_field"])
            return desk.devices.return_value

        desk.devices.side_effect = press_while_looking
        late = bench.send(changes.COMMAND, receiver=first)
        desk.devices.side_effect = None
        assert (late.status, late.reason) == (409, sentence("receiver check"))
        assert not desk.capture.called and not desk.owner.leases()
        assert bench.send(changes.COMMAND, receiver=first).state == "done"
        desk.capture.assert_called_once()


@pytest.mark.parametrize("command,rows,finish", [
    (session_audio.BEGIN, "rows", session_audio.END),
    (logged_audio.BEGIN, "logs", logged_audio.END)])
def test_listen_refuses_a_recording_after_stop_all(tmp_path, command, rows, finish):
    with session_audio.desktop(tmp_path) as desk:
        run, hz = listening.start(desk), 99_500_000
        request = dict(runId=run, freq_hz=hz) | listening.acknowledged(hz, "wfm")
        with overtaken(desk.field, told=False):
            desk.stream.feed(session_audio.PCM)
            late = confirmed(desk.send, command, request)
        assert (late.status_code, late.json.get("error")) == (409, sentence("recording"))
        assert desk.audio.snapshot(run).record is None and desk.stream.session.writer is None
        assert not [path for path in tmp_path.rglob("*") if path.is_file()]

        held, attaching = desk.stream.session, []
        attach, hears = held.attach, held.audio_ready

        def attached(*args, **kwargs):
            attaching.append(1)
            return attach(*args, **kwargs)

        def press_once_the_audio_was_checked():
            heard = hears()
            if attaching:
                press(desk.field)
            return heard

        desk.stream.feed(session_audio.PCM)
        listen, owner = deaf(desk.field)
        with patch.multiple(held, attach=attached, audio_ready=press_once_the_audio_was_checked
                            ), listen, owner:
            late = confirmed(desk.send, command, request)
        assert (late.status_code, late.json.get("error")) == (409, sentence("recording"))
        assert attaching and held.writer is None
        assert not [path for path in tmp_path.rglob("*") if path.is_file()]

        desk.stream.feed(session_audio.PCM)
        row, = confirmed(desk.send, command, request).json["result"][rows]
        with overtaken(desk.field, told=False):
            ended = desk.send(finish, dict(runId=run, record=row["record"]))
        assert ended.status_code == 200, ended.json


@pytest.mark.parametrize("command", [session_audio.BEGIN, logged_audio.BEGIN])
def test_a_press_finds_the_recording_it_came_after(tmp_path, monkeypatch, command):
    monkeypatch.setattr(stop_gate, "WAIT_SECONDS", WAIT)
    with session_audio.desktop(tmp_path) as desk:
        run, hz = listening.start(desk), 99_500_000
        request = dict(runId=run, freq_hz=hz) | listening.acknowledged(hz, "wfm")
        desk.stream.feed(session_audio.PCM)
        held = desk.stream.session
        attach = held.attach
        # The session asks when its checks begin, and again as it takes the writer.
        pressed = Press(lambda: held.writer is not None, asks=2)
        beginning = stop_gate.beginning

        @contextmanager
        def looked_at_once_let_go(stopped):
            with beginning(stopped) as late:
                yield late
            pressed.thread.join(WAIT)

        monkeypatch.setattr(stop_gate, "beginning", looked_at_once_let_go)
        with patch.object(held, "attach",
                          lambda writer, stream, stopped: attach(writer, stream, stopped=pressed)):
            begun = confirmed(desk.send, command, request)
        assert begun.status_code == 200, begun.json
        assert pressed.found_it_begun()
        writer = held.writer
        desk.field.ask_to_stop()
        assert held.claim.cancel.wait(WAIT)
        desk.stream.end()
        assert writer.done.wait(WAIT)


@pytest.mark.parametrize("command", [session_audio.BEGIN, logged_audio.BEGIN])
def test_a_recording_whose_session_stop_all_just_ended_names_stop_all(tmp_path, command):
    with session_audio.desktop(tmp_path) as desk:
        run, hz = listening.start(desk), 99_500_000
        request = dict(runId=run, freq_hz=hz) | listening.acknowledged(hz, "wfm")
        decision = desk.send(command, request).json["decision"]
        audit = desk.field.audit

        def ended_as_it_starts(action, *args, **kwargs):
            if action == "workspace_started":
                desk.field.ask_to_stop()
                assert desk.stream.session.claim.cancel.wait(WAIT)
            return audit(action, *args, **kwargs)

        with patch.object(desk.field, "audit", ended_as_it_starts):
            late = desk.send(command, request, decision)
        assert (late.status_code, late.json["error"]) == (409, sentence("recording"))
        assert desk.stream.session.writer is None
