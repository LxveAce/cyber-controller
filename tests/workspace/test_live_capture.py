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


@pytest.mark.parametrize("expression", [
    "host 192.168.1.5", "net 10.0.0.0/8", "tcp and port 443", "not arp",
    "(src host 2001:db8::1 or dst net 2001:db8:1::/64) and udp portrange 53-123",
    "tcp dst portrange 1000-1100 or not (icmp or icmp6)",
])
def test_numeric_capture_filters(expression):
    assert live.capture_filter(expression) == expression


@pytest.mark.parametrize("expression", [
    "host example.org", "udp port domain", "host 1.2.3", "host bad::zone%eth0",
    "net 192.0.2.3/24", "host 127.0.0.1 or host localhost", "host 0x1234",
    "net 10/8", "host 999.1.1.1", "port 080", "port 65536", "portrange 8-7",
    "port 80 and", "tcp (arp)", "ip or (udp", "()", "not " * 500 + "arp",
])
def test_no_names_invalid_numbers_or_partial_filters(expression):
    with pytest.raises(live.Unavailable):
        live.capture_filter(expression)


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
        assert service.running()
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
        assert not service.running()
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


def test_history_limit_refuses_new_run_and_preserves_older_files(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "RUN_LIMIT", 1)
    source = Source()
    service = live.Captures(tmp_path, source)
    run = service.start("operator", source.adapter, "")
    source.ready.wait()
    service.close()
    restored = live.Captures(tmp_path, Source())
    with pytest.raises(live.Busy, match="limit"):
        restored.start("operator", source.adapter, "")
    file, = run.files
    assert restored.file("operator", run.id, file) == (run.folder / file).read_bytes()
    index = run.folder / "recording.json"
    original = index.read_bytes()
    index.write_bytes(original[:-1] + b', "other": 1}')
    with pytest.raises(live.Unavailable):
        restored.subject("operator", run.id)
    index.write_bytes(original)
    (run.folder / "unrelated.txt").write_bytes(b"other")
    with pytest.raises(live.Unavailable):
        restored.remove("operator", run.id, restored.subject("operator", run.id))
    assert (run.folder / file).exists()
    assert (run.folder / "unrelated.txt").read_bytes() == b"other"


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


def test_interrupted_run_keeps_owner_and_rechecks_contents(tmp_path, monkeypatch):
    source = Source()
    service = live.Captures(tmp_path, source)
    run = service.start("operator", source.adapter, "")
    source.ready.wait()
    try:
        recovered = live.Captures(tmp_path, Source())
        entry, = recovered.history("operator")
        assert entry["recovered"] and entry["created"] == run.created
        assert not recovered.history("another")
        name, = entry["files"]
        assert recovered.file("operator", run.id, name) == (run.folder / name).read_bytes()
        monkeypatch.setattr(live, "RUN_LIMIT", 1)
        with pytest.raises(live.Busy):
            recovered.start("operator", source.adapter, "")
    finally:
        service.close()
    assert not live.Captures(tmp_path, Source()).history("operator")[0].get("recovered")


def test_legacy_unindexed_file_is_listed_without_assigning_an_owner(tmp_path):
    folder = tmp_path / ("a" * 32)
    folder.mkdir()
    name = "frames-1.pcap"
    (folder / name).write_bytes(classic(1))
    service = live.Captures(tmp_path, Source())
    entry, = service.history("operator")
    assert entry["recovered"] and entry["ownerUnknown"]
    assert entry["files"] == [name]
    with pytest.raises(live.Unavailable):
        service.file("operator", folder.name, name)


@pytest.mark.parametrize("accounts", [("operator",), ("operator", "second")])
def test_legacy_access_and_limit_follow_the_same_account_rule(tmp_path, monkeypatch, accounts):
    folder = tmp_path / ("a" * 32)
    folder.mkdir()
    name = "frames-1.pcap"
    (folder / name).write_bytes(classic(1))
    source = Source()
    service = live.Captures(tmp_path, source, accounts=lambda: accounts)
    entry, = service.history("operator")
    monkeypatch.setattr(live, "RUN_LIMIT", 1)
    if len(accounts) == 1:
        assert not entry["ownerUnknown"]
        assert service.file("operator", folder.name, name) == classic(1)
        assert not service.history("second")
        with pytest.raises(live.Busy):
            service.start("operator", source.adapter, "")
        subject = service.subject("operator", folder.name)
        with pytest.raises(live.Unavailable):
            service.remove("second", folder.name, subject)
        service.remove("operator", folder.name, subject)
        assert not folder.exists()
    else:
        assert entry["ownerUnknown"]
        for user in accounts:
            with pytest.raises(live.Unavailable, match=folder.name):
                service.file(user, folder.name, name)
            with pytest.raises(live.Unavailable, match=folder.name):
                service.subject(user, folder.name)
            with pytest.raises(live.Unavailable, match=folder.name):
                service.remove(user, folder.name, "")
    try:
        service.start("operator", source.adapter, "")
        source.ready.wait(5)
        assert source.ready.is_set()
    finally:
        service.close()


@pytest.mark.parametrize("leftover", ["recording.tmp", "frames-2.pcap"])
def test_reviewed_removal_includes_unchanged_crash_files(tmp_path, leftover):
    folder = tmp_path / ("b" * 32)
    folder.mkdir()
    entry = live.Recording(folder, live._owner("operator"), 10, {})
    (folder / "recording.json").write_bytes(entry.encode())
    (folder / "frames-1.pcap").write_bytes(classic(1))
    extra = folder / leftover
    extra.write_bytes(b"{" if leftover == "recording.tmp" else b"")
    service = live.Captures(tmp_path, Source())
    subject = service.subject("operator", folder.name)
    original = extra.read_bytes()
    extra.write_bytes(b"changed")
    with pytest.raises(live.Unavailable):
        service.remove("operator", folder.name, subject)
    assert (folder / "frames-1.pcap").is_file()
    extra.write_bytes(original)
    service.remove("operator", folder.name, subject)
    assert not folder.exists() and not service.history("operator")


def test_both_recording_indexes_are_synced_before_publication(tmp_path, monkeypatch):
    source = Source()
    service = live.Captures(tmp_path, source)
    events = []
    replace = live.Path.replace

    def publish(path, target):
        events.append((path.name, target.name))
        return replace(path, target)

    monkeypatch.setattr(live.os, "fsync", lambda fd: events.append(live.os.fstat(fd).st_size))
    monkeypatch.setattr(live.Path, "replace", publish)
    run = service.start("operator", source.adapter, "")
    try:
        assert source.ready.wait(5)
        index = run.folder / "recording.json"
        initial = index.stat().st_size
    finally:
        service.close()
    change = ("recording.tmp", "recording.json")
    assert events == [initial, change, index.stat().st_size, change]
