"""Identity and digest for the exact Windows setup executable under check."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

APP_ID = "{8F3C2A14-7B6E-4D59-9C2A-CC0DEADBEEF1}"
APP_NAME = "Cyber Controller"
DIR_NAME = "CyberController"
APP_ID_PATTERN = re.compile(r"\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}")


@dataclass(frozen=True)
class Identity:
    app_id: str
    app_name: str
    dir_name: str
    version: str

    def validate(self) -> None:
        if not APP_ID_PATTERN.fullmatch(self.app_id):
            raise ValueError("the receipt has an invalid AppId")
        if not self.version or not self.app_name or not self.dir_name:
            raise ValueError("the receipt has an incomplete installer identity")
        if "\\" in self.dir_name or "/" in self.dir_name or self.dir_name in (".", ".."):
            raise ValueError("the receipt has an invalid installer folder name")
        if self.app_id != APP_ID and (self.app_name == APP_NAME or self.dir_name == DIR_NAME):
            raise ValueError("a test identity needs a distinct app name and folder name")
        if self.app_id == APP_ID and (self.app_name != APP_NAME or self.dir_name != DIR_NAME):
            raise ValueError("the production identity needs its production name and folder")


def production_identity(version: str) -> Identity:
    return Identity(APP_ID, APP_NAME, DIR_NAME, version)


def receipt_path(setup: Path) -> Path:
    return setup.with_suffix(setup.suffix + ".receipt.json")


def sha256(setup: Path) -> str:
    digest = hashlib.sha256()
    with setup.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_receipt(setup: Path, identity: Identity) -> Path:
    identity.validate()
    receipt = receipt_path(setup)
    receipt.write_text(json.dumps({"sha256": sha256(setup), **asdict(identity)}, indent=2),
                       encoding="utf-8")
    return receipt


def read_receipt(setup: Path) -> tuple[Identity, str]:
    try:
        content = json.loads(receipt_path(setup).read_text(encoding="utf-8"))
        if set(content) != {"sha256", "app_id", "app_name", "dir_name", "version"}:
            raise ValueError("the installer receipt has missing or unexpected fields")
        identity = Identity(*(content[key] for key in
                              ("app_id", "app_name", "dir_name", "version")))
        identity.validate()
        digest = content["sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("the installer receipt has an invalid SHA-256")
        if sha256(setup) != digest:
            raise ValueError("the installer executable differs from its receipt")
        return identity, digest
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"the installer has no verifiable receipt: {exc}") from exc
