"""Synchronize recording tests with the WAV writer."""


def wait_for_writer(writer):
    # The done event precedes the receipt and gap log used by the file lists.
    writer._thread.join(timeout=30)
    assert not writer._thread.is_alive(), "Recording writer still running after 30 seconds"
