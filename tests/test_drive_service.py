import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.drive import board_feed, service
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder, drive_evidence
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.source import SourceRef
from src.core.observe.bridge import typed
from src.core.observe.feed import Listening
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import UploadQueue
from tests.test_board_road import BASE, HEARD, BoardInput


@pytest.fixture
def field(tmp_path):
    ingestor = BoardInput()
    services = {"drive_store": SessionStore(tmp_path)}
    calls = []
    ctx = SimpleNamespace(
        hub=FieldHub(), ingestor=ingestor, service=services.get,
        calls=calls, services=services, health=lambda: {"disk_free_bytes": 32 * 1024**2},
        load_settings=lambda: {"drive": {"row_policy": "full"},
                               "scanners": {"country": "GB", "nodes": ["private"]}},
    )
    services["boards"] = board_feed.build(ctx)
    for name in ("hostradio", "aircraft", "alert_watch"):
        services[name] = SimpleNamespace(
            status=lambda: {"ok": True, "running": False},
            start=lambda *args, key=name: calls.append((key, *args)) or {"ok": True},
            stop=lambda key=name: calls.append((key, "stop")) or {"ok": True},
        )
    radio = services["hostradio"]
    radio.stop_session = lambda run, ble: radio.stop()
    ctx.drive = service.build(ctx)
    yield ctx
    ctx.drive.close()


def test_a_start_while_the_boards_are_stopping_leaves_no_empty_drive(field):
    boards, saving, free = field.services["boards"], Event(), Event()

    def slow(row):
        saving.set()
        assert free.wait(10)

    release = field.hub.subscribe("observation", slow)
    boards.start(None, {})
    field.ingestor.feed.publish(
        typed("ap_found", dict(bssid="02:00:00:00:00:AB", ssid="test", rssi=-40)), HEARD, "")
    assert saving.wait(2)
    stopping = Thread(target=boards.stop)
    stopping.start()
    try:
        while boards.running():
            sleep(0.001)
        request = {"sources": ["boards"], "name": "mine"}
        assert field.drive.preflight(request)["reason"] == "boards: Board input is still stopping."
        with pytest.raises(ValueError, match="boards: Board input is still stopping."):
            field.drive.start(request)
        assert not list(field.services["drive_store"].list())
    finally:
        free.set()
        stopping.join(10)
        release()
    assert field.drive.preflight(request)["ok"]


def test_preflight_refuses_before_creating_a_session(field):
    drive = field.drive
    assert drive.preferences()["scanners"] == {"country": "GB"}
    assert "scanners" in drive.preflight({"sources": ["scanners"]})["reason"]
    assert not drive.preflight({"sources": []})["ok"]
    field.services["recon"] = SimpleNamespace(state=lambda: {"running": True})
    with pytest.raises(ValueError, match="Recon"):
        drive.start({"sources": ["boards"]})
    field.services["recon"] = None
    field.health = lambda: {"disk_free_bytes": 32 * 1024**2 - 1}
    with pytest.raises(ValueError, match="32 MiB"):
        drive.start({"sources": ["boards"]})
    assert not field.ingestor.feed.handlers() and not field.service("drive_store").list()


def test_a_drive_stops_while_a_review_reads_the_settings(field):
    record = field.drive.start({"sources": ["boards"]}).id
    read, reading, let_go = field.load_settings, Event(), Event()

    def held():
        reading.set()
        assert let_go.wait(30)
        return read()

    field.load_settings = held
    with ThreadPoolExecutor(max_workers=2) as pool:
        review = pool.submit(field.drive.review, {"sources": ["boards"]})
        try:
            assert reading.wait(10)
            stopped = pool.submit(field.drive.stop, record, keep=True).result(timeout=10)
            assert stopped.state == "stopped" and not field.drive.running()
        finally:
            let_go.set()
    assert review.result()["current"] is None


def test_start_once_and_stop_in_reverse_order(field):
    drive = field.drive
    session = drive.start({"sources": ["hostradio", "aircraft"], "aircraft": {"source": "auto"}})
    first = field.service("drive_store").load(session.id)
    assert first.state == "running"
    assert first.sources == session.sources
    assert [source.id for source in first.sources] == ["hostradio", "aircraft"]
    assert drive.start({}).id == session.id
    assert drive.state()["state"] == "waiting"
    drive.cancel_all()
    drive.close()
    assert field.calls == [
        ("hostradio", session.id, {}), ("aircraft", session.id, {"source": "auto"}),
        ("alert_watch", session.id), ("alert_watch", "stop"), ("aircraft", "stop"),
        ("hostradio", "stop"),
    ]
    assert field.service("drive_store").load(session.id).state == "stopped"


@pytest.mark.parametrize("name", [*service.SOURCE_NAMES, "alert_watch"])
@pytest.mark.parametrize("case", ["empty", "recorded", "resume"])
def test_refused_input_undoes_only_its_own_empty_session(field, name, case, monkeypatch):
    store = field.service("drive_store")
    field.services["scanners"] = field.services["lora"] = field.service("aircraft")
    request = {"sources": ["hostradio" if name == "alert_watch" else name]}
    prior = field.drive.start(request)
    field.drive.stop(prior.id, keep=True)
    uploads = field.drive._uploads
    remove = Mock(side_effect=AssertionError)
    monkeypatch.setattr(files, "remove_tree", remove)
    monkeypatch.setattr(SessionStore, "delete", remove)
    attempted = []

    def refuse(session_id, *args):
        attempted.append(session_id)
        if case == "resume":
            assert store.load(session_id).state == "running"
        else:
            with pytest.raises(FileNotFoundError):
                store.load(session_id)
        if case == "recorded":
            field.hub.publish("observation", replace(BASE, session_id=session_id))
        return {"ok": False, "reason": "input busy"}

    source = field.service(name)
    start = source.start
    monkeypatch.setattr(source, "start", refuse)
    expected = service.StartKept if case == "recorded" else ValueError
    with pytest.raises(expected, match=f"{name}: input busy") as caught:
        if case == "resume":
            field.drive.resume(prior.id)
        else:
            field.drive.start(request)
    assert not field.drive.state()["active"]
    assert type(caught.value) is expected
    if case == "recorded":
        assert str(caught.value.__cause__) == str(caught.value)
    remove.assert_not_called()
    assert field.drive._uploads is uploads
    assert store.load(prior.id).state == "stopped"
    assert (attempted[0] == prior.id) == (case == "resume")
    if case == "recorded":
        assert len(store.list()) == 2
        assert len(store.read(attempted[0], "observations", 0, 2).rows) == 1
    else:
        assert [s.id for s in store.list()] == [prior.id]
        assert list((store.root / "sessions").iterdir()) == [store.folder(prior.id)]
    monkeypatch.setattr(source, "start", start)
    assert field.drive.start(request).state == "running"


@pytest.mark.parametrize("stream", ["track", "alerts", "mesh_packets", "mesh_nodes", "aircraft"])
@pytest.mark.parametrize("checkpoint", [False, True])
def test_rollback_with_only_one_non_observation(field, stream, checkpoint):
    store = field.service("drive_store")
    if stream == "track":
        field.services["position"] = SimpleNamespace(
            current=lambda: Fix(100, 1, 2, None, None, None, None, None, "3d", 4, "manual", True))

    def refuse(session_id, options):
        recorder = DriveRecorder.active(store, session_id)
        if stream == "track":
            recorder._sample_position()
        elif stream == "alerts":
            field.hub.publish("alert", Alert.from_json(dict(
                id="event", time_utc=100, category="test", label="", confidence="low", evidence=[],
                transport="mesh", key="ab123456", name="", vendor="", count=1, first_seen=100,
                last_seen=100, sources=[], priority=1, state="new", incident="",
            )))
        elif stream == "mesh_packets":
            field.hub.publish("mesh_packet", MeshPacket(
                1, 100, "meshtastic", 915000000, 7, 125000, -60, 9, 8, "ab123456", "", {}, None))
        elif stream == "mesh_nodes":
            field.hub.publish("mesh_node", MeshPeer.from_json(dict(
                network="meshtastic", node_id="ab123456", public_key="", name="", short_name="",
                role="", first_seen=100, last_seen=100, heard=1, origin="air", via_mqtt=False,
            )))
        else:
            field.hub.publish("aircraft", Aircraft.from_json(dict(
                icao="ABC123", callsign="", category="", first_seen=100, last_seen=100,
                messages=1, position_valid=False, source="external",
            )))
        if checkpoint:
            recorder.checkpoint()
            assert bool(store.list()) == (stream != "track")
        return {"ok": False, "reason": "input busy"}

    field.service("aircraft").start = refuse
    expected = ValueError if stream == "track" else service.StartKept
    with pytest.raises(expected, match="aircraft: input busy") as caught:
        field.drive.start({"sources": ["aircraft"]})
    assert type(caught.value) is expected
    if stream == "track":
        assert not list((store.root / "sessions").iterdir())
        return
    saved, = store.list()
    assert saved.state == "stopped" and saved.counts["rows"] == 0
    assert len(store.read(saved.id, stream, 0, 2).rows) == 1


def test_passive_stop_after_preflight_leaves_no_empty_drive(field, monkeypatch):
    boards, store = field.service("boards"), field.service("drive_store")
    closing, release = Event(), Event()
    preflight = field.drive.preflight
    request = {"sources": ["boards"]}

    def overlap(request):
        answer = preflight(request)
        assert answer["ok"]
        boards.start(None, {})
        return answer

    close = Listening.close

    def hold(listening, deadline):
        closing.set()
        assert release.wait(10)
        return close(listening, deadline)

    reserve = store.hold

    def hold_during_stop(*args):
        stops.append(pool.submit(boards.stop))
        assert closing.wait(5)
        return reserve(*args)

    stops = []
    with ThreadPoolExecutor(1) as pool, monkeypatch.context() as patch:
        patch.setattr(field.drive, "preflight", overlap)
        patch.setattr(Listening, "close", hold)
        patch.setattr(store, "hold", hold_during_stop)
        try:
            with pytest.raises(ValueError, match="boards: Board input is still stopping."):
                field.drive.start(request)
        finally:
            release.set()
        assert stops[0].result(5)["ok"]
    assert store.list() == []
    assert not list((store.root / "sessions").iterdir())
    retry = field.drive.start(request)
    assert [s.id for s in store.list()] == [retry.id]


def test_failed_start_releases_acquired_inputs(field):
    field.service("aircraft").start = lambda *args: {"ok": False, "reason": "receiver busy"}
    with pytest.raises(ValueError, match="receiver busy"):
        field.drive.start({"sources": ["boards", "hostradio", "aircraft"]})
    assert not field.ingestor.feed.handlers() and field.calls[-1] == ("hostradio", "stop")
    assert not field.drive.state()["active"]
    assert not field.service("drive_store").open_incomplete()


def test_resume_recovers_interrupted_drive_with_its_original_inputs(field):
    store = field.service("drive_store")
    session = store.create("live", "Interrupted")
    ref = SourceRef("host_ble", "hostradio", via="", hops=None, air=False)
    store.save(replace(session, sources=(ref,), state="running"))
    resumed = field.drive.resume(session.id)
    assert resumed.origin == "recovered" and resumed.warnings
    assert field.calls[0] == ("hostradio", session.id, {"wifi": False, "ble": True, "deep_scan": False})


def test_boards_record_once_across_resume(field):
    drive = field.drive
    seen = []
    field.hub.subscribe("observation", seen.append)
    session = drive.start({"sources": ["boards"], "row_policy": "representative"})
    field.service("boards").start(session.id, {})
    mac = "02:00:00:00:00:ab"
    data = {"bssid": mac, "ssid": "test"}
    field.ingestor.publish("ap_found", data)
    field.ingestor.publish("ap_found", data, firmware="dragon-detector")
    field.ingestor.publish("ap_found", data, firmware="quartermaster-node")
    node = replace(seen[0], source=SourceRef("qm_node", "node", via="", hops=None, air=False))
    field.hub.publish("observation", node)
    rows = drive.live(0, 10)["rows"]
    assert [row["source"]["family"] for row in rows] == ["board", "qm_node"]
    assert rows[0]["address"] == mac.upper() and rows[0]["session_id"] == session.id
    saved = drive.stop(session.id, keep=True)
    assert not field.ingestor.feed.handlers() and saved.parts[0].rows == 2

    resumed = drive.resume(saved.id)
    assert resumed.row_policy == "representative"
    field.ingestor.publish("client_found", {"client_mac": mac})
    field.ingestor.publish("ble_found", {"addr": mac})
    for label in ("no address", "another tag"):
        field.ingestor.publish("ble_observation", dict(label=label, addressable=False,
                                                       format="live", rssi=-60))
    assert field.service("boards").status()["dropped"] == 0
    page = drive.live(0, 2)
    assert [row["kind"] for row in page["rows"]] == ["wifi", "ble"]
    first, second = drive.live(page["next_cursor"], 3)["rows"]
    assert first["address"] is None and first["label"] == "no address"
    assert first["key"] == seen[-2].key != second["key"]
    result = drive.stop(saved.id, keep=True)
    assert result.counts["rows"] == 6 and len(result.parts) == 2
    assert not field.hub.callback_errors


def test_discard_requires_matching_drive_and_explicit_confirmation(field, monkeypatch):
    drive = field.drive
    session = drive.start({"sources": ["boards"]})
    remove = Mock()
    monkeypatch.setattr(field.service("drive_store"), "delete", remove)
    with pytest.raises(ValueError):
        drive.stop("another", keep=False, confirm_discard=True)
    with pytest.raises(ValueError, match="Confirm"):
        drive.stop(session.id, keep=False, confirm_discard="true")
    assert field.ingestor.feed.handlers()
    remove.assert_not_called()
    assert drive.stop(session.id, keep=False, confirm_discard=True).state == "discarded"
    remove.assert_called_once_with(session.id, confirm=True)


@pytest.mark.parametrize("outcome", ["done", "duplicate", "unconfirmed"])
def test_finished_exports_and_remote_outcomes_survive_resume(field, tmp_path, monkeypatch, outcome):
    sent = {}

    def send(file, progress):
        sent[file.kind] = file.path.read_bytes()
        return {"state": outcome}

    provider = SimpleNamespace(send=send, eligible=lambda file: {
        "eligible": file.kind in ("wigle", "aircraft_gz", "mesh_gz"),
    })
    ledger = Ledger(tmp_path / "ledger.json")
    queue = UploadQueue(ledger, {"uploads": {"auto_upload": True}}, None, {"local": provider})
    field.services["uploads"] = queue
    field.services["position"] = SimpleNamespace(
        nearest=lambda when: Fix(when, 1, 2, None, None, None, None, None, "3d", 4, "manual", True),
        status=lambda: {"usable": True},
    )
    session = field.drive.start({"sources": ["boards"]})
    field.ingestor.publish("ble_observation", dict(label="private", rssi=-60,
                                                   format="live", addressable=False))
    field.ingestor.publish("ap_found", {"bssid": "02:00:00:00:00:AB", "rssi": -50})
    times = dict(first_seen=session.started_at, last_seen=session.started_at)
    field.hub.publish("aircraft", Aircraft.from_json(dict(
        **times, icao="ABCDEF", callsign="", category="", messages=1, position_valid=False, source="external",
    )))
    field.hub.publish("mesh_node", MeshPeer.from_json(dict(
        **times, network="meshtastic", node_id="01234567", public_key="", name="", short_name="",
        role="", heard=1, origin="air", via_mqtt=False,
    )))
    saved = field.drive.stop(session.id, keep=True)
    assert saved.state == "stopped" and queue.wait_idle(5)
    assert set(sent) == {"wigle", "aircraft_gz", "mesh_gz"}
    assert b"02:00:00:00:00:ab" in sent["wigle"] and b"private" not in sent["wigle"]
    assert all(key.startswith(session.id + "/") for key in ledger.entries())
    assert field.drive.state()["uploads"]["queued"] == 3
    field.drive.resume(session.id)
    files = field.drive.state()["uploads"]["files"]
    assert sum(row["services"]["local"] == outcome for row in files) == 3
    monkeypatch.setattr(field.service("drive_store"), "delete", Mock())
    result = field.drive.stop(session.id, keep=False, confirm_discard=True)
    assert any("Remote copies may remain" in w.text for w in result.warnings)
    assert len(ledger.entries()) == 3
    queue.close()


def test_manual_mode_and_cancellation_do_not_prepare_uploads(field, tmp_path):
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), {}, None, {})
    field.services["uploads"] = queue
    session = field.drive.start({"sources": ["boards"]})
    field.drive.stop(session.id, keep=True)
    assert field.drive.state()["uploads"]["mode"] == "manual"
    field.drive.resume(session.id)
    field.drive.cancel_all()
    assert "mode" not in field.drive.state()["uploads"]
    queue.close()


@pytest.mark.parametrize("error", [OSError("refused"), KeyboardInterrupt()])
def test_input_raises_during_start(field, error):
    field.service("aircraft").start = Mock(side_effect=error)
    with pytest.raises(type(error)) as caught:
        field.drive.start({"sources": ["hostradio", "aircraft"]})
    assert caught.value is error
    assert field.calls[-1] == ("hostradio", "stop")
    assert not list((field.service("drive_store").root / "sessions").iterdir())


def test_input_belongs_to_another_drive(field):
    source = field.service("aircraft")
    source.start = lambda *_: {"session_id": "another"}
    source.stop = Mock()
    with pytest.raises(ValueError, match="already in use"):
        field.drive.start({"sources": ["aircraft"]})
    source.stop.assert_not_called()
    assert not list((field.service("drive_store").root / "sessions").iterdir())


@pytest.mark.parametrize("save_fails", [True, False])
def test_unclosed_input_keeps_even_an_empty_drive(field, save_fails, monkeypatch, caplog):
    store = field.service("drive_store")
    if save_fails:
        monkeypatch.setattr(store, "publish", Mock(side_effect=OSError("full")))
    field.service("hostradio").stop = lambda: {"ok": False}
    field.service("aircraft").start = lambda *_: {"ok": False, "reason": "busy"}
    with pytest.raises(service.StartUncertain, match="aircraft: busy") as caught:
        field.drive.start({"sources": ["hostradio", "aircraft"]})
    assert str(caught.value.__cause__) == "hostradio did not stop."
    records = [r for r in caplog.records if r.message == service.StartUncertain.said]
    assert len(records) == 1 and records[0].exc_info[1] is caught.value.__cause__
    if save_fails:
        assert not store.list()
        return
    saved, = store.list()
    assert saved.state == "stopped" and not saved.counts["rows"]


def test_upkeep_cannot_start(field, monkeypatch):
    store = field.service("drive_store")
    keys = []
    hold = store.hold

    def attempt(*args):
        session = hold(*args)
        keys.append(session.id)
        return session

    monkeypatch.setattr(store, "hold", attempt)
    monkeypatch.setattr(Thread, "start", Mock(side_effect=RuntimeError("no threads")))
    with pytest.raises(RuntimeError, match="no threads") as error:
        field.drive.start({"sources": ["aircraft"]})
    assert str(error.value) == "no threads" and not field.calls
    assert not list((store.root / "sessions").iterdir())
    assert DriveRecorder.active(store, keys[0]) is None


def test_manifest_unwritable_after_a_row(field, monkeypatch):
    store = field.service("drive_store")

    def refuse(key, options):
        field.hub.publish("observation", replace(BASE, session_id=key))
        return {"ok": False, "reason": "input busy"}

    field.service("aircraft").start = refuse
    publish = Mock(side_effect=OSError("full"))
    monkeypatch.setattr(store, "publish", publish)
    with pytest.raises(service.StartUncertain, match="input busy") as caught:
        field.drive.start({"sources": ["aircraft"]})
    assert str(caught.value.__cause__) == "aircraft: input busy"
    publish.assert_called_once()
    assert not store.list()


def test_manifest_unwritable_after_all_inputs_start(field, monkeypatch):
    store = field.service("drive_store")
    monkeypatch.setattr(store, "publish", Mock(side_effect=OSError("full")))
    with pytest.raises(OSError, match="full"):
        field.drive.start({"sources": ["hostradio", "aircraft"]})
    assert field.calls[-3:] == [("alert_watch", "stop"), ("aircraft", "stop"), ("hostradio", "stop")]
    assert not list((store.root / "sessions").iterdir())


def test_a_start_after_the_app_died(field, monkeypatch):
    monkeypatch.setattr("src.core.drive.store.time.time", lambda: 1700000000)
    store = field.service("drive_store")
    held = store.hold("live", "")
    running = replace(store.hold("live", ""), state="running")
    store.publish(running)
    for _ in range(2):
        session = field.drive.start({"sources": ["aircraft"]})
        assert session.id != held.id
        field.drive.stop(session.id, keep=True)
        assert held.id not in {s.id for s in store.list()}
        assert sorted(p.name for p in store.folder(held.id).iterdir()) == ["exports", "originals"]
        recovered = store.load(running.id)
        assert recovered.state == "incomplete" and len(recovered.warnings) == 1


@pytest.mark.parametrize("method", ["publish", "save", "append"])
def test_an_unwritable_old_drive_is_skipped_and_retried(field, monkeypatch, caplog, method):
    store = field.service("drive_store")
    old = store.hold("live", "") if method == "publish" else store.create("live", "")
    folder = store.folder(old.id)
    row = replace(BASE, session_id=old.id).to_json()
    if method == "append":
        data = dict(session=replace(old, state="running", counts={"rows": 1}).to_json(),
                    observations=[row], alerts=[], mesh_packets=[], track=[],
                    cursors=dict(observations=0, alerts=0, mesh_packets=0, track=0))
        (folder / "journal.json").write_text(json.dumps(data))
    else:
        (folder / "observations.jsonl").write_text(json.dumps(row) + "\n")
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    write = getattr(store, method)

    def deny(session, *args):
        if (session if method == "append" else session.id) == old.id:
            raise PermissionError("in use")
        return write(session, *args)

    with monkeypatch.context() as patch:
        patch.setattr(store, method, deny)
        new = field.drive.start({"sources": ["aircraft"]})
        field.drive.stop(new.id, keep=True)
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == before
    assert len([m for m in caplog.messages if old.id in m]) == 1
    field.drive.start({"sources": ["aircraft"]})
    assert store.load(old.id).state == "incomplete"
    assert store.read(old.id, "observations", 0, 2).rows == [row]


def test_row_arriving_during_input_close_is_kept(field):
    store = field.service("drive_store")

    def close():
        field.hub.publish("observation", replace(BASE, session_id=None))
        return {"ok": True}

    field.service("hostradio").stop = close
    field.service("aircraft").start = lambda *_: {"ok": False, "reason": "busy"}
    with pytest.raises(service.StartKept, match="busy"):
        field.drive.start({"sources": ["hostradio", "aircraft"]})
    saved, = store.list()
    assert len(store.read(saved.id, "observations", 0, 2).rows) == 1


def test_track_survives_an_accepted_start(field):
    store = field.service("drive_store")
    field.services["position"] = SimpleNamespace(
        current=lambda: Fix(100, 1, 2, None, None, None, None, None, "3d", 4, "manual", True))

    def accept(key, options):
        recorder = DriveRecorder.active(store, key)
        recorder._sample_position()
        recorder.checkpoint()
        assert not store.list()
        return {"ok": True}

    field.service("aircraft").start = accept
    session = field.drive.start({"sources": ["aircraft"]})
    field.drive.stop(session.id, keep=True)
    assert len(store.read(session.id, "track", 0, 2).rows) == 1


def test_board_line_before_refusal_survives_a_checkpoint(field, monkeypatch):
    boards = field.service("boards")
    store = field.service("drive_store")
    monkeypatch.setattr(boards, "connected", lambda: ["board"])

    def refuse(key, options):
        field.hub.publish("observation", replace(BASE, session_id=key))
        DriveRecorder.active(store, key).checkpoint()
        assert store.load(key).counts["wifi"] == 1
        return {"ok": False, "reason": "busy"}

    monkeypatch.setattr(boards, "start", refuse)
    with pytest.raises(service.StartKept, match="boards: busy"):
        field.drive.start({"sources": ["boards"], "boards": {"ports": ["board"]}})
    saved, = store.list()
    assert service.saved_boards(service.Front(store, None, ""), saved)[0]["wifi"] == 1
    assert len(store.read(saved.id, "observations", 0, 2).rows) == 1


def test_interrupted_start_keeps_a_row_and_propagates_the_interrupt(field):
    store = field.service("drive_store")
    interrupt = KeyboardInterrupt()

    def interrupted(key, options):
        field.hub.publish("observation", replace(BASE, session_id=key))
        raise interrupt

    field.service("aircraft").start = interrupted
    with pytest.raises(KeyboardInterrupt) as caught:
        field.drive.start({"sources": ["aircraft"]})
    assert caught.value is interrupt
    saved, = store.list()
    assert len(store.read(saved.id, "observations", 0, 2).rows) == 1


@pytest.mark.parametrize("stream", [
    "observations", "evidence", "mesh_packets", "mesh_nodes", "aircraft", "alerts", "track",
    "part-00001", "part-100000", "journal", "cut",
])
def test_start_recovers_a_recording_left_without_a_manifest(field, stream, monkeypatch):
    store = field.service("drive_store")
    monkeypatch.setattr("src.core.drive.store.time", SimpleNamespace(time=lambda: 1800000000))
    store.hold("live", "")
    store.hold("live", "")
    session = store.hold("live", "Interrupted")
    assert session.id.endswith("-2")
    monkeypatch.setattr("src.core.drive.store.time", SimpleNamespace(time=lambda: 1800086400))
    monkeypatch.setattr("src.core.drive.recorder.time", SimpleNamespace(time=lambda: 1799996400, monotonic=monotonic))
    folder = store.folder(session.id)
    row = replace(BASE, session_id=session.id).to_json()
    cut = stream == "cut"
    if cut:
        (folder / "session.json").write_bytes(b'{"id":"2027')
        stream = "observations"
    if stream == "journal":
        saved = replace(session, state="running", counts={"rows": 1},
                        sources=(SourceRef("aircraft", "aircraft", via="", hops=None, air=False),))
        data = dict(session=saved.to_json(), observations=[row], alerts=[], mesh_packets=[], track=[],
                    cursors=dict(observations=0, alerts=0, mesh_packets=0, track=0))
        path = folder / "journal.json"
    elif stream == "evidence":
        data = Alert.from_json(dict(
            id="event", time_utc=100, category="test", label="", confidence="low", evidence=[],
            transport="mesh", key="ab123456", name="", vendor="", count=1, first_seen=100,
            last_seen=100, sources=[], priority=1, state="new", incident="",
        )).to_json()
        path = folder / "evidence.jsonl"
    else:
        data = row
        path = folder / (stream + ".jsonl")
    original = (json.dumps(data) + "\n").encode()
    path.write_bytes(original)
    assert store.list() == [] and store.open_incomplete() == []
    for _ in range(2):
        new = field.drive.start({"sources": ["aircraft"]})
        recovered = store.load(session.id)
        assert recovered.state == "incomplete" and recovered.origin == "recovered"
        assert len(recovered.warnings) == 1 and recovered.warnings[0].lasting
        if cut:
            assert (folder / "session.damaged.json").read_bytes() == b'{"id":"2027'
        assert recovered.started_at == 1800000000
        assert recovered.stopped_at >= recovered.started_at
        assert recovered in store.list() and path.read_bytes() == original
        if stream == "journal":
            assert recovered.name == saved.name and recovered.sources == saved.sources
            assert store.read(session.id, "observations", 0, 2).rows == [row]
        elif stream == "evidence":
            assert [entry.id for entry in drive_evidence(Front(store, None, ""), session.id).entries()] == ["event"]
        elif stream.startswith("part-") or stream == "observations":
            if stream.startswith("part-"):
                assert store.read_file(session.id, "parts", path.name) == original
            assert recovered.sources == (BASE.source,)
            assert recovered.counts["rows"] == recovered.counts["wifi"] == 1
            assert store.read(session.id, "observations", 0, 2).rows == [row]
        else:
            assert store.read(session.id, stream, 0, 2).rows == [row]
        field.drive.stop(new.id, keep=True)


def test_start_ignores_empty_streams_and_unrelated_files(field):
    store = field.service("drive_store")
    held = store.hold("live", "")
    folder = store.folder(held.id)
    (folder / "observations.jsonl").touch()
    (folder / "evidence.jsonl").touch()
    (folder / "aircraft.jsonl").touch()
    (folder / "other.jsonl").write_bytes(b"unrelated")
    (folder / "temporary").write_bytes(b"partial manifest")
    (folder / "exports" / "track.jsonl").write_bytes(b"export")
    before = set(folder.iterdir())
    new = field.drive.start({"sources": ["aircraft"]})
    assert store.list() == [new]
    assert set(folder.iterdir()) == before


def _another_start(field, store):
    services = dict(field.services, drive_store=SessionStore(store.root))
    other = service.build(SimpleNamespace(**{**vars(field), "hub": FieldHub(), "service": services.get}))
    session = other.start({"sources": ["aircraft"]})
    other.stop(session.id, keep=True)


def test_another_start_leaves_the_owner_in_charge_until_stop(field):
    store = field.service("drive_store")

    def starting(key, options):
        (store.folder(key) / "evidence.jsonl").write_bytes(b"{}\n")
        _another_start(field, store)
        assert not (store.folder(key) / "session.json").exists()
        return {"ok": True}

    field.service("hostradio").start = starting
    session = field.drive.start({"sources": ["hostradio"]})
    _another_start(field, store)
    assert store.load(session.id).state == "running"
    field.drive.stop(session.id, keep=True)
    assert store.load(session.id).state == "stopped"


def test_two_starts_cannot_both_append_the_same_journal(field, monkeypatch):
    store = field.service("drive_store")
    old = store.hold("live", "")
    row = replace(BASE, session_id=old.id, seq=1).to_json()
    data = dict(session=replace(old, state="running", counts={"rows": 1}).to_json(),
                observations=[row], alerts=[], mesh_packets=[], track=[],
                cursors=dict(observations=0, alerts=0, mesh_packets=0, track=0))
    (store.folder(old.id) / "journal.json").write_text(json.dumps(data))
    read = store.read

    def overlap(key, stream, cursor, limit):
        page = read(key, stream, cursor, limit)
        if key == old.id and stream == "observations":
            monkeypatch.setattr(store, "read", read)
            _another_start(field, store)
        return page

    monkeypatch.setattr(store, "read", overlap)
    field.drive.start({"sources": ["aircraft"]})
    assert store.read == read
    assert read(old.id, "observations", 0, 2).rows == [row]


@pytest.mark.parametrize("prior_checkpoint", [None, "full", "representative", "unlisted"])
def test_resume_keeps_the_last_part_written_before_the_journal(field, monkeypatch, prior_checkpoint):
    store = field.service("drive_store")
    old = replace(store.create("live", "Walk"), sources=(SourceRef("aircraft", "aircraft", via="", hops=None, air=False),))
    with monkeypatch.context() as patch:
        patch.setattr("src.core.drive.recorder.Thread", Mock())
        policy = "representative" if prior_checkpoint == "representative" else "full"
        recorder = DriveRecorder(store, old, None, {"row_policy": policy}, None)
        if prior_checkpoint in ("full", "representative"):
            recorder.on_observation(replace(BASE, session_id=old.id, name="first", lat=1, lon=2))
            recorder.checkpoint()
        recorder.on_observation(replace(BASE, session_id=old.id, name="original"))
        patch.setattr(store, "write_snapshot", Mock(side_effect=OSError("full")))
        recorder.checkpoint()
        del recorder
    part = store.folder(old.id) / "part-00001.jsonl"
    original = part.read_bytes()
    assert b"original" in original
    if prior_checkpoint == "unlisted":
        store.save(replace(store.load(old.id), origin="recovered", state="incomplete"))
    fresh = field.drive.start({"sources": ["aircraft"]})
    field.drive.stop(fresh.id, keep=True)
    field.drive.resume(old.id)
    field.hub.publish("observation", replace(BASE, session_id=old.id, name="next"))
    saved = field.drive.stop(old.id, keep=True)
    assert store.read_file(old.id, "parts", part.name) == original
    expected = [json.loads(line)["name"] for line in original.splitlines()] + ["next"]
    assert len(expected) == (3 if prior_checkpoint in ("full", "representative") else 2)
    assert [r["name"] for r in store.read(old.id, "observations", 0, 5).rows] == expected
    assert saved.counts["rows"] == saved.counts["wifi"] == len(expected)
