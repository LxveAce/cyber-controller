"""
SD-card imaging backend for Raspberry Pi-based devices (Pwnagotchi, RaspyJack, Kali ARM).

Downloads compressed .img archives from GitHub releases, decompresses them in a streaming
fashion (never loads the full image into RAM), and writes block-level to a removable SD card.
Cross-platform: Windows via ctypes PhysicalDriveN, Linux/macOS by opening the device node.

Safety invariants enforced BEFORE any write:
  * The write takes the DriveTarget the drive picker returned; the drive is listed again and
    must still match it.
  * Target must be a removable drive, never a system or boot disk.
  * Target must be < 256 GB (SD card sanity check).
  * Caller must pass confirmed=True (no accidental writes).
"""

import ctypes
import errno
import gzip
import hashlib
import json
import logging
import lzma
import os
import re
import stat
import subprocess
import tempfile
import threading
import urllib.parse
import uuid
import zipfile
from contextlib import ExitStack
from dataclasses import dataclass, fields
from pathlib import Path
from subprocess import TimeoutExpired
from typing import BinaryIO, Callable, Dict, List, Mapping, Optional, Tuple

import requests

from src.core import host_platform as platform
from src.core import kept_files
from src.core.storage import paths

log = logging.getLogger(__name__)
Line = Callable[[str], None]

# A 1 MiB chunk keeps progress updates frequent without slowing the transfer.
_CHUNK = 1 << 20

# SD card sanity ceiling: refuse to write to anything >= 256 GB
_MAX_SD_BYTES = 256 * (1 << 30)

_ALLOWED_HOSTS = frozenset((
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "kali.download",
))
_ALLOWED_HOST_SUFFIXES = (".githubusercontent.com", ".kali.download")


def _host_allowed(host: Optional[str]) -> bool:
    """True if host is on the allowlist or matches a suffix."""
    if not host:
        return False
    h = host.lower().split("@")[-1].split(":")[0]
    if h in _ALLOWED_HOSTS:
        return True
    return any(h.endswith(s) for s in _ALLOWED_HOST_SUFFIXES)


def _require_allowed_url(url: str) -> str:
    """Validate url is https to an allowlisted host; raise ValueError otherwise."""
    if not isinstance(url, str) or not url:
        raise ValueError("refusing empty/invalid download URL")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        raise ValueError(f"refusing non-https URL scheme {parts.scheme!r}: {url!r}")
    if not _host_allowed(parts.hostname):
        raise ValueError(f"refusing URL to non-allowlisted host {parts.hostname!r}: {url!r}")
    return url


def _safe_filename(name: str) -> str:
    """Reject path-traversal in a downloaded file name (mirrors flasher._safe_cache_name)."""
    if not isinstance(name, str) or name in ("", ".", ".."):
        raise ValueError(f"refusing unsafe file name: {name!r}")
    if os.path.basename(name) != name:
        raise ValueError(f"refusing non-basename file name: {name!r}")
    if os.path.isabs(name):
        raise ValueError(f"refusing absolute file name: {name!r}")
    drive, _ = os.path.splitdrive(name)
    if drive:
        raise ValueError(f"refusing file name with drive/UNC prefix: {name!r}")
    norm = name.replace(chr(92), "/")
    if ".." in norm.split("/") or "/" in norm:
        raise ValueError(f"refusing file name with path separator/'..': {name!r}")
    return name


PI_IMAGE_PROFILES: Dict[str, Dict] = {
    "pwnagotchi": {
        "id": "pwnagotchi",
        "label": "Pwnagotchi (jayofelony)",
        "repo": "jayofelony/pwnagotchi",
        "file_pattern": r"pwnagotchi.*\.img\.(xz|gz|zip)$",
    },
    "raspyjack": {
        "id": "raspyjack",
        "label": "RaspyJack (7h30th3r0n3)",
        "repo": "7h30th3r0n3/Raspyjack",
        "file_pattern": r".*\.(img|img\.xz|img\.gz|zip)$",
    },
    "kali-arm": {
        "id": "kali-arm",
        "label": "Kali Linux ARM64",
        "repo": None,
        "download_url": "https://kali.download/arm-images/",
        "file_pattern": r"kali-linux.*arm64.*\.img\.xz$",
    },
}


def list_pi_profiles() -> List[Tuple[str, str]]:
    """Return [(id, label) ...] for every registered Pi image profile."""
    return [(p["id"], p["label"]) for p in PI_IMAGE_PROFILES.values()]


def get_pi_profile(profile_id: str) -> Dict:
    """Return the profile dict for an id (raises KeyError on unknown id)."""
    return PI_IMAGE_PROFILES[profile_id]


_UA = {"User-Agent": "universal-flasher"}


def _github_release_assets(repo: str) -> Tuple[str, List[Dict]]:
    """GET /repos/{repo}/releases/latest and return (tag, [{name, url, size}, ...])."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    _require_allowed_url(api_url)
    resp = requests.get(api_url, headers=_UA, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    tag = data.get("tag_name", "latest")
    assets = []
    for a in data.get("assets", []):
        url = a.get("browser_download_url", "")
        if url:
            _require_allowed_url(url)
        assets.append({
            "name": a.get("name", ""),
            "url": url,
            "size": a.get("size", 0),
        })
    return tag, assets


def discover_images(profile_id: str, on_line: Line) -> List[Dict]:
    """Return downloadable image assets for a Pi profile, filtered by file_pattern."""
    prof = get_pi_profile(profile_id)
    pat = re.compile(prof["file_pattern"], re.IGNORECASE)
    if prof.get("repo"):
        on_line(f"[sd] querying latest release for {prof['repo']}...")
        tag, assets = _github_release_assets(prof["repo"])
        on_line(f"[sd] release {tag}: {len(assets)} asset(s)")
        matched = [a for a in assets if pat.search(a["name"])]
        on_line(f"[sd] {len(matched)} image(s) match pattern")
        return matched
    on_line(f"[sd] {prof['label']}: no GitHub release — use download_url directly")
    return []


def download_image(url: str, dest_dir: str, on_line: Line,
                   on_progress: Optional[Callable[[float], None]] = None) -> str:
    """Download url into dest_dir with streaming progress. Returns the local path."""
    _require_allowed_url(url)
    os.makedirs(dest_dir, exist_ok=True)
    name = _safe_filename(url.rsplit("/", 1)[-1].split("?")[0])
    dest = os.path.join(dest_dir, name)
    real_dir = os.path.realpath(dest_dir)
    real_dest = os.path.realpath(dest)
    if not (real_dest == os.path.join(real_dir, name) or real_dest.startswith(real_dir + os.sep)):
        raise ValueError(f"refusing download dest that escapes the cache dir: {dest!r}")
    on_line(f"[download] {name}")
    resp = requests.get(url, headers=_UA, stream=True, timeout=60,
                        allow_redirects=False)
    max_redirects = 10
    for _ in range(max_redirects):
        if not (resp.is_redirect or resp.is_permanent_redirect):
            break
        redirect_url = resp.headers.get("Location", "")
        _require_allowed_url(redirect_url)
        resp = requests.get(redirect_url, headers=_UA, stream=True, timeout=60,
                            allow_redirects=False)
    else:
        if resp.is_redirect or resp.is_permanent_redirect:
            raise ValueError(f"too many redirects (>{max_redirects}) downloading {url!r}")
    resp.raise_for_status()
    written = save_download(resp, dest, on_progress)
    on_line(f"[download] {written} bytes -> {dest}")
    return dest


def _publish(dest: str, fill: Callable[[BinaryIO], None]) -> None:
    """Have *fill* write into a new temporary file beside *dest*, then move it to *dest* whole.

    *fill* gets the file ``mkstemp`` opened, and nothing is opened by its name before the move:
    a link put in its place in between would turn a write by root onto the file it points at.
    Another job may be reading *dest*; it never sees a truncated or half-written file. What
    *fill* raises leaves *dest* as it was."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest) or ".",
                               prefix=os.path.basename(dest) + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            fill(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError as exc:
            log.warning("could not remove the unfinished file %s: %s", tmp, exc)
        raise


def save_download(resp, dest: str, on_progress: Optional[Callable[[float], None]] = None, *,
                  require_length: bool = False,
                  cancelled: Optional[Callable[[], bool]] = None) -> int:
    """Save the body of the streamed response *resp* to *dest* and return its byte count.

    *dest* appears only once the whole body is in. A body whose length differs from its
    content-length fails with both numbers: iter_content can stop early without raising."""
    total = int(resp.headers.get("content-length", 0) or 0)
    if require_length and total <= 0:
        raise ValueError("download has no known content length")
    written = 0

    def fill(f: BinaryIO) -> None:
        nonlocal written
        for chunk in resp.iter_content(chunk_size=_CHUNK):
            if cancelled and cancelled():
                raise RuntimeError("download cancelled before writing")
            f.write(chunk)
            written += len(chunk)
            if on_progress and total > 0:
                on_progress(min(written / total, 1.0))
        if total and written != total:
            raise ValueError(f"incomplete download: got {written} of {total} bytes")

    _publish(dest, fill)
    return written


def _copy_out(fin, fout: BinaryIO, on_progress: Optional[Callable[[float], None]],
              total: int) -> None:
    written = 0
    for chunk in iter(lambda: fin.read(_CHUNK), b""):
        fout.write(chunk)
        written += len(chunk)
        if on_progress and total > 0:
            on_progress(min(written / total, 1.0))


def _decompress_xz(src: str, fout: BinaryIO, on_line: Line,
                   on_progress: Optional[Callable[[float], None]] = None) -> None:
    """Decompress .xz into *fout*, streaming chunk-by-chunk."""
    on_line(f"[decompress] xz: {os.path.basename(src)}")
    # The compressed size is a rough measure of the image; progress is clamped to 1.0.
    with lzma.open(src, "rb") as fin:
        _copy_out(fin, fout, on_progress, os.path.getsize(src) * 3)


def _decompress_gz(src: str, fout: BinaryIO, on_line: Line,
                   on_progress: Optional[Callable[[float], None]] = None) -> None:
    """Decompress .gz into *fout*, streaming chunk-by-chunk."""
    on_line(f"[decompress] gz: {os.path.basename(src)}")
    with gzip.open(src, "rb") as fin:
        _copy_out(fin, fout, on_progress, os.path.getsize(src) * 3)


def _decompress_zip(src: str, fout: BinaryIO, on_line: Line,
                    on_progress: Optional[Callable[[float], None]] = None) -> None:
    """Extract the first .img of a zip archive into *fout*, streaming."""
    on_line(f"[decompress] zip: {os.path.basename(src)}")
    with zipfile.ZipFile(src, "r") as zf:
        imgs = [n for n in zf.namelist() if n.lower().endswith(".img")]
        if not imgs:
            raise ValueError(f"no .img file found inside {src}")
        img_name = imgs[0]
        total = zf.getinfo(img_name).file_size
        on_line(f"[decompress] extracting {img_name} ({total} bytes)")
        with zf.open(img_name) as fin:
            _copy_out(fin, fout, on_progress, total)


class _Hashing:
    """A binary file that also takes the SHA-256 and the length of what is written to it."""

    def __init__(self, f: BinaryIO):
        self._f = f
        self.sha256 = hashlib.sha256()
        self.size = 0

    def write(self, data: bytes) -> int:
        self.sha256.update(data)
        self.size += len(data)
        return self._f.write(data)


def decompress(src: str, dest_dir: str, on_line: Line,
               on_progress: Optional[Callable[[float], None]] = None) -> str:
    """Auto-detect compression and decompress src into dest_dir. Returns .img path."""
    os.makedirs(dest_dir, exist_ok=True)
    base = os.path.basename(src)
    # Match discover_images() case-insensitively so a downloaded .IMG.XZ still opens. Slice the
    # original name to preserve its case.
    low = base.lower()
    if low.endswith(".img.xz"):
        img_name = base[:-3]
    elif low.endswith(".img.gz"):
        img_name = base[:-3]
    elif low.endswith(".zip"):
        img_name = base[:-4] + ".img"
    elif low.endswith(".img"):
        on_line("[decompress] already an .img, no decompression needed")
        return src
    else:
        raise ValueError(f"unsupported archive format: {base}")
    dest = os.path.join(dest_dir, _safe_filename(img_name))
    if low.endswith(".img.xz"):
        unpack = _decompress_xz
    elif low.endswith(".img.gz"):
        unpack = _decompress_gz
    else:
        unpack = _decompress_zip
    # Jobs on different cards can write the same image at once. One unpacks while the other
    # waits, then finds the finished image and reuses it. The card is checked against this
    # same file afterwards, so a reused image is hashed again and must be what was unpacked.
    with _image_lock(dest):
        archive = _sha256_of(src)
        stamp_path = dest + ".source"
        stamp = _read_stamp(stamp_path)
        if stamp.get("archive") == archive and os.path.isfile(dest):
            if (os.path.getsize(dest) == stamp.get("size")
                    and _sha256_of(dest) == stamp.get("image")):
                on_line(f"[decompress] {os.path.basename(dest)} is already unpacked from "
                        "this archive")
                return dest
            on_line(f"[decompress] {os.path.basename(dest)} changed since it was unpacked; "
                    "unpacking it again")
        if os.path.exists(stamp_path):
            os.unlink(stamp_path)
        image: Dict[str, object] = {}

        def fill(f: BinaryIO) -> None:
            out = _Hashing(f)
            unpack(src, out, on_line, on_progress)
            image.update(image=out.sha256.hexdigest(), size=out.size)

        _publish(dest, fill)
        record = json.dumps({"archive": archive, **image}).encode("ascii")
        _publish(stamp_path, lambda f: f.write(record))
    on_line(f"[decompress] -> {dest} ({os.path.getsize(dest)} bytes)")
    return dest


_IMAGE_LOCKS: Dict[str, threading.Lock] = {}
_IMAGE_LOCKS_GUARD = threading.Lock()


def _image_lock(path: str) -> threading.Lock:
    key = os.path.normcase(os.path.realpath(path))
    with _IMAGE_LOCKS_GUARD:
        return _IMAGE_LOCKS.setdefault(key, threading.Lock())


def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_stamp(path: str) -> Dict:
    """What the stamp beside an unpacked image says it was unpacked from; empty when there is
    no stamp or it cannot be read, which unpacks the image again."""
    try:
        with open(path, "r", encoding="ascii") as fh:
            stamp = json.loads(fh.read())
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        log.warning("unreadable stamp %s, unpacking again: %s", path, exc)
        return {}
    return stamp if isinstance(stamp, dict) else {}


def _medium_id(disk_id, volumes) -> str:
    parts = [str(disk_id).strip()] if disk_id not in (None, "", 0) else []
    parts.extend(str(value).strip() for value in volumes if value not in (None, "", 0))
    if not parts:
        return ""
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _normalize_disk_id(value) -> str:
    if isinstance(value, int):
        return f"{value:08x}" if value else ""
    return str(value or "").strip("{} ").removeprefix("0x").lower()


def raw_write_permission_reason() -> Optional[str]:
    if platform.system() not in ("Linux", "Darwin"):
        return None
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0:
        return ("Writing an OS image needs this app to run with administrator rights "
                "on this system.")
    return None


def _disk_id_from_header(header: bytes, expected_disk_id: Optional[str] = None) -> str:
    if expected_disk_id and len(expected_disk_id) == 8 and all(
            char in "0123456789abcdef" for char in expected_disk_id.lower()):
        if len(header) >= 512 and header[510:512] == b"\x55\xaa":
            return _normalize_disk_id(int.from_bytes(header[440:444], "little"))
        return ""
    if len(header) >= 584 and header[512:520] == b"EFI PART":
        return str(uuid.UUID(bytes_le=header[568:584]))
    if len(header) >= 512 and header[510:512] == b"\x55\xaa":
        return _normalize_disk_id(int.from_bytes(header[440:444], "little"))
    return ""


def _detect_sd_windows(on_line: Line) -> List[Dict]:
    """List removable disk drives on Windows via WMI/PowerShell."""
    cards: List[Dict] = []
    # Get-Disk lacks a reliable MediaType. Check BusType and exclude system and boot disks.
    ps_cmd = (
        "$winDisks = @(Get-CimInstance Win32_DiskDrive -ErrorAction SilentlyContinue); "
        "Get-Disk | Where-Object { $_.BusType -ne 'NVMe' -and $_.BusType -ne 'SATA' -and $_.BusType -ne 'RAID' } "
        "| ForEach-Object { $disk = $_; $win = @($winDisks | Where-Object { "
        "$_.Index -eq $disk.Number })[0]; "
        "$labels = @(); $labelsKnown = $true; "
        "try { $parts = @(Get-Partition -DiskNumber $disk.Number -ErrorAction Stop); "
        "$volumeIds = @(); $volumePaths = @(); foreach ($part in $parts) { "
        "$volume = $part | Get-Volume -ErrorAction Stop; "
        "$volumeIds += @($part.Guid, $volume.UniqueId); "
        "if ($volume.Path) { $volumePaths += $volume.Path } "
        "else { $labelsKnown = $false }; "
        "if ($volume.FileSystemLabel) { $labels += $volume.FileSystemLabel } "
        "else { $labels += '(unlabeled)' } } } "
        "catch { $labelsKnown = $disk.PartitionStyle -eq 'RAW' }; "
        "[pscustomobject]@{ Number=$disk.Number; FriendlyName=$disk.FriendlyName; "
        "Size=$disk.Size; BusType=$disk.BusType; PartitionStyle=$disk.PartitionStyle; "
        "IsSystem=$disk.IsSystem; "
        "IsBoot=$disk.IsBoot; IsOffline=$disk.IsOffline; "
        "MediaType=$win.MediaType; Capabilities=@($win.Capabilities); "
        "UniqueId=$disk.UniqueId; SerialNumber=$disk.SerialNumber; "
        "DiskGuid=$disk.Guid; DiskSignature=$disk.Signature; "
        "VolumeIds=$volumeIds; VolumePaths=$volumePaths; "
        "VolumeLabels=$labels; LabelsKnown=$labelsKnown } } "
        "| ConvertTo-Json -Compress -Depth 4"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            on_line(f"[sd] PowerShell disk query failed: {r.stderr.strip()}")
            return cards
        text = r.stdout.strip()
        if not text:
            return cards
        data = json.loads(text)
        if isinstance(data, dict):
            data = [data]
        # Built-in readers report SD or MMC. External readers report USB. Treat other buses as
        # fixed disks to keep them out of the write list.
        removable_buses = ("USB", "SD", "MMC")
        for d in data:
            num = d.get("Number")
            if num is None:
                continue
            size = d.get("Size", 0)
            name = d.get("FriendlyName", f"Disk {num}")
            bus = d.get("BusType", "")
            # Never offer a system or boot disk, even over USB. A raw write would destroy the
            # running system.
            if d.get("IsSystem") or d.get("IsBoot"):
                continue
            removable = bus in removable_buses
            if not removable:
                continue
            if size and size >= _MAX_SD_BYTES:
                continue
            labels = d.get("VolumeLabels") or []
            if isinstance(labels, str):
                labels = [labels]
            volume_ids = d.get("VolumeIds") or []
            if isinstance(volume_ids, str):
                volume_ids = [volume_ids]
            volume_paths = d.get("VolumePaths") or []
            if isinstance(volume_paths, str):
                volume_paths = [volume_paths]
            disk_id = d.get("DiskGuid") or d.get("DiskSignature")
            media = str(d.get("MediaType") or "").lower()
            capabilities = d.get("Capabilities") or []
            reported_removable = "removable" in media or 7 in capabilities
            reported_fixed = "fixed" in media or "hard disk" in media
            fixed = None if reported_removable == reported_fixed else reported_fixed
            cards.append({
                "device": f"\\\\.\\PhysicalDrive{num}",
                "name": name,
                "size": size,
                "bus": bus,
                "removable": removable,
                "identity": str(d.get("UniqueId") or d.get("SerialNumber") or "").strip(),
                "medium_id": _medium_id(disk_id, volume_ids),
                "disk_id": _normalize_disk_id(disk_id),
                "volume_paths": [str(path).rstrip("\\") for path in volume_paths if path],
                "system": bool(d.get("IsSystem")),
                "boot": bool(d.get("IsBoot")),
                "fixed": fixed,
                "labels": [str(label) for label in labels],
                "labels_known": (d.get("LabelsKnown") is True or
                                 (d.get("PartitionStyle") == "RAW" and not labels)),
            })
    except Exception as e:
        on_line(f"[sd] Windows disk detection error: {e}")
    return cards


def _detect_sd_linux(on_line: Line) -> List[Dict]:
    """List removable block devices on Linux via lsblk."""
    cards: List[Dict] = []
    try:
        r = subprocess.run(
            ["lsblk", "-J", "-b", "-o",
             "NAME,SIZE,RM,TYPE,TRAN,MODEL,SERIAL,WWN,PTUUID,UUID,PARTUUID,MOUNTPOINTS,LABEL,FSTYPE"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            on_line(f"[sd] lsblk failed: {r.stderr.strip()}")
            return cards
        data = json.loads(r.stdout)
        for dev in data.get("blockdevices", []):
            if dev.get("type") != "disk":
                continue
            rm = dev.get("rm")
            # rm can be bool, int, or string "1"/"0"/"true"/"false" depending on lsblk version
            if isinstance(rm, str):
                removable = rm.lower() in ("1", "true")
            else:
                removable = bool(rm)
            tran = (dev.get("tran") or "").lower()
            # accept removable disks, or USB-connected disks (card readers)
            if not removable and tran != "usb":
                continue
            size = int(dev.get("size") or 0)
            if size >= _MAX_SD_BYTES:
                continue
            name = dev.get("model") or dev.get("name", "")
            descendants = list(dev.get("children") or [])
            for child in descendants:
                descendants.extend(child.get("children") or [])
            mountpoints = [mount for part in [dev, *descendants]
                           for mount in (part.get("mountpoints") or [])]
            cards.append({
                "device": f"/dev/{dev['name']}",
                "name": name.strip(),
                "size": size,
                "bus": tran,
                "removable": True,
                "identity": str(dev.get("wwn") or dev.get("serial") or "").strip(),
                "medium_id": _medium_id(dev.get("ptuuid"),
                                        [value for part in descendants
                                         for value in (part.get("partuuid"), part.get("uuid"))]),
                "disk_id": _normalize_disk_id(dev.get("ptuuid")),
                "system": "/" in mountpoints,
                "boot": any(m in ("/", "/boot", "/boot/efi") for m in mountpoints),
                "fixed": not removable,
                "labels": [str(part.get("label") or "(unlabeled)") for part in descendants
                           if part.get("fstype")],
                "labels_known": True,
            })
    except Exception as e:
        on_line(f"[sd] Linux disk detection error: {e}")
    return cards


def _detect_sd_macos(on_line: Line) -> List[Dict]:
    """List removable disk devices on macOS via diskutil."""
    cards: List[Dict] = []
    try:
        r = subprocess.run(
            ["diskutil", "list", "-plist", "external"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            on_line(f"[sd] diskutil failed: {r.stderr.strip()}")
            return cards
        import plistlib
        plist = plistlib.loads(r.stdout.encode("utf-8"))
        whole_disks = plist.get("WholeDisks", [])
        details = {part.get("DeviceIdentifier"): part
                   for part in plist.get("AllDisksAndPartitions", [])}
        for disk_id in whole_disks:
            if details.get(disk_id, {}).get("APFSPhysicalStores"):
                continue
            dev = f"/dev/{disk_id}"
            info_r = subprocess.run(
                ["diskutil", "info", "-plist", disk_id],
                capture_output=True, text=True, timeout=10,
            )
            if info_r.returncode != 0:
                continue
            info = plistlib.loads(info_r.stdout.encode("utf-8"))
            size = info.get("TotalSize", info.get("Size", 0))
            removable = info.get("Removable", info.get("RemovableMedia", False))
            name = info.get("MediaName", disk_id)
            partitions = details.get(disk_id, {}).get("Partitions", [])
            apfs_parts = {part.get("DeviceIdentifier") for part in partitions
                          if "APFS" in str(part.get("Content", ""))}
            containers = [part for part in details.values()
                          if any(store.get("DeviceIdentifier") in apfs_parts
                                 for store in part.get("APFSPhysicalStores", []))]
            apfs_volumes = [volume for container in containers
                            for volume in container.get("APFSVolumes", [])]
            mounts = [part.get("MountPoint") for part in [*partitions, *apfs_volumes]]
            if size >= _MAX_SD_BYTES:
                continue
            # only offer removable or external media
            if not (removable or info.get("Internal", True) is False):
                continue
            cards.append({
                "device": dev,
                "name": name,
                "size": size,
                "bus": info.get("BusProtocol", ""),
                "removable": True,
                "identity": str(info.get("SerialNumber") or info.get("MediaUUID") or "").strip(),
                "medium_id": _medium_id(info.get("MediaUUID"),
                                        [part.get("PartitionUUID") or part.get("VolumeUUID")
                                         for part in [*partitions, *apfs_volumes]]),
                "disk_id": _normalize_disk_id(info.get("DiskUUID")),
                "system": "/" in mounts,
                "boot": any(m in ("/", "/boot", "/boot/efi") for m in mounts),
                "fixed": not bool(removable),
                "labels": [str(part.get("VolumeName") or "(unlabeled)")
                           for part in [*partitions, *apfs_volumes]
                           if part.get("VolumeName") or part.get("MountPoint")],
                "labels_known": disk_id in details and not apfs_parts,
                "unavailable_reason": ("APFS volumes and boot status are not verified on this Mac"
                                       if apfs_parts else ""),
            })
    except Exception as e:
        on_line(f"[sd] macOS disk detection error: {e}")
    return cards


def detect_sd_cards(on_line: Line) -> List[Dict]:
    """Return a list of removable SD-card-sized drives. Each dict has:
    device, name, size, bus, removable."""
    system = platform.system()
    on_line(f"[sd] scanning for removable drives ({system})...")
    if system == "Windows":
        cards = _detect_sd_windows(on_line)
    elif system == "Linux":
        cards = _detect_sd_linux(on_line)
    elif system == "Darwin":
        cards = _detect_sd_macos(on_line)
    else:
        on_line(f"[sd] unsupported platform: {system}")
        cards = []
    on_line(f"[sd] found {len(cards)} candidate drive(s)")
    for c in cards:
        size_gb = c["size"] / (1 << 30) if c["size"] else 0
        on_line(f"  {c['device']}  {c['name']}  {size_gb:.1f} GB  [{c['bus']}]")
    return cards


@dataclass(frozen=True, slots=True)
class DriveTarget:
    """A drive as the picker listed it when the person chose it. A raw write takes one of
    these: the drive is listed again and must still match it before anything is opened.

    So nothing may change it on the way. It has slots because ``vars`` of a record without them is
    the record itself and can be written to, and it takes no value that can be changed."""

    device: str
    name: str
    size: int
    bus: str
    removable: bool
    identity: str
    medium_id: str
    disk_id: str
    system: bool
    boot: bool
    fixed: Optional[bool]
    labels: Tuple[str, ...]
    labels_known: bool

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name == "fixed":
                good = value is None or type(value) is bool
            elif field.name == "labels":
                good = type(value) is tuple and all(type(label) is str for label in value)
            else:
                # Not isinstance: True is an int.
                good = type(value) is field.type
            if not good:
                raise ValueError(f"drive {field.name} is not what a drive listing gives; "
                                 "list the drives again")

    @classmethod
    def from_card(cls, card: Mapping) -> "DriveTarget":
        """The record for one entry of :func:`detect_sd_cards`."""
        if isinstance(card, cls):
            return card
        return cls(
            device=str(card["device"]),
            name=str(card.get("name") or ""),
            size=int(card.get("size") or 0),
            bus=str(card.get("bus") or ""),
            removable=bool(card.get("removable")),
            identity=str(card.get("identity") or ""),
            medium_id=str(card.get("medium_id") or ""),
            disk_id=str(card.get("disk_id") or ""),
            system=bool(card.get("system")),
            boot=bool(card.get("boot")),
            fixed=card.get("fixed"),
            labels=tuple(str(label) for label in card.get("labels") or ()),
            labels_known=card.get("labels_known") is True,
        )


_SAME_DRIVE_FIELDS = ("identity", "medium_id", "disk_id", "size", "bus", "system", "boot",
                      "fixed", "labels", "labels_known")


def _validate_write_target(target: DriveTarget, cards: List[Dict]) -> Dict:
    """Return the listed card that is still the drive *target* names, or raise."""
    listed = [c for c in cards if c.get("device") == target.device]
    if len(listed) != 1:
        raise ValueError(f"device {target.device!r} not found once among detected removable "
                         "drives — re-scan first")
    card = listed[0]
    now = DriveTarget.from_card(card)
    if target.system or target.boot or now.system or now.boot:
        raise ValueError(f"refusing a system or boot drive: {target.device}")
    if not now.identity:
        raise ValueError("drive identity is unavailable")
    for field in _SAME_DRIVE_FIELDS:
        if getattr(now, field) != getattr(target, field):
            raise ValueError(f"drive {field} changed since selection")
    if not now.removable:
        raise ValueError(f"refusing to write to non-removable drive: {target.device}")
    if now.size and now.size >= _MAX_SD_BYTES:
        raise ValueError(f"refusing to write: drive size {now.size} exceeds 256 GB limit")
    return card


def _open_device(path: str) -> int:
    """Open the raw device *path* for reading and writing and return its descriptor."""
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0)
    if platform.system() == "Linux":
        # On a block device O_EXCL makes the kernel refuse the open while any partition of the
        # disk is mounted or held, so the disk the computer runs from cannot be opened for this
        # write whatever the listing said.
        flags |= os.O_EXCL
    try:
        return os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.EBUSY:
            raise ValueError(f"{path} is mounted or held by the system; "
                             "nothing was written") from exc
        raise


def _device_size(fd: int, path: str) -> int:
    """The size in bytes of the disk open on *fd*. Raise when it is not a disk device."""
    mode = os.fstat(fd).st_mode
    if platform.system() == "Darwin":
        # /dev/rdiskN, the raw node written on macOS, is a character device, and seeking to
        # its end gives no size; the disk ioctls give the block size and count.
        if not stat.S_ISCHR(mode):
            raise ValueError(f"{path} is not a raw disk device; nothing was written")
        import fcntl
        import struct
        block = struct.unpack("I", fcntl.ioctl(fd, 0x40046418, b"\0" * 4))[0]
        count = struct.unpack("Q", fcntl.ioctl(fd, 0x40086419, b"\0" * 8))[0]
        return block * count
    if not stat.S_ISBLK(mode):
        raise ValueError(f"{path} is not a block device; nothing was written")
    size = os.lseek(fd, 0, os.SEEK_END)
    os.lseek(fd, 0, os.SEEK_SET)
    return size


def _write_direct(img_path: str, device: str, on_line: Line, *,
                  target: DriveTarget,
                  on_progress: Optional[Callable[[float], None]] = None,
                  on_open: Optional[Callable[[], None]] = None) -> int:
    """Write img to the raw *device* once the open device itself is shown to be *target*:
    a disk device, of the size listed, with the disk id listed. The path alone can name
    another disk by the time it is opened."""
    image_size = os.path.getsize(img_path)
    fd = _open_device(device)
    with os.fdopen(fd, "r+b", buffering=0) as fh:
        size = _device_size(fh.fileno(), device)
        if size != target.size:
            raise ValueError(f"{device} holds {size} bytes as opened, but the chosen drive "
                             f"held {target.size}; nothing was written")
        observed = _disk_id_from_header(fh.read(1024), target.disk_id)
        if observed != target.disk_id:
            raise ValueError("app read a different identity for this drive than the one "
                             "confirmed; the medium signature did not match; nothing was written")
        fh.seek(0)
        if on_open:
            on_open()
        written = 0
        with open(img_path, "rb") as image:
            for chunk in iter(lambda: image.read(4 * _CHUNK), b""):
                if fh.write(chunk) != len(chunk):
                    raise OSError("short raw write; drive is incomplete")
                written += len(chunk)
                if on_progress and image_size:
                    on_progress(min(written / image_size, 1.0))
        fh.flush()
        os.fsync(fh.fileno())
    on_line(f"[sd] wrote {written} bytes to {device}")
    return 0


def _linux_mounts(device: str) -> List[Tuple[str, str]]:
    """Each (partition, mount point) mounted from *device*, as lsblk lists them."""
    try:
        r = subprocess.run(["lsblk", "-J", "-o", "NAME,MOUNTPOINT", device],
                           capture_output=True, text=True, timeout=10)
    except (OSError, TimeoutExpired) as exc:
        raise ValueError(f"could not list the mounts on {device}: {exc}; "
                         "nothing was written") from exc
    if r.returncode != 0:
        raise ValueError(f"could not list the mounts on {device}: "
                         f"{(r.stderr or '').strip() or 'lsblk failed'}; nothing was written")
    try:
        nodes = list(json.loads(r.stdout).get("blockdevices") or [])
    except ValueError as exc:
        raise ValueError(f"could not read the mounts on {device}: {exc}; "
                         "nothing was written") from exc
    for node in nodes:
        nodes.extend(node.get("children") or [])
    return [(f"/dev/{node.get('name')}", node["mountpoint"])
            for node in nodes if node.get("mountpoint")]


def _unmount_or_refuse(device: str, on_line: Line) -> None:
    """Unmount every volume on *device*. Raise, naming what is still mounted and what the
    system said holds it, when any volume stays mounted: a raw write under a mounted volume
    is overwritten by the system's own writes afterwards."""
    if platform.system() == "Darwin":
        on_line(f"[sd] unmounting {device}...")
        try:
            r = subprocess.run(["diskutil", "unmountDisk", device],
                               capture_output=True, text=True, timeout=15)
        except (OSError, TimeoutExpired) as exc:
            raise ValueError(f"could not unmount {device}: {exc}; nothing was written") from exc
        if r.returncode != 0:
            said = " ".join(f"{r.stdout or ''} {r.stderr or ''}".split())
            raise ValueError(f"could not unmount {device}: {said or 'diskutil failed'}; "
                             "nothing was written")
        return
    on_line(f"[sd] unmounting partitions on {device}...")
    for part, mount in _linux_mounts(device):
        try:
            u = subprocess.run(["umount", mount], capture_output=True, text=True, timeout=10)
        except (OSError, TimeoutExpired) as exc:
            raise ValueError(f"could not unmount {part} at {mount}: {exc}; "
                             "nothing was written") from exc
        if u.returncode != 0:
            said = (u.stderr or u.stdout or "").strip() or f"umount exited {u.returncode}"
            raise ValueError(f"could not unmount {part} at {mount}: {said}; "
                             "nothing was written")
    # A partition mounted at two places, or mounted again by a desktop automounter, is still
    # mounted after its umount succeeded.
    left = _linux_mounts(device)
    if left:
        raise ValueError("still mounted after unmounting: "
                         + ", ".join(f"{part} at {mount}" for part, mount in left)
                         + "; nothing was written")


def _write_posix(img_path: str, device: str, on_line: Line,
                 on_progress: Optional[Callable[[float], None]] = None,
                 on_open: Optional[Callable[[], None]] = None, *,
                 target: DriveTarget) -> int:
    """Unmount *device* and write img to it on Linux or macOS. Returns exit code."""
    _unmount_or_refuse(device, on_line)
    # macOS: rdiskN is the raw (unbuffered) device.
    raw_dev = device.replace("/dev/disk", "/dev/rdisk") if platform.system() == "Darwin" else device
    return _write_direct(img_path, raw_dev, on_line, target=target,
                         on_progress=on_progress, on_open=on_open)


def _configure_kernel32(k) -> None:
    """Declare argtypes/restype on the raw-disk kernel32 calls so a pointer-sized HANDLE marshals
    correctly on 64-bit Windows. Without this, ctypes defaults each integer argument to a signed 32-bit
    ``c_int``, so a handle value above the 2^31 range raises ``OverflowError`` on the first WriteFile/
    ReadFile/DeviceIoControl — AFTER the device is open — leaking the locked/dismounted raw-disk handle.
    Idempotent (the kernel32 function objects are process-cached), so it's safe to call per write."""
    from ctypes import wintypes
    LPDWORD = ctypes.POINTER(wintypes.DWORD)
    HANDLE, DWORD, BOOL = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    k.CreateFileW.restype = HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, DWORD, DWORD, ctypes.c_void_p, DWORD, DWORD, HANDLE]
    k.DeviceIoControl.restype = BOOL
    k.DeviceIoControl.argtypes = [HANDLE, DWORD, ctypes.c_void_p, DWORD, ctypes.c_void_p, DWORD,
                                  LPDWORD, ctypes.c_void_p]
    k.WriteFile.restype = BOOL
    k.WriteFile.argtypes = [HANDLE, ctypes.c_void_p, DWORD, LPDWORD, ctypes.c_void_p]
    k.ReadFile.restype = BOOL
    k.ReadFile.argtypes = [HANDLE, ctypes.c_void_p, DWORD, LPDWORD, ctypes.c_void_p]
    k.FlushFileBuffers.restype = BOOL
    k.FlushFileBuffers.argtypes = [HANDLE]
    k.CloseHandle.restype = BOOL
    k.CloseHandle.argtypes = [HANDLE]


def _windows_disk_id(handle, kernel32, expected_disk_id: Optional[str] = None) -> str:
    from ctypes import wintypes

    seek = kernel32.SetFilePointerEx
    seek.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
    seek.restype = wintypes.BOOL
    header = ctypes.create_string_buffer(1024)
    read = ctypes.c_ulong(0)
    if not kernel32.ReadFile(handle, header, 1024, ctypes.byref(read), None) or read.value != 1024:
        raise OSError("could not read the medium signature through its write handle")
    if not seek(handle, 0, None, 0):
        raise OSError("could not reset the write handle after checking the medium")
    return _disk_id_from_header(header.raw, expected_disk_id)


def _write_windows_after_volume_locks(img_path: str, device: str, on_line: Line,
                                      on_progress: Optional[Callable[[float], None]] = None,
                                      on_open: Optional[Callable[[], None]] = None, *,
                                      expected_disk_id: str) -> int:
    """Write img to PhysicalDriveN on Windows using ctypes CreateFile + WriteFile."""
    img_size = os.path.getsize(img_path)
    on_line(f"[sd] writing {os.path.basename(img_path)} ({img_size} bytes) to {device}...")

    GENERIC_WRITE = 0x40000000
    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x1
    FILE_SHARE_WRITE = 0x2
    OPEN_EXISTING = 3
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    _configure_kernel32(kernel32)

    handle = kernel32.CreateFileW(
        device,
        GENERIC_READ | GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE:
        err = ctypes.GetLastError()
        on_line(f"[error] CreateFile failed for {device} (error {err})")
        on_line("[error] run as Administrator for raw disk access")
        return 1

    try:
        if _windows_disk_id(handle, kernel32, expected_disk_id) != expected_disk_id:
            raise ValueError("app read a different identity for this drive than the one "
                             "confirmed; the medium signature did not match; nothing was written")
        if on_open:
            on_open()
        written_total = 0
        buf_size = 4 * _CHUNK  # 4 MiB aligned writes
        written_dword = ctypes.c_ulong(0)

        with open(img_path, "rb") as fin:
            while True:
                data = fin.read(buf_size)
                if not data:
                    break
                # pad last chunk to sector alignment (512 bytes)
                remainder = len(data) % 512
                if remainder:
                    data += b"\x00" * (512 - remainder)
                buf = ctypes.create_string_buffer(data)
                ok = kernel32.WriteFile(
                    handle, buf, len(data), ctypes.byref(written_dword), None,
                )
                if not ok:
                    err = ctypes.GetLastError()
                    on_line(f"[error] WriteFile failed at offset {written_total} (error {err})")
                    return 1
                # WriteFile can report success with a short count. The input has already
                # advanced, so continuing would leave a gap on the card.
                if written_dword.value != len(data):
                    on_line(f"[error] short write at offset {written_total}: wrote "
                            f"{written_dword.value} of {len(data)} bytes — aborting to avoid a corrupt card")
                    return 1
                written_total += written_dword.value
                if on_progress and img_size > 0:
                    on_progress(min(written_total / img_size, 1.0))

        kernel32.FlushFileBuffers(handle)
        on_line(f"[sd] wrote {written_total} bytes to {device}")
    finally:
        kernel32.CloseHandle(handle)

    return 0


def _write_windows(img_path: str, device: str, on_line: Line,
                   on_progress: Optional[Callable[[float], None]] = None,
                   on_open: Optional[Callable[[], None]] = None,
                   volume_paths: Optional[List[str]] = None, *,
                   expected_disk_id: str) -> int:
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    _configure_kernel32(kernel32)
    invalid = ctypes.c_void_p(-1).value
    with ExitStack() as locks:
        for path in volume_paths or []:
            handle = kernel32.CreateFileW(path, 0xC0000000, 0x3, None, 3, 0, None)
            if handle == invalid:
                on_line(f"[error] could not open volume {path} for locking")
                return 1
            locks.callback(kernel32.CloseHandle, handle)
            done = ctypes.c_ulong(0)
            for control in (0x00090018, 0x00090020):
                if not kernel32.DeviceIoControl(handle, control, None, 0, None, 0,
                                                ctypes.byref(done), None):
                    on_line(f"[error] could not lock and dismount volume {path}")
                    return 1
        return _write_windows_after_volume_locks(img_path, device, on_line, on_progress,
                                                 on_open=on_open,
                                                 expected_disk_id=expected_disk_id)


def write_image(img_path: str, target: DriveTarget, on_line: Line,
                on_progress: Optional[Callable[[float], None]] = None, *,
                confirmed: bool = False,
                on_open: Optional[Callable[[], None]] = None,
                before_open: Optional[Callable[[], None]] = None) -> int:
    """Write a raw .img to the drive *target* names. Returns 0 on success.

    Safety: *target* is the record the drive picker returned. The drive is listed again and
    must still be that drive, removable, and neither a system nor a boot disk. The confirmed
    parameter must be True — this is a destructive operation that overwrites the entire drive.

    *before_open* is called once the drive is checked again and takes the image, before
    anything on it is unmounted, locked, opened or started. What it raises ends the write
    with the drive untouched."""
    if not isinstance(target, DriveTarget):
        raise TypeError("write_image takes the DriveTarget the drive picker returned, "
                        f"not {type(target).__name__}")
    if not confirmed:
        raise ValueError("write_image requires confirmed=True — data on the target will be destroyed")
    if not os.path.isfile(img_path):
        raise FileNotFoundError(f"image not found: {img_path}")
    reason = raw_write_permission_reason()
    if reason:
        raise PermissionError(reason)

    card = _validate_write_target(target, detect_sd_cards(on_line))
    on_line(f"[sd] target confirmed: {card['name']} ({card['device']})")

    # Check capacity before opening the device. A partial write would destroy the start of the
    # card.
    img_size = os.path.getsize(img_path)
    if card.get("size") and img_size > card["size"]:
        raise ValueError(
            f"refusing to write: image is {img_size} bytes but target card {card['name']} is only "
            f"{card['size']} bytes — it will not fit. Use a larger card or a smaller image."
        )
    if before_open is not None:
        before_open()

    system = platform.system()
    if system == "Windows":
        # The Windows writer reads the disk id from the open handle; this code has no size
        # call for a handle, so the size is checked only against the second listing.
        return _write_windows(img_path, target.device, on_line, on_progress, on_open=on_open,
                              volume_paths=card.get("volume_paths") or [],
                              expected_disk_id=target.disk_id)
    if system in ("Linux", "Darwin"):
        return _write_posix(img_path, target.device, on_line, on_progress, on_open=on_open,
                            target=target)
    on_line(f"[error] unsupported platform for SD write: {system}")
    return 1


def sha256_file(path: str, on_line: Line,
                on_progress: Optional[Callable[[float], None]] = None) -> str:
    """Return lowercase hex SHA-256 of a file, streamed with progress."""
    size = os.path.getsize(path)
    on_line(f"[verify] hashing {os.path.basename(path)} ({size} bytes)...")
    h = hashlib.sha256()
    read_total = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
            read_total += len(chunk)
            if on_progress and size > 0:
                on_progress(min(read_total / size, 1.0))
    digest = h.hexdigest()
    on_line(f"[verify] SHA-256: {digest}")
    return digest


def _drop_block_cache(fd: int, length: int) -> None:
    """Try to evict cached pages so a verify read cannot miss a corrupt write by reading
    RAM. No effect without posix_fadvise and POSIX_FADV_DONTNEED (Windows and macOS).
    """
    fadvise = getattr(os, "posix_fadvise", None)
    dontneed = getattr(os, "POSIX_FADV_DONTNEED", None)
    if fadvise is None or dontneed is None:
        return
    try:
        fadvise(fd, 0, length, dontneed)
    except OSError:
        pass


def _hash_reader(reader, img_size: int, h, on_progress: Optional[Callable[[float], None]]) -> None:
    """Read exactly img_size bytes from a binary reader into hasher h, reporting fractional progress."""
    read_total = 0
    while read_total < img_size:
        data = reader.read(min(_CHUNK, img_size - read_total))
        if not data:
            break
        h.update(data)
        read_total += len(data)
        if on_progress and img_size > 0:
            on_progress(min(read_total / img_size, 1.0))


def _verify_read_via_sudo_dd(dev: str, img_size: int, h, on_progress, on_line: Line) -> bool:
    """On Linux a non-root caller cannot reopen the device after a privileged write.
    Stream img_size bytes from ``sudo dd`` into the hash with ``iflag=direct`` to bypass
    the cache and avoid a false verification failure.
    """
    blocks = (img_size + _CHUNK - 1) // _CHUNK
    argv = ["sudo", "dd", f"if={dev}", f"bs={_CHUNK}", f"count={blocks}", "iflag=direct"]
    on_line("[verify] reading back at write-privilege (sudo dd, cache bypassed)...")
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except (OSError, ValueError) as exc:
        on_line(f"[verify] privileged read-back failed to start ({exc}); run the imaging as root to verify")
        return False
    stdout = proc.stdout
    if stdout is not None:
        _hash_reader(stdout, img_size, h, on_progress)
        # dd rounds up to whole MiB blocks. Drain the extra bytes so SIGPIPE doesn't turn a good
        # write into a verification failure.
        for _ in iter(lambda: stdout.read(_CHUNK), b""):
            pass
        stdout.close()
    proc.wait()
    if proc.returncode:
        on_line(f"[verify] privileged read-back (sudo dd) exited {proc.returncode}")
        return False
    return True


def verify_write(img_path: str, device: str, on_line: Line,
                 on_progress: Optional[Callable[[float], None]] = None) -> bool:
    """Read back img_size bytes from device and compare SHA-256 against the image file."""
    img_size = os.path.getsize(img_path)
    on_line("[verify] computing image hash...")
    img_hash = sha256_file(img_path, on_line)

    on_line(f"[verify] reading {img_size} bytes back from {device}...")
    h = hashlib.sha256()
    read_total = 0
    system = platform.system()

    if system == "Windows":
        GENERIC_READ = 0x80000000
        FILE_SHARE_READ = 0x1
        FILE_SHARE_WRITE = 0x2
        OPEN_EXISTING = 3
        INVALID_HANDLE = ctypes.c_void_p(-1).value
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        _configure_kernel32(kernel32)
        handle = kernel32.CreateFileW(
            device, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, 0, None,
        )
        if handle == INVALID_HANDLE:
            on_line(f"[verify] failed to open {device} for reading")
            return False
        try:
            buf_size = 4 * _CHUNK
            buf = ctypes.create_string_buffer(buf_size)
            read_dword = ctypes.c_ulong(0)
            while read_total < img_size:
                to_read = min(buf_size, img_size - read_total)
                aligned = to_read + (512 - to_read % 512) % 512
                ok = kernel32.ReadFile(handle, buf, aligned, ctypes.byref(read_dword), None)
                if not ok or read_dword.value == 0:
                    break
                actual = min(read_dword.value, img_size - read_total)
                h.update(buf[:actual])
                read_total += actual
                if on_progress and img_size > 0:
                    on_progress(min(read_total / img_size, 1.0))
        finally:
            kernel32.CloseHandle(handle)
    else:
        # macOS reads the raw device. On Linux a cached read can hide a bad write, and a device
        # written via sudo may also require privileges to read.
        dev = device
        if system == "Darwin":
            dev = device.replace("/dev/disk", "/dev/rdisk")
        try:
            with open(dev, "rb") as f:
                if system == "Linux":
                    _drop_block_cache(f.fileno(), img_size)  # bypass the page cache
                _hash_reader(f, img_size, h, on_progress)
        except PermissionError:
            # Match the privileges used for the write so verification can open the device.
            if system == "Linux":
                if not _verify_read_via_sudo_dd(dev, img_size, h, on_progress, on_line):
                    return False
            else:
                on_line("[verify] permission denied reading device — run as root/Administrator")
                return False

    dev_hash = h.hexdigest()
    on_line(f"[verify] device SHA-256: {dev_hash}")
    if img_hash == dev_hash:
        on_line("[verify] MATCH — write verified successfully")
        return True
    else:
        on_line(f"[verify] MISMATCH — image {img_hash} != device {dev_hash}")
        return False


def sd_cache_dir(on_line: Optional[Line] = None) -> str:
    """Return the folder Pi images are downloaded and unpacked in, made on first use."""
    return private_cache_dir("sd_images", on_line)


_CACHES_ANNOUNCED: set = set()

#: What a person can do when the folder they chose for the app's data is not safe for images.
_ANOTHER_FOLDER = (f"set {paths.ROOT_VARIABLE} to a folder where only you and the system can write, "
                   "in it and in every folder above it, or clear it")


def private_cache_dir(name: str, on_line: Optional[Line] = None) -> str:
    """The folder *name* in the app's own folder for this account, checked to be private and
    made on first use. *on_line* is told where it is the first time a run uses it.

    Images to be written to a drive are kept here, not in the shared temp folder: on Linux and
    macOS a drive is written as root, and a folder another account made or can write in would
    let that account swap the image or plant a link that root then writes through."""
    if platform.system() in ("Linux", "Darwin"):
        euid = os.geteuid()
        app = str(paths.cache_root(system=platform.system(), euid=euid, own_home=_own_home))
        d = os.path.join(app, name)
        # Everything that exists is checked before anything is made, so nothing is created or
        # changed inside a folder another account controls. Kept.folder() is not used here
        # because it creates and chmods first.
        fix = ""
        if euid and paths.chosen_root() is not None:
            fix = _ANOTHER_FOLDER
            # Who can write in any folder above can put another in the place of the one below it.
            # From the top down, what was checked can no longer be moved.
            for path in reversed(Path(app).parents):
                _require_private_dir(str(path), fix=fix, above=True)
        else:
            home = os.path.dirname(app)
            _require_private_dir(home,
                                 fix=f"remove write for group and others: chmod g-w,o-w {home}")
        missing = [path for path in (app, d) if not _private_if_there(path, fix=fix)]
        for path in missing:
            os.mkdir(path, 0o700)
            _require_private_dir(path, fix=fix)
    else:
        d = kept_files.Kept(name, "").folder()
    if d not in _CACHES_ANNOUNCED:
        _CACHES_ANNOUNCED.add(d)
        (on_line or log.info)(f"[cache] images are kept in {d} until removed; they used to sit "
                              "in the system's temp folder")
    return d


def _own_home(uid: int) -> str:
    return paths.own_home(uid)


def _private_if_there(path: str, *, fix: str = "") -> bool:
    """False when *path* does not exist; raise when it exists and is not private."""
    try:
        _require_private_dir(path, fix=fix)
    except FileNotFoundError:
        return False
    return True


def _require_private_dir(path: str, *, fix: str = "", above: bool = False) -> None:
    """Refuse *path* unless it is a real folder of the effective user that no one else can
    write in. One that only lies *above* the images may be root's, and others may write in it
    when it is sticky, because they cannot rename what is not theirs there. *fix* says what the
    person can do about it."""
    st = os.lstat(path)
    mode, uid, euid = st.st_mode, st.st_uid, os.geteuid()
    if above:
        uid = uid or euid
        if mode & stat.S_ISVTX:
            mode &= ~0o022
    problem = _private_dir_problem(mode, uid, euid)
    if problem:
        raise ValueError(f"refusing the image folder {path}: it {problem}"
                         + (f"; {fix}" if fix else ""))


def _private_dir_problem(mode: int, uid: int, euid: int) -> str:
    """What makes a folder with *mode* and owner *uid* unsafe for user *euid*; "" for none."""
    if stat.S_ISLNK(mode):
        return "is a link"
    if not stat.S_ISDIR(mode):
        return "is not a folder"
    if uid != euid:
        return f"belongs to user {uid}, not {euid}"
    if mode & 0o002:
        return f"can be written by others (mode {stat.S_IMODE(mode):o})"
    if mode & 0o020:
        return f"can be written by its group (mode {stat.S_IMODE(mode):o})"
    return ""


def flash_sd(profile_id: str, asset: Dict, target: DriveTarget, on_line: Line,
             on_progress: Optional[Callable[[float], None]] = None, *,
             confirmed: bool = False, verify: bool = True,
             before_open: Optional[Callable[[], None]] = None) -> int:
    """Full pipeline: download -> decompress -> write -> verify. Returns 0 on success.
    *before_open* is handed to :func:`write_image`."""
    if not confirmed:
        raise ValueError("flash_sd requires confirmed=True — all data on the target will be destroyed")

    cache = sd_cache_dir(on_line)

    on_line(f"[sd] downloading {asset['name']}...")
    archive_path = download_image(asset["url"], cache, on_line, on_progress)

    on_line("[sd] decompressing image...")
    img_path = decompress(archive_path, cache, on_line, on_progress)

    on_line(f"[sd] writing to {target.device}...")
    rc = write_image(img_path, target, on_line, on_progress, confirmed=True,
                     before_open=before_open)
    if rc != 0:
        on_line(f"[sd] write FAILED (exit {rc})")
        return rc

    if verify:
        on_line("[sd] verifying write...")
        ok = verify_write(img_path, target.device, on_line, on_progress)
        if not ok:
            on_line("[sd] verification FAILED — the SD card may be corrupted")
            return 1
        on_line("[sd] verification passed")

    on_line("[sd] done — SD card is ready")
    return 0
