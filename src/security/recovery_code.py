"""The recovery code: a way through the access gate that needs neither the password nor the key.

A code is 26 random characters and 2 check characters, shown in seven groups of four::

    7KQ2-M9XA-04TZ-HC3D-V8NP-6YRW-B1EF

The alphabet is Crockford's base 32: the digits and the capitals without I, L, O and U, so that
no character can be taken for another when it is copied by hand. A typed O is read as 0 and a
typed I or L as 1. Spaces, dashes and lower case are accepted.

The random part is 130 bits. The check characters do not add to that. They are there so that a
mistyped code is told from a wrong one: a slip of the hand is caught here and never reaches the
gate, where it would count as a failed attempt.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Optional

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
RANDOM_CHARS, CHECK_CHARS, GROUP = 26, 2, 4
LENGTH = RANDOM_CHARS + CHECK_CHARS
_READ_AS = str.maketrans({"O": "0", "I": "1", "L": "1", "-": None, " ": None, "\t": None})


def _check(body: str) -> str:
    """The two characters that follow *body*: ten bits of a hash of it."""
    digest = hashlib.sha256(b"cyber-controller recovery code\0" + body.encode("ascii")).digest()
    ten_bits = int.from_bytes(digest[:2], "big") >> 6
    return ALPHABET[ten_bits >> 5] + ALPHABET[ten_bits & 31]


def new_code() -> str:
    """A fresh code, as it is shown: seven groups of four."""
    body = "".join(secrets.choice(ALPHABET) for _ in range(RANDOM_CHARS))
    whole = body + _check(body)
    return "-".join(whole[at:at + GROUP] for at in range(0, LENGTH, GROUP))


def as_read(typed: str) -> str:
    """What was typed, the way a code is read: upper case, O as 0, I and L as 1, and no spaces
    or dashes."""
    return typed.upper().translate(_READ_AS)


def _characters(typed) -> Optional[str]:
    """What was typed, as the characters of a code, when it has the length and alphabet of one."""
    if type(typed) is not str or len(typed) > 4 * LENGTH:
        return None
    characters = as_read(typed)
    if len(characters) != LENGTH or any(c not in ALPHABET for c in characters):
        return None
    return characters


def looks_like_one(typed) -> bool:
    """True when *typed* has the length and the alphabet of a code, right or mistyped."""
    return _characters(typed) is not None


def secret(typed) -> Optional[bytes]:
    """The bytes a code's verifier and vault slot are made from, or None when *typed* is not a
    well-formed code: the wrong length, a character outside the alphabet, or check characters
    that do not match, which is what a typing mistake looks like."""
    characters = _characters(typed)
    if characters is None or _check(characters[:RANDOM_CHARS]) != characters[RANDOM_CHARS:]:
        return None
    return characters.encode("ascii")
