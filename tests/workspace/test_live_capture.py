import ctypes as c
import threading
from contextlib import contextmanager
from io import BytesIO
from unittest.mock import Mock

import pytest

from src.core import live_capture as live
from src.core.toolkit.classic_file import ClassicFile
from src.ui.web.field_wiring import FieldContext
from tests.workspace.test_wire_frames import classic


class Source:
    def __init__(self, data=None):
        self.frames = list(ClassicFile(BytesIO(data or classic(42, count=5))))
        self.ready = threading.Event()
        self.closed = threading.Event()
        self.opened = []
        self.drops = 7
        self.adapter = live.Interface(b"adapter", "Test Ethernet")

    def interfaces(self):
        return [self.adapter]

    @contextmanager
    def open(self, interface, expression):
        self.opened.append((interface, expression))
        try:
            yield self
        finally:
            self.closed.set()

    def read(self):
        if self.frames:
            records, self.frames = self.frames, []
            return records, self.drops
        self.ready.set()
        return [], self.drops


def test_field_stop_rotates_only_this_run_and_can_restart(tmp_path):
    source = Source()
    service = live.Captures(tmp_path, source, size=62, count=2, preview=2)
    ctx = object.__new__(FieldContext)
    ctx._services = {"live_capture": service}
    ctx._lock = threading.RLock()
    for attempt in range(2):
        source.ready.clear()
        source.closed.clear()
        source.frames = list(ClassicFile(BytesIO(classic(42, count=5))))
        run = service.start("operator", source.adapter, "udp")
        source.ready.wait()
        report = service.status("operator")
        assert report["state"] == "running"
        assert (report["packets"], report["bytes"]) == (5, 15)
        assert (report["kernelDrops"], report["appDrops"]) == (7, 0)
        assert report["expired"] == 2 and report["hidden"] == 3
        assert service.status("other") is None
        with pytest.raises(live.Busy):
            service.start("other", source.adapter, "")
        ctx.stop_all()
        run.thread.join()
        assert source.closed.is_set()
        status = service.status("operator")
        assert status["state"] == "stopped"
        assert len(status["files"]) == 2
        records = []
        for file in status["files"]:
            data = service.file("operator", run.id, file)
            assert len(data) <= 62
            records.extend(ClassicFile(BytesIO(data)))
            with pytest.raises(live.Unavailable):
                service.file("other", run.id, file)
        assert [r.data[1] for r in records] == [2, 3, 4]
        assert len(list(tmp_path.rglob("*.pcap"))) == (attempt + 1) * 2
    ctx.close_all()
    with pytest.raises(live.Busy):
        service.start("operator", source.adapter, "")


def test_app_drop_is_distinct_from_unknown_kernel_loss(tmp_path):
    source = Source()
    source.drops = None
    source.frames = [live.ClassicRecord(1, b"x" * 100, 100, 1)]
    service = live.Captures(tmp_path, source, size=62)
    run = service.start("operator", source.adapter, "")
    source.ready.wait()
    service.close()
    assert not run.thread.is_alive()
    status = service.status("operator")
    assert status["kernelDrops"] is None and status["appDrops"] == 1
    assert not status["files"]


def test_lost_interface_keeps_complete_frames(tmp_path):
    source = Source()
    source.read = Mock(side_effect=[(source.frames, 8), live.Unavailable("Interface lost.")])
    service = live.Captures(tmp_path, source)
    run = service.start("operator", source.adapter, "")
    run.thread.join()
    status = run.status()
    assert status["state"] == "failed" and status["message"] == "Interface lost."
    file, = status["files"]
    data = service.file("operator", run.id, file)
    assert len(list(ClassicFile(BytesIO(data)))) == 5


def test_unwritable_folder_never_opens_driver(tmp_path):
    source = Source()
    path = tmp_path / "occupied"
    path.write_bytes(b"unrelated")
    service = live.Captures(path, source)
    run = service.start("operator", source.adapter, "")
    run.thread.join()
    assert run.status()["state"] == "failed" and not source.opened
    assert path.read_bytes() == b"unrelated"


def test_optional_library_and_receive_only_driver(monkeypatch):
    load = Mock(side_effect=OSError)
    monkeypatch.setattr(c, "CDLL", load)
    source = live.Pcap()
    with pytest.raises(live.Unavailable, match="Npcap"):
        source.interfaces()

    lib = Mock()
    load.side_effect = None
    load.return_value = lib
    device = live._Device(name=b"\\Device\\NPF_test", description=b"Fixture")
    monkeypatch.setattr(live.socket, "if_nameindex", lambda: [(1, device.name.decode())],
                        raising=False)

    def interfaces(head, error):
        c.cast(head, c.POINTER(c.POINTER(live._Device)))[0] = c.pointer(device)
        return 0

    header = live._Header(1, 9, 3, 5)
    data = c.create_string_buffer(b"abc")

    def receive(handle, meta, payload):
        c.cast(meta, c.POINTER(c.POINTER(live._Header)))[0] = c.pointer(header)
        c.cast(payload, c.POINTER(c.c_void_p))[0] = c.addressof(data)
        lib.pcap_next_ex.side_effect = None
        return 1

    lib.pcap_findalldevs.side_effect = interfaces
    lib.pcap_open_live.return_value = 123
    lib.pcap_setnonblock.return_value = lib.pcap_compile.return_value = 0
    lib.pcap_setfilter.return_value = 0
    lib.pcap_datalink.return_value = 1
    lib.pcap_stats.return_value = -1
    lib.pcap_next_ex.side_effect = receive
    lib.pcap_next_ex.return_value = 0
    adapter, = source.interfaces()
    assert adapter.name == device.name
    with source.open(adapter, "udp") as reader:
        assert reader.read() == ([live.ClassicRecord(1_000_009_000, b"abc", 5, 1)], None)
    assert lib.pcap_open_live.call_args.args[:3] == (device.name, 65535, 0)
    assert lib.pcap_compile.call_args.args[2] == b"udp"
    lib.pcap_freecode.assert_called_once()
    lib.pcap_close.assert_called_once_with(123)
    lib.pcap_setfilter.return_value = -1
    with pytest.raises(live.Unavailable, match="refused"), source.open(adapter, "udp"):
        pytest.fail("An invalid filter must never fall back to unfiltered capture")
    assert lib.pcap_close.call_count == 2
