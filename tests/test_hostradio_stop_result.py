"""What the stop of this computer's radios answers, and what a start that fails leaves on."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from src.core.drive import service as drive_service
from src.core.drive.store import SessionStore
from src.core.field.hub import FieldHub
from src.core.hostradio import service, wifi_inventory, wifi_sweep

STOPPING = "Bluetooth LE is still stopping."
UNRELEASED = "Bluetooth LE release was not confirmed. Check the adapter and restart the app."
CLEAN = {"ok": True, "reason": ""}
STILL = {"ok": False, "reason": STOPPING}
HELD = {"ok": False, "reason": UNRELEASED}
ADAPTER = {"interface": "wifi0", "bands": ["2.4", "6"], "external": False}
BLE = {"wifi": False, "ble": True}
WIFI = {"wifi": True, "ble": False}
DEEP = {"wifi": False, "ble": True, "deep_scan": True}


class Input:
    def __init__(self, name, asked, stopped, **status):
        self.name, self.asked, self.stopped = name, asked, stopped
        self.state = {"ok": True, "running": False, **status}

    def status(self):
        return dict(self.state)

    def start(self, *_):
        self.asked.append((self.name, "start"))
        self.state["running"] = True
        return dict(CLEAN)

    def readers(self):
        return []

    def stop(self, *_):
        self.asked.append((self.name, "stop"))
        self.state["running"] = False
        return self.stopped


class Scanner(Input):
    """Answers `unstopped` from what it is doing, for as long as that is so."""

    stopping = unreleased = False

    def start(self, *_):
        self.stopping = False
        return super().start()

    def stop(self):
        said = super().stop()
        self.stopping = True
        self.state["running"] = said == STILL
        self.unreleased = self.unreleased or said == HELD
        return said

    def end(self):
        self.state["running"] = False
        self.stopped = CLEAN

    def unstopped(self):
        if self.unreleased:
            return UNRELEASED
        return STOPPING if self.stopping and self.state["running"] else ""


def radios(ble=None, deep=None):
    """The real service over stand-ins that answer their stop as given."""
    asked = []
    services = {"host_ble": Scanner("host_ble", asked, ble),
                "deepscan": Input("deepscan", asked, deep, listeners=[])}
    host = service.build(SimpleNamespace(service=services.get, hub=FieldHub()))
    services["hostradio"] = host
    return host, services, asked


@pytest.fixture(autouse=True)
def one_adapter(monkeypatch):
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: [dict(ADAPTER)])
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", lambda self: [])


@pytest.fixture
def drives(tmp_path):
    """Real drives on the real radio service, over a scanner that answers its stop as given."""
    made = []

    def build(answer=CLEAN):
        host, services, asked = radios(ble=answer, deep=CLEAN)
        store = SessionStore(tmp_path)
        services.update(drive_store=store, alert_watch=Input("alert_watch", [], CLEAN))
        drive = drive_service.build(SimpleNamespace(
            hub=FieldHub(), service=services.get, load_settings=dict,
            health=lambda: {"disk_free_bytes": 32 * 1024**2}))

        def start(options=BLE):
            return drive.start({"sources": ["hostradio"], "hostradio": options}).id

        made.append(host)
        return SimpleNamespace(drive=drive, start=start, host=host, store=store, asked=asked,
                               scanner=services["host_ble"], deep=services["deepscan"])
    yield build
    for host in made:
        host.stop()


def refuse_to_delete(*_, **__):
    raise AssertionError("The drive was deleted.")


def told_and_kept(on, id, keep=False):
    """The end of the drive fails, and nothing of it is deleted."""
    on.store.delete = refuse_to_delete
    with pytest.raises(RuntimeError, match="hostradio did not stop."):
        on.drive.stop(id, keep=keep, confirm_discard=not keep)
    assert on.store.load(id).state == "stopped"


def discarded(on, id):
    return on.drive.stop(id, keep=False, confirm_discard=True).state == "discarded"


@contextmanager
def sweeping(host, monkeypatch):
    """A sweep asked for by hand that is on the air until the block ends."""
    began, go = Event(), Event()

    def sweep(_):
        began.set()
        assert go.wait(10)
        return []

    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", sweep)
    with ThreadPoolExecutor(max_workers=1) as pool:
        answer = pool.submit(host.sweep_now, "wifi0")
        try:
            assert began.wait(10)
            yield answer
        finally:
            go.set()


# What can stop the radios before the drive that started them asks: STOP ALL, the closing app,
# and a stop that names no run.
@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("overtaker", [None, "cancel_all", "close", "stop"])
@pytest.mark.parametrize("answer", [STILL, HELD])
def test_a_drive_is_kept_when_its_bluetooth_did_not_stop(drives, answer, overtaker, keep):
    on = drives(answer)
    id = on.start()
    if overtaker:
        getattr(on.host, overtaker)()
    told_and_kept(on, id, keep)


@pytest.mark.parametrize("overtaker", ["cancel_all", "close"])
def test_a_discard_that_waits_on_another_stop_is_told_that_it_failed(drives, overtaker):
    on = drives(STILL)
    id = on.start()
    on.store.delete = refuse_to_delete
    entered, free, heard = Event(), Event(), []
    answer = on.scanner.stop

    def slow():
        entered.set()
        assert free.wait(10)
        return answer()

    def discard():
        try:
            heard.append(on.drive.stop(id, keep=False, confirm_discard=True))
        except RuntimeError as error:
            heard.append(str(error))

    on.scanner.stop = slow
    pressed, asked = Thread(target=getattr(on.host, overtaker)), Thread(target=discard)
    pressed.start()
    try:
        assert entered.wait(10)
        asked.start()
        end = monotonic() + 10
        while on.drive.state()["state"] != "stopping" and monotonic() < end:
            sleep(0.001)
        assert on.drive.state()["state"] == "stopping"
    finally:
        free.set()
        pressed.join(10)
    asked.join(10)

    assert heard == ["hostradio did not stop."]
    assert on.store.load(id).state == "stopped"


@pytest.mark.parametrize("overtaken", [False, True])
def test_a_failed_stop_is_told_for_as_long_as_it_is_so(overtaken):
    host, services, asked = radios(ble=STILL)
    host.start("drive", BLE)
    if overtaken:
        host.cancel_all()

    for _ in range(2):
        said = host.stop_session("drive", ble=True)
        assert said["ok"] is False and said["reason"] == STOPPING

    services["host_ble"].end()
    said = host.stop_session("drive", ble=True)
    assert said["ok"] is True and said["reason"] == ""
    assert asked == [("host_ble", "start"), ("host_ble", "stop")]


def test_a_failed_stop_is_told_though_the_scan_ends_right_after_it(drives, monkeypatch):
    on = drives(STILL)
    id = on.start()
    monkeypatch.setattr(on.scanner, "unstopped", lambda: "")
    told_and_kept(on, id)


def test_a_status_that_cannot_be_read_uses_nothing_up(monkeypatch):
    host, _, _ = radios(ble=STILL)
    host.start("drive", BLE)

    def unreadable():
        raise OSError("status unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(host, "status", unreadable)
        with pytest.raises(OSError, match="status unavailable"):
            host.stop_session("drive", ble=True)

    said = host.stop_session("drive", ble=True)
    assert said["ok"] is False and said["reason"] == STOPPING


@pytest.mark.parametrize("unplugged", [True, False])
@pytest.mark.parametrize("answer", [CLEAN, STILL])
def test_the_end_of_a_run_leaves_the_radios_of_a_later_run_alone(drives, monkeypatch, answer,
                                                                unplugged):
    on = drives(answer)
    first = on.start()
    on.host.cancel_all()
    assert on.host.start("second", WIFI)["ok"]
    if unplugged:
        monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: [])
        on.host.adapters(refresh=True)
        assert on.host.status()["ok"] is False
    before, workers = on.host.status(), dict(on.host._workers)
    assert bool(workers) is not unplugged

    if answer is STILL:
        told_and_kept(on, first)
    else:
        assert discarded(on, first)
    after = on.host.status()
    assert (after["session_id"], after["running"], after["reason"]) == (
        "second", True, before["reason"])
    assert on.host._workers == workers
    assert not any(worker.stop.is_set() for worker in workers.values())

    said = on.host.stop_session(first, ble=True)
    assert said["ok"] is (answer is CLEAN)
    assert said["reason"] == ("" if answer is CLEAN else STOPPING)


def raising(error):
    def fail(*_, **__):
        raise error
    return fail


@pytest.mark.parametrize("where, name, error", [
    ("deepscan", "status", OSError("deep scan status")),
    ("deepscan", "start", KeyError("deep scan start")),
    ("deepscan", "start", SystemExit("deep scan start")),
    ("hostradio", "status", OSError("radio status")),
])
def test_a_start_that_raises_turns_off_what_it_had_switched_on(monkeypatch, where, name, error):
    host, services, asked = radios(ble=CLEAN, deep=CLEAN)
    monkeypatch.setattr(services[where], name, raising(error))

    with pytest.raises(type(error)) as caught:
        host.start("drive", DEEP)

    assert caught.value is error
    assert asked[0] == ("host_ble", "start") and asked[-1] == ("host_ble", "stop")
    assert not services["host_ble"].state["running"]
    assert host._owned == [] and not host.running()


def test_a_start_that_finds_the_radios_in_use_leaves_them_on(monkeypatch):
    host, _, asked = radios(ble=CLEAN)
    assert host.start("live", BLE)["ok"]

    said = host.start("other", BLE)
    assert said["ok"] is False and said["reason"] == "Host radio is in use."

    with monkeypatch.context() as patch:
        patch.setattr(host, "status", raising(OSError("radio status")))
        with pytest.raises(OSError, match="radio status"):
            host.start("live", BLE)

    assert asked == [("host_ble", "start")]
    assert host.running() and host.status()["session_id"] == "live"


@pytest.mark.parametrize("ending", ["cancel_all", "keep", "discard"])
def test_a_later_start_that_raises_leaves_no_radio_for_the_first_drive_to_miss(
        drives, monkeypatch, ending):
    on = drives()
    first = on.start()
    on.host.cancel_all()
    monkeypatch.setattr(on.deep, "status", raising(OSError("deep scan status")))
    with pytest.raises(OSError, match="deep scan status"):
        on.host.start("second", DEEP)

    assert not on.scanner.state["running"]
    if ending == "cancel_all":
        on.drive.cancel_all()
    else:
        on.drive.stop(first, keep=ending == "keep", confirm_discard=ending == "discard")

    assert not on.scanner.state["running"] and not on.host.running()
    assert on.asked == [("host_ble", "start"), ("host_ble", "stop")] * 2


def test_the_end_of_a_drive_whose_radios_were_stopped_spares_a_later_sweep(drives, monkeypatch):
    on = drives()
    id = on.start()
    on.host.cancel_all()
    with sweeping(on.host, monkeypatch) as sweep:
        on.drive.stop(id, keep=True)
    assert sweep.result(10)["ok"] is True


def test_a_run_without_a_name_spares_a_sweep_begun_after_its_radios_were_stopped(monkeypatch):
    host, _, _ = radios(ble=CLEAN)
    assert host.start(None, BLE)["ok"]
    host.cancel_all()
    with sweeping(host, monkeypatch) as sweep:
        assert host.stop_session(None, ble=True)["ok"] is True
    assert sweep.result(10)["ok"] is True


def test_the_end_of_a_drive_with_live_radios_cancels_a_sweep(drives, monkeypatch):
    on = drives()
    id = on.start()
    with sweeping(on.host, monkeypatch) as sweep:
        on.drive.stop(id, keep=True)
    assert sweep.result(10)["reason"] == "Wi-Fi sweep cancelled."


@pytest.mark.parametrize("answer", [STILL, HELD])
def test_a_drive_without_bluetooth_is_not_told_of_an_earlier_scan(drives, answer):
    on = drives(answer)
    assert on.host.start("earlier", BLE)["ok"]
    on.host.stop()
    assert on.scanner.unstopped()

    assert discarded(on, on.start(WIFI))


def test_a_drive_that_asked_for_bluetooth_is_told_of_a_scan_still_stopping(drives):
    on = drives(STILL)
    told_and_kept(on, on.start(), keep=True)

    second = on.start()
    assert on.asked == [("host_ble", "start"), ("host_ble", "stop")]
    told_and_kept(on, second)
    assert on.host.stop_session(second, ble=True)["reason"] == STOPPING


@pytest.mark.parametrize("answer", [CLEAN, None])
def test_a_clean_stop_answers_as_the_status_does(answer):
    host, _, _ = radios(ble=answer)
    host.start("drive", BLE)
    said = host.stop()
    assert said["ok"] is True and said["reason"] == ""
    assert said == host.status()


def test_a_clean_stop_of_a_run_answers_as_the_status_does():
    host, _, _ = radios(ble=CLEAN)
    host.start("drive", BLE)
    assert host.stop_session("drive", ble=True) == host.status()


@pytest.mark.parametrize("stop_all_first", [False, True])
def test_a_discarded_drive_goes_when_its_radios_stopped(drives, stop_all_first):
    on = drives()
    id = on.start()
    if stop_all_first:
        on.host.cancel_all()
    assert discarded(on, id)
    assert not on.store.list()


def test_an_older_deep_scan_error_is_not_a_failed_stop():
    older = {"ok": False, "running": False, "readers": [],
             "error": "Busy CPU: Deep scan stopped. Scanning normally."}
    host, _, asked = radios(deep=older)
    assert host.start("drive", {"wifi": False, "deep_scan": True})["ok"]

    assert host.stop()["ok"] is True
    assert asked[-1] == ("deepscan", "stop")


def test_every_input_is_asked_to_stop_and_the_scanner_is_told():
    host, _, asked = radios(ble=STILL, deep={"ok": True, "running": False, "readers": []})
    assert host.start("drive", DEEP)["ok"]

    said = host.stop_session("drive", ble=True)

    assert asked[-2:] == [("deepscan", "stop"), ("host_ble", "stop")]
    assert said["ok"] is False and said["reason"] == STOPPING


@pytest.mark.parametrize("answer, reason", [
    (STILL, STOPPING),
    (HELD, UNRELEASED),
    ({"ok": False, "reason": ""}, "A host radio input did not stop."),
    ({"ok": False}, "A host radio input did not stop."),
])
def test_a_stop_that_names_no_run_tells_a_failure_once(answer, reason):
    host, services, _ = radios(ble=answer)
    assert host.start("first", BLE)["ok"]

    said = host.stop()
    assert said["ok"] is False and said["reason"] == reason
    assert said["running"] is False and not said["session_id"]

    assert host.status()["ok"] is True and host.status()["reason"] == ""
    services["host_ble"].end()
    assert host.start("second", BLE)["ok"]
    assert host.stop()["ok"] is True


def test_a_drive_resumed_after_the_scan_has_ended_stops_clean(drives):
    on = drives(STILL)
    id = on.start()
    with suppress(RuntimeError):
        on.drive.stop(id, keep=True)
    on.scanner.end()

    assert on.drive.resume(id).id == id
    assert on.drive.stop(id, keep=True).state == "stopped"
