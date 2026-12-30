"""Image tests use fake drives and temporary files."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from webview_double import fake_webview, run_selected

from src.core import os_catalog, tails
from src.core.backends import sd_backend as sd
from src.core.os_work import OSWorkService

_DIRECT_TO_TEMP_FILE = sd._write_direct


@pytest.fixture(autouse=True)
def no_real_drive(monkeypatch):
    def refuse(*_args, **_kwargs):
        pytest.fail("a real drive path was reached")

    for name in ("detect_sd_cards", "_write_windows", "_write_windows_after_volume_locks",
                 "_write_posix", "_write_direct", "verify_write", "_verify_read_via_sudo_dd"):
        monkeypatch.setattr(sd, name, refuse)
    monkeypatch.setattr(sd, "subprocess", SimpleNamespace(run=refuse, Popen=refuse))


def _at_first_write(opened):
    """Note in *opened* that the first write to the drive is next."""
    return lambda step: step == sd.Reached.WRITING and opened.append(True)


def card(**changes):
    facts = {"device": "fake-drive", "name": "Reader", "size": 4096, "bus": "USB",
             "removable": True, "identity": "reader-serial", "medium_id": "copied-image-id",
             "disk_id": "12345678", "system": False, "boot": False, "fixed": False,
             "labels": ["bootfs"], "labels_known": True}
    return dict(facts, **changes)


@pytest.mark.parametrize("medium_id", ["", "copied-image-id"])
def test_one_erase_question_warns_for_blank_and_same_image_media(medium_id):
    question = os_catalog.build_erase_question(card(medium_id=medium_id),
                                                "Kali Live", "v1", "digest")
    assert "cannot tell" in question
    assert "blank media" in question
    assert "made from the same image" in question
    assert "Do not change the card or stick" in question
    assert "Reader" in question and "bootfs" in question


def test_workspace_and_cli_use_the_same_clone_warning(tmp_path, monkeypatch, capsys, data_root):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    target = card()
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [dict(target)])

    payload = b"image bytes"
    local = tmp_path / "local.iso"
    local.write_bytes(payload)
    resolved = os_catalog.Resolved("kali", "v1", "https://cdimage.kali.org/kali.iso", "iso",
                                   "image_sig", sha256=hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(os_catalog, "resolve", lambda *_a, **_k: resolved)
    response = os_catalog.requests.Response()
    response.status_code = 200
    response.headers["Content-Length"] = str(len(payload))
    response.raw = BytesIO(payload)
    monkeypatch.setattr(os_catalog.requests, "get", lambda *_a, **_k: response)
    work = OSWorkService(lambda _event: None, scratch_root=tmp_path)
    selection, = work.choices("owner")
    work_id = work.start("kali", selection["selection"], "owner")
    work.wait(work_id)
    workspace_question = work.status(work_id, "owner")["preview"]["erase_question"]
    assert "made from the same image" in workspace_question
    work.cancel(work_id, "owner")

    monkeypatch.setattr("builtins.input", lambda _prompt: "wrong-drive")
    assert os_catalog.run_os_flash_cli("kali", target="fake-drive", image=str(local)) == 2
    cli_question = capsys.readouterr().out
    assert workspace_question in cli_question
    assert local.read_bytes() == payload
    assert not list(cwd.iterdir())


@pytest.mark.parametrize("command", ["os", "tails"])
def test_assumed_cli_write_is_bound_to_the_selected_medium(command, tmp_path, monkeypatch):
    image = tmp_path / ("tails.img" if command == "tails" else "kali.iso")
    image.write_bytes(b"image bytes")
    first = card()
    second = card(medium_id="another-card", disk_id="87654321")
    scans = []

    def detect(_line):
        scans.append(1)
        return [dict(first if len(scans) <= 2 else second)]

    monkeypatch.setattr(sd, "detect_sd_cards", detect)
    monkeypatch.setattr(sd.platform, "system", lambda: "Windows")
    writes = []
    monkeypatch.setattr(sd, "_write_windows", lambda *_a, **_k: writes.append(True) or 0)
    monkeypatch.setattr(sd, "verify_write", lambda *_a, **_k: True)

    if command == "os":
        def prepare(entry, *_args, **_kwargs):
            resolved = os_catalog.Resolved(entry.id, "v1", "https://example.invalid/k.iso",
                                           "iso", "image_sig")
            return os_catalog.PreparedImage(entry, resolved, str(image),
                                            hashlib.sha256(image.read_bytes()).hexdigest(), 11,
                                            "sha256")

        monkeypatch.setattr(os_catalog, "prepare_os_image", prepare)
        result = os_catalog.run_os_flash_cli("kali", target="fake-drive", image=str(image),
                                             assume_yes=True)
    else:
        result = tails.run_flash_cli(target="fake-drive", image=str(image),
                                     sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
                                     assume_yes=True)
    assert result == 1
    assert writes == []
    assert len(scans) >= 3


def test_tails_cli_uses_the_shared_erase_question(tmp_path, monkeypatch, capsys):
    image = tmp_path / "tails.img"
    image.write_bytes(b"image bytes")
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [card()])
    monkeypatch.setattr("builtins.input", lambda _prompt: "wrong-drive")
    assert tails.run_flash_cli(target="fake-drive", image=str(image)) == 2
    question = capsys.readouterr().out
    assert "made from the same image" in question
    assert "Do not change the card or stick" in question


def test_close_during_confirmation_check_spends_it_before_write(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [card()])

    def prepare(entry, folder, _line, **_kwargs):
        image = Path(folder) / "kali.iso"
        image.write_bytes(b"image bytes")
        resolved = os_catalog.Resolved(entry.id, "v1", "https://example.invalid/k.iso",
                                       "iso", "image_sig")
        return os_catalog.PreparedImage(entry, resolved, str(image),
                                        hashlib.sha256(b"image bytes").hexdigest(), 11, "sha256")

    monkeypatch.setattr(os_catalog, "prepare_os_image", prepare)
    writes = []
    monkeypatch.setattr(os_catalog, "write_prepared_image",
                        lambda *_a, **_k: writes.append(True) or 0)
    work = OSWorkService(lambda _event: None, scratch_root=tmp_path)
    selection, = work.choices("owner")
    work_id = work.start("kali", selection["selection"], "owner")
    work.wait(work_id)
    preview = work.status(work_id, "owner")["preview"]
    entered, release = threading.Event(), threading.Event()

    def checking(_selected):
        entered.set()
        assert release.wait(5)
        return card()

    monkeypatch.setattr(work, "_fresh_disk", checking)
    errors = []
    thread = threading.Thread(target=lambda: _confirm(work, work_id, preview, errors))
    thread.start()
    assert entered.wait(5)
    try:
        assert work.prepare_desktop_close() == []
        status = work.status(work_id, "owner")
        assert status["phase"] == "failure" and status["terminal"] is True
        assert "nothing was written" in status["message"]
        assert work._jobs[work_id].confirmation == ""
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert errors and isinstance(errors[0], ValueError)
    assert writes == []


def _confirm(work, work_id, preview, errors):
    try:
        work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], False)
    except Exception as exc:
        errors.append(exc)


def test_window_close_asks_the_shared_hold_before_return():
    view = fake_webview()
    order = []

    class Closing:
        def __iadd__(self, handler):
            self.handler = handler
            return self

    closing = Closing()
    view.create_window = lambda *_a, **_k: SimpleNamespace(
        events=SimpleNamespace(closing=closing), destroy=lambda: None)

    class Hold:
        def request(self):
            order.append("asked")
            return SimpleNamespace(may_close=True)

        def on_safe(self, callback):
            self.safe = callback

    assert run_selected(view, 45678, "token", close_hold=Hold()) == 0
    assert closing.handler() is True
    assert order == ["asked"]


def test_unfinished_note_stays_with_its_medium_after_other_card_succeeds(tmp_path, monkeypatch):
    first = card(medium_id="card-a", disk_id="aaaa0001", labels=["bootfs"])
    second = card(medium_id="card-b", disk_id="bbbb0002", labels=["PHOTOS"])
    work = OSWorkService(lambda _event: None, scratch_root=tmp_path)
    note_a = work._note_path(first)
    note_b = work._note_path(second)
    assert note_a != note_b
    note_a.parent.mkdir(parents=True, exist_ok=True)
    note_a.write_text(json.dumps({"model": "Reader", "size": first["size"],
                                  "labels": first["labels"], "time": 1}), encoding="utf-8")
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [dict(second)])
    choice, = work.choices("owner")
    assert choice["previous_write_unfinished"] is False

    def prepare(entry, folder, _line, **_kwargs):
        image = Path(folder) / "kali.iso"
        image.write_bytes(b"image bytes")
        resolved = os_catalog.Resolved(entry.id, "v1", "https://example.invalid/k.iso",
                                       "iso", "image_sig")
        return os_catalog.PreparedImage(entry, resolved, str(image),
                                        hashlib.sha256(b"image bytes").hexdigest(), 11, "sha256")

    monkeypatch.setattr(os_catalog, "prepare_os_image", prepare)
    monkeypatch.setattr(os_catalog, "write_prepared_image",
                        lambda *_a, on_open, **_k: on_open() or 0)
    work_id = work.start("kali", choice["selection"], "owner")
    work.wait(work_id)
    preview = work.status(work_id, "owner")["preview"]
    work.confirm(work_id, "owner", preview["confirmation"], preview["erase_question"], False)
    work.wait(work_id)
    assert work.status(work_id, "owner")["phase"] == "success"
    assert note_a.exists() and not note_b.exists()

    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [dict(first)])
    choice_a, = work.choices("owner")
    assert choice_a["previous_write_unfinished"] is True
    id_a = work.start("kali", choice_a["selection"], "owner")
    work.wait(id_a)
    question = work.status(id_a, "owner")["preview"]["erase_question"]
    assert "recorded medium was Reader" in question
    assert "bootfs" in question


def test_hybrid_mbr_gpt_uses_the_confirmed_identity_and_names_a_mismatch(tmp_path,
                                                                        monkeypatch):
    header = bytearray(1024)
    header[440:444] = bytes.fromhex("efbeadde")
    header[510:512] = b"\x55\xaa"
    header[512:520] = b"EFI PART"
    header[568:584] = uuid.UUID("12345678-1234-5678-1234-567812345678").bytes_le
    assert sd._disk_id_from_header(bytes(header), "deadbeef") == "deadbeef"
    image = tmp_path / "new.iso"
    image.write_bytes(b"NEW-IMAGE")
    fake_drive = tmp_path / "hybrid-stick.bin"
    fake_drive.write_bytes(header)
    monkeypatch.setattr(sd, "_device_size", lambda fd, path: len(header))

    def listed(disk_id):
        return sd.DriveTarget.from_card({"device": str(fake_drive), "size": len(header),
                                         "disk_id": disk_id})

    opened = []
    with pytest.raises(ValueError, match="read a different identity for this drive"):
        _DIRECT_TO_TEMP_FILE(str(image), str(fake_drive), lambda _line: None,
                             target=listed("cafebabe"),
                             reached=_at_first_write(opened))
    assert opened == [] and fake_drive.read_bytes() == header

    assert _DIRECT_TO_TEMP_FILE(str(image), str(fake_drive), lambda _line: None,
                                target=listed("deadbeef"),
                                reached=_at_first_write(opened)) == 0
    assert opened == [True]
    assert fake_drive.read_bytes().startswith(b"NEW-IMAGE")


def test_nonroot_linux_offers_no_os_erase_question(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sd.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sd.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [card()])
    monkeypatch.setattr(sd, "private_cache_dir", lambda *_a: str(tmp_path))
    monkeypatch.setattr("builtins.input", lambda _prompt: pytest.fail("erase question offered"))

    work = OSWorkService(lambda _event: None, scratch_root=tmp_path)
    choice, = work.choices("owner")
    assert choice["selection"] is None
    assert "administrator rights" in choice["unavailable_reason"]

    image = tmp_path / "tails.img"
    image.write_bytes(b"image bytes")

    def prepare(entry, *_args, **_kwargs):
        resolved = os_catalog.Resolved(entry.id, "v1", "https://example.invalid/k.iso",
                                       "iso", "image_sig")
        return os_catalog.PreparedImage(entry, resolved, str(image),
                                        hashlib.sha256(image.read_bytes()).hexdigest(),
                                        11, "sha256")

    monkeypatch.setattr(os_catalog, "prepare_os_image", prepare)
    assert os_catalog.run_os_flash_cli("kali", target="fake-drive", image=str(image)) == 1
    assert tails.run_flash_cli(target="fake-drive", image=str(image)) == 1
    output = capsys.readouterr()
    assert "administrator rights" in output.err
    assert "ERASE EVERYTHING" not in output.out


def test_bound_linux_writer_refuses_nonroot_before_disk_scan(tmp_path, monkeypatch):
    image = tmp_path / "kali.iso"
    image.write_bytes(b"image bytes")
    monkeypatch.setattr(sd.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sd.os, "geteuid", lambda: 1000, raising=False)
    with pytest.raises(PermissionError, match="administrator rights"):
        sd.write_image(str(image), sd.DriveTarget.from_card(card()), lambda _line: None,
                       confirmed=True)
