"""Public chat on a simulated listening turn, with the real sender and field hub."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.field.hub import FieldHub
from src.core.lora import sender, session
from src.core.lora.sx1262 import RxFrame
from src.ui.web.workspace.handlers import route_chat
from src.ui.web.workspace.kit.routes import discover


def test_public_chat_extends_only_messages():
    host, = [module for module in discover()
             if "pages/operate/messages/chat.js" in module["extensions"]]
    assert host["page"] == host["slug"] == "messages"
    assert {"name": "chat", "title": "Public chat"} in host["panels"]


@pytest.fixture
def chat(monkeypatch):
    clock = SimpleNamespace(now=100)
    timer = SimpleNamespace(monotonic=lambda: clock.now, time=lambda: 1700000000 + clock.now)
    for module in (sender, session, route_chat):
        monkeypatch.setattr(module, "time", timer)
    services = {}
    field = SimpleNamespace(service=services.get, event_bus=Mock(), hub=FieldHub(), audit=Mock(),
                            load_settings=lambda: {"lora": {"country": "US", "sending": True}})
    listener = session.LoraService(object(), None, field)
    outgoing = sender.Sender(listener, field)
    services.update(lora=listener, lora_sender=outgoing)
    profile = {"meshtastic": {"node": "12345678", "long_name": "Lake", "short_name": "L"}}
    monkeypatch.setattr(outgoing, "_identity", lambda opts: (profile, False))
    monkeypatch.setattr(sender.frames_out, "build_mt_nodeinfo", lambda *args: b"info")
    monkeypatch.setattr(sender.frames_out, "build_mt_text", lambda *args: b"text")
    monkeypatch.setattr(outgoing, "_packet_id", lambda: 1)
    radio = Mock(_max_dbm=10)
    radio.transmit.return_value = {"sent": True}
    monkeypatch.setattr(session, "_open", lambda *args, **options: (radio, "simulated", None))
    monkeypatch.setattr(session, "Thread", lambda **kwargs: Mock(is_alive=lambda: False))

    def start():
        assert listener.start(None, {"country": "US", "networks": ["longfast"]})["running"]

    def receive(relay=None, text="Trail open"):
        if relay is None:
            decoded = {"id": text.encode().hex(), "text": text, "name": "Hill"}
        else:
            decoded = {"id": "1234567800000001", "text": "Thank you", "hops": 1}
        monkeypatch.setattr(session.meshtastic_air, "decode", lambda *a, **kw: decoded)
        frame = RxFrame(bytes(15) + bytes([relay or 0]), -80, 1)
        packet, _ = listener._feed.receive(frame, listener._turn, timer.time(), None, True)
        field.hub.publish("mesh_packet", packet)
        assert not field.hub.callback_errors
        return packet

    def queue(text="Thank you"):
        reply = outgoing.submit("meshtastic", text, user="operator", confirmed=True)
        assert reply["state"] == "queued"

    def complete():
        outgoing._idle(radio, listener._turn, 60)

    start()
    try:
        yield SimpleNamespace(clock=clock, start=start, listener=listener, sender=outgoing,
                              field=field, receive=receive, queue=queue, complete=complete,
                              radio=radio)
    finally:
        listener.stop()
        listener.close()
        outgoing.close()


def test_binding_is_lazy():
    assert list(route_chat.bind(None)) == ["messages.history"]


def test_no_timing_claim_for_unobserved_completion_or_reused_identity(chat):
    history = route_chat.History(chat.listener, chat.sender, chat.field.hub)
    chat.queue("Before the first read")
    chat.complete()
    assert not history.read()["outgoing"]
    chat.clock.now += 5
    chat.queue()
    chat.complete()
    chat.receive(1)
    row, = history.read()["outgoing"]
    assert row["text"] == "Thank you"
    assert row["repeat_status"] == "unknown" and row["repeats"] is None


def test_listener_failure_clears_both_directions(chat):
    history = route_chat.History(chat.listener, chat.sender, chat.field.hub)
    history.read()
    chat.receive()
    chat.queue()
    chat.complete()
    assert history.read()["outgoing"]
    chat.listener._finish("reception failed")
    page = history.read()
    assert page["phase"] == "stopped" and page["rows"] == page["outgoing"] == []


def test_pending_then_local_rejection_and_uncertain_result(chat):
    history = route_chat.History(chat.listener, chat.sender, chat.field.hub)
    history.read()
    chat.queue()
    chat.sender.cancel_all()
    chat.clock.now += 40
    row, = history.read()["outgoing"]
    assert row["state"] == "failed" and row["detail"] == "stopped"
    assert row["repeat_status"] == "unknown"
    chat.radio.transmit.return_value = {"sent": False, "reason": "unknown"}
    chat.queue("Second")
    chat.complete()
    latest = history.read()["outgoing"][0]
    assert latest["state"] == latest["repeat_status"] == "unknown"
