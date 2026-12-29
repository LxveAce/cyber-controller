from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.hostradio import deepscan as deep
from src.core.hostradio import recovery, service
from src.ui.web.workspace.kit import routes


def test_receiver_extension_uses_the_existing_read_binding():
    page = next(row for row in routes.discover() if row["slug"] == "receivers")
    assert "pages/devices/receivers/throttle.js" in page["extensions"]
    assert {"name": "throttle", "title": "Reader recovery"} in page["panels"]


class Radio:
    def __init__(self):
        self.address = "02:00:00:00:00:01"
        self.index = 12
        self.mode = "managed"
        self.channel = 6
        self.writes = []
        self.ignore = False
        self.closed = False
        self.gone = True

    def command(self, argv, *, whole):
        assert argv[:3] == ["iw", "dev", "Listener"]
        if argv[3] == "info":
            return SimpleNamespace(code=0, seen_gone=True, stdout=(
                f"wiphy 5\nifindex {self.index}\naddr {self.address}\n"
                f"type {self.mode}\nchannel {self.channel} (2437 MHz)\n"))
        self.writes.append(argv[4:])
        if not self.ignore:
            if argv[4] == "channel":
                self.channel = int(argv[5])
            else:
                self.mode = argv[5]
        return SimpleNamespace(code=0, seen_gone=True)

    def run(self, scan, listener, during):
        listener.adapter = dict(listener.adapter, external=True, phy="phy5", mac=self.address,
                                usb_id="1234:5678", driver="ath9k_htc", type="managed")

        def close():
            self.closed = True

        def read(_descriptor):
            self.mode = "monitor"
            self.channel = 1
            during()
            assert listener.stop.is_set()
            return None

        tree = SimpleNamespace(ran=True, gone=lambda: False, end=lambda: self.gone, close=close,
                               output=0, process=SimpleNamespace(pid=12))
        with (
            patch.object(service, "_owners", service.ReceiverOwner()),
            patch.object(deep, "_default_route", set),
            patch.object(recovery, "linux_link", return_value=listener.adapter.copy()),
            patch.object(deep.tool_process, "capture", self.command),
            patch.object(deep.tool_process, "OwnedTree", return_value=tree),
            patch.object(deep.tool_process, "bytes_from", read),
            patch.object(deep.psutil, "Process", side_effect=deep.psutil.NoSuchProcess(12)),
        ):
            scan._run(listener, "reader", "iw")
        assert self.closed and listener.tree is None


@pytest.mark.parametrize("case", ["verified", "replacement", "new_index", "unchanged", "still_running"])
def test_release_requires_the_original_radio_and_readback(case):
    radio = Radio()
    scan = deep.DeepScan(None)
    listener = deep._Listener(dict(interface="Listener", type="managed", mac=radio.address), [])
    scan._listeners = [listener]

    def stop():
        listener.stop.set()
        if case == "replacement":
            radio.address = "02:00:00:00:00:02"
        if case == "new_index":
            radio.index += 1
        radio.ignore = case == "unchanged"
        radio.gone = case != "still_running"

    radio.run(scan, listener, stop)
    assert not scan.status()["running"]
    result = scan.stop()
    row, = result["completed"]
    assert not result["requested"] and result["active"] == 0
    assert row["prior_mode"] == "managed" and row["check"]["at"] > 0
    assert row["check"]["verified"] is (case == "verified")
    if case in ("replacement", "new_index", "still_running"):
        assert radio.writes == []
    elif case == "unchanged":
        assert radio.writes == [["channel", "6"]] * recovery.MAX_ATTEMPTS
        assert radio.mode == "monitor" and radio.channel == 1
    else:
        assert radio.writes == [["channel", "6"], ["type", "managed"]]
        assert radio.mode == "managed" and radio.channel == 6
    if case != "verified":
        assert row["check"]["reason"] and row["error"] == "Adapter restoration uncertain"
    assert scan.stop()["completed"] == [row]


def test_swap_between_restore_steps_cancels_the_mode_write():
    radio = Radio()
    listener = deep._Listener({"interface": "Listener"}, [])
    command = radio.command

    def swap(argv, *, whole):
        answer = command(argv, whole=whole)
        if radio.writes:
            radio.index += 1
        return answer

    radio.command = swap
    radio.run(deep.DeepScan(None), listener, listener.stop.set)
    assert "identity changed" in listener.check["reason"]
    assert not listener.check["verified"]
    assert radio.writes == [["channel", "6"]]


def test_stop_waits_for_release_and_keeps_the_completed_check():
    scan = deep.DeepScan(None)
    listener = deep._Listener({"interface": "Listener", "type": "managed"}, [])
    scan._listeners.append(listener)
    radio = Radio()
    reading = Event()

    def wait_for_stop():
        reading.set()
        assert listener.stop.wait(5)

    listener.thread = Thread(target=radio.run, args=(scan, listener, wait_for_stop))
    listener.thread.start()
    assert reading.wait(5)
    assert scan.status()["running"]
    result = scan.stop()
    assert not listener.thread.is_alive() and radio.closed
    assert result["completed"][0]["check"]["verified"]
    assert not result["running"] and not result["requested"]


class Load:
    def __init__(self, scan, primary):
        self.scan, self.primary = scan, primary
        self.clock = self.total = 0
        primary.tree = SimpleNamespace(process=SimpleNamespace(pid=10))
        self.sample(0)
        assert primary.cpu is None

    def sample(self, seconds, interval=10):
        self.total += seconds
        self.clock += interval
        process = SimpleNamespace(pid=10, children=lambda recursive: [],
                                  cpu_times=lambda: SimpleNamespace(user=self.total, system=0))
        with patch.object(deep.psutil, "Process", return_value=process):
            self.scan._load(self.primary, self.clock)


def test_capacity_waits_for_three_low_intervals_and_release_then_stays_stopped():
    scan = deep.DeepScan(None)
    primary, spare = scan._listeners = [deep._Listener({"interface": name}, []) for name in ("main", "extra")]
    load = Load(scan, primary)
    load.sample(4)
    assert spare.stop.is_set() and not primary.stop.is_set()
    assert "40.0%" in spare.relief and scan.status()["active"] == 1
    for _ in range(3):
        load.sample(1)
    assert scan.status()["cap"] == 1
    spare.check = dict(verified=True, at=900, reason="")
    load.sample(2)
    load.sample(1)
    load.sample(1, interval=45)
    assert primary.cpu is None
    for _ in range(2):
        load.sample(1)
    assert scan.status()["cap"] == 1
    load.sample(1)
    check = scan.status()["capacity_check"]
    assert check["samples"] == 3 and check["cap"] == 3 and check["at"] > 0
    assert scan.status()["cap"] == 3 and spare.stop.is_set()
    scan.stop()
    load.sample(5)
    assert not scan.running() and not scan.status()["requested"] and primary.stop.is_set()


def test_start_failure_after_stop_cannot_cancel_the_next_job():
    scan = deep.DeepScan(None)
    old = scan._listeners = [deep._Listener({"interface": "first"}, [])]
    scan.stop()
    current = deep._Listener({"interface": "second"}, [])
    scan._listeners.append(current)
    scan._stop(old, "Delayed failure")
    assert not current.stop.is_set() and not scan.status()["reason"]
    scan.close()
    assert not scan.start("balanced", [])["ok"]
