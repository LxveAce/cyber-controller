"""before_open runs after drive revalidation and before unmounting, locking or opening the
drive. A refusal or earlier cancellation must leave the drive untouched. Once marked, the
write cannot safely stop, even during readback. Closing the app must wait.

``sd_backend.write_image`` asks its ``before_open`` once the drive it was handed is checked again
and found to take the image, and before anything on the drive is unmounted, locked, opened or
started. What ``before_open`` raises ends the write with the drive untouched.

No drive is opened, listed or written. Every way of ``sd_backend`` to a drive stands in: the scan
of the drives, the writer of each system, the readback, and the start of a program. The drive's
name is the test's own word.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core.backends import sd_backend

MEDIA = "MEDIA-OF-A-TEST"
SYSTEMS = ("Windows", "Linux", "Darwin")
ASSET = {"name": "an image of the test.img.xz", "url": "https://example.invalid/an-image.img.xz"}


def a_card(**changed) -> dict:
    """A removable card of 1 GiB on USB, by the test's own name, as the scan of drives gives it."""
    return {"device": MEDIA, "name": "A card of the test", "size": 1 << 30, "bus": "USB",
            "removable": True, "identity": "IDENTITY-OF-A-TEST", "medium_id": "MEDIUM-OF-A-TEST",
            "disk_id": "DISK-OF-A-TEST", "system": False, "boot": False, "fixed": False,
            "labels": [], "labels_known": True, **changed}


class Drive:
    """Record each drive operation in done and run its hook from at before returning
    success. Process starts are recorded only.
    """

    def __init__(self, monkeypatch, tmp_path, system: str, cards: list | None = None):
        self.done: list[str] = []
        self.at: dict = {}
        self.image = tmp_path / "an image of the test.img"
        self.image.write_bytes(b"\x5a" * 4096)
        cards = [a_card()] if cards is None else cards
        monkeypatch.setattr(sd_backend, "platform", SimpleNamespace(system=lambda: system))
        monkeypatch.setattr(sd_backend, "subprocess", SimpleNamespace(
            run=self.step("a program started", None), Popen=self.step("a program started", None),
            PIPE=-1, STDOUT=-2, DEVNULL=-3))
        monkeypatch.setattr(sd_backend, "sd_cache_dir", lambda: str(tmp_path))
        monkeypatch.setattr(sd_backend, "download_image",
                            self.step("download", str(tmp_path / ASSET["name"])))
        monkeypatch.setattr(sd_backend, "decompress", self.step("decompress", str(self.image)))
        monkeypatch.setattr(sd_backend, "detect_sd_cards", self.step("detect", cards))
        monkeypatch.setattr(sd_backend, "raw_write_permission_reason", lambda: None)
        monkeypatch.setattr(sd_backend, "_write_windows", self.step("write", 0))
        monkeypatch.setattr(sd_backend, "_write_dd", self.step("write", 0))
        monkeypatch.setattr(sd_backend, "verify_write", self.step("verify", True))

    def step(self, name: str, answer):
        def stood_in(*args, **kwargs):
            self.done.append(name)
            if name in self.at:
                self.at[name]()
            return answer

        return stood_in


class StoppedOnPurpose(Exception):
    """What the test's own ``before_open`` raises."""


def stopped_on_purpose():
    raise StoppedOnPurpose


@pytest.mark.parametrize("by_identity", [False, True], ids=["by its path", "by its identity"])
@pytest.mark.parametrize("system", SYSTEMS)
def test_before_open_comes_between_the_check_of_the_drive_and_its_writer(
        monkeypatch, tmp_path, system, by_identity):
    drive = Drive(monkeypatch, tmp_path, system)

    written = sd_backend.write_image(
        str(drive.image), MEDIA, lambda line: None, confirmed=True,
        expected_target=a_card() if by_identity else None,
        before_open=lambda: drive.done.append("before_open"))

    assert written == 0
    assert drive.done == ["detect", "before_open", "write"]


@pytest.mark.parametrize("card, refused", [
    (a_card(removable=False), "non-removable"),
    (a_card(size=1024), "will not fit"),
], ids=["a drive that is not removable", "a card the image does not fit"])
@pytest.mark.parametrize("system", SYSTEMS)
def test_a_drive_the_check_refuses_is_never_asked_before_open(monkeypatch, tmp_path, system,
                                                               card, refused):
    drive = Drive(monkeypatch, tmp_path, system, cards=[card])

    with pytest.raises(ValueError, match=refused):
        sd_backend.write_image(str(drive.image), MEDIA, lambda line: None, confirmed=True,
                               before_open=lambda: drive.done.append("before_open"))

    assert drive.done == ["detect"]


@pytest.mark.parametrize("by_identity", [False, True], ids=["by its path", "by its identity"])
@pytest.mark.parametrize("system", SYSTEMS)
def test_what_before_open_raises_ends_the_write_before_the_drive_is_touched(
        monkeypatch, tmp_path, system, by_identity):
    drive = Drive(monkeypatch, tmp_path, system)

    with pytest.raises(StoppedOnPurpose):
        sd_backend.write_image(str(drive.image), MEDIA, lambda line: None, confirmed=True,
                               expected_target=a_card() if by_identity else None,
                               before_open=stopped_on_purpose)

    assert drive.done == ["detect"]


def test_flash_sd_hands_before_open_on_to_the_write_only_when_it_is_given(monkeypatch,
                                                                            tmp_path):
    Drive(monkeypatch, tmp_path, "Linux")
    handed = []
    monkeypatch.setattr(sd_backend, "write_image",
                        lambda image, device, on_line, on_progress=None, **how:
                        handed.append(how) or 0)

    def mark():
        pass

    sd_backend.flash_sd("pwnagotchi", ASSET, MEDIA, lambda line: None, confirmed=True,
                        before_open=mark)
    sd_backend.flash_sd("pwnagotchi", ASSET, MEDIA, lambda line: None, confirmed=True)

    assert handed == [{"confirmed": True, "before_open": mark}, {"confirmed": True}]


def test_what_before_open_raises_passes_up_out_of_flash_sd_with_nothing_written(monkeypatch,
                                                                                tmp_path):
    drive, lines = Drive(monkeypatch, tmp_path, "Linux"), []

    with pytest.raises(StoppedOnPurpose):
        sd_backend.flash_sd("pwnagotchi", ASSET, MEDIA, lines.append, confirmed=True,
                            before_open=stopped_on_purpose)

    assert drive.done == ["download", "decompress", "detect"]
    assert not [line for line in lines if "write FAILED" in line]
