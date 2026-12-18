"""Read only the installed public layout and save a non-flashable review locally."""

import hashlib
from pathlib import Path
from uuid import uuid4

from src.core import suicide_setup


def review(target: suicide_setup.SetupTarget) -> bytes:
    ready, _ = suicide_setup.dms_runtime_status()
    if not ready:
        raise RuntimeError("Protection runtime unavailable.")
    layout = suicide_setup.partitions_csv(target)
    return target.bundle(layout.read_bytes())


def digest(bundle: bytes) -> str:
    return hashlib.sha256(bundle).hexdigest()


def prepare(bundle: bytes, storage: Path) -> dict:
    directory = storage / "protection"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    reference = str(uuid4())
    with (directory / (reference + ".json")).open("xb") as output:
        output.write(bundle)
    return dict(bundleRef=reference, sha256=digest(bundle), flashable=False)
