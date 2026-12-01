"""A download that trickles in ends, and one that is slow but steady does not.

``downloads._arrive``, through ``flash_core.download_to``. GitHub is stood in for
(``tests/github_stand_in.py``) and nothing is fetched. The clock is handed in: each read of the
body is one step of it, and no test waits for anything.
"""
from __future__ import annotations

import os
import shutil
import time
import types
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core
from src.core.downloads import MIB, Refused
from tests.github_stand_in import Answer, serve

FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


class Clock:
    """A clock that is at *now* and moves only when told to. It does not begin at zero: the
    app's clock is the system's, which has run for a while."""

    def __init__(self):
        self.now = 5000.5

    def monotonic(self) -> float:
        return self.now


class Paced(Answer):
    """An answer that gives *sizes* bytes at a read, one after the other, and moves the clock
    *step* seconds at each read. The last size goes on to the end of the body."""

    def __init__(self, body: bytes, clock: Clock, step: float, sizes, **how):
        super().__init__(body, **how)
        self.clock, self.step, self.sizes, self.reads = clock, step, list(sizes), 0

    def read(self, most: int = -1) -> bytes:
        self.clock.now += self.step
        self.piece = self.sizes[min(self.reads, len(self.sizes) - 1)]
        self.reads += 1
        return super().read(most)


def arrive(monkeypatch, body: bytes, step: float, sizes, **how):
    clock = Clock()
    answer = Paced(body, clock, step, sizes, **how)
    monkeypatch.setattr(downloads, "time", types.SimpleNamespace(
        monotonic=clock.monotonic, time=time.time, strftime=time.strftime))
    serve(monkeypatch, {FILE: answer})
    return answer


def download() -> str:
    return flash_core.download_to(FILE, flash_core.cache_dir(), "fw.bin", lambda _line: None)


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


STOPPED = ("fw.bin stopped coming: less than 16 KB arrived in the last minute. Nothing was kept. "
           "Try again, or get the file another way.")


@pytest.mark.parametrize("declares", [True, False])
def test_a_download_that_trickles_in_ends_after_its_minute(monkeypatch, declares):
    body = bytes(MIB)
    answer = arrive(monkeypatch, body, 1.0, [100], **({} if declares else {"declares": None}))

    with pytest.raises(Refused) as refused:
        download()

    assert str(refused.value) == STOPPED
    assert answer.reads == 60, "it ended with the first piece that is a minute after the start"
    assert answer.closed
    assert in_the_store() == []


def test_a_download_that_was_fast_and_then_stops_ends_one_minute_after_the_fast_part(
        monkeypatch):
    body = bytes(MIB)
    answer = arrive(monkeypatch, body, 1.0, [200_000] + [100] * 100)

    with pytest.raises(Refused, match="stopped coming"):
        download()

    assert answer.reads == 61, "the 200,000 bytes of the first second count for 60 seconds only"
    assert in_the_store() == []


@pytest.mark.parametrize("piece, ends", [(4096, False), (4095, True)])
def test_a_download_of_16_kb_in_each_minute_goes_on_and_one_byte_less_a_piece_ends(
        monkeypatch, piece, ends):
    body = bytes(piece * 20)
    arrive(monkeypatch, body, 15.0, [piece])

    if ends:
        with pytest.raises(Refused, match="stopped coming"):
            download()
        assert in_the_store() == []
    else:
        assert Path(download()).read_bytes() == body


def test_a_download_whose_last_piece_comes_after_a_slow_minute_is_kept(monkeypatch):
    body = bytes(6000)
    arrive(monkeypatch, body, 1.0, [100])

    assert Path(download()).read_bytes() == body


def test_a_download_that_is_slow_for_less_than_a_minute_goes_on(monkeypatch):
    body = bytes(5900)
    arrive(monkeypatch, body, 1.0, [100])

    assert Path(download()).read_bytes() == body
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
