from __future__ import annotations

import json
import secrets
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from .model import SCAN_ID_RE, Scan, new_scan_id, scan_from_json, scan_to_json
from .nmap_xml import parse_nmap_xml
from .radio_model import Sighting, sightings_from_json, sightings_to_json


def _resolved(path: Path) -> Path:
    try:
        return path.resolve()
    except RuntimeError as error:
        raise ValueError("The scan path cannot be resolved.") from error


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except RecursionError as error:
        raise ValueError("The saved scan JSON is nested too deeply.") from error


def _atomic_write(path: Path, data: bytes):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _write_scan(folder: Path, scan: Scan):
    metadata = scan_to_json(scan)
    hosts = metadata.pop("hosts")
    for filename, data in (("hosts.json", hosts), ("scan.json", metadata)):
        _atomic_write(folder / filename, json.dumps(data, ensure_ascii=False).encode("utf-8"))


class ScanStore:
    def __init__(self, root: Path):
        self.root = _resolved(Path(root))
        self._live: set[str] = set()

    def _folder(self, scan_id: str) -> Path:
        if not isinstance(scan_id, str) or not SCAN_ID_RE.fullmatch(scan_id):
            raise ValueError("The scan ID is invalid.")
        folder = self.root / scan_id
        if _resolved(folder).parent != self.root or folder.is_symlink():
            raise ValueError("The scan folder must be a direct child of the scan store.")
        return folder

    def _file(self, scan_id: str, filename: str) -> Path:
        folder = self._folder(scan_id)
        path = folder / filename
        if _resolved(path).parent != _resolved(folder) or path.is_symlink():
            raise ValueError("The scan file must be inside its scan folder.")
        return path

    def _create(self, scan: Scan, raw_xml: bytes | None = None) -> Path:
        folder = self._folder(scan.id)
        if folder.exists():
            raise FileExistsError("A scan with this ID already exists.")
        self.root.mkdir(parents=True, exist_ok=True)
        staging = self.root / f"{scan.id}.tmp"
        staging.mkdir()
        try:
            _write_scan(staging, scan)
            if raw_xml is not None:
                _atomic_write(staging / "nmap.xml", raw_xml)
            staging.rename(folder)
        except BaseException:
            if _resolved(staging).parent == self.root and not staging.is_symlink():
                shutil.rmtree(staging)
            raise
        return folder

    def create(self, scan: Scan) -> Path:
        return self._create(scan)

    def save(self, scan: Scan, output: str | None = None) -> None:
        folder = self._folder(scan.id)
        _write_scan(folder, scan)
        if output is not None:
            _atomic_write(folder / "output.txt", output.encode("utf-8"))

    def mark_live(self, ids) -> None:
        self._live = set(ids)

    def _metadata(self, scan_id: str) -> dict:
        data = _read_json(self._file(scan_id, "scan.json"))
        scan = scan_from_json(data)
        if scan.id != scan_id:
            raise ValueError("The saved scan ID does not match its folder.")
        if scan.state == "running" and scan_id not in self._live:
            data["state"] = "interrupted"
        return data

    def list(self) -> list[Scan]:
        if not self.root.exists():
            return []
        scans = []
        for folder in self.root.iterdir():
            try:
                if SCAN_ID_RE.fullmatch(folder.name):
                    metadata = self._metadata(folder.name)
                    metadata.pop("hosts", None)
                    scans.append(scan_from_json(metadata))
            except (OSError, ValueError):
                continue
        return sorted(scans, key=lambda scan: scan.id, reverse=True)

    def load(self, scan_id: str) -> Scan:
        metadata = self._metadata(scan_id)
        metadata["hosts"] = _read_json(self._file(scan_id, "hosts.json"))
        return scan_from_json(metadata)

    def save_sightings(self, scan_id: str, sightings: list[Sighting], not_kept: int = 0) -> None:
        """What a radio survey saw, in its scan's folder."""
        data = json.dumps(sightings_to_json(sightings, not_kept), ensure_ascii=False)
        _atomic_write(self._file(scan_id, "sightings.json"), data.encode("utf-8"))

    def load_sightings(self, scan_id: str) -> tuple[list[Sighting], int]:
        """A survey's sightings and how many it could not keep. A scan that is no survey has
        no such file, and has none."""
        path = self._file(scan_id, "sightings.json")
        if not path.is_file():
            return [], 0
        return sightings_from_json(_read_json(path))

    def read_output(self, scan_id: str, offset: int = 0) -> tuple[str, int]:
        path = self._file(scan_id, "output.txt")
        if type(offset) is not int or offset < 0:
            raise ValueError("The output offset must be a nonnegative byte count.")
        try:
            with path.open("rb") as stream:
                stream.seek(offset)
                data = stream.read()
                return data.decode("utf-8", errors="replace"), stream.tell()
        except FileNotFoundError:
            return "", offset

    def raw_xml_path(self, scan_id: str) -> Path | None:
        path = self._file(scan_id, "nmap.xml")
        return path if path.is_file() else None

    def import_xml(self, data: bytes, label: str, now: datetime) -> Scan:
        scan = parse_nmap_xml(data)
        scan.label = label
        for _ in range(100):
            scan.id = new_scan_id(now, secrets.token_bytes(2))
            try:
                self._create(scan, data)
                return scan
            except FileExistsError:
                continue
        raise FileExistsError("A unique scan ID could not be allocated.")

    def delete(self, scan_id: str) -> None:
        shutil.rmtree(self._folder(scan_id))
        self._live.discard(scan_id)
