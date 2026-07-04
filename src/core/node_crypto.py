r"""Node crypto — the authenticated wire frame for the wireless NodeLink transport (W1.0).

This is the *host-side*, hardware-free foundation of wireless control: an AEAD (authenticated
encryption) frame plus anti-replay, so a controller and a remote CC node can exchange serial
traffic over an untrusted link (a USB gateway dongle now, ESP-NOW/BLE later) with confidentiality,
integrity, and replay protection. It is a pure library — no I/O, no UI, no key storage. NodeLink
(W1.0, later) will `seal()` on `write()` and `unseal()` incoming frames, riding the exact same
transport seam as ``SerialConnection`` (``write_bytes`` / ``on_line``).

Wire format (big-endian), matching the roadmap spec
``version | node_id | epoch(u32) | counter(u64) | AES-256-GCM(ciphertext‖tag)``::

    +---------+-----------+-----------+-------------+------------------------+
    | ver u8  | node_id u16| epoch u32 | counter u64 | AES-256-GCM(ct + 16B tag)|
    +---------+-----------+-----------+-------------+------------------------+
     \__________________ 15-byte header (authenticated as AAD) ____________/

Crypto choices (deliberate, not hand-rolled):
  * **AES-256-GCM** from ``cryptography`` (a vetted primitive). 32-byte per-node key, 16-byte tag.
  * **Nonce = epoch(4) ‖ counter(8) = 96 bits** — exactly the GCM nonce width. GCM's one hard rule
    is *never reuse a (key, nonce) pair*; :class:`FrameSealer` guarantees that **by construction**
    with a monotonic counter that rotates the epoch on overflow, so a nonce is never repeated under
    a key. The 96 bits are fully spent on epoch‖counter, so ``node_id`` is authenticated but *not*
    part of the nonce — which means **each node MUST hold its own key**. Sharing one key across two
    nodes would reuse nonces and break GCM; per-node provisioning (W1.1) is what makes it safe. Keys
    are provisioned host-side and never travel on air — this module only *uses* a key you hand it; it
    neither generates, derives, nor stores secrets.
  * The **whole 15-byte header is authenticated** as GCM associated data, so version/node_id/epoch/
    counter cannot be tampered without failing the tag. Callers may bind extra context via ``aad``.
  * **Anti-replay** (:class:`ReplayWindow`) is an IPsec/DTLS-style sliding bitmap window, checked
    **only after** the tag verifies — a forged frame can never poison the window.

MTU note: header(15) + tag(16) = **31 bytes** of overhead. ESP-NOW's payload MTU is 250 bytes, so a
single node frame carries up to ``max_plaintext(250)`` = 219 bytes; NodeLink fragments above that.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
KEY_LEN = 32           # AES-256
TAG_LEN = 16           # GCM tag
_HEADER_FMT = ">BHIQ"  # version u8 | node_id u16 | epoch u32 | counter u64
HEADER_LEN = struct.calcsize(_HEADER_FMT)
OVERHEAD = HEADER_LEN + TAG_LEN            # 31 bytes on top of the plaintext

ESP_NOW_MTU = 250      # ESP-NOW single-frame payload budget (roadmap); NodeLink fragments above this.

_MAX_U16 = (1 << 16) - 1
_MAX_U32 = (1 << 32) - 1
_MAX_U64 = (1 << 64) - 1


class NodeCryptoError(Exception):
    """Base class for node-crypto failures."""


class AuthenticationError(NodeCryptoError):
    """Tag verification failed due to tampering, forgery, a wrong key or truncation."""


class ReplayError(NodeCryptoError):
    """The frame authenticated but is a replay (duplicate) or older than the replay window."""


class NonceExhaustedError(NodeCryptoError):
    """Rotate the key after 2**32 epochs of 2**64 counters. Refuse exhaustion to prevent silent
    nonce reuse.
    """


@dataclass(frozen=True)
class Frame:
    """A parsed node frame header (the ciphertext is returned separately as the plaintext)."""

    version: int
    node_id: int
    epoch: int
    counter: int


def max_plaintext(mtu: int = ESP_NOW_MTU) -> int:
    """Largest plaintext that fits in a single transport frame of *mtu* bytes."""
    return max(0, mtu - OVERHEAD)


def _check_key(key: bytes) -> None:
    if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_LEN:
        raise ValueError(f"key must be exactly {KEY_LEN} bytes (AES-256)")


def _check_field(name: str, value: int, hi: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > hi:
        raise ValueError(f"{name} must be an int in [0, {hi}]")


def _nonce(epoch: int, counter: int) -> bytes:
    # 96-bit GCM nonce = epoch(u32) ‖ counter(u64). Unique per frame because the counter is monotonic.
    return struct.pack(">IQ", epoch, counter)


def seal(
    key: bytes,
    node_id: int,
    epoch: int,
    counter: int,
    plaintext: bytes,
    aad: bytes = b"",
    version: int = VERSION,
) -> bytes:
    """Return an authenticated encrypted frame. The caller must supply a unique (epoch, counter)
    per key or use FrameSealer. Both peers must agree on aad, which the tag binds alongside
    the header.
    """
    _check_key(key)
    _check_field("node_id", node_id, _MAX_U16)
    _check_field("epoch", epoch, _MAX_U32)
    _check_field("counter", counter, _MAX_U64)
    _check_field("version", version, 0xFF)
    if not isinstance(plaintext, (bytes, bytearray)):
        raise TypeError("plaintext must be bytes")
    if not isinstance(aad, (bytes, bytearray)):
        raise TypeError("aad must be bytes")

    header = struct.pack(_HEADER_FMT, version, node_id, epoch, counter)
    # Authenticate the whole header + caller aad; the nonce is epoch‖counter (a slice of the header).
    ct = AESGCM(bytes(key)).encrypt(_nonce(epoch, counter), bytes(plaintext), bytes(header) + bytes(aad))
    return header + ct


def unseal(
    key: bytes,
    wire: bytes,
    replay: "ReplayWindow | None" = None,
    aad: bytes = b"",
) -> "tuple[Frame, bytes]":
    """Return (Frame, plaintext). Malformed frames and invalid tags raise AuthenticationError.
    Verify the tag before touching the optional replay window so forgeries cannot poison it.
    Duplicates and old frames raise ReplayError. The tag authenticates frame.version but does
    not restrict it. Callers must route supported versions themselves.
    """
    _check_key(key)
    if not isinstance(wire, (bytes, bytearray)):
        raise TypeError("wire must be bytes")
    if len(wire) < HEADER_LEN + TAG_LEN:
        # Treat truncated headers and tags as authentication failures.
        raise AuthenticationError("frame shorter than header + tag")

    header = bytes(wire[:HEADER_LEN])
    version, node_id, epoch, counter = struct.unpack(_HEADER_FMT, header)
    ct = bytes(wire[HEADER_LEN:])
    if not isinstance(aad, (bytes, bytearray)):
        raise TypeError("aad must be bytes")

    try:
        plaintext = AESGCM(bytes(key)).decrypt(_nonce(epoch, counter), ct, header + bytes(aad))
    except InvalidTag as exc:
        raise AuthenticationError("frame failed authentication (tampered/forged/wrong key)") from exc

    # Only authenticated frames may advance the replay window.
    if replay is not None and not replay.check_and_update(epoch, counter):
        raise ReplayError(f"replayed or stale frame (epoch={epoch}, counter={counter})")

    return Frame(version=version, node_id=node_id, epoch=epoch, counter=counter), plaintext


class FrameSealer:
    """Use one sealer per sender (key, node_id). It is not thread-safe. Each successful seal
    advances the counter. After 2**64 - 1, advance the epoch and reset the counter. Rotate
    the key on NonceExhaustedError when epochs run out.

    Persist epoch and counter exactly as exposed and restore them at construction. They
    identify the next nonce. Saving the last used counter would reuse a nonce. If unsure,
    advance the epoch on restart to skip in-flight counters.
    """

    def __init__(self, key: bytes, node_id: int, epoch: int = 0, counter: int = 0) -> None:
        _check_key(key)
        _check_field("node_id", node_id, _MAX_U16)
        _check_field("epoch", epoch, _MAX_U32)
        _check_field("counter", counter, _MAX_U64)
        self._key = bytes(key)
        self._node_id = node_id
        self._epoch = epoch
        self._counter = counter

    @property
    def node_id(self) -> int:
        return self._node_id

    @property
    def epoch(self) -> int:
        return self._epoch

    @property
    def counter(self) -> int:
        return self._counter

    def seal(self, plaintext: bytes, aad: bytes = b"") -> bytes:
        """Seal *plaintext* with the next fresh nonce. Rotates the epoch on counter overflow."""
        if self._counter > _MAX_U64:
            if self._epoch >= _MAX_U32:
                raise NonceExhaustedError("nonce space exhausted for this key — rotate the key")
            self._epoch += 1
            self._counter = 0
        wire = seal(self._key, self._node_id, self._epoch, self._counter, plaintext, aad)
        self._counter += 1
        return wire


class ReplayWindow:
    """Use one window per sender link. It is not thread-safe. Accept each authentic (epoch,
    counter) at most once. A newer epoch resets the window on restart or key rotation. Reject
    older epochs. Within an epoch, advance the head for newer counters and accept unseen
    counters in the window. Reject duplicates and older counters.
    """

    def __init__(
        self,
        window_size: int = 1024,
        *,
        initial_epoch: int | None = None,
        initial_highest: int = -1,
    ) -> None:
        if not isinstance(window_size, int) or window_size < 1:
            raise ValueError("window_size must be a positive int")
        self._size = window_size
        self._mask = (1 << window_size) - 1
        self._epoch: int | None = None
        self._highest = -1
        self._bitmap = 0  # bit i set == counter (highest - i) has been seen
        if initial_epoch is not None:
            # A restart loses the individual counters in the saved window. Mark them all seen
            # so only newer counters can pass after restart.
            if not isinstance(initial_epoch, int) or isinstance(initial_epoch, bool) or initial_epoch < 0:
                raise ValueError("initial_epoch must be a non-negative int")
            if not isinstance(initial_highest, int) or initial_highest < -1:
                raise ValueError("initial_highest must be an int >= -1")
            self._epoch = initial_epoch
            self._highest = initial_highest
            self._bitmap = self._mask if initial_highest >= 0 else 0

    @property
    def epoch(self) -> int | None:
        return self._epoch

    @property
    def highest(self) -> int:
        return self._highest

    def check_and_update(self, epoch: int, counter: int) -> bool:
        """Call only for authenticated frames. Record fresh frames and return True. Return False
        without recording duplicates, older epochs or counters below the window.
        """
        if (
            not isinstance(epoch, int)
            or not isinstance(counter, int)
            or isinstance(epoch, bool)
            or isinstance(counter, bool)
            or epoch < 0
            or counter < 0
        ):
            return False

        if self._epoch is None or epoch > self._epoch:
            self._epoch = epoch
            self._highest = counter
            self._bitmap = 1
            return True

        if epoch < self._epoch:
            return False  # stale epoch

        if counter > self._highest:
            shift = counter - self._highest
            if shift >= self._size:
                # A jump past the window leaves only the new head. Shifting first could
                # allocate gigabytes before the mask takes effect.
                self._bitmap = 1
            else:
                self._bitmap = ((self._bitmap << shift) | 1) & self._mask
            self._highest = counter
            return True

        offset = self._highest - counter
        if offset >= self._size:
            return False  # older than the window
        bit = 1 << offset
        if self._bitmap & bit:
            return False
        self._bitmap |= bit
        return True


__all__ = [
    "VERSION",
    "KEY_LEN",
    "TAG_LEN",
    "HEADER_LEN",
    "OVERHEAD",
    "ESP_NOW_MTU",
    "Frame",
    "NodeCryptoError",
    "AuthenticationError",
    "ReplayError",
    "NonceExhaustedError",
    "max_plaintext",
    "seal",
    "unseal",
    "FrameSealer",
    "ReplayWindow",
]
