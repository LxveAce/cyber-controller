"""Run the Receivers command against the signed-in desktop with synthetic USB reports."""

import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from src.core.hostradio import deepscan, service
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/devices/receivers"


def blocked(*args, **kwargs):
    raise AssertionError("Unexpected external operation")


@contextmanager
def desktop():
    clock = [100]
    adapters = [
        dict(interface=name, external=True, type="managed", guid=name + "-id")
        for name in ("Recorder", "Side reader", "Listener")
    ]
    jobs = []

    def worker(**job):
        return SimpleNamespace(start=lambda: jobs.append(job))

    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch("src.config.settings.saved_serial_port", return_value="USB-B"),
        patch.object(service, "monotonic", lambda: clock[0]),
        patch.object(service.wifi_inventory, "wifi_adapters", return_value=adapters),
        patch.object(service, "Thread", worker),
        patch.object(service, "_owners", service.ReceiverOwner()),
        patch.object(service.wifi_sweep.Scanner, "sweep", return_value=[]),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        field.device_manager._conn_owners["USB-A"] = {"terminal", "wardrive"}
        host = field._services["hostradio"] = service.build(field)
        deep = field._services["deepscan"] = deepscan.DeepScan(field)
        listener = deepscan._Listener(adapters[2], [], frames=56, dropped=2)
        listener.tree = object()
        alive = [True]
        listener.thread = SimpleNamespace(is_alive=lambda: alive[0], join=lambda timeout=None: None)

        def start(plan, inventory):
            deep._listeners.append(listener)
            return deep.status()

        with patch.object(deep, "start", start):
            assert host.start("recording", {"deep_scan": True})["ok"]
        assert len(jobs) == 2
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]

        def sample(measured, supply=False):
            clock[0] += 1
            field.hub.publish("status", dict(
                service="usb_power", observed=clock[0], hub="Offline test hub",
                measured_ma=measured, budget_ma=500, self_powered=supply,
                hub_ma=40, downstream_ma=[320, 120, 160],
                optional={"Recorder": 320, "Side reader": 120, "Listener": 160},
            ))
            assert field.hub.callback_errors == 0

        def finish():
            assert listener.stop.is_set()
            alive[0] = False
            listener.tree = None

        def trial():
            job = jobs[1]
            worker = job["args"][0]
            assert worker.power_state == "resuming"
            with patch.object(worker.stop, "wait", lambda delay: worker.sweeps > 0):
                host._scan(*job["args"])
            assert worker.power_state == "verifying"

        yield SimpleNamespace(client=client, headers=headers, html=html, boot=boot,
                              host=host, listener=listener, sample=sample, finish=finish,
                              trial=trial)


def event_for(desk):
    registry = desk.client.get(COMMANDS).json
    return dict(id="receivers.refresh", request={}, documentId=desk.boot["documentId"],
                revision=desk.boot["revision"], registryRevision=registry["revision"])


def test_power_relief_and_recovery_in_receivers():
    with desktop() as desk:
        event = event_for(desk)

        def read():
            reply = desk.client.post(INVOKE, headers=desk.headers, json=event)
            assert reply.status_code == 200
            return reply.json["result"]["hostradio"]["wifi"]

        desk.sample(None)
        wifi = read()
        assert wifi["power"]["hubs"][0]["estimated_ma"] == 640
        assert not desk.listener.stop.is_set()
        assert all(w["power_state"] == "running" for w in wifi["workers"])
        desk.sample(580)
        primary, optional = read()["workers"]
        assert primary["power_state"] == "running" and optional["power_state"] == "paused"
        assert "580 mA" in optional["power_reason"]
        assert desk.listener.stop.is_set()
        assert read()["power"]["listeners"]["Listener"]["state"] == "stopping"
        desk.finish()
        assert read()["power"]["listeners"]["Listener"]["state"] == "stopped"
        desk.sample(300, True)
        wifi = read()
        assert wifi["power"]["hubs"][0]["estimated_ma"] == 40
        assert wifi["workers"][1]["power_state"] == "paused"
        desk.sample(300, True)
        desk.trial()
        assert read()["workers"][1]["power_state"] == "verifying"
        desk.sample(440, True)
        assert read()["workers"][1]["power_state"] == "restored"
        record, = desk.host.stop()["deep_records"]
        assert "580 mA" in record["reason"] and not record["restored"]
        assert record["dropped"] == 2
        desk.host.adapters(refresh=True)
        assert read()["deep_records"][0]["restored"]


def test_stale_document_cannot_read_power():
    with desktop() as desk:
        event = event_for(desk)
        for _ in range(4):
            bootstrap(desk.client)
        with patch.object(desk.host, "status", blocked):
            reply = desk.client.post(INVOKE, headers=desk.headers, json=event)
        assert reply.status_code == 409 and reply.json["refused"]


def browser_session():
    with redirect_stderr(StringIO()), desktop() as desk:
        client = desk.client
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        reads = 0
        for line in sys.stdin:
            message = json.loads(line)
            assert message["document"] == desk.boot["documentId"]
            headers = {"X-Workspace-Document": message["document"]}
            if "event" not in message:
                reply = client.get(COMMANDS, headers=headers)
            else:
                assert message["csrf"] == desk.headers["X-CSRF-Token"]
                assert message["event"] == event_for(desk)
                headers.update(desk.headers)
                if reads == 0:
                    desk.sample(None)
                elif reads == 1:
                    desk.sample(580)
                    desk.finish()
                elif reads == 2:
                    desk.sample(300, True)
                elif reads == 3:
                    desk.sample(300, True)
                    desk.trial()
                    desk.sample(440, True)
                else:
                    for _ in range(4):
                        bootstrap(client)
                reply = client.post(INVOKE, headers=headers, json=message["event"])
                reads += 1
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
