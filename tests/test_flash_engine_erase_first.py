"""Apply erase_first within the write so esptool can validate the input before erasing. A
separate erase could leave a blank board if the write never starts. Network and esptool
calls are simulated.
"""

from __future__ import annotations

import pytest

flash_engine = pytest.importorskip("src.core.flash_engine")
from src.core import flash_core  # noqa: E402
from src.core.flash_engine import FirmwareProfile, FlashEngine  # noqa: E402


def _local_profile(tmp_path, **over) -> FirmwareProfile:
    """A profile that flashes a file of its own, the shortest way through the esptool path. The
    board is stood in for and says it is a classic ESP32."""
    p = tmp_path / "app.bin"
    p.write_bytes(b"\x00" * 16)
    kw = dict(backend="esptool", chip="esp32", local_path=str(p), erase_first=True)
    kw.update(over)
    return FirmwareProfile(**kw)


class _Custom:
    """Stands in for flash_core's profile of a local file. Notes the options of each write."""

    def __init__(self, code: int = 0):
        self.code, self.writes = code, []

    def flash_local(self, port, chip, app_path, on_line, app_offset="0x0", baud=921600,
                    support=None, flash_freq=None, extra_args=None, *, mark):
        self.writes.append(extra_args)
        return self.code


@pytest.fixture
def custom(monkeypatch):
    def install(code: int = 0) -> _Custom:
        stand_in = _Custom(code)
        monkeypatch.setattr(flash_core, "get_profile", lambda pid: stand_in)
        monkeypatch.setattr(flash_core, "read_board",
                            lambda port, on_line: flash_core.Board("esp32", 4))
        monkeypatch.setattr(flash_core, "erase", lambda port, chip, on_line: pytest.fail(
            "the engine started an erase of its own before the write"))
        return stand_in

    return install


def test_the_erase_is_part_of_the_one_write(custom, tmp_path):
    stand_in = custom()

    ok = FlashEngine().flash("COM5", _local_profile(tmp_path, erase_first=True))

    assert ok is True
    assert stand_in.writes == [["--erase-all"]], "one write, with the erase in it"


def test_a_write_that_fails_with_the_erase_in_it_is_reported_as_failed(custom, tmp_path):
    """esptool ends the call when its erase fails, so nothing is written over stale flash and
    nothing reads "Flash complete"."""
    stand_in = custom(code=2)

    ok = FlashEngine().flash("COM5", _local_profile(tmp_path, erase_first=True))

    assert ok is False and len(stand_in.writes) == 1


def test_no_erase_when_the_profile_does_not_ask_for_one(custom, tmp_path):
    stand_in = custom()

    ok = FlashEngine().flash("COM5", _local_profile(tmp_path, erase_first=False))

    assert ok is True
    assert stand_in.writes == [None], "the flag gates the erase, and nothing else adds one"
