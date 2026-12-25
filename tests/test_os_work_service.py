"""Workspace imaging tests replace every detector, downloader, raw writer, and read-back."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import pytest

from src.core import os_catalog as catalog
from src.core.backends import sd_backend as sd
from src.core.os_work import OSWorkService


@pytest.fixture
def service(tmp_path, monkeypatch):
    disk = {"device": "fake-disk", "name": "External SSD", "size": 4096, "bus": "USB",
            "removable": True, "identity": "disk-identity", "system": False, "boot": False,
            "fixed": True, "labels": ["DATA", "BACKUP"], "labels_known": True}
    disks = [disk]
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    resolved = catalog.Resolved("arch", "v1", "https://example.invalid/arch.iso", "iso",
                                "image_sig", source="pinned")
    prepared = catalog.PreparedImage(catalog.get_image("arch"), resolved, str(image), digest,
                                     image.stat().st_size, "unverified")
    events = []
    writes = []
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: list(disks))
    def fake_prepare(_entry, dest_dir, _line, **kwargs):
        copied = Path(dest_dir) / image.name
        copied.write_bytes(image.read_bytes())
        prepared.image_path = str(copied)
        for phase in ("fetch", "check"):
            kwargs["on_phase"](phase)
        return prepared

    monkeypatch.setattr(catalog, "prepare_os_image", fake_prepare)
    monkeypatch.setattr(catalog, "write_prepared_image",
                        lambda *_a, **_k: writes.append(_a) or 0)
    work = OSWorkService(events.append, scratch_root=tmp_path)
    yield work, disk, disks, prepared, writes, events
    work.begin_close()
    work.wait()


def _ready(service):
    work, *_ = service
    choice, = work.choices("owner")
    work_id = work.start("arch", choice["selection"], "owner")
    work.wait(work_id)
    assert work.status(work_id, "owner")["phase"] == "ready"
    return work_id


def test_exact_preview_and_explicit_unverified_acknowledgement(service):
    work, disk, _disks, prepared, writes, events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    assert preview["os"] == "Arch Linux"
    assert preview["version"] == "v1" and preview["source"] == "pinned"
    assert preview["image"] == "arch.iso" and preview["size"] == prepared.size
    assert preview["verification"] == "unverified" and preview["digest"] == prepared.digest
    assert preview["disk"]["fixed"] is True
    assert preview["disk"]["labels"] == ["DATA", "BACKUP"]
    assert "ERASE" in preview["erase_question"]
    assert all(word in preview["erase_question"]
               for word in ("External SSD", "4096", "DATA", "BACKUP"))

    with pytest.raises(ValueError, match="acknowledge"):
        work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], False)
    with pytest.raises(ValueError, match="confirmation"):
        work.confirm(work_id, "owner", "old-token", preview["erase_question"], True)
    with pytest.raises(ValueError, match="confirmation"):
        work.confirm(work_id, "owner", preview["confirmation"], "old-question", True)
    assert writes == []
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    work.wait(work_id)
    assert work.status(work_id, "owner")["phase"] == "success"
    assert len(writes) == 1 and writes[0][1] == disk["device"]
    assert sum(event["terminal"] for event in events if event["work_id"] == work_id) == 1


def test_unknown_removability_is_named_in_the_erase_question(service):
    work, disk, disks, *_ = service
    disks[0] = dict(disk, fixed=None)
    choice, = work.choices("owner")
    work_id = work.start("arch", choice["selection"], "owner")
    work.wait(work_id)
    preview = work.status(work_id, "owner")["preview"]
    assert preview["disk"]["fixed"] is None
    assert "removability is not known" in preview["erase_question"]


def test_swapped_disk_and_changed_image_refuse_before_raw_write(service):
    work, disk, disks, prepared, writes, _events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    disks[0] = dict(disk, identity="replacement")
    with pytest.raises(ValueError, match="identity"):
        work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    assert writes == []
    assert work.status(work_id, "owner")["phase"] == "failure"
    disks[0] = disk
    next_id = _ready(service)
    next_preview = work.status(next_id, "owner")["preview"]
    with open(prepared.image_path, "r+b") as fh:
        fh.write(b"x")
    with pytest.raises(ValueError, match="image changed"):
        work.confirm(next_id, "owner", next_preview["confirmation"],
                     next_preview["erase_question"], True)
    assert writes == []
    assert work.status(next_id, "owner")["phase"] == "failure"


def test_swapped_card_with_same_reader_and_labels_refuses_confirmation(service):
    work, disk, disks, _prepared, writes, _events = service
    disk["medium_id"] = "volume-a"
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    disks[0] = dict(disk, medium_id="volume-b")
    with pytest.raises(ValueError, match="medium"):
        work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    assert writes == []
    assert work.status(work_id, "owner")["phase"] == "failure"
    with pytest.raises(ValueError, match="ready"):
        work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)


def test_blank_same_size_media_have_an_explicit_swap_warning(service):
    work, disk, _disks, *_ = service
    disk["medium_id"] = ""
    work_id = _ready(service)
    question = work.status(work_id, "owner")["preview"]["erase_question"]
    assert "cannot tell two blank" in question
    assert "Do not change" in question


def test_refusal_before_raw_open_says_nothing_was_written(service, monkeypatch):
    work, _disk, _disks, _prepared, _writes, _events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    monkeypatch.setattr(catalog, "write_prepared_image",
                        lambda *_a, **_k: (_ for _ in ()).throw(ValueError("drive changed")))
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    work.wait(work_id)
    status = work.status(work_id, "owner")
    assert status["phase"] == "failure"
    assert status["may_be_incomplete"] is False
    assert "nothing was written" in status["message"]
    assert "drive is incomplete" not in status["message"]


def test_failed_write_after_raw_open_says_drive_must_be_written_again(service, monkeypatch):
    work, _disk, _disks, _prepared, _writes, _events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]

    def failed_after_open(*_args, on_open, **_kwargs):
        on_open()
        return 1

    monkeypatch.setattr(catalog, "write_prepared_image", failed_after_open)
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    work.wait(work_id)
    status = work.status(work_id, "owner")
    assert status["may_be_incomplete"] is True
    assert "drive is incomplete and must be written again" in status["message"]


def test_cancel_ready_image_releases_drive_and_private_folder(service):
    work, _disk, _disks, _prepared, writes, _events = service
    work_id = _ready(service)
    folder = Path(work._jobs[work_id].folder)
    assert folder.is_dir()
    work.cancel(work_id, "owner")
    assert work.status(work_id, "owner")["phase"] == "failure"
    assert not folder.exists()
    assert writes == []
    choice, = work.choices("owner")
    next_id = work.start("kali", choice["selection"], "owner")
    work.wait(next_id)
    assert work.status(next_id, "owner")["phase"] == "ready"


def test_ready_image_expires_on_the_next_request(service, tmp_path):
    _work, _disk, _disks, _prepared, writes, events = service
    now = [100.0]
    work = OSWorkService(events.append, scratch_root=tmp_path, clock=lambda: now[0])
    work_id = _ready((work,))
    folder = Path(work._jobs[work_id].folder)
    now[0] += 901
    assert work.status(work_id, "owner")["phase"] == "failure"
    assert not folder.exists()
    assert writes == []


def test_confirmation_scans_and_hashes_outside_the_service_lock(service, monkeypatch):
    from src.core import os_work

    work, _disk, _disks, _prepared, writes, _events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    original_scan = work._fresh_disk
    original_hash = hashlib.sha256

    def checked_scan(selected):
        assert not work._lock._is_owned()
        return original_scan(selected)

    class CheckedHash:
        def __init__(self):
            self.digest = original_hash()

        def update(self, data):
            assert not work._lock._is_owned()
            self.digest.update(data)

        def hexdigest(self):
            return self.digest.hexdigest()

    monkeypatch.setattr(work, "_fresh_disk", checked_scan)
    monkeypatch.setattr(os_work.hashlib, "sha256", CheckedHash)
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    work.wait(work_id)
    assert len(writes) == 1


def test_active_write_keeps_recovery_note_and_bounded_close_wait(service, tmp_path, monkeypatch):
    work, disk, _disks, _prepared, _writes, events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    opened, release = threading.Event(), threading.Event()

    def blocked_write(*_args, on_open, **_kwargs):
        on_open()
        opened.set()
        release.wait()
        return 0

    monkeypatch.setattr(catalog, "write_prepared_image", blocked_write)
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    try:
        assert opened.wait(10)
        notes = list((tmp_path / "os-writes").glob("*.json"))
        assert len(notes) == 1
        assert disk["name"] in notes[0].read_text(encoding="utf-8")
        work.begin_close()
        assert any(event["phase"] == "waiting" for event in events)
        with pytest.raises(TimeoutError, match="still writing"):
            work.wait_for_close(0)
    finally:
        release.set()
        work.wait()
    assert not notes[0].exists()


def test_close_does_not_wait_for_a_blocked_image_download(service, monkeypatch):
    work, _disk, _disks, _prepared, _writes, events = service
    entered, release = threading.Event(), threading.Event()

    def blocked_prepare(*_args, **_kwargs):
        entered.set()
        release.wait()
        raise ValueError("download cancelled")

    monkeypatch.setattr(catalog, "prepare_os_image", blocked_prepare)
    choice, = work.choices("owner")
    work_id = work.start("arch", choice["selection"], "owner")
    try:
        assert entered.wait(10)
        work.begin_close()
        work.wait_for_close(0)
        assert any(event["phase"] == "failure" for event in events)
    finally:
        release.set()
        work.wait(work_id)


def test_previous_unfinished_write_is_named_before_another_confirmation(service):
    work, disk, _disks, _prepared, _writes, _events = service
    note = work._note_path(disk)
    note.parent.mkdir(parents=True)
    note.write_text('{"model":"External SSD","size":4096}', encoding="utf-8")
    choice, = work.choices("owner")
    assert choice["previous_write_unfinished"] is True
    work_id = work.start("arch", choice["selection"], "owner")
    work.wait(work_id)
    question = work.status(work_id, "owner")["preview"]["erase_question"]
    assert "was not seen to end" in question
    assert "must be written again" in question


@pytest.mark.parametrize("size", [0, 256 * (1 << 30)])
def test_unknown_or_overfull_capacity_refuses_before_preparation(service, size):
    work, disk, disks, _prepared, writes, _events = service
    disks[0] = dict(disk, size=size)
    assert work.choices("owner") == []
    assert writes == []


@pytest.mark.parametrize(("field", "value"), [
    ("identity", ""), ("bus", "SATA"), ("system", True), ("boot", True),
    ("labels_known", False),
])
def test_unidentifiable_or_unsafe_disk_is_not_offered(service, field, value):
    work, disk, disks, _prepared, writes, _events = service
    disks[0] = dict(disk, **{field: value})
    assert work.choices("owner") == []
    assert writes == []


def test_sector_padding_must_fit_before_confirmation(service):
    work, disk, disks, _prepared, writes, _events = service
    disks[0] = dict(disk, size=511)
    choice, = work.choices("owner")
    work_id = work.start("arch", choice["selection"], "owner")
    work.wait(work_id)
    assert work.status(work_id, "owner")["phase"] == "failure"
    assert writes == []


def test_empty_image_refuses_before_confirmation(service):
    work, _disk, _disks, prepared, writes, _events = service
    prepared.size = 0
    choice, = work.choices("owner")
    work_id = work.start("arch", choice["selection"], "owner")
    work.wait(work_id)
    assert work.status(work_id, "owner")["phase"] == "failure"
    assert writes == []


def test_duplicate_disk_identity_is_not_offered(service):
    work, disk, disks, _prepared, writes, _events = service
    disks.append(dict(disk, device="another-path"))
    assert work.choices("owner") == []
    assert writes == []


def test_second_write_refused_and_close_waits_for_active_writer(service, monkeypatch):
    work, _disk, _disks, _prepared, writes, events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    entered = threading.Event()
    release = threading.Event()

    def blocked_writer(*args, **kwargs):
        entered.set()
        release.wait()
        writes.append(args)
        return 0

    monkeypatch.setattr(catalog, "write_prepared_image", blocked_writer)
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    closer = None
    try:
        entered.wait()
        choice, = work.choices("owner")
        with pytest.raises(ValueError, match="busy"):
            work.start("arch", choice["selection"], "owner")
        work.begin_close()
        assert any(event["phase"] == "waiting" for event in events)
        at_join = threading.Event()
        joined = threading.Event()
        active = work._jobs[work_id].thread
        real_join = active.join

        def observed_join():
            at_join.set()
            real_join()

        active.join = observed_join
        closer = threading.Thread(target=lambda: (work.wait(), joined.set()))
        closer.start()
        at_join.wait()
        assert not joined.is_set()
    finally:
        release.set()
        if closer is not None:
            closer.join()
    assert len(writes) == 1
    assert sum(event["terminal"] for event in events if event["work_id"] == work_id) == 1


def test_same_image_name_is_private_to_each_work(service, monkeypatch):
    work, disk, disks, prepared, writes, _events = service
    disks.append(dict(disk, device="second-disk", identity="second-identity"))
    paths = []

    def fake_prepare(_entry, dest_dir, _line, **kwargs):
        path = Path(dest_dir) / "same.iso"
        path.write_bytes(b"image bytes")
        paths.append(path)
        kwargs["on_phase"]("fetch")
        kwargs["on_phase"]("check")
        return catalog.PreparedImage(prepared.entry, prepared.resolved, str(path),
                                     prepared.digest, prepared.size, prepared.verification)

    monkeypatch.setattr(catalog, "prepare_os_image", fake_prepare)
    choices = work.choices("owner")
    ids = [work.start("arch", choice["selection"], "owner") for choice in choices]
    for work_id in ids:
        work.wait(work_id)
        assert work.status(work_id, "owner")["phase"] == "ready"
    assert len(paths) == 2 and paths[0] != paths[1]
    assert all(path.read_bytes() == b"image bytes" for path in paths)
    assert writes == []


def test_disconnected_event_listener_does_not_abort_preparation(service, monkeypatch):
    work, _disk, _disks, _prepared, writes, _events = service

    def lost_listener(_event):
        raise RuntimeError("client disconnected")

    monkeypatch.setattr(work, "_on_event", lost_listener)
    work_id = _ready(service)
    assert work.status(work_id, "owner")["phase"] == "ready"
    assert writes == []


def test_closing_refuses_new_choices_and_confirms_nothing(service):
    work, _disk, _disks, _prepared, writes, _events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    work.begin_close()
    with pytest.raises(ValueError, match="closing"):
        work.choices("owner")
    with pytest.raises(ValueError, match="closing"):
        work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], True)
    assert writes == []


def test_close_probe_stops_checking_before_a_write_and_keeps_service_open(service, monkeypatch):
    work, disk, _disks, _prepared, writes, _events = service
    work_id = _ready(service)
    preview = work.status(work_id, "owner")["preview"]
    checking, release = threading.Event(), threading.Event()
    real_fresh = work._fresh_disk

    def held_fresh(selected):
        checking.set()
        release.wait()
        return real_fresh(selected)

    monkeypatch.setattr(work, "_fresh_disk", held_fresh)
    errors = []
    thread = threading.Thread(target=lambda: _confirm_and_record(
        work, work_id, preview, errors))
    thread.start()
    try:
        assert checking.wait(5)
        stopped = work.stop_checking_for_close()
        assert stopped == [disk["name"]]
        assert work._jobs[work_id].confirmation == ""
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert len(errors) == 1 and "closing" in str(errors[0])
    assert writes == []
    assert work.status(work_id, "owner")["phase"] == "failure"
    assert work.choices("owner")


def _confirm_and_record(work, work_id, preview, errors):
    try:
        work.confirm(work_id, "owner", preview["confirmation"],
                     preview["erase_question"], True)
    except ValueError as exc:
        errors.append(exc)


def test_without_a_scratch_root_images_are_fetched_into_the_private_folder(
        tmp_path, monkeypatch):
    disk = {"device": "fake-disk", "name": "Stick", "size": 4096, "bus": "USB",
            "removable": True, "identity": "disk-identity", "system": False, "boot": False,
            "fixed": False, "labels": ["DATA"], "labels_known": True}
    private = tmp_path / "private"
    private.mkdir()
    asked, fetched_into = [], []
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [disk])
    monkeypatch.setattr(sd, "private_cache_dir",
                        lambda name, *_a: asked.append(name) or str(private))

    def prepare(_entry, dest_dir, _line, **_kwargs):
        fetched_into.append(Path(dest_dir))
        raise ValueError("stop here")

    monkeypatch.setattr(catalog, "prepare_os_image", prepare)
    work = OSWorkService(lambda _event: None)
    choice, = work.choices("owner")
    work.wait(work.start("arch", choice["selection"], "owner"))
    work.begin_close()
    work.wait()

    assert asked == ["os_work"]
    assert fetched_into and fetched_into[0].parent == private
