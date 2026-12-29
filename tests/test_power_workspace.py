from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.field.hub import FieldHub
from src.core.hostradio import deepscan, service
from src.ui.web.workspace.kit import routes


def test_receivers_discovers_power_alongside_the_existing_panel():
    page = next(item for item in routes.discover() if item["slug"] == "receivers")
    assert "pages/devices/receivers/power.js" in page["extensions"]
    assert {"name": "power", "title": "USB power guard"} in page["panels"]
    assert any(item["name"] == "wire-input-state" for item in page["panels"])


@pytest.fixture
def drive(monkeypatch):
    clock = [100]
    monkeypatch.setattr(service, "monotonic", lambda: clock[0])
    adapters = [dict(interface=name, external=True, type="managed", guid=name + "-id")
                for name in ("main", "extra", "spare")]
    monkeypatch.setattr(service.wifi_inventory, "wifi_adapters", lambda: adapters)
    monkeypatch.setattr(service, "_owners", service.ReceiverOwner())
    threads = []
    def worker(**kw):
        return SimpleNamespace(start=lambda: threads.append(kw))

    monkeypatch.setattr(service, "Thread", worker)
    ctx = SimpleNamespace(hub=FieldHub(), service=lambda key: None)
    host = service.build(ctx)

    def report(measured=580, **changes):
        clock[0] += 1
        event = dict(service="usb_power", hub="Dock", observed=clock[0], budget_ma=500,
                     measured_ma=measured, estimated_ma=640,
                     optional={"main": 100, "extra": 120, "spare": 90})
        ctx.hub.publish("status", {**event, **changes})
        assert ctx.hub.callback_errors == 0
        return host.status()

    try:
        yield SimpleNamespace(host=host, ctx=ctx, adapters=adapters, clock=clock,
                              report=report, threads=threads)
    finally:
        host.close()


def states(status):
    return {w["interface"]: w["power_state"] for w in status["workers"]}


@pytest.mark.parametrize("supply,loads,expected", [
    (True, [100, 170], 30), (False, [100, 170], 300), (None, [100, 170], None),
    (False, [100, None], None), ("true", [100], None), (False, [], 30),
])
def test_upstream_estimate_never_substitutes_for_a_measurement(drive, supply, loads, expected):
    drive.host.start("trip", {})
    result = drive.report(None, estimated_ma=None, self_powered=supply, hub_ma=30,
                          downstream_ma=loads, budget_ma=10)
    hub, = result["power"]["hubs"]
    assert hub["estimated_ma"] == expected
    assert hub["headroom_ma"] is None and set(states(result).values()) == {"running"}


def test_staggered_starts_and_freshness_of_both_recovery_samples(drive):
    drive.host.start("trip", {})
    assert [job["args"][2] for job in drive.threads] == [0, 0.25, 0.5]
    drive.report()
    drive.report(200)
    drive.clock[0] += 60
    assert states(drive.report(200))["extra"] == "paused"


@pytest.mark.parametrize("change", [
    {"measured_ma": None}, {"measured_ma": True}, {"measured_ma": "580"},
    {"measured_ma": float("nan")}, {"measured_ma": float("inf")}, {"measured_ma": -1},
    {"budget_ma": None}, {"budget_ma": 0}, {"budget_ma": False},
    {"measured_ma": 500}, {"observed": 41}, {"observed": 102}, {"optional": {}},
])
def test_estimates_and_unusable_reports_never_pause(drive, change):
    drive.host.start("trip", {})
    assert set(states(drive.report(**change)).values()) == {"running"}


def test_disabled_guard_still_reports_load(drive):
    drive.host.start("trip", {"power_guard": False})
    state = drive.report()
    assert set(states(state).values()) == {"running"}
    assert not state["power"]["enabled"]
    assert state["power"]["hubs"][0]["headroom_ma"] == -80


@pytest.mark.parametrize("owned,enabled", [(False, True), (True, False), (True, True)])
def test_listener_relief_preserves_primary_and_other_sessions(drive, owned, enabled):
    from src.core.hostradio.deepscan import DeepScan, _Listener

    deep = DeepScan(drive.ctx)
    main, extra, internal = [_Listener(adapter, []) for adapter in drive.adapters]
    internal.adapter["external"] = False
    for reader in (main, extra, internal):
        reader.tree = object()

    def start(plan, adapters):
        deep._listeners = [main, extra, internal]
        return deep.status()

    deep.start = start
    drive.ctx.service = lambda key: deep
    if not owned:
        start("balanced", drive.adapters)
    drive.host.start("trip", {"wifi": False, "deep_scan": True, "power_guard": enabled})
    drive.report(None)
    drive.report(580, observed=40)
    assert not extra.stop.is_set()
    drive.report()
    assert extra.stop.is_set() is (owned and enabled)
    assert not main.stop.is_set() and not internal.stop.is_set()


@pytest.fixture
def deep(drive):
    """The deep scan service, whose start puts the given readers in place of capture tools."""
    scan = deepscan.DeepScan(drive.ctx)
    drive.ctx.service = {"deepscan": scan}.get

    def reader(index, **values):
        return deepscan._Listener(drive.adapters[index], [], tree=object(), **values)

    def claim(listener):
        listener.claim = service._owners.claim(service._radio(listener.adapter), "deepscan")
        return listener

    def record(*readers):
        def start(plan, adapters):
            scan._listeners = [claim(listener) for listener in readers]
            return scan.status()

        scan.start = start
        assert drive.host.start("trip", {"wifi": False, "deep_scan": True})["ok"]

    scan.reader, scan.claim, scan.record = reader, claim, record
    return scan


def refreshed(host):
    host.adapters(refresh=True)
    return host.status()["deep_records"]


def test_a_drive_leaves_a_reader_started_after_its_own_alone(drive, deep):
    host = drive.host
    first = deep.reader(1, frames=4)
    deep.record(first)
    first.release("verified")
    deep.stop()
    later = deep.claim(deep.reader(1, frames=9))
    deep._listeners = [later]
    host.stop()
    assert not later.stop.is_set() and deep.running()
    assert service._owners.owner_of("extra-id") == "deepscan"
    row, = refreshed(host)
    assert row["frames"] == 4 and not row["uncertain"] and not row["restored"]
    deep.stop()
    assert deep.status()["restoration_uncertain"]
    assert not refreshed(host)[0]["restored"]
    later.release("verified")
    row, = refreshed(host)
    assert row["frames"] == 4 and row["restored"]


def test_a_stop_for_no_readers_spares_those_of_a_later_start(drive):
    scan = deepscan.DeepScan(drive.ctx)
    run = scan.readers()
    assert run == []
    scan.start("unknown", [])
    later = deepscan._Listener(drive.adapters[1], [])
    scan._listeners.append(later)
    scan.stop(run)
    assert not later.stop.is_set()
    scan.stop()
    assert later.stop.is_set()


def test_a_drive_does_not_count_a_later_adapter_check_as_its_reader(drive, deep):
    deep.record(deep.reader(1, frames=4))
    # A capability check whose tool was not seen gone joins the list the drive's readers are in.
    deep._listeners.append(deep.claim(deep.reader(2)))
    row, = drive.host.stop()["deep_records"]
    assert (row["interface"], row["frames"]) == ("extra", 4)


@pytest.mark.parametrize("ending", ["verified", "unconfirmed", "shed"])
@pytest.mark.parametrize("stopped_before", [False, True])
def test_a_drives_record_is_what_its_own_reader_says(drive, deep, ending, stopped_before):
    main, extra = deep.reader(0), deep.reader(1, frames=4, dropped=1)
    deep.record(main, extra)
    if ending == "shed":
        drive.report()
        assert extra.stop.is_set()
    if ending != "unconfirmed":
        extra.release("verified")
    if stopped_before:
        deep.stop()
    row = drive.host.stop()["deep_records"][1]
    assert (row["frames"], row["dropped"]) == (4, 1)
    assert row["uncertain"] is extra.uncertain is (ending == "unconfirmed")
    assert row["reason"] == {
        "verified": "Drive stopped", "unconfirmed": "Adapter restoration uncertain",
        "shed": "Dock measured 580 mA against a 500 mA budget."}[ending]


def test_stop_all_still_stops_a_reader_started_after_the_drives_own(drive, deep):
    first = deep.reader(1)
    deep.record(first)
    first.release("verified")
    deep.stop()
    later = deep.claim(deep.reader(1))
    deep._listeners = [later]
    for running in (drive.host, deep):
        running.cancel_all()
    assert first.stop.is_set() and later.stop.is_set()
    assert not drive.host.running() and not deep.running()


@pytest.fixture
def given_back(drive, deep):
    """A drive has ended whose deep scan reader gave its adapter back."""
    reader = deep.reader(1)
    deep.record(reader)
    reader.release("verified")
    drive.host.stop()


def test_a_later_wifi_drive_keeps_the_adapter_a_deep_scan_gave_back(drive, given_back):
    host = drive.host
    assert host.start("next", {})["ok"]
    worker = host._workers["extra"]
    assert not refreshed(host)[0]["restored"]
    assert host._workers["extra"] is worker and not worker.stop.is_set()
    assert not host.adapters()[1].get("reason")
    host.stop()
    service._owners.release(worker.claim)
    assert refreshed(host)[0]["restored"]


def test_an_adapter_is_not_called_restored_during_a_sweep_by_hand(drive, given_back, monkeypatch):
    seen = []

    def sweep(scanner):
        seen.append(refreshed(drive.host)[0]["restored"])
        return []

    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)
    assert drive.host.sweep_now("extra")["ok"]
    assert seen == [False] and refreshed(drive.host)[0]["restored"]


def test_a_reading_taken_while_a_later_deep_scan_held_the_adapter_restores_nothing(
        drive, deep, given_back):
    later = deep.claim(deep.reader(1))
    deep._listeners = [later]
    assert not refreshed(drive.host)[0]["restored"]
    later.stop.set()
    later.release("idle")
    assert not drive.host.status()["deep_records"][0]["restored"]
    assert refreshed(drive.host)[0]["restored"]


def test_a_drive_does_not_take_the_readers_of_a_scan_still_finishing(drive, monkeypatch):
    scan = deepscan.DeepScan(drive.ctx)
    drive.ctx.service = {"deepscan": scan}.get
    monkeypatch.setattr(deepscan, "_tshark", lambda ctx: (None, "Offline."))
    ending = deepscan._Listener(drive.adapters[1], [], frames=17)
    ending.stop.set()
    alive = Mock(return_value=True)
    ending.thread = SimpleNamespace(is_alive=alive, join=lambda timeout=None: None)
    scan._listeners = [ending]
    request = {"wifi": False, "deep_scan": True}
    said = drive.host.start("trip", request)
    assert (said["ok"], said["reason"]) == (False, "Deep scan is still finishing. Try again.")
    assert not drive.host.running() and not drive.host.stop()["deep_records"]
    alive.return_value = False
    assert drive.host.start("trip", request)["reason"] == "Offline."


def test_a_second_deep_scan_replaces_the_record_of_an_adapter_given_back(drive, deep):
    first = deep.reader(1)
    deep.record(first)
    first.release("verified")
    drive.host.stop()
    assert refreshed(drive.host)[0]["restored"]
    deep.record(deep.reader(1))
    assert not drive.host.status()["deep_records"]


def test_a_current_report_protects_the_first_sweep(drive):
    drive.report(optional={"extra": 120})
    state = drive.host.start("trip", {})
    assert states(state) == {"main": "running", "extra": "paused", "spare": "running"}


def test_only_optional_external_readers_can_pause_and_hold_their_claim(drive):
    drive.adapters[-1]["external"] = False
    drive.host.start("trip", {})
    state = drive.report()
    assert state["power"]["primary"] == "main"
    assert states(state) == {"main": "running", "extra": "paused", "spare": "running"}
    assert state["owners"]["extra"] == "drive"
    assert not drive.host.sweep_now("extra")["ok"]
    assert "580 mA" in state["workers"][1]["power_reason"]
    assert states(drive.report(0, observed=100))["extra"] == "paused"
    assert states(drive.report(0, hub="Other"))["extra"] == "paused"
    assert states(drive.report(0, optional={"extra": None}))["extra"] == "paused"
    assert states(drive.report(390))["extra"] == "paused"
    assert states(drive.report(0))["extra"] == "paused"
    assert states(drive.report(None))["extra"] == "paused"
    assert states(drive.report(0))["extra"] == "paused"
    drive.clock[0] += 60
    hub, other = drive.host.status()["power"]["hubs"]
    assert hub["stale"] and hub["headroom_ma"] is None and hub["measured_ma"] == 0
    assert states(drive.report(0))["extra"] == "paused"
    assert states(drive.report(0))["extra"] == "resuming"


@pytest.mark.parametrize("fail", [True, False])
def test_worker_waits_for_recovery_and_confirmation(drive, monkeypatch, fail):
    from threading import Thread

    host = drive.host
    host.start("trip", {})
    waiting, swept, finished, continued = Event(), Event(), Event(), Event()
    wait_for = host._ready.wait_for

    def wait(predicate):
        if not predicate():
            (finished if swept.is_set() else waiting).set()
        return wait_for(predicate)

    def sweep(scanner):
        if swept.is_set():
            continued.set()
        swept.set()
        if fail:
            raise service.wifi_sweep.ScanError("Busy")
        return []

    monkeypatch.setattr(host._ready, "wait_for", wait)
    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)
    job = drive.threads[1]
    worker = job["args"][0]
    stop_wait = worker.stop.wait

    def delay(seconds):
        if worker.sweeps > 1:
            return stop_wait(5)
        return False

    monkeypatch.setattr(worker.stop, "wait", delay)
    drive.report()
    thread = Thread(**job)
    thread.start()
    try:
        assert waiting.wait(3)
        assert states(drive.report(300))["extra"] == "paused"
        assert not swept.is_set()
        drive.report(300)
        assert finished.wait(3) and swept.is_set()
        state = states(host.status())
        assert state["spare"] == "paused"
        assert state["extra"] == ("paused" if fail else "verifying")
        assert states(drive.report(None)) == state
        assert not continued.is_set()
        assert states(drive.report(440))["extra"] == ("paused" if fail else "restored")
        if not fail:
            assert continued.wait(3)
    finally:
        host.stop()
        thread.join(3)
    assert not thread.is_alive()


def test_recovery_rechecks_queued_work_and_never_combines_two_budgets(drive):
    drive.host.start("trip", {})
    drive.report()
    drive.report(200)
    assert states(drive.report(200, budget_ma=400))["extra"] == "paused"
    assert states(drive.report(200, budget_ma=400))["extra"] == "resuming"
    assert states(drive.report(420))["extra"] == "paused"
    drive.report(200)
    drive.report(200)
    assert states(drive.report(None))["extra"] == "paused"


def test_usb_retry_total_survives_success_disconnect_and_manual_retry(drive, monkeypatch):
    host = drive.host
    host.start("trip", {})
    calls = []

    def sweep(scanner):
        calls.append(scanner.interface)
        if len(calls) in (2, 3, 6):
            return []
        raise service.wifi_sweep.ScanError("Lost link")

    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)
    job = drive.threads[1]
    original = job["args"][0]
    monkeypatch.setattr(original.stop, "wait", lambda delay: len(calls) >= 2)
    host._scan(*job["args"])
    assert original.usb_retries == 1 and not original.error
    removed = drive.adapters.pop(1)
    host.adapters(refresh=True)
    assert original.stop.is_set()
    service._owners.release(original.claim)
    drive.adapters.append(removed)
    host.adapters(refresh=True)
    reconnected = drive.threads[-1]
    worker = reconnected["args"][0]
    assert worker is not original and worker.usb_retries == 1
    monkeypatch.setattr(worker.stop, "wait", lambda delay: len(calls) >= 3)
    host._scan(*reconnected["args"])
    assert worker.usb_retries == 2 and not worker.error and not worker.given_up
    monkeypatch.setattr(worker.stop, "wait", lambda delay: len(calls) > 5)
    reconnected["target"](*reconnected["args"])
    assert calls == ["extra"] * 5
    rows = {row["interface"]: row for row in host.status()["workers"]}
    assert rows["extra"]["given_up"] and rows["extra"]["usb_retries"] == 3
    assert "Lost link" in rows["extra"]["error"] and "Sweep now" in rows["extra"]["error"]
    assert rows["spare"]["usb_retries"] == 0
    assert "extra" not in host.status()["owners"]

    removed["guid"] = "swapped"
    assert not host.sweep_now("extra")["ok"]
    host.adapters(refresh=True)
    assert "extra" not in host.status()["selected"]
    removed["guid"] = "extra-id"
    host.adapters(refresh=True)
    busy = service._owners.claim("extra-id", "another")
    assert not host.sweep_now("extra")["ok"]
    service._owners.release(busy)
    assert len(drive.threads) == 4 and len(calls) == 5
    assert host.sweep_now("extra")["ok"]
    resumed = drive.threads[-1]
    assert resumed is not reconnected
    monkeypatch.setattr(resumed["args"][0].stop, "wait", lambda delay: len(calls) > 7)
    resumed["target"](*resumed["args"])
    assert len(calls) == 7 and host._workers["extra"].given_up
    host.stop()
    assert host.start("next", {"wifi_adapters": "extra"})["ok"]
    assert host._workers["extra"].usb_retries == 0


def test_recovery_rechecks_usb_identity_before_each_retry(drive, monkeypatch):
    host = drive.host
    host.start("trip", {})
    job = drive.threads[1]
    worker = job["args"][0]
    calls = []

    def sweep(scanner):
        calls.append(scanner.interface)
        drive.adapters[1]["guid"] = "replacement"
        raise service.wifi_sweep.ScanError("Reader disconnected")

    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)
    monkeypatch.setattr(worker.stop, "wait", lambda delay: worker.usb_retries > 3)
    job["target"](*job["args"])
    assert calls == ["extra"] and worker.sweeps == 1
    assert worker.usb_retries == 3 and "changed" in worker.given_up
    assert not host.sweep_now("extra")["ok"]
    assert calls == ["extra"]


def test_usb_power_trials_stop_and_manual_sweep_still_needs_headroom(drive, monkeypatch):
    host = drive.host
    host.start("trip", {"wifi_adapters": ["main", "extra"]})
    job = drive.threads[1]
    worker = job["args"][0]
    calls = []

    def fail(scanner):
        calls.append(scanner.interface)
        raise service.wifi_sweep.ScanError("Reader missing")

    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", fail)
    drive.report()
    for attempt in range(1, 4):
        drive.report(300)
        assert states(drive.report(300))["extra"] == "resuming"
        monkeypatch.setattr(worker.stop, "wait", lambda delay: len(calls) >= attempt)
        host._scan(*job["args"])
        assert worker.usb_retries == attempt
    service._owners.release(worker.claim)
    assert not host.sweep_now("extra")["ok"]
    for _ in range(5):
        assert states(drive.report(300))["extra"] == "given_up"
    drive.clock[0] += 60
    assert not host.sweep_now("extra")["ok"]
    assert calls == ["extra"] * 3
    drive.report(300)
    drive.report(300)
    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", lambda scanner: [])
    assert host.sweep_now("extra")["ok"]
    assert states(host.status())["extra"] == "verifying"
    assert states(drive.report(440))["extra"] == "restored"
    assert states(drive.report())["extra"] == "given_up"


@pytest.mark.parametrize("lost", ["before the retry", "during the adapter check", "to an overload"])
def test_a_retry_waits_when_its_recovery_readings_no_longer_hold(drive, monkeypatch, lost):
    host = drive.host
    host.start("trip", {})
    worker, *_ = job = drive.threads[1]["args"]
    worker.usb_retries = service._USB_RETRY_LIMIT - 1
    drive.report()
    drive.report(300)
    drive.clock[0] += 58
    assert states(drive.report(300))["extra"] == "resuming"
    sweep = Mock(return_value=[])
    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)

    def inventory():
        if lost == "during the adapter check":
            drive.clock[0] = 162
        elif lost == "to an overload":
            drive.report()
        return drive.adapters

    monkeypatch.setattr(service.wifi_inventory, "wifi_adapters", inventory)
    if lost == "before the retry":
        drive.clock[0] = 162

    def one_pass():
        monkeypatch.setattr(worker.stop, "wait", Mock(side_effect=[False, True]))
        host._scan(*job)

    one_pass()
    assert drive.clock[0] == 162 and not sweep.called
    # Without a sweep it is not one of the few retries a recording gets.
    assert worker.usb_retries == service._USB_RETRY_LIMIT - 1 and not worker.given_up
    assert bool(worker.error) is (lost != "before the retry")
    assert states(host.status())["extra"] == "paused"
    monkeypatch.setattr(service.wifi_inventory, "wifi_adapters", lambda: drive.adapters)
    drive.report(300)
    assert states(drive.report(300))["extra"] == "resuming"
    one_pass()
    sweep.assert_called_once()
    assert states(host.status())["extra"] == "verifying"


def test_a_manual_retry_needs_both_recovery_readings(drive, monkeypatch):
    sweep = Mock(return_value=[])
    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)
    host = drive.host
    host.start("trip", {"wifi_adapters": ["main", "extra"]})
    worker = drive.threads[1]["args"][0]
    worker.usb_retries = service._USB_RETRY_LIMIT
    drive.report()
    assert worker.given_up
    service._owners.release(worker.claim)
    drive.report(300)
    drive.clock[0] += 58
    drive.report(300)
    drive.clock[0] += 1
    refused = host.sweep_now("extra")
    assert (refused["ok"], refused["reason"]) == (False, "Wait for confirmed USB headroom.")
    assert not sweep.called
    drive.report(300)
    drive.report(300)
    assert host.sweep_now("extra")["ok"]
    sweep.assert_called_once()


def test_in_flight_sweep_is_not_reported_as_paused_until_it_finishes(drive, monkeypatch):
    drive.host.start("trip", {})
    job = drive.threads[1]
    worker = job["args"][0]
    observed = []

    def sweep(scanner):
        observed.append(states(drive.report())["extra"])
        return []

    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", sweep)
    monkeypatch.setattr(worker.stop, "wait", lambda delay: worker.sweeps > 0)
    job["target"](*job["args"])
    assert observed == ["pausing"]
    assert states(drive.host.status())["extra"] == "paused"


def test_shared_connection_reports_owners_without_changing_the_preference(drive, monkeypatch):
    monkeypatch.setattr("src.config.settings.saved_serial_port", lambda: "Board B")
    drive.ctx.device_manager = SimpleNamespace(
        _lock=RLock(), _conn_owners={"Board A": {"terminal", "wardrive"}},
        _devices={"Board A": SimpleNamespace(port="Board A", connected=True)})
    assert drive.host.status()["ports"] == {
        "next_start": "Board B",
        "connections": [{"port": "Board A", "owners": ["Terminal", "Drive"], "connected": True}],
    }


@pytest.mark.parametrize("uncertain", [False, True])
def test_deep_scan_stop_retains_loss_and_requires_a_matching_managed_adapter(drive, deep, uncertain):
    host = drive.host
    extra = deep.reader(1, frames=40)
    spare = deep.reader(2, frames=18, dropped=2, relief="spare used 40% CPU. The limit is 25%.")
    deep.record(extra, spare)
    extra.release("verified")
    if uncertain:
        spare.restoration = "release_unconfirmed"
    else:
        spare.release("verified")
    record = host.stop()["deep_records"][1]
    assert record["reason"] == spare.relief
    assert record["frames"] == 18 and record["dropped"] == 2 and not record["restored"]
    for guid, mode, expected in [("other", "managed", False), ("spare-id", "monitor", False),
                                 ("spare-id", "managed", not uncertain)]:
        drive.adapters[-1].update(guid=guid, type=mode)
        host.adapters(refresh=True)
        assert host.status()["deep_records"][1]["restored"] is expected
        if guid == "spare-id":
            assert (guid in host._listeners(drive.adapters)) is not expected
            assert bool(host.adapters()[-1].get("reason")) is not expected
