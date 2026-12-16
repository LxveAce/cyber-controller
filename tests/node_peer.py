"""In-memory sensor with its own enrollment and data frame codecs."""
from __future__ import annotations

import base64
import hmac
import struct
from contextlib import contextmanager

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class Sensor:
    def __init__(self, node_id: int):
        self.node_id = node_id
        self._identity = struct.pack(">H", node_id)
        self._secret = None
        self._pending = None
        self.offers = 0
        self.envelope = b""

    @property
    def enrolled(self):
        return self._secret is not None

    def offer(self):
        self.offers += 1
        self._pending = X25519PrivateKey.generate()
        return self._identity + self._pending.public_key().public_bytes_raw()

    @contextmanager
    def install(self, envelope):
        private, self._pending = self._pending, None
        if private is None or len(envelope) != 92:
            raise ValueError("Missing offer or invalid envelope")
        self.envelope = envelope
        sender = X25519PublicKey.from_public_bytes(envelope[:32])
        offer = self._identity + private.public_key().public_bytes_raw()
        context = b"cc-node-enroll v1" + bytes([self.enrolled]) + offer + envelope[:32]
        wrapping = HKDF(hashes.SHA256(), 32, self._secret, context).derive(private.exchange(sender))
        candidate = AESGCM(wrapping).decrypt(envelope[32:44], envelope[44:], context)

        def direction(label):
            info = b"cc-node-link v1 " + label + b"|node=" + self._identity
            return AESGCM(HKDF(hashes.SHA256(), 32, None, info).derive(candidate))

        receive, send = direction(b"host->node"), direction(b"node->host")
        yield hmac.digest(candidate, b"cc-node-enroll v1 accepted" + offer + envelope, "sha256")
        self._secret = candidate
        self._receive, self._send = receive, send
        self._highest = -1
        self._counter = 0

    def receive(self, line):
        """Accept strictly increasing, authenticated host frames on this ordered link."""
        if not self.enrolled:
            return None
        try:
            raw = base64.b64decode(line, validate=True)
            if not 31 <= len(raw) <= 250 or raw[:3] != b"\x01" + self._identity:
                return None
            nonce = raw[3:15]
            payload = self._receive.decrypt(nonce, raw[15:], raw[:15])
        except (ValueError, InvalidTag):
            return None
        cursor = int.from_bytes(nonce, "big")
        if cursor <= self._highest:
            return None
        self._highest = cursor
        return payload

    def reply(self, data, *, node_id=None, version=1):
        identity = self.node_id if node_id is None else node_id
        header = struct.pack(">BHIQ", version, identity, 0, self._counter)
        self._counter += 1
        sealed = self._send.encrypt(header[3:], data, header)
        return base64.b64encode(header + sealed).decode("ascii")
