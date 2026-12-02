"""Third-part OS image decisions with only fake drives and temporary files."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from src.core import os_catalog, tails
from src.core.backends import sd_backend as sd
from src.core.os_work import OSWorkService


@pytest.fixture(autouse=True)
def no_real_drive(monkeypatch):
    def refuse(*_args, **_kwargs):
        pytest.fail("a real drive path was reached")

    for name in ("detect_sd_cards", "_write_windows", "_write_windows_after_volume_locks",
                 "_write_dd", "_write_direct", "verify_write", "_verify_read_via_sudo_dd"):
        monkeypatch.setattr(sd, name, refuse)
    monkeypatch.setattr(sd.subprocess, "run", refuse)
    monkeypatch.setattr(sd.subprocess, "Popen", refuse)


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


def test_workspace_and_cli_use_the_same_clone_warning(tmp_path, monkeypatch, capsys):
    target = card()
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [dict(target)])

    def prepare(entry, folder, _line, **_kwargs):
        path = Path(folder) / "kali.iso"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"image bytes")
        resolved = os_catalog.Resolved(entry.id, "v1", "https://example.invalid/k.iso",
                                       "iso", "image_sig")
        return os_catalog.PreparedImage(entry, resolved, str(path),
                                        hashlib.sha256(b"image bytes").hexdigest(), 11, "sha256")

    monkeypatch.setattr(os_catalog, "prepare_os_image", prepare)
    work = OSWorkService(lambda _event: None, scratch_root=tmp_path)
    selection, = work.choices("owner")
    work_id = work.start("kali", selection["selection"], "owner")
    work.wait(work_id)
    workspace_question = work.status(work_id, "owner")["preview"]["erase_question"]
    assert "made from the same image" in workspace_question

    monkeypatch.setattr("builtins.input", lambda _prompt: "wrong-drive")
    assert os_catalog.run_os_flash_cli("kali", target="fake-drive", image="fake.iso") == 2
    cli_question = capsys.readouterr().out
    assert workspace_question in cli_question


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
