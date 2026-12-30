"""Synchronize recording tests with the WAV writer and the receiver."""

from contextlib import contextmanager
from unittest.mock import patch

from src.core.sdr import audio, recordings

_LIVE_WAIT = recordings.SAVE_WAIT


def save_wait(*, held=False):
    """Only deliberately stalled writers should race the live command deadline."""
    return patch.object(recordings, "SAVE_WAIT", _LIVE_WAIT if held else 30)


class ReceiverClock:
    """Time as the receiver's audio tells it. It passes while a stream waits for its first block.
    After that only the blocks sent move it, so a slow computer cannot make them look old."""

    def __init__(self, source):
        self.time = source.time
        self._source = source.monotonic
        self._behind = 0.0
        self._held = None

    def monotonic(self):
        held = self._held
        return self._source() - self._behind if held is None else held

    def step(self, seconds):
        self._held = self.monotonic() + seconds

    def resume(self):
        self._behind = self._source() - self.monotonic()
        self._held = None


@contextmanager
def unbroken_audio():
    """Real blocks cannot fill the pauses of a test, because the tests count every frame. The clock
    waits for the next block instead, and the app still stamps and judges the audio itself."""
    clock = ReceiverClock(audio.time)
    opened, process = audio._Stream.__init__, audio._Stream.process

    def open_stream(stream, *args):
        clock.resume()
        opened(stream, *args)

    def receive(stream, data, *args):
        clock.step(len(data) / 2 / audio.RATE)
        process(stream, data, *args)

    with (patch.object(audio, "time", clock),
          patch.object(audio._Stream, "__init__", open_stream),
          patch.object(audio._Stream, "process", receive)):
        yield clock


def wait_for_writer(writer):
    assert writer.done.wait(30), "Recording writer still running after 30 seconds"
