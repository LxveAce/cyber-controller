"""Wrap a fresh node key for a trusted, local enrollment adapter.

The adapter authenticates the physical endpoint and its one-use public key out of band.
A gateway line cannot establish this trust. Rotation also requires the current node key.
The transaction contract is for local simulation. A remote device would need durable
recovery across a power loss or an ambiguous commit.
"""
from __future__ import annotations

import hmac
import os
from contextlib import AbstractContextManager, contextmanager
from typing import Iterator, Protocol

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.core.node_crypto import KEY_LEN

_DOMAIN = b"cc-node-enroll v1"


class EnrollmentAdapter(Protocol):
    def offer(self) -> bytes:
        """Return the trusted node ID (u16 big-endian) and a fresh X25519 public key."""
        ...

    def install(self, envelope: bytes) -> AbstractContextManager[bytes]:
        """Consume the offer and yield a key confirmation. Publish only on clean exit.
        Any exception, including a failed exit, must leave the prior key and counters active.
        """
        ...


@contextmanager
def deliver_key(
    adapter: EnrollmentAdapter, node_id: int, key: bytes, previous: bytes | None,
) -> Iterator[None]:
    """Keep the peer's replacement provisional until the caller saves its vault record."""
    offer = adapter.offer()
    if len(offer) != 34 or offer[:2] != node_id.to_bytes(2, "big"):
        raise ValueError("Unexpected enrollment identity")

    peer = X25519PublicKey.from_public_bytes(offer[2:])
    private = X25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    context = _DOMAIN + bytes([previous is not None]) + offer + public
    wrapping = HKDF(
        algorithm=hashes.SHA256(), length=KEY_LEN, salt=previous, info=context,
    ).derive(private.exchange(peer))
    nonce = os.urandom(12)
    envelope = public + nonce + AESGCM(wrapping).encrypt(nonce, key, context)
    expected = hmac.digest(key, _DOMAIN + b" accepted" + offer + envelope, "sha256")
    with adapter.install(envelope) as receipt:
        if not hmac.compare_digest(expected, receipt):
            raise ValueError("Sensor did not confirm the new key")
        yield
