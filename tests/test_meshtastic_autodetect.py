from __future__ import annotations

from src.core.device_detect import match_firmware
from src.core.handshake import probe_device
from src.models.device import Device
from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer


def _run(put):
    """An admission wrapper that lets every write through."""
    return put()


def _from_radio_my_info(num=0x043AE298):
    return StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, num)))


class _StreamConn:
    """The fake connection supports both line and byte callbacks."""

    def __init__(self, reply_frame=None, text_reply=()):
        self.is_connected = True
        self.raw = False
        self.writes: list[str] = []
        self._line_cbs: list = []
        self._byte_cbs: list = []
        self._reply_frame = reply_frame
        self._text_reply = list(text_reply)

    def on_line(self, cb):
        self._line_cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._line_cbs:
            self._line_cbs.remove(cb)

    def write(self, cmd):
        self.writes.append(cmd)
        for ln in self._text_reply:
            for cb in list(self._line_cbs):
                cb(ln)

    def on_bytes(self, cb):
        self._byte_cbs.append(cb)

    def remove_byte_callback(self, cb):
        if cb in self._byte_cbs:
            self._byte_cbs.remove(cb)

    def write_bytes(self, data):
        if self._reply_frame is not None:
            for cb in list(self._byte_cbs):
                cb(self._reply_frame)


def test_match_firmware_real_heltec_boot_line():
    name, _ = match_firmware("S:B:43,2.7.15.567b8ea,heltec-v3,meshtastic/firmware")
    assert name == "meshtastic"


def test_match_firmware_versioned_banner():
    name, ver = match_firmware("Meshtastic v2.7.15")
    assert name == "meshtastic"
    assert ver == "2.7.15"


def test_probe_device_identifies_a_stream_device_with_one_frame_and_no_text():
    dev = Device(port="COM-TEST", firmware="meshtastic")
    conn = _StreamConn(reply_frame=_from_radio_my_info())
    frames: list[bytes] = []
    write_bytes = conn.write_bytes
    conn.write_bytes = lambda data: (frames.append(bytes(data)), write_bytes(data))[1]
    probe_device(conn, dev, admitted=_run, timeout=0.15, settle=0.05)
    assert match_firmware(dev.fw_banner or "")[0] == "meshtastic"
