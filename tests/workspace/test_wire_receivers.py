"""Run recorded measurements through the authenticated receiver document."""

import json
import sys
from contextlib import contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.hostradio import deepscan, recovery, service as wifi
from src.core.sdr.owner import Busy, ReceiverOwner
from src.core.toolkit.load_trace import Level, LossCount, align_load
from src.core.toolkit.radio_input import RadioInput, ReceiveBatch
from src.ui.web.workspace.handlers import wire_receivers
from tests.test_stop_all_app_work import settle
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_route_power import desktop as power_desktop, event_for
from tests.workspace.test_wire_input_state import HOME, blocked, desktop

COMMAND = "receivers.load"


class Transfers:
    def __init__(self, missing, size):
        self.batches = iter((
            ReceiveBatch(tuple(complex(i, -i) for i in range(size)), 48000, None, missing),
            ReceiveBatch((1j, 2j), 48000, None),
        ))
        self.closed = False

    def read_samples(self, maximum):
        return next(self.batches)

    def close(self):
        self.closed = True


def recorded(missing=3, size=5, width=1000):
    transfers = Transfers(missing, size)
    source = RadioInput(transfers, max_blocks=1)
    cursor = source.cursor()
    assert source.pump(16).gap_before == missing
    source.pump(16)
    assert cursor.read().gap_before == missing + size
    cursor.close()
    assert transfers.closed
    return (f"0,0,0,20,2,50\n{width // 4},,,60,6,50\n"
            f"{width},{source.overflow_samples},{cursor.lost_samples},,,")


def finish(desk, swapped=None, index=0):
    host = desk.field.service("hostradio")
    deep = desk.field.service("deepscan")
    adapter = host._adapters[index]
    name = adapter["interface"]
    worker = deepscan._Listener(adapter, [])
    deep._listeners = [worker]
    host._drive_listeners[name] = worker
    link = adapter.copy()
    mode = "managed"
    writes = []

    def borrow(argv, env, *, own):
        nonlocal mode
        mode = "monitor"
        if swapped == "before":
            link["phy"] = "phy9"
        worker.stop.set()
        return SimpleNamespace(ran=True, end=lambda: True, close=lambda: None)

    def command(argv, *, whole):
        nonlocal mode
        assert argv[:3] == ["offline", "dev", name]
        if argv[3] == "set":
            writes.append(argv[4:])
            mode = argv[5]
            if swapped == "after":
                link["phy"] = "phy9"
        else:
            assert argv[3:] == ["info"]
        info = f"wiphy {index}\nifindex 1\naddr {link['mac']}\ntype {mode}\nchannel 6\n"
        return SimpleNamespace(code=0, seen_gone=True, stdout=info)

    with (patch.object(deepscan, "_default_route", set),
          patch.object(recovery, "linux_link", return_value=link),
          patch.object(deep, "_sample_cpu", return_value=None),
          patch.object(deepscan.tool_process, "OwnedTree", borrow),
          patch.object(deepscan.tool_process, "capture", command)):
        deep._run(worker, "unused", "offline")
    assert writes == ([] if swapped == "before" else [["type", "managed"]])
    assert (worker.claim is None) == (swapped is None)
    host._stop_deep(deep, {name: wifi._identity(adapter)}, deep.readers())
    host._check_restoration(host._adapters)
    return worker.check


@contextmanager
def receiver():
    with (patch.object(wifi, "_owners", ReceiverOwner()),
          patch.object(wifi.HostRadioService, "sweep_now", blocked),
          patch.object(wifi.wifi_sweep, "Scanner", blocked),
          patch.object(deepscan.DeepScan, "start", blocked),
          patch.object(deepscan.tool_process, "OwnedTree", blocked),
          patch.object(wire_receivers, "align_load", wraps=align_load) as engine,
          desktop() as desk):
        desk.engine = engine
        host = desk.field.service("hostradio")
        desk.field._services["deepscan"] = deepscan.build(desk.field)
        host._adapters = [
            dict(interface=f"wifi{i}", phy=f"phy{i}", mac=f"02:00:00:00:00:0{i + 1}",
                 type="managed", external=True, driver="ath9k_htc", usb_id="1234:5678",
                 serial="private-serial", path="private-path")
            for i in range(2)
        ]
        for index, age in enumerate((0, 120)):
            host._power_report(dict(service="usb_power", hub=f"hub{index}", observed=monotonic() - age,
                                    measured_ma=320, budget_ma=500, optional={f"wifi{index}": 100}))
        desk.check = finish(desk)
        desk.claim = wifi._owners.claim("phy0", "recording")
        try:
            yield desk
        finally:
            wifi._owners.release(desk.claim)


def event(desk, **changes):
    snapshot = desk.client.get(COMMANDS).json
    command, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert COMMAND not in snapshot["disabled"]
    data = dict(interface="wifi0", readings=recorded(), windowMs=1000, selection=1)
    return dict(documentId=desk.boot["documentId"], revision=desk.boot["revision"],
                registryRevision=snapshot["revision"], id=COMMAND, request=data | changes)


def compare(desk, **changes):
    before = desk.engine.call_count
    reply = desk.client.post(INVOKE, json=event(desk, **changes), headers=desk.headers)
    assert reply.status_code == 200, reply.json
    assert desk.engine.call_count == before + 1
    assert b"private-" not in reply.data
    return reply.json["result"]["receiverLoad"]


def test_separate_losses_and_weighted_load():
    with receiver() as desk:
        for missing, queued in ((3, 5), (0, 8)):
            row, = compare(desk, readings=recorded(missing, queued))["windows"]
            expected, = align_load([
                LossCount("receiver", 0, 0), LossCount("receiver", 1000, missing),
                Level("receiver", "cpu_percent", 0, 250, 20),
                Level("receiver", "cpu_percent", 250, 1000, 60),
                Level("receiver", "queue_depth", 0, 250, 2),
                Level("receiver", "queue_depth", 250, 1000, 6),
                Level("receiver", "storage_percent", 0, 1000, 50),
            ], start_ms=0, window_ms=1000, window_count=1, max_counter_gap_ms=1000)
            assert row["receiver"] == asdict(expected)
            assert row["forwarding_loss"] == queued
            assert expected.cpu_percent == 50 and expected.queue_depth == 5


def test_counter_reset_gap_and_unavailable_service():
    with receiver() as desk:
        desk.field._services["hostradio"] = desk.field._services["sdr"] = None
        data = compare(desk, readings="0,10,,90,,\n1000,5,3,,2,\n3000,9,7,,,")
        first, middle, last = data["windows"]
        assert first["receiver"]["counter_reset"] and first["receiver"]["reader_loss"] is None
        assert first["forwarding_loss"] is None
        for row in (middle, last):
            assert row["receiver"]["queue_depth"] is None
            assert row["receiver"]["reader_loss"] is row["forwarding_loss"] is None
        assert not data["wifi"] and not data["sdr"] and data["active"] is None
        assert data["adapter"]["power"] is None


def test_busy_changed_and_stale_power():
    with receiver() as desk:
        with pytest.raises(Busy):
            wifi._owners.claim("phy0", "another")
        busy = compare(desk)["adapter"]
        assert busy["owner"] == "recording" and busy["power"]["headroom_ma"] == 180
        stale = compare(desk, interface="wifi1")["adapter"]["power"]
        assert stale["stale"] and stale["headroom_ma"] is None
        host = desk.field.service("hostradio")
        host._adapters[0] = dict(host._adapters[0], mac="OTHER")
        changed = compare(desk)["adapter"]
        assert changed["uncertain"] and changed["power"] is None
        assert "identity changed" in changed["reason"]
        assert wifi._owners.owner_of("phy0") == "recording" and not host._workers


def test_power_guard_allows_one_trial_per_hub_after_two_fresh_reports():
    with receiver() as desk, patch.object(wifi, "monotonic") as clock:
        host = desk.field.service("hostradio")
        host._options = {"power_guard": True}
        for name in ("main", "extra", "spare"):
            adapter = dict(interface=name, external=True, guid=name)
            host._adapters.append(adapter)
            host._workers[name] = wifi._Worker(adapter, wifi._owners.claim(name, "drive"))

        start = monotonic() - 5

        def report(offset, measured):
            at = clock.return_value = start + offset
            host._power_report(dict(service="usb_power", hub="dock", observed=at, budget_ma=500,
                                    measured_ma=measured, optional={"main": 50, "extra": 50, "spare": 50}))

        def state(name):
            return compare(desk, interface=name)["adapter"]["power_state"]

        report(0, 550)
        assert state("main") == "running" and state("extra") == "paused"
        report(1, 250)
        report(1, 250)
        assert state("extra") == "paused"
        report(2, 250)
        report(3, 250)
        assert state("extra") == "resuming" and state("spare") == "paused"
        clock.return_value = start + 4
        host._workers["extra"].finish_sweep("no response")
        report(5, 250)
        assert state("extra") == "paused"


@pytest.mark.parametrize("swapped", ["before", "after"])
def test_restore_readback_after_cancellation(swapped):
    with receiver() as desk:
        result = compare(desk)["adapter"]
        assert result["check"] == desk.check and desk.check["verified"]
        assert not result["restoration"]["restored"] and not result["uncertain"]
        wifi._owners.release(desk.claim)
        assert compare(desk)["adapter"]["restoration"]["restored"]
        failed = finish(desk, swapped)
        result = compare(desk)["adapter"]
        assert result["check"] == failed and not failed["verified"]
        assert result["uncertain"] and not result["restoration"]["restored"]
        assert "identity changed" in failed["reason"]


def test_refusals_before_alignment():
    with receiver() as desk:
        body = event(desk)
        assert desk.app.test_client().post(INVOKE, json=body).status_code == 401
        assert desk.client.post(INVOKE, json=body).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=body, headers=remote).status_code == 403
        for change in ({"windowMs": 0}, {"readings": "0,1,2,101,,\n1000,1,2,,,"},
                       {"readings": "0,1,2,,,\n1000,1,2,,,\n1000,1,2,,,"},
                       {"readings": "0,,,,,\n129000,,,,,"}, {"readings": "x" * 32769}):
            bad = dict(body, request=body["request"] | change)
            assert desk.client.post(INVOKE, json=bad, headers=desk.headers).status_code == 400
        for _ in range(4):
            bootstrap(desk.client)
        assert desk.client.post(INVOKE, json=body, headers=desk.headers).status_code == 409
        desk.engine.assert_not_called()
        desk.reads.assert_not_called()


def test_usb_retry_limit_and_manual_recovery_through_signed_in_routes():
    with power_desktop() as desk:
        worker = desk.host._workers["Side reader"]
        with (patch.object(worker.stop, "wait", lambda delay: worker.sweeps > 4),
              patch.object(wifi.wifi_sweep.Scanner, "sweep", side_effect=wifi.wifi_sweep.ScanError(
                  "Reader disconnected")) as sweeps):
            desk.host._run(worker, desk.host._options, 0)
        assert sweeps.call_count == 4
        reply = desk.client.post(INVOKE, headers=desk.headers, json=event_for(desk))
        assert reply.status_code == 200
        row = reply.json["result"]["hostradio"]["wifi"]["workers"][1]
        assert row["given_up"] and row["usb_retries"] == 3 and "Reader disconnected" in row["error"]
        url = "/api/hostradio/sweep"
        data = {"adapter": "Side reader"}
        assert desk.client.post(url, json=data).status_code == 403
        assert desk.client.post(url, headers=desk.headers, json=data).status_code == 200
        resumed = desk.host._workers["Side reader"]
        assert resumed is not worker and not resumed.given_up and resumed.usb_retries == 3


def test_stop_all_interrupts_usb_retry_wait():
    with power_desktop() as desk:
        worker = desk.host._workers["Side reader"]
        field = desk.client.application.extensions["cc_field"]
        waiting = Event()
        wait = worker.stop.wait

        def delay(seconds):
            if not worker.sweeps:
                return False
            waiting.set()
            return wait(5)

        with (patch.object(worker.stop, "wait", delay),
              patch.object(wifi.wifi_sweep.Scanner, "sweep", side_effect=wifi.wifi_sweep.ScanError(
                  "Reader disconnected")) as sweeps):
            thread = Thread(target=desk.host._run, args=(worker, desk.host._options, 0), daemon=True)
            thread.start()
            try:
                assert waiting.wait(3)
                event = dict(event_for(desk), id="stop-all")
                response = desk.client.post(INVOKE, json=event, headers=desk.headers)
                assert "hostradio" in response.json["field_stopped"]
                settle(field)
                thread.join(3)
                assert worker.stop.is_set() and not thread.is_alive()
                assert not desk.host.running() and sweeps.call_count == 1
                assert wifi._owners.owner_of(worker.claim.receiver_id) is None
            finally:
                worker.stop.set()
                thread.join(3)


def browser():
    with redirect_stderr(StringIO()), receiver() as desk:
        revision = None
        print(json.dumps([recorded(), recorded(7, 2, 500)]), flush=True)
        for line in sys.stdin:
            msg = json.loads(line)
            path = msg["path"]
            assert path in (HOME, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            before = desk.engine.call_count
            if path == INVOKE:
                body = json.loads(msg["body"])
                assert body["id"] == COMMAND and msg["method"] == "POST"
                assert msg["headers"]["x-csrf-token"] == desk.headers["X-CSRF-Token"]
                assert body["documentId"] == msg["headers"]["x-workspace-document"]
                assert revision is not None and body["registryRevision"] == revision
                if before == 1:
                    finish(desk, "after", index=1)
                elif before == 2:
                    for _ in range(4):
                        bootstrap(desk.client)
            with desk.client.open(path, method=msg["method"], headers=msg["headers"],
                                  data=msg["body"]) as reply:
                if path == COMMANDS:
                    revision = reply.json["revision"]
                print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                      body=reply.get_data(as_text=True), calls=desk.engine.call_count - before)),
                      flush=True)


if __name__ == "__main__":
    browser()
