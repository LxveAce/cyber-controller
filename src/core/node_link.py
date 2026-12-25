r"""Expose a wireless node through the SerialConnection interface. A borrowed serial gateway
carries one sealed frame per base64 line. Base64 has no control characters, so it passes the
gateway's injection guard. The caller provisions the key. NodeLink neither generates nor
persists secrets.

Both peers start at counter zero. The nonce contains only epoch and counter, with the node ID
authenticated separately. Sharing a key across directions would reuse GCM nonces. HKDF-SHA256
derives host->node and node->host keys from the shared 32-byte key. Role selects which seals
outbound commands and which verifies inbound frames.

Never repeat a nonce across restarts. A random u32 epoch only reduces collision risk. Host
provisioning persists tx_epoch and tx_counter for restoration as epoch and counter. Restore
rx_epoch and rx_highest for replay protection.

Reject C0 and DEL as SerialConnection.write does so scanned names cannot inject commands.
Silently discard unauthenticated and replayed frames before callbacks so forged results
cannot enter the target pool. Mock gateway tests do not verify live RF.
"""
from __future__ import annotations

import base64
import binascii
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.core.node_crypto import (
    ESP_NOW_MTU,
    KEY_LEN,
    OVERHEAD,
    VERSION,
    AuthenticationError,
    FrameSealer,
    NonceExhaustedError,
    ReplayWindow,
    max_plaintext,
    unseal,
)
from src.core.serial_handler import CANNOT_CARRY, ConnectionState, NotSentReason, not_sent

log = logging.getLogger(__name__)

# Both endpoints must use the same versioned HKDF labels. The labels are public.
_LABEL_HOST_TO_NODE = b"cc-node-link v1 host->node"
_LABEL_NODE_TO_HOST = b"cc-node-link v1 node->host"


@dataclass
class _StatusCheck:
    expected: bytes
    verified: bool = False


def _derive_dir_key(key: bytes, label: bytes, node_id: int) -> bytes:
    """Derive a 32-byte directional key from the shared per-node key (HKDF-SHA256).

    ``node_id`` is folded into the HKDF ``info`` as defense-in-depth: two nodes accidentally
    provisioned with the same key still get distinct directional keys, so their nonce spaces can't
    collide even though ``node_id`` is not part of the AEAD nonce itself.
    """
    info = label + b"|node=" + int(node_id).to_bytes(2, "big")
    return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=None, info=info).derive(bytes(key))


def _reject_control_chars(text: str) -> None:
    """The exact command-injection guard SerialConnection.write applies: no C0 (0x00-0x1F) or DEL."""
    bad = [ch for ch in text if ord(ch) < 0x20 or ord(ch) == 0x7F]
    if bad:
        raise ValueError(
            f"Refusing to send command with embedded control character(s) "
            f"{[hex(ord(c)) for c in bad]} — possible command injection"
        )


class NodeLink:
    """One link per node ID (0..65535). Supply a 32-byte node key and a serial gateway with
    connect, disconnect, write, is_connected, on_line, remove_line_callback and optional
    on_state_change. The default host role and the node role used for loopback tests reverse
    the keys for sending and receiving.
    """

    def __init__(
        self,
        gateway: Any,
        key: bytes,
        node_id: int,
        *,
        role: str = "host",
        port: str | None = None,
        window_size: int = 1024,
        line_ending: str = "\n",
        encoding: str = "utf-8",
        baud: int = 115200,
        epoch: int | None = None,
        counter: int = 0,
        rx_epoch: int | None = None,
        rx_highest: int = -1,
        sibling: Callable[[int], NodeLink | None] | None = None,
    ) -> None:
        if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_LEN:
            raise ValueError(f"key must be exactly {KEY_LEN} bytes")
        if role not in ("host", "node"):
            raise ValueError("role must be 'host' or 'node'")

        k_h2n = _derive_dir_key(key, _LABEL_HOST_TO_NODE, node_id)
        k_n2h = _derive_dir_key(key, _LABEL_NODE_TO_HOST, node_id)
        # Host seals host->node and opens node->host; the node is the mirror image.
        seal_key, open_key = (k_h2n, k_n2h) if role == "host" else (k_n2h, k_h2n)

        self._gateway = gateway
        self._role = role
        self.node_id = node_id
        self.port = port or f"node:{node_id}"
        self.line_ending = line_ending
        self.encoding = encoding
        self.baud = baud

        # A random initial epoch reduces the chance of reusing a nonce when two links start
        # with the same key. Only restoring the saved epoch and counter guarantees uniqueness
        # across restarts.
        tx_epoch = epoch if epoch is not None else int.from_bytes(os.urandom(4), "big")
        self._sealer = FrameSealer(seal_key, node_id, epoch=tx_epoch, counter=counter)  # outbound
        # As with SerialConnection, callers can write from several threads. Lock from sealing
        # through the gateway write because FrameSealer does not advance its counter
        # atomically. Concurrent seals could reuse an AES-GCM nonce.
        self._io_lock = threading.Lock()
        self._open_key = open_key                                                        # inbound verify key
        self._window = ReplayWindow(window_size, initial_epoch=rx_epoch, initial_highest=rx_highest)
        self._max_pt = max_plaintext(ESP_NOW_MTU)

        self._line_callbacks: list[Callable[[str], None]] = []
        self._state_callbacks: list[Callable[[ConnectionState], None]] = []
        self._error_callbacks: list[Callable[[Exception], None]] = []
        self._rx_advance_cb: Callable[[], None] | None = None
        self._authenticated_at: float | None = None
        self._status: _StatusCheck | None = None
        self._rejected_replays = 0
        self._rx_lock = threading.RLock()
        self._sibling = sibling
        self._listening = False
        self._retired = False

        self._attach_to_gateway()

    @property
    def state(self) -> ConnectionState:
        return getattr(self._gateway, "state", ConnectionState.DISCONNECTED)

    @property
    def is_connected(self) -> bool:
        return not self._retired and bool(getattr(self._gateway, "is_connected", False))

    @property
    def retired(self) -> bool:
        return self._retired

    def retire(self) -> None:
        """Permanently invalidate this link when its node key changes."""
        self._retired = True
        self.forget_authentication()
        self.close()

    @property
    def gateway_port(self) -> str:
        """The REAL port of the gateway this link borrows (distinct from this link's own ``node:<id>``
        port). Lets the owner register the borrow against the gateway's refcount so the shared dongle
        isn't closed out from under an attached node."""
        return getattr(self._gateway, "port", "")

    @property
    def authenticated_at(self) -> float | None:
        """``time.monotonic()`` of the last frame this link authenticated on its gateway as that
        gateway is connected now, else ``None``. Only the node holding the link's key can produce
        such a frame, so it shows what is on the far end of the gateway's port."""
        return None if self._retired else self._authenticated_at

    def forget_authentication(self) -> None:
        """Invalidate both the proof and any reply still in flight."""
        with self._rx_lock:
            self._authenticated_at = None
            self._status = None

    def uses_gateway(self, gateway: Any) -> bool:
        return self._gateway is gateway

    @property
    def verified(self) -> bool:
        """Only a reply to this connection's latest status request proves a round trip."""
        with self._rx_lock:
            return self.is_connected and self._status is not None and self._status.verified

    def begin_status(self) -> bytes:
        """Arm before sending so a synchronous relay cannot outrun the request."""
        with self._rx_lock:
            if self._role != "host" or not self._listening or not self.is_connected:
                raise ValueError("Status requires a connected host link.")
            challenge = os.urandom(16).hex().encode("ascii")
            self._status = _StatusCheck(b"status " + challenge + b" ok\n")
            return b"status? " + challenge + b"\n"

    # Save these values before teardown and restore them when reopening the link.
    @property
    def tx_epoch(self) -> int:
        """Persist the next outbound epoch with tx_counter to avoid nonce reuse."""
        return self._sealer.epoch

    @property
    def tx_counter(self) -> int:
        """Persist the next outbound counter with tx_epoch."""
        return self._sealer.counter

    @property
    def rx_epoch(self) -> int | None:
        """Persist the highest inbound epoch with rx_highest to reject replays across restarts."""
        return self._window.epoch

    @property
    def rx_highest(self) -> int:
        """Highest inbound counter accepted in :attr:`rx_epoch`."""
        return self._window.highest

    def on_line(self, cb: Callable[[str], None]) -> None:
        self._line_callbacks.append(cb)

    def remove_line_callback(self, cb: Callable[[str], None]) -> None:
        try:
            self._line_callbacks.remove(cb)
        except ValueError:
            pass

    def on_state_change(self, cb: Callable[[ConnectionState], None]) -> None:
        self._state_callbacks.append(cb)

    def remove_state_callback(self, cb: Callable[[ConnectionState], None]) -> None:
        try:
            self._state_callbacks.remove(cb)
        except ValueError:
            pass

    def on_error(self, cb: Callable[[Exception], None]) -> None:
        self._error_callbacks.append(cb)

    def on_rx_advance(self, cb: Callable[[], None] | None) -> None:
        """Call back on each accepted frame so the owner can persist rx_epoch and rx_highest
        before a crash rolls back replay protection. This runs on the receive path. Keep it
        cheap, throttle writes internally and never raise.
        """
        self._rx_advance_cb = cb

    def _attach_to_gateway(self) -> None:
        """Detach before registering line and state callbacks at construction and on connect().
        This preserves callbacks across reconnects without delivering each event twice.
        """
        self._detach_from_gateway()   # remove-before-add: never stack duplicate callbacks
        self._listening = True
        self._gateway.on_line(self._on_gateway_line)
        gw_state = getattr(self._gateway, "on_state_change", None)
        if callable(gw_state):
            gw_state(self._emit_state)

    def _detach_from_gateway(self) -> None:
        """Unhook OUR line + state callbacks from the (borrowed) gateway. Fully symmetric so a closed
        NodeLink leaves no dead callback behind on a gateway that outlives it (which leaked the NodeLink +
        its key material and fanned state events out to stale links across dongle reuse)."""
        with self._rx_lock:
            self._listening = False
            self.forget_authentication()
        for method, cb in (("remove_line_callback", self._on_gateway_line),
                           ("remove_state_callback", self._emit_state)):
            remover = getattr(self._gateway, method, None)
            if callable(remover):
                try:
                    remover(cb)
                except Exception:
                    pass

    def connect(self) -> None:
        if self._retired:
            raise RuntimeError("Node key retired. Open a new link.")
        # Disconnect removes both callbacks. A reused link could appear connected without
        # receiving frames or state changes.
        self._attach_to_gateway()
        self._gateway.connect()

    def disconnect(self) -> None:
        # Other nodes may share the dongle. DeviceManager closes the port when its last owner
        # leaves.
        self._detach_from_gateway()

    def close(self) -> None:
        """Detach callbacks so the stale key stops decoding frames. DeviceManager disconnects
        the shared gateway only when its last owner releases it.
        """
        self._detach_from_gateway()

    def write(self, data: str) -> None:
        """Send one command line to the node (control-byte guarded, sealed, base64-framed)."""
        cleaned = data.rstrip("\r\n")
        try:
            _reject_control_chars(cleaned)
            payload = (cleaned + self.line_ending).encode(self.encoding)
        except ValueError as failure:
            not_sent(failure, NotSentReason.CANNOT_CARRY, CANNOT_CARRY)
            raise
        self._send_sealed(payload)

    def write_bytes(self, payload: bytes) -> None:
        """Send a raw byte payload to the node, sealed (no line terminator, no text guard)."""
        self._send_sealed(bytes(payload))

    def send_interrupt(self) -> None:
        """Relay a single Ctrl-C (0x03) to the node's firmware shell, sealed like any frame."""
        self._send_sealed(b"\x03")

    def _send_sealed(self, payload: bytes) -> None:
        if len(payload) > self._max_pt:
            # The link cannot fragment a command. Refuse it rather than truncate it.
            raise not_sent(ValueError(
                f"payload {len(payload)}B exceeds the node MTU budget ({self._max_pt}B); "
                f"fragmentation is not implemented yet"
            ), NotSentReason.TOO_LONG,
                f"This is {len(payload)} bytes, and one frame to a node carries at most "
                f"{self._max_pt}. The link does not split a message, so nothing was sent.",
                len(payload))
        with self._io_lock:
            if self._retired:
                raise not_sent(
                    RuntimeError("Node key retired. Open a new link."), NotSentReason.KEY_RETIRED,
                    f"The key of the link to {self.port} was replaced, so this link sends "
                    "nothing more. Nothing was sent.", len(payload))
            try:
                frame = self._sealer.seal(payload)
            except NonceExhaustedError as failure:
                not_sent(failure, NotSentReason.KEY_SPENT,
                         f"The link to {self.port} has sealed every message its key allows, and "
                         "it never uses a message number twice. A new key for the node starts "
                         "them again. Nothing was sent.", len(payload))
                raise
            line = base64.b64encode(frame).decode("ascii")  # control-char-free -> passes the gateway guard
            self._gateway.write(line)

    def _on_gateway_line(self, line: str) -> None:
        """Silently drop invalid base64, malformed frames, authentication failures and replays
        before notifying line subscribers. Bad frames must never inject commands or fake
        targets.
        """
        text = (line or "").strip()
        if not text:
            return
        try:
            frame = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            log.debug("NodeLink %s: dropped non-base64 line", self.port)
            return
        with self._rx_lock:
            if (self._retired or not self._listening
                    or not getattr(self._gateway, "is_connected", True)):
                return
            try:
                header, plaintext = unseal(self._open_key, frame)
            except AuthenticationError:
                # A shared relay fans out every frame. The clear ID can exclude a sibling's
                # traffic from this check, but can never establish proof.
                if self._sibling and len(frame) >= OVERHEAD:
                    sibling = self._sibling(int.from_bytes(frame[1:3], "big"))
                    if sibling and sibling is not self and sibling.uses_gateway(self._gateway):
                        return
                self.forget_authentication()
                return

            if header.version != VERSION or header.node_id != self.node_id:
                self.forget_authentication()
                return
            if not self._window.check_and_update(header.epoch, header.counter):
                # Old traffic can neither prove nor revoke this connection. Count every
                # refusal but log only powers of two so a repeated frame cannot flood the log.
                self._rejected_replays += 1
                count = self._rejected_replays
                if count & (count - 1) == 0:
                    log.info("NodeLink %s rejected a replayed or stale frame (total %d)",
                             self.port, count)
                return
            # Match the entire sealed payload before splitting console output into lines.
            status_reply = re.search(rb"status [0-9a-f]{32}", plaintext) is not None
            check = self._status
            if not status_reply:
                self._authenticated_at = time.monotonic()
            elif check and not check.verified and plaintext == check.expected:
                self._authenticated_at = time.monotonic()
                check.verified = True
            else:
                self.forget_authentication()
        # Periodic saves limit how far the replay window can roll back after a crash.
        cb = self._rx_advance_cb
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001 — persistence must never break the RX path
                log.exception("NodeLink %s: rx-advance callback error", self.port)

        if status_reply:
            return
        decoded = plaintext.decode(self.encoding, errors="replace")
        # The node relays the firmware's own line(s); frame on any terminator, emit each non-empty line.
        for part in re.split(r"[\r\n]+", decoded):
            if part:
                self._emit_line(part)

    def _emit_line(self, line: str) -> None:
        for cb in list(self._line_callbacks):
            if self._retired:
                return
            try:
                cb(line)
            except Exception:
                log.exception("NodeLink line callback error")

    def _emit_state(self, new_state: ConnectionState) -> None:
        # The gateway's link changed. What an earlier frame showed belonged to the link before.
        self.forget_authentication()
        for cb in list(self._state_callbacks):
            try:
                cb(new_state)
            except Exception:
                log.exception("NodeLink state callback error")

    def _emit_error(self, exc: Exception) -> None:
        for cb in list(self._error_callbacks):
            try:
                cb(exc)
            except Exception:
                log.exception("NodeLink error callback error")

    def __enter__(self) -> "NodeLink":
        self.connect()
        return self

    def __exit__(self, *_: object) -> None:
        self.disconnect()


# LoRa and any link reporting compact mode need slower polling and limits on streaming. A
# compact link can report any tier.
_LOW_BANDWIDTH_TIERS = frozenset({"lora"})

# A 15-second interval keeps status requests from saturating LoRa.
POLL_BASE_MS = 2000
POLL_THROTTLED_MS = 15000

# A relay can go silent without sending DOWN. Allow for the slowest poll before ignoring its
# last tier for streaming and polling decisions.
LINK_STALE_S = 45.0


def current_tier(link: dict) -> str:
    """Return the lowercase tier, or '' if unknown. A failover reports the new tier in
    to and leaves the previous tier in the merged dict. Prefer to when the last event
    was a tier change so the badge and bandwidth limits update immediately.
    """
    if link.get("link_event") == "tier" and link.get("to"):
        return str(link["to"]).strip().lower()
    return str(link.get("tier", "")).strip().lower()


def _is_constrained(link: dict) -> bool:
    """Throttle polls and block streams for LoRa or when the firmware reports compact
    framing with mode=compact.
    """
    if not isinstance(link, dict) or not link:
        return False
    if current_tier(link) in _LOW_BANDWIDTH_TIERS:
        return True
    return str(link.get("mode", "")).strip().lower() == "compact"


def poll_interval_ms(link: dict, base_ms: int = POLL_BASE_MS,
                     throttled_ms: int = POLL_THROTTLED_MS, stale: bool = False) -> int:
    """Return milliseconds between status polls. Slow down on LoRa and compact links to
    avoid saturating the relay, and on stale links because the relay may be gone. Use
    normal timing for Wi-Fi, ESP-NOW and direct connections.
    """
    return throttled_ms if (stale or _is_constrained(link)) else base_ms


def stream_blocked(link: dict, stale: bool = False) -> bool:
    """Block high-bandwidth commands on LoRa, compact or stale links that may lack
    capacity or have gone silent. Allow them on fresh Wi-Fi, ESP-NOW and direct
    connections. Compact console output still passes in either case.
    """
    return stale or _is_constrained(link)


__all__ = ["NodeLink", "LINK_STALE_S", "POLL_BASE_MS", "POLL_THROTTLED_MS",
           "current_tier", "poll_interval_ms", "stream_blocked"]
