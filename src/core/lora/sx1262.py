"""SX1262 command and packet handling over a USB SPI bridge."""

import time
from dataclasses import dataclass
from threading import Event

from .ch341 import RadioTransportError


@dataclass(frozen=True)
class RxFrame:
    payload: bytes
    rssi_dbm: float
    snr_db: float


_BANDWIDTH = {62500: 0x03, 125000: 0x04, 250000: 0x05, 500000: 0x06}
_REGISTERS = {0x0740: 2, 0x08AC: 1, 0x0736: 1, 0x08D8: 1}


class Sx1262:
    def __init__(self, bridge, *, max_dbm=22, release=None):
        self._bridge = bridge
        self._max_dbm = max_dbm
        self._release = release
        self._closed = False
        self._configured = False
        self._packet_params = b""
        self._counts = {"buffers": 0, "received": 0, "header_errors": 0,
                        "crc_errors": 0, "rx_timeouts": 0, "empty_buffers": 0,
                        "transmitted": 0}
        try:
            bridge.reset()
            self._command(0x80, b"\x00")
            self._command(0x97, b"\x02\x00\x01\x40")
            self._command(0x89, b"\x7f")
            self._command(0x96, b"\x01")
            self._command(0x8A, b"\x01")
            if self._command(0x11, read=1) != b"\x01":
                raise RadioTransportError("unsupported radio")
            self._command(0x9D, b"\x01")
            self._command(0x8F, b"\x00\x00")
        except BaseException:
            self.close()
            raise

    def _command(self, opcode, arguments=b"", *, read=0):
        self._bridge.wait_ready()
        request = bytes((opcode,)) + arguments
        if read:
            request += b"\x00" * (read + 1)
        response = self._bridge.spi(request)
        if len(response) != len(request):
            raise RadioTransportError("short SPI transfer")
        return response[len(response) - read:] if read else b""

    def _read_register(self, address, count):
        return self._command(0x1D, address.to_bytes(2, "big"), read=count)

    def _write_register(self, address, value):
        if _REGISTERS.get(address) != len(value):
            raise ValueError("unexpected register write")
        self._command(0x0D, address.to_bytes(2, "big") + value)
        if self._read_register(address, len(value)) != value:
            raise RadioTransportError("register readback mismatch")

    def configure(self, freq_hz, sf, bw_hz, cr, sync, preamble):
        if not 868_000_000 <= freq_hz <= 923_200_000:
            raise ValueError("frequency outside supported range")
        if sf not in range(5, 13) or bw_hz not in _BANDWIDTH or cr not in range(5, 9):
            raise ValueError("invalid LoRa modulation")
        if not 1 <= preamble <= 65535 or not 0 <= sync <= 255:
            raise ValueError("invalid packet settings")
        self._command(0x80, b"\x00")
        self._bridge.receive_enable(False)
        self._command(0x98, b"\xe1\xe9" if freq_hz >= 902_000_000 else b"\xd7\xdb")
        rf = round(freq_hz * (1 << 25) / 32_000_000)
        self._command(0x86, rf.to_bytes(4, "big"))
        long_symbols = (1 << sf) / bw_hz > 0.016
        self._command(0x8B, bytes((sf, _BANDWIDTH[bw_hz], cr - 4, int(long_symbols))))
        self._write_register(0x0740, bytes(((sync >> 4) << 4 | 4, (sync & 15) << 4 | 4)))
        self._write_register(0x08AC, b"\x96")
        self._write_register(0x0736, bytes((self._read_register(0x0736, 1)[0] | 0x04,)))
        self._write_register(0x08D8, bytes((self._read_register(0x08D8, 1)[0] | 0x1E,)))
        self._packet_params = preamble.to_bytes(2, "big") + b"\x00\xff\x01\x00"
        self._command(0x8C, self._packet_params)
        self._receive_mode()
        self._configured = True

    def _receive_mode(self):
        self._command(0x08, b"\x02\x62\x02\x62\x00\x00\x00\x00")
        self._command(0x02, b"\xff\xff")
        self._bridge.receive_enable(True)
        self._command(0x82, b"\xff\xff\xff")

    def receive(self, timeout_s):
        if not self._configured:
            raise RuntimeError("radio is not configured")
        end = time.monotonic() + max(0, timeout_s)
        while not self._bridge.dio1():
            if time.monotonic() >= end:
                return None
            time.sleep(min(1 / 30, max(0, end - time.monotonic())))
        flags = int.from_bytes(self._command(0x12, read=2), "big")
        self._counts["header_errors"] += bool(flags & 0x20)
        self._counts["crc_errors"] += bool(flags & 0x40)
        self._counts["rx_timeouts"] += bool(flags & 0x200)
        self._command(0x02, flags.to_bytes(2, "big"))
        if not flags & 0x02:
            return None
        length, offset = self._command(0x13, read=2)
        if not length:
            self._counts["empty_buffers"] += 1
            return None
        payload = self._command(0x1E, bytes((offset,)), read=length)
        self._counts["buffers"] += 1
        if flags & 0x60:
            return None
        strength, margin, _ = self._command(0x14, read=3)
        self._counts["received"] += 1
        signed_margin = margin if margin < 128 else margin - 256
        return RxFrame(payload, -strength / 2, signed_margin / 4)

    def transmit(self, payload: bytes, power_dbm: int, timeout_s: float,
                 *, cancel: Event | None = None) -> dict:
        if not self._configured:
            raise RuntimeError("radio is not configured")
        if not 1 <= len(payload) <= 255 or not -9 <= power_dbm <= self._max_dbm or timeout_s <= 0:
            raise ValueError("invalid transmit settings")
        if cancel is not None and cancel.is_set():
            return {"sent": False, "left": False, "reason": "stopped"}
        self._bridge.receive_enable(False)
        try:
            self._command(0x80, b"\x00")
            self._command(0x8E, bytes((power_dbm & 0xFF, 0x04)))
            self._command(0x0E, b"\x00" + payload)
            self._command(0x8C, self._packet_params[:3] + bytes((len(payload),)) + self._packet_params[4:])
            self._command(0x08, b"\x02\x01\x02\x01\x00\x00\x00\x00")
            self._command(0x02, b"\xff\xff")
            if cancel is not None and cancel.is_set():
                return {"sent": False, "left": False, "reason": "stopped"}
            self._command(0x83, min(0xFFFFFF, round(timeout_s * 64000)).to_bytes(3, "big"))
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                if self._bridge.dio1():
                    flags = int.from_bytes(self._command(0x12, read=2), "big")
                    self._command(0x02, flags.to_bytes(2, "big"))
                    if flags & 0x01:
                        self._counts["transmitted"] += 1
                        return {"sent": True, "left": True}
                    if flags & 0x0200:
                        break
                if cancel is not None and cancel.is_set():
                    return {"sent": False, "left": True, "reason": "stopped"}
                wait = min(0.01, max(0, end - time.monotonic()))
                if cancel is not None:
                    if cancel.wait(wait):
                        return {"sent": False, "left": True, "reason": "stopped"}
                else:
                    time.sleep(wait)
            return {"sent": False, "left": True, "reason": "timeout"}
        finally:
            self._command(0x80, b"\x00")
            self._command(0x8C, self._packet_params)
            self._receive_mode()

    def counters(self):
        return dict(self._counts)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            try:
                self._command(0x80, b"\x00")
            except RadioTransportError:
                pass
        finally:
            try:
                self._bridge.close()
            finally:
                if self._release:
                    self._release()
