"""Synchronize recording tests with the WAV writer and the receiver."""

from unittest.mock import patch

from src.core.sdr import audio, recordings

_LIVE_WAIT = recordings.SAVE_WAIT


def save_wait(*, held=False):
    """Only deliberately stalled writers should race the live command deadline."""
    return patch.object(recordings, "SAVE_WAIT", _LIVE_WAIT if held else 30)


class _JustNow(float):
    """A time that is always no age at all, so the receiver's own limit still judges it."""

    def __rsub__(self, now):
        return 0.0


def unbroken_audio():
    """A scripted receiver sends only the blocks its test feeds. The time since the last one
    measures how busy the computer is, so it must not count as a receiver that went silent."""
    process = audio._Stream.process

    def receive(stream, *args):
        process(stream, *args)
        stream.last_audio = _JustNow(stream.last_audio)

    return patch.object(audio._Stream, "process", receive)


def wait_for_writer(writer):
    assert writer.done.wait(30), "Recording writer still running after 30 seconds"
