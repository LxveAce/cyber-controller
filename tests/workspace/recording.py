"""Synchronize recording tests with the WAV writer."""

from unittest.mock import patch

from src.core.sdr import recordings

_LIVE_WAIT = recordings.SAVE_WAIT


def save_wait(*, held=False):
    """Only deliberately stalled writers should race the live command deadline."""
    return patch.object(recordings, "SAVE_WAIT", _LIVE_WAIT if held else 30)


def wait_for_writer(writer):
    assert writer.done.wait(30), "Recording writer still running after 30 seconds"
