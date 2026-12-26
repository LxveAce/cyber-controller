"""An emergency stop through a second client while the first is still starting work."""
from threading import RLock
from types import SimpleNamespace

import pytest

from src.core.hostradio import service, wifi_inventory, wifi_sweep
from tests.test_hostradio_wifi import ADAPTER
from tests.test_lora_send import setup
from tests.test_stop_all_app_work import settle
from tests.test_stop_before_the_body import Sender
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_wire_terminal import desk  # noqa: F401

CHAT = "/api/lora/chat"
MESSAGE = dict(network="meshtastic", text="hello", confirm=True)
SWEEP = "/api/hostradio/sweep"
ADAPTER_REQUEST = {"adapter": ADAPTER["interface"]}
REFUSED = "STOP ALL was pressed before this {} could start. It was not started and sent nothing."


@pytest.fixture
def radios(desk, tmp_path, monkeypatch):  # noqa: F811
    desk.board("COM7")
    desk.start()
    sender, listener, _, audit = setup(tmp_path, monkeypatch)
    listener.submission_lock = RLock()
    wifi = service.build(SimpleNamespace())
    seen = []
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: [ADAPTER])
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", lambda scanner: seen.append(scanner) or [])
    desk.field._services.update(lora_sender=sender, lora=listener, hostradio=wifi)
    return SimpleNamespace(send=Sender(desk.app, desk.client), field=desk.field, wifi=wifi,
                           seen=seen, sender=sender, listener=listener, audit=audit)


def stop(radios):
    radios.send._stop_all()
    assert radios.send.answers[-1].status_code == 200
    settle(radios.field)


@pytest.mark.parametrize("when", ["header", "body", "clearing", "after"])
def test_message(radios, when, monkeypatch):
    sender = radios.sender
    if when == "clearing":
        clear = sender._cancel.clear

        def clearing():
            radios.send._stop_all()
            clear()

        monkeypatch.setattr(sender._cancel, "clear", clearing)
    elif when == "after":
        queue = sender._send

        def after(*args):
            stop(radios)
            return queue(*args)

        monkeypatch.setattr(sender, "_send", after)
    post = radios.send
    if when in ("header", "body"):
        answer = post(CHAT, MESSAGE, stopped=True, token=when)
    else:
        answer = post.client.post(CHAT, json=MESSAGE, headers=post.headers)
    settle(radios.field)
    assert post.answers[0].status_code == 200
    radios.listener.offer()
    assert not radios.listener.device.frames
    assert not sender.running()
    if when == "after":
        return
    assert not radios.audit
    assert answer.status_code == 409
    assert answer.json == dict(ok=False, status=409, error=REFUSED.format("message"))
    if when == "clearing":
        monkeypatch.setattr(sender._cancel, "clear", clear)
    assert post.client.post(CHAT, json=MESSAGE, headers=post.headers).json["state"] == "queued"
    radios.listener.offer()
    assert radios.listener.device.frames


@pytest.mark.parametrize("when", ["header", "body", "registering", "after"])
def test_sweep(radios, when, monkeypatch):
    wifi, post = radios.wifi, radios.send
    if when == "registering":
        class Manual(dict):
            def __setitem__(self, key, value):
                post._stop_all()
                super().__setitem__(key, value)

        wifi._manual = Manual()
    elif when == "after":
        monkeypatch.setattr(wifi_inventory, "wifi_adapters", lambda: stop(radios) or [ADAPTER])
    if when in ("header", "body"):
        answer = post(SWEEP, ADAPTER_REQUEST, stopped=True, token=when)
    else:
        answer = post.client.post(SWEEP, json=ADAPTER_REQUEST, headers=post.headers)
    settle(radios.field)
    assert post.answers[0].status_code == 200
    assert not radios.seen and not wifi.running()
    assert answer.status_code == 409
    if when == "after":
        assert answer.json["reason"] == "Wi-Fi sweep cancelled."
        return
    assert answer.json == dict(ok=False, reason=REFUSED.format("sweep"))
    if when == "registering":
        wifi._manual = {}
    assert post.client.post(SWEEP, json=ADAPTER_REQUEST, headers=post.headers).json["ok"]
    assert len(radios.seen) == 1


def test_no_stop(radios):
    for path, data in [(CHAT, MESSAGE), (SWEEP, ADAPTER_REQUEST)]:
        assert radios.send(path, data, stopped=False).json["ok"]
    radios.listener.offer()
    assert radios.listener.device.frames and len(radios.seen) == 1
