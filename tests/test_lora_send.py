from threading import RLock
from types import SimpleNamespace

import pytest

from src.core.field.hub import FieldHub
from src.core.lora import identity, meshcore, meshtastic_air, sender


class Radio:
    _max_dbm = 22

    def __init__(self):
        self.frames = []

    def transmit(self, frame, power, timeout):
        self.frames.append(frame)
        return {"sent": True}


class Service:
    radio_lock = RLock()

    def __init__(self, turn):
        self.turn = turn
        self.device = Radio()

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
    assert result["state"] == "sent"
    assert len(service.device.frames) == 2
    assert meshtastic_air.decode(service.device.frames[0])["name"].startswith("Cyber Controller")
    assert meshtastic_air.decode(service.device.frames[1])["text"] == "hello"
    assert calls == [("lora_send", {"network": "meshtastic",
                                  "frequency_hz": service.turn["freq_hz"], "bytes": 5})]
    outgoing.submit("meshtastic", "again", user="person", confirmed=True)
    assert len(service.device.frames) == 3
    settings["lora"]["alias_mt"] = "Field Radio"
    outgoing.submit("meshtastic", "renamed", user="person", confirmed=True)
    assert len(service.device.frames) == 5
    assert meshtastic_air.decode(service.device.frames[3])["name"] == "Field Radio"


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
    assert result["state"] == "sent"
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
    assert outgoing.submit("meshcore", "hi", user="person", confirmed=True)["state"] == "sent"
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
    outgoing, _, _, _ = setup(tmp_path, monkeypatch)
    path = tmp_path / "lora-identity.json"
    from src.core.field import files

    files.atomic_write(path, b"{invalid")
    result = outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    assert result["state"] == "sent"
    assert "identity_notice" in result
    assert (tmp_path / "lora-identity.json.bad").read_bytes() == b"{invalid"
