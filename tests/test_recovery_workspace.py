"""Offline checks for radio ownership, bounded recovery and reader status."""

import ctypes as ct
import json
import shutil
import subprocess
import sys
from contextlib import nullcontext, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.core.hostradio import ble_host, deepscan, recovery, service
from src.core.sdr.owner import ReceiverOwner
from src.ui.web import hostradio_api
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import COMMAND, HOME, desktop


@pytest.mark.parametrize("failure", ["silence", "timeout", "release", "recovered"])
def test_bluetooth_recovery(monkeypatch, failure):
    scanner = ble_host.BleHostScanner(Mock())
    starts, stops, states = [], [], []

    class Scanner:
        def __init__(self, detection_callback):
            self.detect = detection_callback

        async def start(self):
            starts.append(self)
            if failure == "timeout":
                raise TimeoutError
            if failure == "recovered" and len(starts) == 2:
                states.append(scanner.status()["recovery"])
                self.detect(SimpleNamespace(address="bad"), SimpleNamespace(rssi=-42))
                states.append(scanner.status()["recovery"])
                self.detect(SimpleNamespace(address="02:01:02:03:04:05"), SimpleNamespace(rssi=-42))
                states.append(scanner.status()["recovery"])
                scanner.cancel_all()

        async def stop(self):
            stops.append(self)
            if failure == "release":
                raise TimeoutError

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=Scanner))
    monkeypatch.setattr(ble_host, "_QUIET_SECONDS", 0)
    scanner._run()
    status = scanner.status()
    assert stops == starts
    if failure == "recovered":
        assert states == ["retrying", "retrying", "recovered"]
        assert len(starts) == 2 and status["observations"] == 1
        assert not status["reason"]
    elif failure == "release":
        assert len(starts) == 1 and "release" in status["reason"]
        assert not scanner.stop()["ok"] and not scanner.start()["ok"]
    else:
        assert len(starts) == 4 and status["restarts"] == 3
        assert status["recovery"] == "manual"
        assert ("startup" if failure == "timeout" else "advertisements") in status["reason"]
        assert "Check" in status["reason"]


@pytest.fixture
def radio(monkeypatch):
    adapter = dict(interface="spare", external=True, type="managed", phy="phy2",
                   mac="02:01:02:03:04:05", usb_id="1234:5678", driver="ath9k_htc",
                   bands=["2.4"], monitor=True)
    wifi = SimpleNamespace(adapters=lambda **kw: [adapter], status=lambda: {})
    ctx = SimpleNamespace(requires_auth=lambda f: f, requires_csrf=lambda f: f,
                          admit=lambda: lambda: False,
                          local_only=True, behind_proxy=False, starting=lambda: nullcontext(True),
                          load_settings=lambda: {})
    scan = deepscan.DeepScan(ctx)
    ctx.service = {"hostradio": wifi, "deepscan": scan}.get
    app = Flask(__name__)
    app.testing = True
    hostradio_api.register(app, ctx)
    rig = SimpleNamespace(scan=scan, client=app.test_client(), adapter=adapter,
                          current=adapter.copy(), mode="managed", channel=6, writes=[],
                          failures=0, released=True, on_end=lambda: None)

    class Capture:
        ran = True

        def __init__(self, argv, env, *, own):
            rig.mode = "monitor"
            rig.channel = 11

        def gone(self):
            return True

        def end(self):
            rig.on_end()
            return rig.released

        def close(self):
            pass

    def command(argv, *, whole):
        assert argv[:3] == ["iw", "dev", "spare"]
        if argv[3] == "set":
            rig.writes.append(argv[4:])
            if argv[4] == "channel":
                rig.channel = int(argv[5])
            elif rig.failures:
                rig.failures -= 1
            else:
                rig.mode = argv[5]
        info = (f"Interface spare\n\tifindex 7\n\twiphy 2\n\taddr {rig.current['mac']}\n"
                f"\ttype {rig.mode}\n"
                f"\tchannel {rig.channel} (2437 MHz)\n")
        return SimpleNamespace(code=0, stdout=info, seen_gone=True)

    monkeypatch.setattr(service, "_owners", ReceiverOwner())
    monkeypatch.setattr(deepscan, "_tshark", lambda ctx: ("tshark", ""))
    monkeypatch.setattr(deepscan, "_default_route", set)
    monkeypatch.setattr(deepscan, "_privilege", lambda *args: "")
    monkeypatch.setattr(scan, "_load", lambda worker, now: None)
    monkeypatch.setattr(deepscan, "shutil", SimpleNamespace(which=lambda name: name))
    monkeypatch.setattr(recovery, "linux_link", lambda name: rig.current)
    monkeypatch.setattr(deepscan.tool_process, "capture", command)
    monkeypatch.setattr(deepscan.tool_process, "OwnedTree", Capture)
    rig.worker = deepscan._Listener(adapter.copy(), [])
    scan._listeners.append(rig.worker)
    rig.run = lambda: scan._run(rig.worker, "tshark", "iw")
    return rig


def test_restores_once_and_verifies_after_transient_failure(radio):
    radio.failures = 1
    radio.run()
    assert radio.mode == "managed" and radio.channel == 6
    assert radio.writes == [["channel", "6"], ["type", "managed"], ["type", "managed"]]
    status = radio.scan.stop()
    assert not status["restoration_uncertain"] and not status["listeners"]
    assert status["readers"][0]["restoration"] == "verified"
    assert service._owners.owner_of("phy2") is None
    assert not radio.scan.running()


def test_successful_exit_without_mode_change_exhausts_the_limit(radio):
    radio.failures = 20
    radio.run()
    assert radio.mode == "monitor"
    assert radio.writes.count(["type", "managed"]) == recovery.MAX_ATTEMPTS


def test_status_during_release_keeps_cached_adapter_unavailable(radio, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    radio.scan._listeners = []
    assert radio.client.post("/api/hostradio/refresh", json={}).status_code == 200
    assert radio.client.get("/api/hostradio/state").get_json()["capabilities"][0]["available"]
    radio.scan._listeners.append(radio.worker)
    during = {}
    radio.on_end = lambda: during.update(radio.client.get("/api/hostradio/state").get_json())
    radio.run()
    assert during["health"]["restoration_uncertain"]
    assert not during["capabilities"][0]["available"]
    after = radio.client.get("/api/hostradio/state").get_json()
    assert not after["health"]["restoration_uncertain"]


@pytest.mark.parametrize("reattached", [True, False])
def test_one_recheck_when_usb_disappears(radio, monkeypatch, reattached):
    missing = []

    def read(name):
        if not missing or not reattached:
            missing.append(name)
            raise FileNotFoundError
        return radio.current

    radio.on_end = lambda: monkeypatch.setattr(recovery, "linux_link", read)
    radio.run()
    assert len(missing) == (1 if reattached else 2)
    assert radio.scan.stop()["restoration_uncertain"] is not reattached
    assert bool(radio.writes) is reattached


def test_refresh_after_failed_restore_is_read_only(radio, monkeypatch):
    radio.failures = 20
    radio.run()
    for _ in range(2):
        assert not radio.scan.stop()["ok"]
        result = radio.client.get("/api/hostradio/state?brief=1").get_json()
        assert result["health"]["restoration_uncertain"]
        assert not result["deepscan"]["available"]
        assert result["deepscan"]["active"] == 0
        assert service._owners.owner_of("phy2") == "deepscan"
    assert radio.client.post("/api/hostradio/sweep", json={"adapter": "spare"}).status_code == 409
    radio.mode = "managed"
    monkeypatch.setattr(sys, "platform", "linux")
    assert radio.client.post("/api/hostradio/refresh", json={}).status_code == 200
    state = radio.client.get("/api/hostradio/state").get_json()
    assert not state["health"]["restoration_uncertain"]
    assert state["deepscan"]["readers"][0]["restoration"] == "verified"
    assert radio.writes.count(["type", "managed"]) == recovery.MAX_ATTEMPTS


@pytest.mark.parametrize("outcome", ["verified", "unresolved", "release_unconfirmed"])
def test_power_stop_keeps_loss_until_the_same_adapter_is_verified(radio, monkeypatch, outcome):
    ctx = radio.scan._ctx
    host = service.build(ctx)
    ctx.service = {"hostradio": host, "deepscan": radio.scan}.get
    inventory = [dict(interface="main", external=False, type="managed", bands=["2.4"]),
                 radio.adapter.copy()]
    monkeypatch.setattr(service.wifi_inventory, "wifi_adapters", lambda: inventory)
    monkeypatch.setattr(service, "Thread", Mock())
    monkeypatch.setattr(deepscan, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(deepscan, "_steps", lambda *args: [])
    monkeypatch.setattr(deepscan.tool_process.OwnedTree, "gone",
                        lambda tree: radio.scan._listeners[0].stop.wait())
    radio.scan._listeners = []
    radio.failures = recovery.MAX_ATTEMPTS if outcome == "unresolved" else 0
    radio.released = outcome != "release_unconfirmed"
    try:
        assert host.start("drive", {"deep_scan": True})["ok"]
        reader, = radio.scan._listeners
        reader.frames, reader.dropped = 56, 2
        host._power_report(dict(service="usb_power", observed=service.monotonic(), hub="Dock",
                                measured_ma=580, budget_ma=500, optional={"spare": 160}))
        assert reader.stop.is_set()
        reader.thread.join()
        assert reader.restoration == outcome
        record, = host.stop()["deep_records"]
        assert "580 mA" in record["reason"] and not record["restored"]
        assert (record["frames"], record["dropped"]) == (56, 2)
        writes = list(radio.writes)

        def refresh():
            assert radio.client.post("/api/hostradio/refresh", json={}).status_code == 200
            state = radio.client.get("/api/hostradio/state").get_json()
            record, = state["wifi"]["deep_records"]
            assert record["uncertain"] == state["health"]["restoration_uncertain"]
            return record["restored"]

        inventory[1]["mac"] = "02:99:99:99:99:99"
        assert not refresh()
        inventory[1] = radio.adapter.copy()
        assert refresh() is (outcome == "verified")
        radio.mode, radio.channel = "managed", 6
        assert refresh() is (outcome != "release_unconfirmed")
        assert radio.writes == writes
    finally:
        host.close()


def test_one_pending_reader_does_not_hide_another_readers_recovery(radio, monkeypatch):
    other = dict(radio.adapter, interface="second", phy="phy3", mac="02:01:02:03:04:06")
    monkeypatch.setattr(service.wifi_inventory, "wifi_adapters", lambda: [radio.adapter, other])
    host = service.build(radio.scan._ctx)
    held = deepscan._Listener(other, [])

    def start(plan, inventory):
        radio.scan._listeners.append(held)
        held.claim = service._owners.claim("phy3", "deepscan")
        return radio.scan.status()

    monkeypatch.setattr(radio.scan, "start", start)
    assert host.start("drive", {"wifi": False, "deep_scan": True})["ok"]
    radio.scan._reduce_load(radio.worker, 45, 10)
    assert held.stop.is_set() and "CPU" in held.relief
    held.restoration = "release_unconfirmed"
    radio.run()
    assert radio.worker.restoration == "verified"
    host.stop()
    host.adapters(refresh=True)
    finished, pending = host.status()["deep_records"]
    assert finished["restored"] and not finished["uncertain"]
    assert pending["uncertain"] and not pending["restored"]
    assert pending["reason"] == held.relief


@pytest.mark.parametrize("change", [{"mac": "02:99:99:99:99:99"}, {"phy": "phy9"},
                                    {"connected": True}, {"busy": True}])
def test_swap_or_new_user_after_capture_prevents_writes(radio, change):
    radio.on_end = lambda: radio.current.update(change)
    radio.run()
    assert not radio.writes
    assert radio.scan.stop()["restoration_uncertain"]


def test_unconfirmed_process_exit_blocks_restoration(radio):
    radio.released = False
    radio.run()
    assert not radio.writes and radio.scan.stop()["restoration_uncertain"]


def test_capture_never_borrowed_does_not_restore(radio, monkeypatch):
    def failed(*args, own):
        raise OSError

    monkeypatch.setattr(deepscan.tool_process, "OwnedTree", failed)
    radio.run()
    assert not radio.writes
    assert not radio.scan.stop()["restoration_uncertain"]
    assert service._owners.owner_of("phy2") is None


def test_swap_between_channel_and_mode_writes(radio, monkeypatch):
    command = deepscan.tool_process.capture

    def swap(argv, *, whole):
        result = command(argv, whole=whole)
        if argv[3:5] == ["set", "channel"]:
            radio.current["mac"] = "02:99:99:99:99:99"
        return result

    monkeypatch.setattr(deepscan.tool_process, "capture", swap)
    radio.run()
    assert radio.writes == [["channel", "6"]]
    assert radio.scan.stop()["restoration_uncertain"]


def test_replacement_before_start_is_never_borrowed(radio):
    radio.current["mac"] = "02:99:99:99:99:99"
    radio.run()
    assert not radio.writes and radio.mode == "managed"
    assert "identity" in radio.worker.error


@pytest.mark.parametrize("swapped", [False, True])
def test_windows_rechecks_adapter_after_capture(radio, monkeypatch, swapped):
    radio.worker.adapter.update(guid="original", phy="")
    current = radio.worker.adapter.copy()
    monkeypatch.setattr(recovery.wifi_inventory, "wifi_adapters", lambda: [current])
    mode = Mock(return_value=recovery.Mode("managed"))
    monkeypatch.setattr(recovery, "_windows_mode", mode)
    if swapped:
        radio.on_end = lambda: current.update(guid="replacement")
    radio.scan._run(radio.worker, "tshark", None)
    assert radio.scan.stop()["restoration_uncertain"] is swapped
    assert mode.call_count == (1 if swapped else 2)
    assert not radio.writes


@pytest.mark.parametrize("operation", [1, 4, 0x80000000])
def test_windows_operation_mode_is_read_from_the_driver(monkeypatch, operation):
    values = {6: ct.c_uint32(4), 12: ct.c_uint32(operation)}

    def query(handle, interface, opcode, reserved, size, data, kind):
        size._obj.value = 4
        data._obj.value = ct.addressof(values[opcode])
        return 0

    api = Mock()
    api.WlanOpenHandle.return_value = 0
    api.WlanQueryInterface.side_effect = query
    monkeypatch.setattr(ct, "WinDLL", lambda *a, **kw: api, raising=False)
    guid = "00000000-0000-0000-0000-000000000001"
    if operation == 0x80000000:
        with pytest.raises(recovery.Unavailable):
            recovery._windows_mode(guid)
    else:
        assert recovery._windows_mode(guid) == recovery.Mode("managed", operation=operation)
    assert api.WlanFreeMemory.call_count == 2
    api.WlanCloseHandle.assert_called_once()


def test_windows_probe_must_release_before_reuse(radio, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    radio.scan._listeners = []
    radio.adapter.update(guid="first", phy="")
    monkeypatch.setattr(recovery.wifi_inventory, "wifi_adapters", lambda: [radio.adapter])
    monkeypatch.setattr(recovery, "_windows_mode", lambda guid: recovery.Mode("managed"))
    probe = Mock(return_value=SimpleNamespace(code=0, stdout="data", seen_gone=False))
    monkeypatch.setattr(deepscan.tool_process, "capture", probe)
    assert not radio.scan.capabilities()[0]["available"]
    assert radio.scan.status()["restoration_uncertain"]
    radio.adapter.update(guid="second")
    assert not radio.scan.capabilities()[0]["available"]
    probe.assert_called_once()


def test_separate_stops_retain_each_unconfirmed_probe(radio, monkeypatch):
    monkeypatch.setattr(deepscan, "sys", SimpleNamespace(platform="win32"))
    radio.scan._listeners = []
    radio.adapter.update(guid="first", phy="")
    monkeypatch.setattr(recovery.wifi_inventory, "wifi_adapters", lambda: [radio.adapter])
    monkeypatch.setattr(recovery, "_windows_mode", lambda guid: recovery.Mode("managed"))
    probe = Mock(return_value=SimpleNamespace(code=0, stdout="data", seen_gone=False))
    monkeypatch.setattr(deepscan.tool_process, "capture", probe)
    assert not radio.scan.capabilities()[0]["available"]
    assert radio.scan.stop()["restoration_uncertain"]
    radio.adapter.update(interface="other", guid="second", mac="02:01:02:03:04:06")
    assert not radio.scan.capabilities()[0]["available"]
    for state in (radio.scan.status(), radio.scan.stop()):
        assert {r["interface"] for r in state["readers"] if r["restoration_uncertain"]} == {
            "spare", "other"}
    radio.adapter.update(interface="spare", guid="replacement")
    assert not radio.scan.capabilities()[0]["available"]
    assert probe.call_count == 2


def test_windows_recheck_verifies_without_borrowing_again(radio, monkeypatch):
    monkeypatch.setattr(deepscan, "sys", SimpleNamespace(platform="win32"))
    radio.scan._listeners = []
    radio.adapter.update(guid="first", phy="")
    monkeypatch.setattr(recovery.wifi_inventory, "wifi_adapters", lambda: [radio.adapter])
    station = recovery.Mode("managed", operation=4)
    mode = Mock(side_effect=[station, recovery.Unavailable("Mode unknown.")])
    monkeypatch.setattr(recovery, "_windows_mode", mode)
    probe = Mock(return_value=SimpleNamespace(code=0, stdout="data", seen_gone=True))
    monkeypatch.setattr(deepscan.tool_process, "capture", probe)
    assert not radio.scan.capabilities()[0]["available"]
    assert radio.scan.status()["restoration_uncertain"]
    mode.side_effect = None
    mode.return_value = station
    result, = radio.scan.capabilities()
    assert not result["available"] and "restored" in result["reason"]
    assert not radio.scan.status()["restoration_uncertain"]
    assert radio.scan.status()["readers"][0]["restoration"] == "verified"
    probe.assert_called_once()


def test_other_owner_keeps_adapter(radio):
    claim = service._owners.claim("phy2", "sweep")
    radio.run()
    assert not radio.writes and radio.mode == "managed"
    assert service._owners.owner_of("phy2") == claim.job_id
    assert "busy" in radio.worker.error.lower()


def test_load_pauses_each_reader_for_a_reason(radio):
    scan = radio.scan
    other = deepscan._Listener(dict(radio.adapter, interface="second"), [])
    scan._listeners.append(other)
    scan._reduce_load(radio.worker, 45, 10)
    assert other.stop.is_set() and not radio.worker.stop.is_set()
    for now in (20, 30, 40, 50):
        scan._reduce_load(radio.worker, 45, now)
    state = scan.status()
    assert not state["running"] and state["active"] == 0
    assert all("CPU" in row["pause_reason"] for row in state["readers"])


def test_cpu_sampling_retains_the_previous_reading(radio, monkeypatch):
    readings = iter([2, 6])
    process = SimpleNamespace(pid=123, children=lambda recursive: [],
                              cpu_times=lambda: SimpleNamespace(user=next(readings), system=0))
    monkeypatch.setattr(deepscan.psutil, "Process", lambda pid: process)
    radio.worker.tree = SimpleNamespace(process=SimpleNamespace(pid=123))
    for now in (10, 20):
        deepscan.DeepScan._load(radio.scan, radio.worker, now)
    assert radio.worker.cpu == 40
    assert radio.scan.status()["level"] == 1


def test_bluetooth_route_refuses_reuse_when_release_fails(monkeypatch):
    class Scanner:
        def __init__(self, detection_callback):
            pass

        async def start(self):
            raise TimeoutError

        async def stop(self):
            raise TimeoutError

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=Scanner))
    with redirect_stderr(StringIO()), factory() as app:
        client, headers = sign_in(app)
        field = app.extensions["cc_field"]
        scanner = field._services["host_ble"] = ble_host.BleHostScanner(field.hub)

        def control(action):
            return client.post("/api/hostradio/ble", headers=headers, json={"action": action})

        assert control("on").status_code == 200
        scanner._thread.join()
        assert control("off").status_code == 409
        assert not scanner.running()
        assert control("on").status_code == 409
        ble = client.get("/api/hostradio/state?brief=1").json["ble"]
        assert not ble["available"] and ble["recovery"] == "release_unconfirmed"
        assert "release" in ble["reason"]


def test_deep_scan_routes_keep_the_borrowed_adapter_until_verified(radio, monkeypatch):
    radio.scan._listeners = []
    monkeypatch.setattr(deepscan, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(deepscan, "_steps", lambda *args: [])
    monkeypatch.setattr(deepscan.tool_process.OwnedTree, "gone",
                        lambda tree: radio.scan._listeners[0].stop.wait())
    with redirect_stderr(StringIO()), desktop() as desk:
        radio.scan._ctx = desk.field
        desk.field._services["deepscan"] = radio.scan
        wifi = desk.field.service("hostradio")
        wifi._adapters = [dict(interface="internal", external=False, type="managed",
                               bands=["2.4"]), radio.adapter]

        def control(action, **options):
            return desk.client.post("/api/hostradio/deepscan", headers=desk.headers,
                                    json=dict(action=action, **options))

        for plan, adapter in (("balanced", "auto"), ("flock", "spare")):
            started = control("start", plan=plan, adapter=adapter)
            assert started.status_code == 200, started.json
            assert started.json["plan"] == plan and radio.scan.running()
            assert started.json["listeners"][0]["interface"] == "spare"
            assert radio.mode == "monitor"
            if plan == "flock":
                radio.on_end = lambda: radio.current.update(mac="02:99:99:99:99:99")
            radio.writes.clear()
            stopped = control("stop")
            assert not radio.scan.running()
            if plan == "balanced":
                assert stopped.status_code == 200
                assert stopped.json["readers"][0]["restoration"] == "verified"
                assert (radio.mode, radio.channel) == ("managed", 6)
            else:
                assert stopped.status_code == 409 and stopped.json["restoration_uncertain"]
                assert control("start", plan=plan, adapter=adapter).status_code == 409
                assert not radio.writes and radio.mode == "monitor"


_RECEIVERS = r"""
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");
const lines = require("node:readline").createInterface({input: process.stdin});
const replies = lines[Symbol.asyncIterator]();

async function run() {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    const page = await browser.newPage({serviceWorkers: "block"});
    page.setDefaultTimeout(20000);
    const origin = "https://workspace.invalid";
    await page.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      const path = url.pathname;
      if (!path.startsWith("/work/") && !["/api/work/commands", "/api/work/invoke"].includes(path))
        return route.abort();
      const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
        ["x-csrf-token", "x-workspace-document", "content-type"].includes(name)));
      console.log(JSON.stringify({path, method: request.method(), headers, data: request.postData()}));
      await route.fulfill(JSON.parse((await replies.next()).value));
    });
    await page.goto(origin + "/work/devices/receivers");
    const button = page.locator("#document").getByRole("button", {name: "Refresh", exact: true});
    const report = page.getByRole("region", {name: "Recorded receiver state"});
    const result = page.locator('.work-results pre[aria-label="Result"]');
    for (const state of ["unresolved", "verified"]) {
      await button.click();
      if (state === "unresolved") {
        await report.getByText(/Uncertain\./).waitFor();
        await page.locator(".work-results").getByRole("button", {name: "Raw", exact: true}).click();
      }
      const restored = new RegExp('"restoration"\\s*:\\s*"' + state + '"');
      await result.filter({hasText: restored}).waitFor();
      const radio = JSON.parse(await result.innerText()).hostradio;
      assert.equal(radio.deepscan.readers[0].restoration, state);
      assert.equal(radio.health.restoration_uncertain, state === "unresolved");
      assert.equal((await report.innerText()).includes("Uncertain."), state === "unresolved");
    }
    await button.click();
    await page.locator("#command-announcement").filter({hasText: /^Refused/}).waitFor();
    assert.equal(await report.innerText(), "");
  } finally {
    await browser.close();
  }
}
run().then(() => process.exit(0), error => {console.error(error); process.exit(1);});
"""


_BROWSER = bool(shutil.which("node")) and subprocess.run(
    ["node", "-e", "require.resolve('playwright-core')"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _BROWSER, reason="needs node with playwright-core")
def test_mounted_receivers_refresh_shows_engine_recovery_and_refusal(radio, monkeypatch):
    radio.failures = 10
    radio.run()
    monkeypatch.setattr(deepscan, "sys", SimpleNamespace(platform="linux"))
    statuses = []
    with (
        subprocess.Popen(["node", "-e", _RECEIVERS], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, encoding="utf-8") as browser,
        redirect_stderr(StringIO()),
        desktop() as desk,
        monkeypatch.context() as inventory,
    ):
        desk.field._services["deepscan"] = radio.scan
        desk.field.service("hostradio")._adapters = [radio.adapter]
        inventory.setattr(recovery.wifi_inventory, "wifi_adapters", lambda: [radio.adapter])
        for line in lines_of(browser):
            request = json.loads(line)
            path = request["path"]
            assert path.startswith("/work/assets/") or path in (HOME, COMMANDS, INVOKE)
            if path == INVOKE:
                assert json.loads(request["data"])["id"] == COMMAND
                if len(statuses) == 1:
                    radio.mode = "managed"
                    refreshed = desk.client.post("/api/hostradio/refresh", headers=desk.headers,
                                                 json={})
                    assert refreshed.status_code == 200
                elif len(statuses) == 2:
                    for _ in range(4):
                        bootstrap(desk.client)
            response = desk.client.open(**request)
            if path == INVOKE:
                statuses.append(response.status_code)
            reply = dict(status=response.status_code, contentType=response.content_type,
                         body=response.get_data(as_text=True))
            print(json.dumps(reply), file=browser.stdin, flush=True)
        assert browser.wait() == 0
        assert statuses == [200, 200, 409]
