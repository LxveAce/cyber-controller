"""Synchronize recording tests with the WAV writer."""


def wait_for_writer(writer):
    assert writer.done.wait(30), "Recording writer still running after 30 seconds"
