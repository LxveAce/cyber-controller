"""Frame Meshtastic StreamAPI payloads without decoding protobuf.

The header is 0x94 0xC3 followed by an unsigned big-endian 16-bit length. Reject lengths
over 512 as corrupt. The payload is a ToRadio message to the device or a FromRadio
message from it. StreamDriver can use the raw frames independently of the protobuf
decoder.
"""

from __future__ import annotations

from typing import Callable


class StreamFramer:
    """Keep partial frames across feed calls. Encoding is stateless. Skip garbage, lone
    start bytes and oversized lengths, then resume at the next magic header.

    The radio mixes ASCII boot and debug logs into the same stream. Pass on_skipped to
    receive discarded bytes or leave it unset for frames only.
    """

    START1 = 0x94
    START2 = 0xC3
    HEADER_LEN = 4
    MAX_PAYLOAD = 512  # Meshtastic: a declared length above this means the frame is corrupt.

    def __init__(self, on_skipped: Callable[[bytes], None] | None = None) -> None:
        self._buf = bytearray()
        self._on_skipped = on_skipped
        self._invalid_lengths = 0

    def _skip(self, data: bytes | bytearray) -> None:
        """Route discarded non-frame bytes (radio debug/boot text) to the optional sink."""
        if self._on_skipped is not None and data:
            try:
                self._on_skipped(bytes(data))
            except Exception:  # noqa: BLE001 — a text sink must never break framing
                pass

    def feed(self, data: bytes) -> list[bytes]:
        """Append *data* to the internal buffer and return every complete payload now available (in order).
        Incomplete trailing bytes stay buffered for the next call. Returns an empty list when no full frame
        is ready yet."""
        self._buf.extend(data)
        out: list[bytes] = []
        while True:
            payload = self._extract_one()
            if payload is None:  # need more bytes (note: an empty b"" frame is valid and is NOT None)
                break
            out.append(payload)
        return out

    def reset(self) -> None:
        """Drop any buffered partial frame (e.g. on reconnect)."""
        self._buf.clear()
        self._invalid_lengths = 0

    @property
    def invalid_lengths(self) -> int:
        """Saturating invalid-length count, read/reset only by the caller owning this framer."""
        return self._invalid_lengths

    @property
    def buffered(self) -> int:
        """Bytes currently held waiting for a complete frame (diagnostics/tests)."""
        return len(self._buf)

    def _extract_one(self) -> bytes | None:
        """Pull one complete payload off the front of the buffer, discarding garbage/false starts as it goes.
        Returns the payload bytes (possibly empty), or None when more data is needed."""
        buf = self._buf
        while True:
            start = buf.find(self.START1)
            if start == -1:
                self._skip(buf)  # No frame can start in this buffer.
                buf.clear()
                return None
            if start > 0:
                self._skip(buf[:start])  # debug text before the magic byte
                del buf[:start]  # resync: discard leading garbage before the magic byte
            if len(buf) < 2:
                return None  # need START2 to decide
            if buf[1] != self.START2:
                self._skip(buf[:1])  # A lone 0x94 can occur in debug text.
                del buf[:1]  # drop it and rescan
                continue
            if len(buf) < self.HEADER_LEN:
                return None  # have the magic, need the length bytes
            length = (buf[2] << 8) | buf[3]  # big-endian
            if length > self.MAX_PAYLOAD:
                self._invalid_lengths = min(self._invalid_lengths + 1, 0xFFFFFFFF)
                self._skip(buf[:1])  # An invalid length rules out this header.
                del buf[:1]  # treat as corrupt, skip this START1 and resync
                continue
            if len(buf) < self.HEADER_LEN + length:
                return None
            payload = bytes(buf[self.HEADER_LEN:self.HEADER_LEN + length])
            del buf[:self.HEADER_LEN + length]
            return payload

    @classmethod
    def frame(cls, payload: bytes) -> bytes:
        """Wrap a protobuf *payload* in a Stream-API frame (the TX/encode side). Raises ValueError if the
        payload exceeds the 512-byte maximum."""
        n = len(payload)
        if n > cls.MAX_PAYLOAD:
            raise ValueError(f"payload {n} bytes exceeds Meshtastic max {cls.MAX_PAYLOAD}")
        return bytes((cls.START1, cls.START2, (n >> 8) & 0xFF, n & 0xFF)) + bytes(payload)
