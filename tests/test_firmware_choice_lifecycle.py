from __future__ import annotations

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import PortState
from src.models.device import Device
from tests.ports import identified
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench, Board


class ChoiceBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def test_reopen_of_same_record_keeps_choice_but_loses_proof(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("TEST_PORT", "", board=ChoiceBoard("TEST_PORT"), known=False)
    bench.dm.set_firmware("TEST_PORT", "marauder", forced=True)
    identified(bench.dm, "TEST_PORT")
    assert bench.dm.port_state("TEST_PORT") is PortState.IDENTIFIED

    bench.replace(board, ChoiceBoard("TEST_PORT"))

    device = bench.dm.get_device("TEST_PORT")
    assert device.firmware == "marauder" and device.firmware_forced
    assert bench.dm.port_state("TEST_PORT") is PortState.UNKNOWN


def test_new_record_with_same_usb_identity_keeps_warning_not_choice(monkeypatch):
    bench = Bench(monkeypatch)
    old = Device(port="TEST_PORT", vid="1234", pid="5678", serial_number="same")
    bench.dm.add_device(old)
    bench.plug("TEST_PORT", "", board=ChoiceBoard("TEST_PORT"), known=False)
    bench.dm.set_firmware("TEST_PORT", "marauder", forced=True)
    old.seen_running = ("portal",)
    bench.dm.remove_device("TEST_PORT", gone=True)

    new = Device(port="TEST_PORT", vid="1234", pid="5678", serial_number="same")
    bench.dm.add_device(new)
    bench.plug("TEST_PORT", "", board=ChoiceBoard("TEST_PORT"), known=False)

    assert new.running_when_ended == ("portal",)
    assert new.firmware == "" and not new.firmware_forced
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)
    assert plan.concrete == []
    assert plan.skipped[0][2] == (
        "firmware unknown. STOP ALL sent this board nothing. The board may still be transmitting.")


def test_replacement_record_does_not_take_choice(monkeypatch):
    bench = Bench(monkeypatch)
    bench.plug("TEST_PORT", "", board=ChoiceBoard("TEST_PORT"), known=False)
    bench.dm.set_firmware("TEST_PORT", "bruce", forced=True)

    replacement = Device(port="TEST_PORT")
    bench.dm.add_device(replacement)

    assert replacement.firmware == "" and not replacement.firmware_forced
