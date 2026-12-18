"""Exercise the workspace with synthetic air frames and an in-memory USB receiver."""

import json
import re
import struct
import sys
import time
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from queue import Empty, Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.core.field.geo import Fix
from src.core.lora import frames_out, session
from src.core.lora.sx1262 import RxFrame
from src.core.sdr.owner import ReceiverOwner
from src.ui.web.workspace.handlers import parity_lo_ra_listener
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/devices/lora"
COMMAND = "lora.viewer"
FIRST = dict(port="2-1", address=4, bus=2, product="Synthetic A", serial="receiver-a")
SECOND = dict(port="2-2", address=9, bus=2, product="Synthetic B", serial="receiver-b")


class Replay:
    def __init__(self):
        self.frames = Queue()
        self.received = Queue()
        self.devices = [FIRST, SECOND]
        self.opened = []
        self.lost = Event()
        self.resume = Event()
        self.now = 100
        self.clock = SimpleNamespace(time=time.time, monotonic=lambda: self.now)

    def current(self):
        return Fix(time.time(), 19, 29, None, None, None, None, 3, "3d", 7, "manual", True)

    def status(self):
        return {}

    def open(self, info, reservation):
        self.opened.append(info["port"])
        claim = reservation.claim("lora-usb:" + info["port"], "lora-listener")

        def close():
            reservation.release(claim)
            if reservation.recovering:
                self.lost.set()
                self.resume.wait(15)

        return SimpleNamespace(receive=self.receive, configure=lambda *args: None, close=close)

    def receive(self, timeout):
        try:
            item = self.frames.get(timeout=timeout)
        except Empty:
            return None
        if item == "loss":
            raise OSError("disconnected")
        if item == "next":
            self.now += 31
            return None
        return RxFrame(item, -71, 4)

    def hear(self, frame):
        self.frames.put(frame)
        return self.received.get(timeout=3)

    def start(self, device=FIRST, country="US", drive="outing"):
        radio = f'lora:{device["bus"]}-{device["address"]}'
        state = self.service.start(drive, dict(radio_id=radio, country=country, networks=["all"]))
        assert state["running"] and state["radio_id"] == radio
        self.hear(frames_out.build_mt_nodeinfo(42, "Ridge", "RD", "LongFast", 1))

    def reports(self):
        self.hear(struct.pack("<IIIBB2x", 0xffffffff, 85, 2, 0x62, 255) + b"opaque")
        position = struct.pack("<BiBi", 13, -12340000, 21, 56200000)
        self.hear(frames_out._mt_frame(42, "LongFast", 3, 3, position))
        forwarded = frames_out.build_mt_nodeinfo(99, "Remote", "RM", "LongFast", 4)
        self.hear(forwarded[:12] + b"\x72" + forwarded[13:])

    def chat(self):
        self.hear(frames_out.build_mt_text(42, "Lunch at noon", "LongFast", 5))

    def announcements(self):
        self.frames.put("next")
        for name, valid in ((b"Valley", True), (b"Impostor", False)):
            key = Ed25519PrivateKey.generate()
            prefix = key.public_key().public_bytes_raw() + struct.pack("<I", 100)
            body = b"\x82" + name
            signature = key.sign(prefix + body)
            self.hear(b"\x11\0" + prefix + signature + (body if valid else body + b"!"))

    def public_text(self):
        frame = frames_out.build_mc_public("Trail", "<b>Tea?</b>", 123)
        self.hear(frame)
        self.hear(frame)
        self.hear(frame[:-1] + bytes([frame[-1] ^ 1]))

    def disconnect(self):
        self.devices.remove(FIRST)
        self.frames.put("loss")
        assert self.lost.wait(3)

    def replace(self):
        self.resume.set()
        self.service.stop()
        self.start(SECOND, "GB", None)

    def post(self, view="status", listener="", **changes):
        event = self.base | dict(request=dict(view=view, listener=listener)) | changes
        return self.client.post(INVOKE, json=event, headers=self.headers)

    def read(self, *args):
        response = self.post(*args)
        assert response.status_code == 200, response.json
        assert b"receiver-a" not in response.data and "public_key" not in str(response.json["result"])
        return response.json["result"]


@contextmanager
def offline():
    replay = Replay()

    def blocked(*args, **kwargs):
        raise AssertionError("Unexpected device, network or process access")

    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch("subprocess.Popen", blocked),
        patch.object(session.radios, "list_radios", lambda: replay.devices),
        patch.object(session.radios, "open_radio", replay.open),
        patch.object(session, "time", replay.clock),
        patch.object(parity_lo_ra_listener, "time", replay.clock),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        replay.owner = field._services["receiver_owner"] = ReceiverOwner()
        replay.service = field._services["lora"] = session.LoraService(replay.owner, replay, field)
        field.hub.subscribe("mesh_packet", replay.received.put)
        replay.client, replay.headers = sign_in(app)
        replay.html, boot, _ = bootstrap(replay.client, HOME)
        registry = replay.client.get(COMMANDS).json
        assert COMMAND not in registry["disabled"] and "fixture" not in boot["capabilities"]
        replay.base = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                           registryRevision=registry["revision"])
        try:
            replay.start()
            yield replay
        finally:
            replay.resume.set()


def test_sender_role_position_relay_and_optional_text():
    with offline() as desk:
        desk.reports()
        text = frames_out.build_mt_text(42, "Lunch", "LongFast", 5)
        desk.hear(text)
        pin = desk.read()["listener"]
        packets = desk.read("packets", pin)
        assert not packets["decoding"] and "Lunch" not in str(packets)
        _, remote, position, sender, info = packets["records"]
        assert info["name"] == "Ridge" and info["role"] == "CLIENT_MUTE"
        assert sender["kind"] == "Sender only" and sender["node"] == "00000055"
        assert sender["hops"] == 1 and not sender["mqtt"]
        assert remote["mqtt"] and remote["name"] == "Remote"
        assert position["position"] == [-1.234, 5.62]
        nodes = desk.read("nodes", pin)
        assert not nodes["decoding"]
        assert {p["node"] for p in nodes["records"]} == {"0000002a", "00000055"}
        ridge = next(p for p in nodes["records"] if p["name"] == "Ridge")
        assert ridge["position"] == position["position"] and ridge["role"] == info["role"]
        assert not desk.read("chat", pin)["records"]
        desk.hear(text)
        assert desk.read("chat", pin)["records"][0]["text"] == "Lunch"
        assert "Lunch" not in str(desk.read("packets", pin))
        desk.now += 4
        assert not desk.read("nodes", pin)["decoding"]


def test_signed_announcements_and_separate_public_text():
    with offline() as desk:
        pin = desk.read()["listener"]
        desk.announcements()
        desk.public_text()
        assert not desk.read("chat", pin)["records"]
        desk.public_text()
        chat = desk.read("chat", pin)
        message, = chat["records"]
        assert message["text"] == "<b>Tea?</b>" and message["node"] is None
        packets = desk.read("packets", pin)["records"]
        invalid, valid = [row for row in packets if row["kind"] == "Advert"]
        assert not invalid["verified"] and invalid["node"] is None
        assert valid["verified"] and valid["name"] == "Valley"
        peers = desk.read("nodes", pin)["records"]
        peer, = [p for p in peers if p["network"] == "meshcore"]
        assert peer["verified"] and peer["role"] == "REPEATER" and peer["node"] == valid["node"]
        assert "Tea?" not in str(packets + peers) and "Impostor" not in str(packets + peers)


def test_drive_keeps_claim_through_loss_and_profile_refusal():
    with offline() as desk:
        first = desk.read()
        pin = first["listener"]
        assert first["radio"] == "lora:2-4" and first["drive"] == "outing"
        assert [p["label"] for p in first["profiles"]] == ["LongFast", "Public"]
        for view in ("packets", "chat", "nodes"):
            assert desk.read(view, pin)["owner"] == "lora-listener"
        desk.disconnect()
        for path in ("listen", "listen/stop"):
            change = dict(country="GB", networks=["meshcore"], radio_id="lora:2-9", lorawan=False)
            reply = desk.client.post("/api/lora/" + path, json=change, headers=desk.headers)
            assert reply.status_code == 409
        paused = desk.read()
        assert paused["losses"] == 1 and paused["phase"] == "paused" and not paused["listener"]
        assert paused["drive"] == "outing" and paused["radio"] == first["radio"]
        assert desk.owner.owner_of("lora-usb:2-1") == "lora-listener"
        assert desk.opened == ["2-1"]
        for view in ("packets", "chat", "nodes"):
            assert desk.post(view, pin).status_code == 409
        desk.replace()
        assert desk.post("chat", pin).status_code == 409
        second = desk.read()
        assert second["radio"] == "lora:2-9" and second["drive"] is None and second["decoding"]
        assert second["profiles"][0]["frequency"] == 869525000
        assert desk.opened == ["2-1", "2-2"]


def test_stale_document_restart_and_cancelled_claim():
    with offline() as desk:
        pin = desk.read()["listener"]
        assert desk.post("chat", "").status_code == 403
        assert desk.post("change", pin).status_code == 403
        assert desk.post("chat", pin, revision=desk.base["revision"] + 1).status_code == 409
        assert desk.post("chat", pin, registryRevision="old").status_code == 409
        assert not desk.read()["decoding"]
        desk.service.stop()
        assert desk.read()["phase"] == "stopped"
        desk.start()
        assert desk.post("chat", pin).status_code == 409
        current = desk.read()["listener"]
        assert current != pin
        desk.owner.cancel_all()
        assert desk.post("nodes", current).status_code == 409
        assert not desk.read()["listener"]


def test_viewer_can_check_reports_without_text_or_coordinates():
    with offline() as desk:
        desk.reports()
        desk.headers["X-Forwarded-For"] = "192.0.2.1"
        registry = desk.client.get(COMMANDS, headers=desk.headers).json
        desk.base["registryRevision"] = registry["revision"]
        pin = desk.read()["listener"]
        for view in ("packets", "nodes"):
            rows = desk.read(view, pin)["records"]
            assert any(row.get("name") == "Ridge" for row in rows)
            assert all("position" not in row for row in rows)
        assert desk.post("chat", pin).status_code == 403
        assert not desk.read()["decoding"]


def browser():
    with offline() as desk:
        client = desk.client
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            msg = json.loads(line)
            if "step" in msg:
                if msg["step"] == "expire":
                    for _ in range(4):
                        bootstrap(client)
                else:
                    {"reports": desk.reports, "chat": desk.chat, "announcements": desk.announcements,
                     "public": desk.public_text, "loss": desk.disconnect, "replace": desk.replace,
                     "cancel": desk.owner.cancel_all}[msg["step"]]()
                print(json.dumps(desk.opened), flush=True)
                continue
            headers = {"X-Workspace-Document": msg["document"]}
            if "event" in msg:
                assert msg["event"]["id"] in (COMMAND, "lora.refresh")
                headers["X-CSRF-Token"] = msg["csrf"]
                response = client.post(INVOKE, json=msg["event"], headers=headers)
            else:
                response = client.get(COMMANDS, headers=headers)
            print(json.dumps(dict(status=response.status_code, json=response.json)), flush=True)


if __name__ == "__main__":
    browser()
