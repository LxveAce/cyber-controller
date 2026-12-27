from threading import RLock
from types import SimpleNamespace

import pytest

from src.config import settings as app_settings
from src.core.field.hub import FieldHub
from src.core.field.mesh import MeshPacket
from src.core.lora import identity, meshcore, meshtastic_air, sender


class Radio:
    _max_dbm = 22

    def __init__(self):
        self.frames = []

    def transmit(self, frame, power, timeout, *, cancel=None):
        self.frames.append(frame)
        return {"sent": True}


class Service:
    radio_lock = RLock()

    def __init__(self, turn):
        self.turn = turn
        self.device = Radio()
        self.hook = None
        self.sent = []

    def set_transmit_hook(self, hook):
        self.hook = hook

    def remember_sent(self, network, wire_id):
        self.sent.append((network, wire_id))

    def offer(self, turn=None):
        self.hook(self.device, turn or self.turn, 60)

    def status(self):
        return {"running": True, "session_id": None,
                "turns": [self.turn], "current": self.turn}

    def radio(self):
        return self.device


def setup(tmp_path, monkeypatch, *, network="meshtastic", country="US", sending=True):
    monkeypatch.setattr(identity, "config_dir", lambda: tmp_path)
    turns = sender.plans.plan_for(country, ["longfast" if network == "meshtastic" else "meshcore"])
    turn = next(t for t in turns if t["network"] == network)
    service = Service(turn)
    settings = {"lora": {"country": country, "sending": sending, "tx_dbm": 17},
                "safety": {"confirm_dangerous": False}}
    calls = []
    ctx = SimpleNamespace(load_settings=lambda: settings, hub=FieldHub(),
                          service=lambda name: None,
                          audit=lambda action, **details: calls.append((action, details)))
    return sender.Sender(service, ctx), service, settings, calls


def test_public_text_requires_confirmation_and_announces_first(tmp_path, monkeypatch):
    outgoing, service, settings, calls = setup(tmp_path, monkeypatch)
    first = outgoing.submit("meshtastic", "hello", user="person")
    assert first["status"] == 409 and first["error"] == "confirm_required"
    assert not service.device.frames
    result = outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    assert result["state"] == "queued"
    service.offer()
    assert len(service.device.frames) == 2
    assert meshtastic_air.decode(service.device.frames[0])["name"].startswith("Cyber Controller")
    assert meshtastic_air.decode(service.device.frames[1])["text"] == "hello"
    assert calls == [("lora_send", {"network": "meshtastic",
                                  "frequency_hz": service.turn["freq_hz"], "bytes": 5})]
    outgoing._last_group = 0
    outgoing.submit("meshtastic", "again", user="person", confirmed=True)
    service.offer()
    assert len(service.device.frames) == 3
    settings["lora"]["alias_mt"] = "Field Radio"
    outgoing._last_group = 0
    outgoing.submit("meshtastic", "renamed", user="person", confirmed=True)
    service.offer()
    assert len(service.device.frames) == 5
    assert meshtastic_air.decode(service.device.frames[3])["name"] == "Field Radio"


def test_bad_saved_power_keeps_the_lower_limit(tmp_path, monkeypatch, data_root):
    outgoing, service, choices, _ = setup(tmp_path, monkeypatch)
    choices["lora"]["tx_dbm"] = "broken"
    app_settings.patch_settings(choices)
    outgoing._ctx.load_settings = app_settings.load_settings
    powers = []

    def record(frame, power, timeout, *, cancel=None):
        powers.append(power)
        return {"sent": True}

    service.device.transmit = record
    outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    service.offer()
    assert powers and set(powers) == {10}


def test_disabled_and_drive_radio_refuse(tmp_path, monkeypatch):
    outgoing, service, settings, _ = setup(tmp_path, monkeypatch, sending=False)
    assert outgoing.submit("meshtastic", "hello", user="person", confirmed=True)["reason"] == "disabled"
    settings["lora"]["sending"] = True
    service.status = lambda: {"running": True, "session_id": "drive",
                              "turns": [service.turn], "current": service.turn}
    assert outgoing.submit("meshtastic", "hello", user="person", confirmed=True)["reason"] == "radio"
    assert not service.device.frames


def test_country_change_refuses_old_turn(tmp_path, monkeypatch):
    outgoing, service, settings, _ = setup(tmp_path, monkeypatch)
    settings["lora"]["country"] = "DE"
    assert outgoing.submit("meshtastic", "hello", user="person", confirmed=True)["reason"] == "band"
    assert not service.device.frames


def test_generic_meshtastic_uses_current_preset(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch)
    turns = sender.plans.plan_for("US", ["longfast", "longturbo"])
    service.turn = next(t for t in turns if t["label"] == "LongTurbo")
    service.status = lambda: {"running": True, "session_id": None,
                              "turns": turns, "current": service.turn}
    result = outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    assert result["state"] == "queued"
    service.offer()
    assert meshtastic_air.decode(service.device.frames[1])["text"] == "hello"


def test_budget_refuses_complete_group(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch)
    outgoing._ledger = [(sender.time.monotonic(), 359.9)]
    result = outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    assert result["error"] == "budget"
    assert not service.device.frames


def test_meshcore_frame_and_clock_gate(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch, network="meshcore")
    monkeypatch.setattr(outgoing, "_clock", lambda: None)
    assert outgoing.submit("meshcore", "hi", user="person", confirmed=True)["error"] == "clock not confirmed"
    monkeypatch.setattr(outgoing, "_clock", lambda: 1730000000)
    assert outgoing.submit("meshcore", "hi", user="person", confirmed=True)["state"] == "queued"
    service.offer()
    assert meshcore.decode(service.device.frames[0])["text"] == "hi"


def test_identity_validation_and_airtime_formula(tmp_path):
    path = tmp_path / "identity.json"
    data = identity.load(path)
    data["meshcore"]["name"] = "bad:name"
    with pytest.raises(ValueError):
        identity.save(data, path)
    assert identity.load(path)["meshcore"]["name"].startswith("CC-")
    assert sender.plans.airtime_s(30, 11, 250000, 5, 16) == pytest.approx(
        (16 + 4.25 + 8 + 6 * 5) * (2**11 / 250000))


def test_invalid_identity_preserved_and_reported(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch)
    path = tmp_path / "lora-identity.json"
    from src.core.field import files

    files.atomic_write(path, b"{invalid")
    result = outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    assert result["state"] == "queued"
    service.offer()
    assert "identity_notice" in result
    assert (tmp_path / "lora-identity.json.bad").read_bytes() == b"{invalid"


def test_waits_for_selected_turn_and_accepts_long_text(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch)
    turns = sender.plans.plan_for("US", ["longfast", "longturbo"])
    service.turn = turns[0]
    service.status = lambda: {"running": True, "session_id": None,
                              "turns": turns, "current": service.turn}
    body = "x" * 180
    result = outgoing.submit("LongTurbo", body, user="person", confirmed=True)
    assert result["state"] == "queued"
    service.offer(turns[0])
    assert not service.device.frames
    service.turn = turns[1]
    service.offer(turns[1])
    assert meshtastic_air.decode(service.device.frames[1])["text"] == body
    assert outgoing.messages()[0].state == "sent"
    assert service.sent


def test_cancel_queued_send_and_count_distinct_relays(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch)
    outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    outgoing.cancel_all()
    service.offer()
    assert not service.device.frames
    assert outgoing.messages()[0].state == "failed"
    assert outgoing.messages()[0].detail == "stopped"
    outgoing.submit("meshtastic", "again", user="person", confirmed=True)
    service.offer()
    assert outgoing.messages()[1].state == "sent"
    wire_id = service.sent[-1][1]
    for relay in ("01", "01", "02"):
        packet = MeshPacket(1, sender.time.time(), "meshtastic", service.turn["freq_hz"],
                            service.turn["sf"], service.turn["bw_hz"], -50, 2, 30, None,
                            "Message", {"id": wire_id, "relay": relay}, 1)
        outgoing._ctx.hub.publish("mesh_packet", packet)
    assert outgoing.messages()[1].repeats == 2


def test_running_send_passes_cancel_event(tmp_path, monkeypatch):
    outgoing, service, _, _ = setup(tmp_path, monkeypatch, network="meshcore")
    monkeypatch.setattr(outgoing, "_clock", lambda: 1730000000)

    def interrupted(frame, power, timeout, *, cancel):
        assert cancel is outgoing._cancel
        cancel.set()
        return {"sent": False, "left": True, "reason": "stopped"}

    service.device.transmit = interrupted
    outgoing.submit("meshcore", "hello", user="person", confirmed=True)
    service.offer()
    assert outgoing.messages()[0].state == "failed"
    assert outgoing.messages()[0].detail == "stopped"
