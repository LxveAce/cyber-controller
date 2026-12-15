"""Validated local identity for public mesh messages."""

import json
import re
import secrets
from pathlib import Path

from ..field import files
from ..install import config_dir


def clean(value, max_bytes, *, colon=True):
    if not isinstance(value, str):
        raise ValueError("name must be text")
    result = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if not result or len(result.encode("utf-8")) > max_bytes or not colon and ":" in result:
        raise ValueError("invalid public name")
    return result


def clean_message(value):
    if not isinstance(value, str):
        raise ValueError("message must be text")
    return " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())


def _new():
    node = 0
    while node < 10 or node >= 0xFFFFFFFF or not node & 255:
        node = secrets.randbits(32)
    node_hex = f"{node:08x}"
    suffix = node_hex[len(node_hex) - 4:]
    return {"version": 1, "meshtastic": {"node": f"{node:08x}",
            "long_name": "Cyber Controller " + suffix, "short_name": suffix},
            "meshcore": {"name": "CC-" + secrets.token_hex(2)}}


def validate(data):
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("identity version")
    mt, mc = data.get("meshtastic"), data.get("meshcore")
    if not isinstance(mt, dict) or not isinstance(mc, dict):
        raise ValueError("identity fields")
    node = mt.get("node")
    if not isinstance(node, str) or not re.fullmatch(r"[0-9a-f]{8}", node):
        raise ValueError("identity node")
    number = int(node, 16)
    if number < 10 or number >= 0xFFFFFFFF or not number & 255:
        raise ValueError("identity node")
    return {"version": 1, "meshtastic": {"node": node,
            "long_name": clean(mt.get("long_name"), 39),
            "short_name": clean(mt.get("short_name"), 4)},
            "meshcore": {"name": clean(mc.get("name"), 31, colon=False)}}


def load(path=None):
    path = Path(path) if path is not None else config_dir() / "lora-identity.json"
    if path.exists():
        try:
            return validate(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, UnicodeError):
            original = path.read_bytes()
            for number in range(100):
                suffix = ".bad" if number == 0 else f".bad.{number}"
                bad = path.with_name(path.name + suffix)
                if not bad.exists():
                    part = bad.with_name(bad.name + ".part")
                    files.atomic_write(part, original)
                    files.promote(part, bad)
                    break
            else:
                raise ValueError("identity recovery copies full")
            identity = _new()
            files.atomic_write(path, json.dumps(identity, separators=(",", ":")).encode("utf-8"))
            return {**identity, "_regenerated": True}
    identity = _new()
    files.atomic_write(path, json.dumps(identity, separators=(",", ":")).encode("utf-8"))
    return identity


def save(identity, path=None):
    path = Path(path) if path is not None else config_dir() / "lora-identity.json"
    verified = validate(identity)
    files.atomic_write(path, json.dumps(verified, separators=(",", ":")).encode("utf-8"))
    return verified
