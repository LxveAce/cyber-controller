"""Use a simulated USB radio with the workspace, field stop and listener lifecycle."""

import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.config.settings_schema import SettingsView
from src.core.lora import identity, sender, session
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.bench import Bench, signed_in
from tests.workspace.panel_shell import respond
from tests.workspace.test_meshradio import opened

OPTIONS = dict(country="US", plan="longfast", lorawan=True)
RECEIVER = "lora-usb:1-2"
_WHY_NO_USB = session._no_usb


@contextmanager
def connected():
    device = dict(port="1-2", bus=1, address=4, serial="private-usb", product="Stick", kind="generic")
    with (
        patch.object(session.radios, "list_radios", return_value=[device]) as devices,
        patch.object(session.radios, "open_radio") as usb,
        patch.object(session, "_no_usb", return_value=""),
        opened() as app,
    ):
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        service = field._services["lora"] = session.build(field)
        original = field.load_settings
        settings = SettingsView(original())
        settings["lora"] = {}
        field.load_settings = lambda: settings
        field.patch_settings = Mock(side_effect=settings.update)

        def receive(timeout):
            service._stop.wait(timeout)

        radio = Mock(receive=receive)

        def open_radio(info, reservation):
            reservation.claim(RECEIVER, "lora-listener")
            return radio

        usb.side_effect = open_radio
        try:
            yield SimpleNamespace(field=field, owner=owner, service=service, device=device,
                                  usb=usb, radio=radio, devices=devices, desk=signed_in(app, "lora"))
        finally:
            service.close()


@contextmanager
def library_state(packaged, fault):
    """The app's own words for this state of PyUSB.

    ``monkeypatch`` is undone after ``rig`` and would put its stand-in back for good.
    """
    with (
        patch.object(session, "_no_usb", _WHY_NO_USB),
        patch.object(session, "find_spec", return_value=object() if packaged else None),
        patch.object(session.radios, "library_fault", return_value=fault),
    ):
        yield


@pytest.fixture
def rig():
    with connected() as rig:
        yield rig


def pick(rig):
    view = rig.desk.send("lora.radios")
    assert view.state == "done", view
    assert "private-usb" not in str(view.result)
    return view.result["choices"][0]["start"]


def start(rig):
    result = rig.desk.send(pick(rig), **OPTIONS)
    assert result.state == "done" and result.result["phase"] == "listening", result
    return result


def test_reviewed_receiver_saves_only_on_start_and_stops_twice(rig):
    choice = pick(rig)
    assert rig.desk.send(choice, **OPTIONS, confirm=False).status == 428
    assert rig.desk.send(choice, **(OPTIONS | {"country": "ZZ"})).state == "refused"
    rig.usb.assert_not_called()
    rig.field.patch_settings.assert_not_called()
    result = start(rig)
    for word in ("Stick", "lora:1-4", "US", "LongFast", "MHz", "LoRaWAN", "save"):
        assert word in result.review
    assert result.result["saved"]
    assert rig.owner.owner_of(RECEIVER) == "lora-listener"
    rig.field.patch_settings.assert_called_once_with(
        {"lora": {"country": "US", "networks": ["longfast"], "lorawan": True}})
    assert rig.desk.send(choice, **OPTIONS).state == "refused"
    for _ in range(2):
        stopped = rig.desk.send("lora.stop")
        assert not stopped.review and stopped.result["phase"] == "stopped"
    assert rig.owner.owner_of(RECEIVER) is None
    assert rig.desk.send(choice, **OPTIONS).state == "refused"
    rig.usb.assert_called_once()


def test_radio_without_settings_save_is_still_running(rig):
    rig.field.patch_settings.side_effect = OSError()
    result = start(rig)
    assert rig.service.running() and not result.result["saved"]
    assert "could not be saved" in result.result["reason"]


def test_drive_owns_its_stop_and_peers_do_not_extend_decode(rig):
    choice = pick(rig)
    rig.service._session_id = "drive"
    assert rig.desk.send(choice, **OPTIONS).state == "refused"
    assert "Drive" in rig.desk.send("lora.stop").reason
    assert rig.desk.send("lora.peers", radio_id="").state == "done"
    assert not rig.service._attached_until
    assert rig.service.status()["session_id"] == "drive"
    rig.usb.assert_not_called()


def test_missing_radio_and_viewer(rig):
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        viewer = Bench(rig.desk.client, "lora")
        assert not viewer.send("lora.radios").result["choices"]
        assert viewer.send("lora.stop").state == "refused"
    rig.devices.return_value = []
    for platform in ("win32", "linux"):
        with patch.object(sys, "platform", platform):
            view = rig.desk.send("lora.radios")
            assert view.result["status"] == "No USB LoRa radio found."
    rig.usb.assert_not_called()


@pytest.mark.parametrize("packaged, library, said", [
    (False, True, "USB radios need the optional PyUSB package."),
    (True, False, "USB radios need the libusb 1.0 library"),
])
def test_an_empty_list_names_the_missing_library(rig, packaged, library, said):
    rig.devices.return_value = []
    with library_state(packaged, "" if library else "backend"):
        view = rig.desk.send("lora.radios")
    assert view.result["status"].startswith(said) and not view.result["choices"]
    rig.usb.assert_not_called()


def test_replacement_at_open_and_setup_failure(rig):
    real = session._open

    def replaced(*args, **kwargs):
        rig.device["serial"] = "another"
        return real(*args, **kwargs)

    with patch.object(session, "_open", replaced):
        failed = rig.desk.send(pick(rig), **OPTIONS)
        assert failed.review and "changed" in failed.reason
    rig.usb.assert_not_called()
    rig.radio.configure.side_effect = OSError()
    failure = rig.desk.send(pick(rig), **OPTIONS)
    assert "setup" in failure.reason
    assert not rig.owner.owner_of(RECEIVER)
    rig.field.patch_settings.assert_not_called()


def test_stop_all_ends_a_listener(rig):
    start(rig)
    assert "lora" in rig.field.ask_to_stop()
    for thread in rig.field._stopping["lora"]:
        thread.join(3)
    assert not rig.service.running() and rig.owner.owner_of(RECEIVER) is None
    rig.radio.close.assert_called_once()


def test_stop_all_cancels_queued_sender_before_handoff(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(rig.service, "_idle", Mock())
    start(rig)
    rig.field.load_settings()["lora"]["sending"] = True
    outgoing = rig.field._services["lora_sender"] = sender.build(rig.field)
    queued = outgoing.submit("meshtastic", "local test", user="person", confirmed=True)
    assert queued["state"] == "queued"
    rig.field.ask_to_stop()
    for threads in rig.field._stopping.values():
        for thread in threads:
            thread.join(3)
    assert outgoing.messages()[-1].detail == "stopped"
    rig.radio.transmit.assert_not_called()


def test_stop_all_during_setup_releases_claim_without_saving(rig):
    rig.radio.configure.side_effect = lambda *args: rig.field.ask_to_stop()
    answer = rig.desk.send(pick(rig), **OPTIONS)
    assert answer.state == "refused" and "Stopped during" in answer.reason
    rig.field.patch_settings.assert_not_called()
    rig.radio.close.assert_called_once()
    assert not rig.service.running() and rig.owner.owner_of(RECEIVER) is None


def test_saved_damage_and_discovery_failure(rig):
    rig.field.load_settings().rejected = frozenset({"lora.networks"})
    assert "damaged" in rig.desk.send("lora.radios").result["preferences"]
    rig.devices.side_effect = OSError()
    assert rig.desk.send("lora.radios").state == "refused"
    rig.usb.assert_not_called()


@pytest.mark.parametrize("reason", ["denied", "busy", "absent", "missing", "backend", "driver",
                                    "unsupported"])
def test_usb_open_failure_leaves_preferences_alone(rig, reason):
    choice = pick(rig)
    rig.usb.side_effect = session.radios.RadioOpenError(reason)
    with library_state(reason != "missing", "backend" if reason == "backend" else ""):
        result = rig.desk.send(choice, **OPTIONS)
    assert result.state == "refused" and " " in result.reason
    assert not rig.service.running()
    rig.field.patch_settings.assert_not_called()


@pytest.mark.parametrize("all_work", [True, False])
def test_stop_between_confirmation_and_open_wins(rig, all_work):
    real = rig.service.start

    def delayed(*args, **kwargs):
        if all_work:
            rig.field.ask_to_stop()
        else:
            rig.service.stop()
        return real(*args, **kwargs)

    with patch.object(rig.service, "start", delayed):
        answer = rig.desk.send(pick(rig), **OPTIONS)
        assert answer.review and answer.state == "refused", answer
    assert not rig.service.running()
    rig.usb.assert_not_called()
    rig.field.patch_settings.assert_not_called()


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    with connected() as rig:
        for line in sys.stdin:
            request = json.loads(line)
            if "tell" in request:
                if request["tell"] == "absent":
                    rig.devices.return_value = []
                reply = {"running": rig.service.running(), "opens": rig.usb.call_count}
            else:
                reply = respond(rig.desk.client, request)
            print(json.dumps(reply), flush=True)
