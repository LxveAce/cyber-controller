import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.core.recon.model import Address, Host, Scan

ID = "20261111-123456-abcd"


def test_store_round_trip_and_summary(tmp_path):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path / "scans")
    scan = Scan(id=ID, state="done", hosts=[Host(addresses=[Address("192.0.2.1", "ipv4")])])
    folder = store.create(scan)
    assert folder == tmp_path / "scans" / ID
    assert "hosts" not in json.loads((folder / "scan.json").read_text())
    assert isinstance(json.loads((folder / "hosts.json").read_text()), list)
    assert store.load(ID) == scan
    scan.label = "Updated"
    store.save(scan, "first\né\n")
    assert store.load(ID) == scan
    assert store.list()[0].label == "Updated"
    assert store.list()[0].hosts == []
    assert store.raw_xml_path(ID) is None
    assert not list(folder.glob("*.tmp"))
    store.delete(ID)
    assert store.list() == []


def test_output_offsets_are_bytes(tmp_path):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    scan = Scan(id=ID)
    store.create(scan)
    assert store.read_output(ID) == ("", 0)
    store.save(scan, "é\n")
    assert store.read_output(ID) == ("é\n", 3)
    store.save(scan, "é\nnext\n")
    assert store.read_output(ID, 3) == ("next\n", 8)
    assert store.read_output(ID, 8) == ("", 8)
    with pytest.raises(ValueError):
        store.read_output(ID, -1)


def test_list_skips_broken_folders_and_sorts(tmp_path):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    store.create(Scan(id=ID, state="done"))
    newer = "20261112-000000-ffff"
    store.create(Scan(id=newer, state="done"))
    for name in ("junk", "20261113-000000-abcd", "20261114-000000-abcd.tmp"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "scan.json").write_text("junk")
    assert [scan.id for scan in store.list()] == [newer, ID]
    (tmp_path / newer / "hosts.json").write_text("broken")
    assert len(store.list()) == 2
    with pytest.raises(ValueError):
        store.load(newer)


def test_running_only_live_when_marked(tmp_path):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    store.create(Scan(id=ID))
    assert store.load(ID).state == store.list()[0].state == "interrupted"
    store.mark_live({ID})
    assert store.load(ID).state == store.list()[0].state == "running"
    store.mark_live(set())
    assert store.load(ID).state == "interrupted"
    assert json.loads((tmp_path / ID / "scan.json").read_text())["state"] == "running"


@pytest.mark.parametrize("bad_id", ["..", "../scan", "x/y", "x\\y", "C:abc", ID + "\n"])
def test_invalid_id_never_creates_paths(tmp_path, bad_id):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path / "absent")
    for action in (
        lambda: store.create(Scan(id=bad_id)), lambda: store.save(Scan(id=bad_id)),
        lambda: store.load(bad_id), lambda: store.read_output(bad_id),
        lambda: store.raw_xml_path(bad_id), lambda: store.delete(bad_id),
    ):
        with pytest.raises(ValueError):
            action()
    assert not (tmp_path / "absent").exists()


def test_create_does_not_replace_and_atomic_save_preserves_old_file(tmp_path, monkeypatch):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    scan = Scan(id=ID, label="old")
    store.create(scan)
    with pytest.raises(FileExistsError):
        store.create(Scan(id=ID, label="replacement"))
    original = Path.replace

    def fail_metadata(self, target):
        if Path(target).name == "scan.json":
            raise OSError("simulated interruption")
        return original(self, target)

    monkeypatch.setattr(Path, "replace", fail_metadata)
    scan.label = "new"
    with pytest.raises(OSError, match="interruption"):
        store.save(scan)
    assert store.load(ID).label == "old"
    assert not list((tmp_path / ID).glob("*.tmp"))


def test_import_keeps_exact_raw_bytes(tmp_path):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    data = b'<?xml version="1.0"?>\r\n<nmaprun><host/></nmaprun>'
    scan = store.import_xml(data, "example.xml", datetime(2026, 11, 11, tzinfo=timezone.utc))
    assert scan.id.startswith("20261111-000000-")
    assert scan.label == "example.xml" and scan.engine == "import"
    assert store.raw_xml_path(scan.id).read_bytes() == data
    assert store.load(scan.id) == scan


def test_folder_path_escape_refused(tmp_path, monkeypatch):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path / "scans")
    real_resolve = Path.resolve
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")

    def resolved_escape(self, *args, **kwargs):
        return outside if self.name == ID else real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolved_escape)
    with pytest.raises(ValueError):
        store.delete(ID)
    assert (outside / "keep.txt").read_text() == "keep"


@pytest.mark.parametrize("loop_at", ["folder", "metadata"])
def test_path_resolution_loop_does_not_hide_good_history(tmp_path, monkeypatch, loop_at):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    store.create(Scan(id=ID, state="done"))
    bad_id = "20261112-000000-aaaa"
    (tmp_path / bad_id).mkdir()
    real_resolve = Path.resolve

    def cyclic(self, *args, **kwargs):
        if (loop_at == "folder" and self.name == bad_id) or (
            loop_at == "metadata" and self.parent.name == bad_id and self.name == "scan.json"
        ):
            raise RuntimeError("Symlink loop")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", cyclic)
    assert [scan.id for scan in store.list()] == [ID]
    with pytest.raises(ValueError, match="resolved"):
        store.load(bad_id)


@pytest.mark.parametrize("depth", [66, 5000])
def test_json_parser_depth_failure_becomes_invalid_saved_data(tmp_path, depth):
    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    store.create(Scan(id=ID))
    nested = '[' * depth + '"leaf"' + ']' * depth
    (tmp_path / ID / "hosts.json").write_text('[{"scripts":[{"data":' + nested + '}]}]')
    with pytest.raises(ValueError, match="nested"):
        store.load(ID)
