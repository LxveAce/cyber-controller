"""The real survey sources over stand-ins for their radios, links and boards."""

import os
import sys
from copy import deepcopy
from threading import Event
from time import time
from types import SimpleNamespace

from src.core.alerts import recon
from src.core.drive.board_feed import BoardSource
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.hostradio import ble_host, deepscan, service, wifi_inventory, wifi_sweep
from src.core.observe.bridge import typed
from src.core.observe.feed import EventFeed, Heard, Link
from src.core.qmnode.run import ScannerRun
from src.models.device import Device
from tests.test_deepscan import adapter
from tests.test_qm_run import Links, real_registry

WIFI = {"interface": "wifi0", "label": "Built-in Wi-Fi", "bands": ["2.4", "5"], "external": False, "type": "managed"}
SPARE = adapter("usb1", phy="phy1", mac="02:01:02:03:04:05", usb_id="1234:5678")
NODE, OTHER_NODE = "24a1603f11c8", "24a1603f11c9"


def sighting(number=1, family="board", id="COM7", *, kind="ble", name="", heard_at=None, **more):
    now = time() if heard_at is None else heard_at
    row = {"kind": kind, "address": f"02:00:00:{number >> 16:02X}:{number >> 8 & 255:02X}:{number & 255:02X}",
           "address_type": "random" if kind == "ble" else "", "name": name, "auth": "", "band": "",
           "rssi": -50, "rssi_estimated": False, "rcois": "", "heard_at": now, "received_at": now,
           "source": SourceRef(family, id).to_json()}
    return Observation.from_json(row | more)


class Radios:
    """This computer's radios: the real services, with no adapter and no tool behind them."""

    def __init__(self, patch):
        self.adapters = [WIFI, SPARE]
        self.lookup = Event()       # cleared, the read of the adapters waits
        self.lookup.set()
        self.lookups = 0
        self.networks = 0
        self.captures = 0
        self.capture_died = Event()
        self.restores = True
        self.bluetooth = True
        self.bluetooth_died = Event()
        self.bluetooth_stops = True
        rig = self

        def wifi_adapters():
            rig.lookups += 1
            assert rig.lookup.wait(30)
            return deepcopy(rig.adapters)

        def sweep(scanner):
            return [sighting(900 + n, "host_wifi", scanner.interface, kind="wifi", name="Lab")
                    for n in range(rig.networks)]

        class Bleak:
            def __init__(self, detection_callback):
                self.detect = detection_callback

            async def start(self):
                if rig.bluetooth_died.is_set():
                    raise PermissionError

            async def stop(self):
                if not rig.bluetooth_stops:
                    raise OSError

        def available(scanner):
            return (True, "") if rig.bluetooth else (False, "Bluetooth LE is switched off.")

        def capture(scan, worker, tshark, iw):
            rig.captures += 1
            worker.claim = service._owners.claim(service._radio(worker.adapter), "deepscan")
            worker.tree = object()
            worker.ready.set()
            while not worker.stop.wait(0.02):
                if rig.capture_died.is_set():
                    worker.error = scan._error = "Capture process stopped"
                    worker.stop.set()
            worker.tree = None
            if rig.restores:
                worker.release("verified")
            else:
                worker.restoration = "unresolved"

        patch.setattr(wifi_inventory, "wifi_adapters", wifi_adapters)
        patch.setattr(wifi_inventory, "missing_reason", lambda: "No Wi-Fi adapter found.")
        patch.setattr(wifi_sweep.Scanner, "sweep", sweep)
        patch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=Bleak))
        patch.setattr(ble_host.BleHostScanner, "available", available)
        patch.setattr(deepscan, "sys", SimpleNamespace(platform="linux"))
        patch.setattr(deepscan, "shutil", SimpleNamespace(which=lambda name: "/bin/" + name))
        patch.setattr(deepscan, "_tshark", lambda ctx: ("/bin/tshark", ""))
        patch.setattr(deepscan, "_privilege", lambda iw, tshark: "")
        patch.setattr(deepscan, "_default_route", set)
        patch.setattr(deepscan.DeepScan, "_run", capture)
        patch.setattr(service, "_owners", service.ReceiverOwner())

    def services(self, ctx):
        return dict(hostradio=service.HostRadioService(ctx), deepscan=deepscan.DeepScan(ctx),
                    host_ble=ble_host.BleHostScanner(ctx.hub))


class NodeLinks(Links):
    def __init__(self, answers=None):
        super().__init__(answers)
        self.unplugged = set()

    def reach(self, ident):
        return None if ident in self.unplugged else super().reach(ident)


class Position:
    fix = None

    def nearest(self, heard_at):
        return self.fix


class Feed:
    """A board feed that only says it runs, for a test that hands the engine its reports."""

    def __init__(self, *ports):
        self.ports, self.session = ports, None

    def connected(self):
        return list(self.ports)

    def status(self):
        return dict(ok=True, reason="", running=self.session is not None, session_id=self.session,
                    ports=self.ports, settling=False)

    def start(self, session, request, *, stopped=None):
        self.session = session
        return self.status()

    def stop(self):
        self.session = None
        return self.status()

    cancel_all = close = stop


class Context:
    """What the engine is given of the app."""

    def __init__(self, patch):
        self.hub = FieldHub()
        self.alerts = []
        self.hub.subscribe("alert", self.alerts.append)
        self.settings = {"alerts": {"recon_categories": ["camera", "axon"], "recon_display_min": "low",
                                    "recon_alert_min": "low"}}
        self.stops = 0
        self.devices = {}
        self.parsers = {}
        self.feed = EventFeed()
        self.feed.open(1)
        self.sequence = 0
        self.ingestor = SimpleNamespace(feed=self.feed, parser_for=self.parsers.get)
        self.device_manager = SimpleNamespace(list_connected=lambda: list(self.devices.values()))
        self.radios = Radios(patch)
        self.links = NodeLinks()
        self.position = Position()
        self.services = self.radios.services(self) | dict(
            boards=BoardSource(self.ingestor, self.hub, self.device_manager), qm_links=self.links,
            position=self.position)

    def nodes(self, *idents):
        registry = real_registry(*idents)
        self.services.update(node_registry=registry, scanners=ScannerRun(self.links, registry, self))

    def service(self, name):
        return self.services.get(name)

    def service_error(self, name):
        return None

    def load_settings(self):
        return self.settings

    def admit(self):
        before = self.stops
        return lambda: self.stops != before

    def attach(self, port="COM7", firmware="demo", parser=None):
        self.parsers[port] = parser or SimpleNamespace(protocol_name=firmware)
        self.devices[port] = Device(port=port, firmware=firmware)

    def detach(self, port="COM7"):
        self.devices.pop(port)

    def hear(self, number=1, port="COM7", name=""):
        self.sequence += 1
        self.feed.publish(
            typed("ble_found", dict(mac=f"02:00:00:00:{number >> 8:02X}:{number & 255:02X}",
                                    address_type="random", name=name, rssi=-50)),
            Heard(session=1, seq=self.sequence, port=port, firmware="demo", link=Link.WIRED,
                  at=0, wall=time()), "")
        assert self.feed.idle(5)

    def close(self):
        self.radios.lookup.set()
        for name in ("scanners", "hostradio", "boards", "host_ble", "deepscan"):
            if name in self.services:
                self.services[name].close()
        self.feed.shutdown()


def considered(number=0, verdicts=(), heard_at=None, receiver=None, name="Camera"):
    address = f"AA:BB:CC:{number >> 16:02X}:{number >> 8 & 255:02X}:{number & 255:02X}"
    return recon._Report("ble", address, "public", name if verdicts else "", -50,
                         time() if heard_at is None else heard_at, None, receiver, list(verdicts))


def until(ask, seconds=10.0, every=0.01):
    """Wait for *ask* to be true and give its answer."""
    end = time() + seconds
    while not (answer := ask()):
        assert time() < end, "It did not happen in time"
        Event().wait(every)
    return answer


def child(folder):
    """A survey that runs until this process is killed, for the test of an app that ended so."""
    import pytest

    with pytest.MonkeyPatch.context() as patch:
        ctx = Context(patch)
        ctx.attach()
        point = sys.argv[2]
        engine = recon.ReconMode(ctx)
        boards = ctx.services["boards"]
        if point == "start":
            boards.start = lambda *args, stopped=None: (print("ready", flush=True), Event().wait())
        if point == "stop":
            boards.stop = lambda: (print("ready", flush=True), Event().wait())
        assert engine.admit(recon.Plan(boards=("COM7",)))["ok"]
        if point != "start":
            assert engine.settled(engine.state()["id"])["ok"]
            for number in range(3):
                ctx.hear(number, name="Bodyworn")
            until(lambda: engine.state()["logged"] == 3)
        if point == "stop":
            engine.stop()
        elif point == "middle":
            print("ready", flush=True)
        Event().wait()


if __name__ == "__main__":
    os.environ["CC_ALERTS_DIR"] = sys.argv[1]
    child(sys.argv[1])
