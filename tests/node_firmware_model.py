"""A model of firmware/node/node.ino as it stands, rule by rule.

The sketch cannot be compiled or run here, so this mirrors what it does in Python. Each rule names the
line of the sketch it copies, and where the sketch does something a reader would not expect, the model does
it too: the raw key both ways, a replay rule stricter than the host's window, an epoch that is read and
bumped at boot, and a command compared whole. When the sketch changes, the model changes with it, rule
for rule.

The frame is packed here with struct and AES-GCM from `cryptography`, not with src/core/node_crypto.py, so
that a test across the two is a test of the host's frame code against the sketch's.
"""
from __future__ import annotations

import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.core import node_crypto as nc

VERSION = 1                       # node.ino:40
HEADER_LEN = 15                   # node.ino:43
TAG_LEN = 16                      # node.ino:44
MTU = 250                         # node.ino:46
MAX_PT = MTU - HEADER_LEN - TAG_LEN   # node.ino:47, 219
UINT64_MAX = (1 << 64) - 1


class NodeFirmwareModel:
    """The node's key, id, epoch, counter and replay state, and what it does with a frame."""

    def __init__(self, key: bytes, node_id: int = 1, *, stored_epoch: int = 0) -> None:
        self.key = bytes(key)                    # node.ino:35, the raw key; it derives nothing from it
        self.node_id = node_id                   # node.ino:34
        self.tx_epoch = stored_epoch + 1         # node.ino:233, the epoch is read and bumped at boot
        self.tx_counter = 0                      # node.ino:235
        self._have_rx = False                    # node.ino:52, kept in RAM only
        self._rx_epoch = 0                       # node.ino:53
        self._rx_highest = 0                     # node.ino:54
        self.commands: list[bytes] = []          # every plaintext that got as far as handleCommand

    def seal(self, plaintext: bytes) -> bytes:
        """sealFrame, node.ino:65-91. Raises ValueError where the sketch returns 0."""
        if len(plaintext) > MAX_PT:                                   # node.ino:66
            raise ValueError("payload over MAX_PT")
        if self.tx_counter == UINT64_MAX:                             # node.ino:67-71
            self.tx_epoch += 1
            self.tx_counter = 0
        header = struct.pack(">BHIQ", VERSION, self.node_id, self.tx_epoch, self.tx_counter)
        nonce = header[3:]                                            # node.ino:76, epoch and counter
        sealed = AESGCM(self.key).encrypt(nonce, plaintext, header)   # node.ino:82-85, the raw key
        self.tx_counter += 1                                          # node.ino:89
        return header + sealed

    def open(self, wire: bytes) -> bytes:
        """openFrame, node.ino:94-120. A frame the sketch drops raises: AuthenticationError for a bad
        tag, ReplayError for the replay rule, ValueError for the other checks."""
        if len(wire) < HEADER_LEN + TAG_LEN or len(wire) > MTU:       # node.ino:95
            raise ValueError("frame too short or too long")
        if wire[0] != VERSION:                                        # node.ino:96
            raise ValueError("wrong version")
        if struct.unpack(">H", wire[1:3])[0] != self.node_id:         # node.ino:97
            raise ValueError("frame addressed to another node")
        header, sealed = wire[:HEADER_LEN], wire[HEADER_LEN:]
        try:
            plaintext = AESGCM(self.key).decrypt(header[3:], sealed, header)   # node.ino:106-108
        except InvalidTag:
            raise nc.AuthenticationError("bad tag") from None         # node.ino:111
        epoch, counter = struct.unpack(">IQ", header[3:])             # node.ino:114-115
        if not self._have_rx or epoch > self._rx_epoch:               # node.ino:116
            self._have_rx, self._rx_epoch, self._rx_highest = True, epoch, counter
        elif epoch < self._rx_epoch or counter <= self._rx_highest:   # node.ino:117
            raise nc.ReplayError("stale epoch, replay or duplicate")
        else:
            self._rx_highest = counter                                # node.ino:118
        return plaintext

    def reply_to(self, plaintext: bytes) -> str:
        """handleCommand, node.ino:207-220. The whole plaintext is compared with "ping"."""
        cmd = plaintext[:MAX_PT].split(b"\0")[0]                      # node.ino:209-212, C string
        text = cmd.decode("utf-8", errors="replace")
        if cmd == b"ping":                                            # node.ino:214
            return f"node {self.node_id}: pong"                       # node.ino:215
        return f"node {self.node_id}: ran '{text}'"[:MAX_PT]          # node.ino:217, nothing is run

    def send_line(self, line: str) -> bytes:
        """sendLine, node.ino:123-128: seal a line for the air."""
        return self.seal(line.encode("utf-8"))

    def receive(self, wire: bytes) -> list[bytes]:
        """onEspNowRecv, node.ino:222-228: the frames the node puts on the air for one frame it hears."""
        try:
            plaintext = self.open(wire)
        except (nc.NodeCryptoError, ValueError):
            return []                                                 # node.ino:227, dropped without a word
        self.commands.append(plaintext)
        return [self.send_line(self.reply_to(plaintext))]

    def online(self) -> bytes:
        """setup() announces itself, node.ino:264."""
        return self.send_line("online")
