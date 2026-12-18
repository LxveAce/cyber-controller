"""Signed-in recovery reports from the desktop with synthetic load and adapters."""

import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from src.core.hostradio import ble_host, deepscan
from tests.test_throttle_workspace import Load, Radio
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_route_power import desktop, event_for


def exhaust_bluetooth(field):
    starts, stops = [], []

    class Adapter:
        def __init__(self, detection_callback):
            pass

        async def start(self):
            starts.append(self)
            raise TimeoutError

        async def stop(self):
            stops.append(self)

    scanner = field._services["host_ble"] = ble_host.build(field)
    with (patch.object(ble_host.asyncio, "create_task", lambda work: work),
          patch.object(ble_host.asyncio, "wait_for", lambda work, timeout: work),
          patch.dict(sys.modules, bleak=SimpleNamespace(BleakScanner=Adapter))):
        # The fake adapter completes synchronously, without an event loop or socket pair.
        try:
            scanner._scan().send(None)
        except StopIteration:
            pass
    assert len(starts) == 4 and starts == stops
    return scanner


@contextmanager
def recovery(replace=False):
    with desktop() as desk:
        field = desk.host._ctx
        scanner = exhaust_bluetooth(field)
        scan = field.service("deepscan")
        main = deepscan._Listener({"interface": "Primary", "type": "managed"}, [])
        scan._listeners.insert(0, main)
        load = Load(scan, main)
        radio = Radio()

        def overload():
            load.sample(4)
            assert desk.listener.stop.is_set()
            if replace:
                radio.index += 1

        def advance(index):
            if index == 0:
                radio.run(scan, desk.listener, overload)
                desk.finish()
                desk.sample(580)
            elif index == 1:
                load.sample(1)
                desk.sample(300, True)
            elif index == 2:
                load.sample(1)
                desk.sample(300, True)
                desk.trial()
            elif index == 3:
                load.sample(1)
                desk.sample(440, True)
            elif index == 4:
                desk.host.stop()
                desk.sample(200)
                assert main.stop.is_set() and desk.listener.stop.is_set()
            else:
                for _ in range(4):
                    bootstrap(desk.client)

        with patch.object(scanner, "available", return_value=(True, "")):
            yield desk, advance, radio


def test_reader_pressure_trial_confirmation_stop_and_refusal():
    with recovery() as (desk, advance, radio):
        event = event_for(desk)
        assert desk.client.post(INVOKE, json=event).status_code == 403
        for index, expected in enumerate(["paused", "paused", "verifying", "restored", None, None]):
            advance(index)
            response = desk.client.post(INVOKE, headers=desk.headers, json=event)
            if index == 5:
                assert response.status_code == 409 and response.json["refused"]
                continue
            assert response.status_code == 200
            state = response.json["result"]["hostradio"]
            wifi, deep, ble = state["wifi"], state["deepscan"], state["ble"]
            assert ble["attempts"] == 4 and ble["exhausted"] and not ble["running"]
            assert "startup timed out" in ble["reason"]
            assert radio.address.encode() not in response.data
            if expected:
                assert wifi["workers"][1]["power_state"] == expected
                assert wifi["workers"][0]["power_state"] == "running"
                assert "580 mA" in wifi["workers"][1]["power_reason"]
                assert deep["active"] == 1 and deep["cap"] == (3 if index == 3 else 1)
                assert len(deep["listeners"]) == 1
                row, = deep["released"]
            else:
                assert not wifi["running"] and not wifi["workers"]
                assert not deep["running"] and not deep["listeners"]
                assert deep["capacity_check"]["samples"] == 3
                row = deep["completed"][1]
            assert row["check"]["verified"] and row["prior_mode"] == "managed"
            assert "40.0%" in row["relief"]


def test_replacement_at_same_interface_never_verifies_or_restores_capacity():
    with recovery(replace=True) as (desk, advance, radio):
        for index in range(4):
            advance(index)
        result = desk.client.post(INVOKE, headers=desk.headers, json=event_for(desk))
        state = result.json["result"]["hostradio"]
        assert state["health"]["restoration_uncertain"] and not radio.writes
        assert state["deepscan"]["cap"] == 1
        check = state["deepscan"]["released"][0]["check"]
        assert not check["verified"] and "identity changed" in check["reason"]


def test_stop_releases_a_paused_usb_reader_and_later_reports_cannot_revive_it():
    with desktop() as desk:
        host = desk.host
        event = event_for(desk)

        def read():
            response = desk.client.post(INVOKE, headers=desk.headers, json=event)
            assert response.status_code == 200
            return response.json["result"]["hostradio"]["wifi"]

        desk.sample(580)
        desk.finish()
        optional = host._workers["Side reader"]
        paused = Event()
        wait = host._ready.wait_for

        def on_wait(predicate):
            if not predicate():
                paused.set()
            return wait(predicate)

        with patch.object(host._ready, "wait_for", on_wait):
            thread = Thread(target=host._run, args=(optional, host._options, 0))
            thread.start()
            try:
                assert paused.wait(3)
                assert read()["owners"]["Side reader"] == "drive"
            finally:
                host.stop()
                thread.join(3)
        assert not thread.is_alive() and optional.stop.is_set()
        desk.sample(180)
        desk.sample(180)
        state = read()
        assert "Side reader" not in state["owners"] and not state["workers"]
        assert optional.sweeps == 0 and not state["running"]


def shell():
    with redirect_stderr(StringIO()), recovery() as (desk, advance, _):
        client = desk.client
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps({"html": desk.html, "assets": assets}), flush=True)
        index = 0
        for line in sys.stdin:
            message = json.loads(line)
            assert message["document"] == desk.boot["documentId"]
            headers = {"X-Workspace-Document": message["document"]}
            if "event" in message:
                assert message["csrf"] == desk.headers["X-CSRF-Token"]
                assert message["event"] == event_for(desk)
                advance(index)
                index += 1
                reply = client.post(INVOKE, headers={**headers, **desk.headers}, json=message["event"])
            else:
                reply = client.get(COMMANDS, headers=headers)
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    shell()
