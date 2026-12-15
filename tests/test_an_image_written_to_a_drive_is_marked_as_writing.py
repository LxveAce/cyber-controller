"""before_open runs after drive revalidation and before unmounting, locking or opening the
drive. A refusal or earlier cancellation must leave the drive untouched. Once marked, the
write cannot safely stop, even during readback. Closing the app must wait.

Drive discovery, writers, readback and process starts are fakes. No real drive is listed,
opened or written.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import tool_process
from src.core.backends import sd_backend
from src.core.flash_engine import FlashEngine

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


def write_an_image(engine: FlashEngine, said: list[str], device: str = MEDIA) -> bool:
    """The engine writes the test's image to *device*, and *said* takes each line."""
    return engine.flash_sd_image("pwnagotchi", ASSET, device,
                                 lambda pct, line: said.append(line), confirmed=True)


def the_close_sees(writing: bool) -> tuple:
    return ({"port": MEDIA, "kind": "sd-image", "writing": writing, "over": False},)


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_drive_being_written_is_writing_to_the_close_and_a_cancel_cannot_cut_it(
        monkeypatch, tmp_path, system):
    drive, engine, seen = Drive(monkeypatch, tmp_path, system), FlashEngine(), {}

    def while_it_writes():
        seen["close"] = engine.close_work()
        seen["cancel"] = engine.cancel(MEDIA)
        seen["meant"] = engine.cancel(MEDIA, meant=True)
        engine.cancel_all()
        seen["stop asked"] = tool_process.stop_asked()

    drive.at["write"] = while_it_writes
    drive.at["verify"] = lambda: seen.update(readback=engine.close_work())

    assert write_an_image(engine, []) is True
    assert seen == {"close": the_close_sees(True), "cancel": "cannot stop",
                    "meant": "cannot stop", "stop asked": False,
                    "readback": the_close_sees(True)}
    assert drive.done == ["download", "decompress", "detect", "write", "verify"]


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_stop_asked_before_the_write_writes_nothing(monkeypatch, tmp_path, system):
    drive, engine, seen, said = Drive(monkeypatch, tmp_path, system), FlashEngine(), {}, []
    drive.at["download"] = lambda: seen.update(close=engine.close_work(),
                                               cancel=engine.cancel(MEDIA))

    assert write_an_image(engine, said) is False
    assert seen == {"close": the_close_sees(False), "cancel": "asked"}
    assert drive.done == ["download", "decompress", "detect"]
    assert said[-1] == "Cancelled. Nothing was written."
    assert not [line for line in said if "flash failed" in line or "write FAILED" in line]


def test_the_mark_comes_after_the_drive_is_checked_again(monkeypatch, tmp_path):
    """No card is found when the drive is checked again: nothing was marked, nothing written."""
    drive, engine, seen = Drive(monkeypatch, tmp_path, "Linux", cards=[]), FlashEngine(), {}
    drive.at["detect"] = lambda: seen.update(close=engine.close_work())

    assert write_an_image(engine, []) is False
    assert seen == {"close": the_close_sees(False)}
    assert drive.done == ["download", "decompress", "detect"]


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
