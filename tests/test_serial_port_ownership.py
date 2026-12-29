"""Exercise both serial opens without a board or a physical port."""
from __future__ import annotations

import errno
import os
import sys

import pytest
import serial

from src.core.cyd_detect import _read_report
from src.core.serial_handler import SerialConnection

PORT = "PORT-OF-A-TEST"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pseudo-terminal lock")
def test_handler_excludes_a_second_open_until_disconnect(monkeypatch):
    master, slave = os.openpty()
    try:
        name = os.ttyname(slave)
        # Keep the pseudo-terminal allocated until its one-name exception is gone.
        with monkeypatch.context() as patch:
            patch.setitem(sys._cc_device_guards, "live_port", name)
            connection = SerialConnection(name, timeout=0.05)
            connection.connect()
            try:
                with pytest.raises(serial.SerialException) as refused:
                    serial.Serial(name, exclusive=True).close()
                assert refused.value.errno == errno.EAGAIN
            finally:
                connection.disconnect()
            serial.Serial(name, exclusive=True).close()
    finally:
        os.close(slave)
        os.close(master)


@pytest.mark.parametrize("open_port", [
    pytest.param(lambda: SerialConnection(PORT).connect(), id="connection"),
    pytest.param(lambda: _read_report(PORT), id="panel report"),
])
@pytest.mark.parametrize("reason", [errno.EAGAIN, errno.EBUSY, errno.ENOENT])
def test_only_a_busy_open_reports_another_program(monkeypatch, open_port, reason):
    attempts = []
    error = serial.SerialException(reason, "system detail")

    def refused(handle):
        attempts.append((handle.port, handle.exclusive))
        raise error

    monkeypatch.setattr(serial.Serial, "open", refused)
    with pytest.raises(serial.SerialException) as caught:
        open_port()

    assert attempts == [(PORT, True)]
    if reason == errno.ENOENT:
        assert caught.value is error
    else:
        assert "Another program holds the port" in str(caught.value)
