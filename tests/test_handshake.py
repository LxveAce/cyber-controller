from __future__ import annotations

from src.core.handshake import (
    probe_device,
)
from src.models.device import Device


class _FakeConn:
    """Replies arrive synchronously during the write."""

    def __init__(self, reply_lines=(), connected: bool = True) -> None:
        self.is_connected = connected
        self.writes: list[str] = []
        self._cbs: list = []
        self._reply = list(reply_lines)

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def remove_line_callback(self, cb) -> None:
        try:
            self._cbs.remove(cb)
        except ValueError:
            pass

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)
        for ln in self._reply:
            for cb in list(self._cbs):
                cb(ln)


def _run(put):
    """An admission wrapper that lets every write through."""
    return put()


LXVEOS_REPLY = ["LXVEOS/1 status board=cyd fw=0.1.0 arm=safe caps=0x3", "lxveos> "]


def test_match_firmware_regex_recognizes_lxveos():
    from src.core.device_detect import match_firmware
    assert match_firmware("LXVEOS/1 status board=cyd fw=0.1.0")[0] == "lxveos"
    assert match_firmware("LxveOS v0.2.0")[0] == "lxveos"
    assert match_firmware("ESP32 Marauder v1.12.3")[0] == "marauder"


def test_a_provisional_firmware_is_replaced_by_the_one_the_board_proves():
    # A default or a firmware remembered from a previous connection can be wrong. The board's
    # LXVEOS/1 reply takes precedence.
    from src.core.device_detect import match_firmware
    dev = Device(port="C_LX", firmware="marauder")
    probe_device(_FakeConn(LXVEOS_REPLY), dev, admitted=_run)
    assert match_firmware(dev.fw_banner)[0] == "lxveos"
