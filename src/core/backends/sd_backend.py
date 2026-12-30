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
import uuid
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, fields
from enum import IntEnum
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Callable, Dict, List, Mapping, Optional, Tuple

from src.core import admission, downloads, kept_files, local_paths
from src.core import host_platform as platform
from src.core.firmware import drive_images, fetch
from src.core.firmware.backend import Commit
from src.core.firmware.outcome import Performed, Refused
from src.core.storage import paths
from src.core.tool_process import StaleMark

log = logging.getLogger(__name__)
Line = Callable[[str], None]

# A 1 MiB chunk keeps progress updates frequent without slowing the transfer.
_CHUNK = 1 << 20

# SD card sanity ceiling: refuse to write to anything >= 256 GB
_MAX_SD_BYTES = 256 * (1 << 30)


def _host_allowed(host: Optional[str]) -> bool:
    return fetch.allowed(host, purpose=fetch.Purpose.PI)


def _require_allowed_url(url: str) -> str:
    return fetch.require_url(url, purpose=fetch.Purpose.PI)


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
    """GET /repos/{repo}/releases/latest and return its tag and listed asset facts."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    resp = fetch.open_url(api_url, purpose=fetch.Purpose.PI, headers=_UA, timeout=30)
    try:
        resp.raise_for_status()
        data = resp.json()
    finally:
        resp.close()
    tag = data.get("tag_name") or ""
    assets = []
    for a in data.get("assets", []):
        url = a.get("browser_download_url", "")
        if url:
            _require_allowed_url(url)
        assets.append({
            "name": a.get("name", ""),
            "url": url,
            "release": tag,
            **downloads.what_a_release_lists(a),
        })
    return tag or "latest", assets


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


def obtain_image(profile_id: str, asset: dict, into: str, on_line: Line, *,
                 network: bool, on_progress: Callable[[float], None] | None = None
                 ) -> fetch.KeptFile | Refused:
    from src.core.firmware.plan import Expect, FileRef

    name = asset["name"]
    listed = downloads.what_a_release_lists(asset)
    ref = FileRef("drive image", Expect("drive image"), name, asset["url"],
                  size=listed.get("size"), digest=listed.get("digest", ""))
    said = downloads.Said(firmware=profile_id, release=asset.get("release") or "", build=name,
                          updated_at=listed.get("updated_at", ""))
    return fetch.obtain(ref, purpose=fetch.Purpose.PI, into=into, network=network,
                        said=said, on_line=on_line, require_length=ref.size is None,
                        on_progress=on_progress)


def image_name(name: str) -> str:
    low = name.lower()
    if low.endswith((".img.xz", ".img.gz")):
        return name[:-3]
    if low.endswith(".zip"):
        return name[:-4] + ".img"
    if low.endswith(".img"):
        return name
    raise ValueError(f"unsupported archive format: {name}")


@dataclass(frozen=True)
class _Image:
    read: Callable[[int], bytes]
    size: int | None = None


@contextmanager
def unpacked(path: str, name: str, on_line: Line):
    """Read the first image in place. A member name never supplies a disk path."""
    suffix = name.rpartition(".")[2].lower()
    on_line("[sd] decompressing image...")
    on_line(f"[decompress] {suffix}: {name}")
    try:
        if suffix in ("xz", "gz"):
            opener = lzma.open if suffix == "xz" else gzip.open
            with opener(path, "rb") as stream:
                yield _Image(stream.read)
        elif suffix == "zip":
            with zipfile.ZipFile(path) as archive:
                entry = next((info for info in archive.infolist()
                              if info.filename.lower().endswith(".img")), None)
                if entry is None:
                    raise downloads.Refused(f"no .img file found inside {name}")
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if (entry.is_dir() or entry.external_attr & 0x10
                        or kind not in (0, stat.S_IFREG)):
                    raise downloads.Refused(f"The image inside {name} is not a regular file.")
                on_line(f"[decompress] extracting {entry.filename} ({entry.file_size} bytes)")
                with archive.open(entry) as stream:
                    yield _Image(stream.read, entry.file_size)
        else:
            raise ValueError(f"unsupported archive format: {name}")
    except (EOFError, lzma.LZMAError, gzip.BadGzipFile, zipfile.BadZipFile,
            zlib.error, RuntimeError) as exc:
        raise downloads.Refused(f"Could not unpack {name}. Check the archive.") from exc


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


class Reached(IntEnum):
    """How far a write to a drive got, in order. A member is compared by its value."""

    #: Listed again and still the chosen drive, and the image fits. Nothing was touched.
    CHECKED = 1
    #: Every volume is unmounted, or locked and dismounted. The drive was not opened.
    UNMOUNTED = 2
    #: Opened for writing. Nothing was written.
    HANDLE = 3
    #: What was read on the open handle held, the first piece of the image was read, and its
    #: write is next. An image of no bytes never gets here.
    WRITING = 4
    #: Every byte was written, and the system answered that it is on the drive.
    FLUSHED = 5


_NO_BYTES = "Nothing was written. The image holds no bytes."
_NO_SIZE = ("The size of the drive is not known, so the app cannot tell whether the image fits. "
            "Nothing was written.")
_NOT_LOCKED = ("A volume on the drive could not be locked and unmounted. The drive was not "
               "opened.")
_NO_RIGHTS = ("The drive could not be opened for writing. Raw access to a drive needs the app to "
              "run as Administrator.")
_UNMOUNTED = "The drive's volumes were unmounted and the drive was not opened."
# A write call that failed does not say how much of its piece the drive took.
_PARTWAY = ("The write to the drive failed before its end. The drive may hold part of the image. "
            "Write it again.")
_NOT_FLUSHED = "The system did not confirm that the last of the image is on the drive."
_IMAGE_CHANGED = ("The image changed after it was checked. The drive holds bytes that were not "
                  "checked. Write it again.")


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


def _whole_sectors(piece: bytes) -> bytes:
    """*piece* with zeros after it up to a whole sector of 512 bytes, the least that a raw drive
    takes on Windows and macOS. Only the last piece of an image can need them."""
    return piece + bytes(-len(piece) % 512)


def _write_direct(img_path: str, device: str, on_line: Line, *,
                  target: DriveTarget, reached: Callable[[Reached], None],
                  on_progress: Optional[Callable[[float], None]] = None,
                  wrote: Optional[Callable[[bytes], None]] = None) -> int:
    """Write img to the raw *device* once the open device itself is shown to be *target*:
    a disk device, of the size listed, with the disk id listed. The path alone can name
    another disk by the time it is opened. *wrote* is given each piece of the image as it was
    read."""
    image_size = os.path.getsize(img_path)
    fd = _open_device(device)
    try:
        reached(Reached.HANDLE)
        stream = os.fdopen(fd, "r+b", buffering=0)
    except BaseException:
        os.close(fd)
        raise
    with stream as fh:
        size = _device_size(fh.fileno(), device)
        if size != target.size:
            raise ValueError(f"{device} holds {size} bytes as opened, but the chosen drive "
                             f"held {target.size}; nothing was written")
        observed = _disk_id_from_header(fh.read(1024), target.disk_id)
        if observed != target.disk_id:
            raise ValueError("app read a different identity for this drive than the one "
                             "confirmed; the medium signature did not match; nothing was written")
        fh.seek(0)
        written = 0
        with open(img_path, "rb") as image:
            for chunk in iter(lambda: image.read(4 * _CHUNK), b""):
                if not written:
                    reached(Reached.WRITING)
                if wrote:
                    wrote(chunk)
                if platform.system() == "Darwin":
                    chunk = _whole_sectors(chunk)
                if fh.write(chunk) != len(chunk):
                    raise OSError("short raw write; drive is incomplete")
                written += len(chunk)
                if on_progress and image_size:
                    on_progress(min(written / image_size, 1.0))
        fh.flush()
        os.fsync(fh.fileno())
        if written:
            reached(Reached.FLUSHED)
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
                 on_progress: Optional[Callable[[float], None]] = None, *,
                 target: DriveTarget, reached: Callable[[Reached], None],
                 wrote: Optional[Callable[[bytes], None]] = None) -> int:
    """Unmount *device* and write img to it on Linux or macOS. Returns exit code."""
    _unmount_or_refuse(device, on_line)
    reached(Reached.UNMOUNTED)
    # macOS: rdiskN is the raw (unbuffered) device.
    raw_dev = device.replace("/dev/disk", "/dev/rdisk") if platform.system() == "Darwin" else device
    return _write_direct(img_path, raw_dev, on_line, target=target,
                         on_progress=on_progress, reached=reached, wrote=wrote)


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
                                      on_progress: Optional[Callable[[float], None]] = None, *,
                                      expected_disk_id: str,
                                      reached: Callable[[Reached], None],
                                      wrote: Optional[Callable[[bytes], None]] = None) -> int:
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
        reached(Reached.HANDLE)
        if _windows_disk_id(handle, kernel32, expected_disk_id) != expected_disk_id:
            raise ValueError("app read a different identity for this drive than the one "
                             "confirmed; the medium signature did not match; nothing was written")
        written_total = 0
        buf_size = 4 * _CHUNK  # 4 MiB aligned writes
        written_dword = ctypes.c_ulong(0)

        with open(img_path, "rb") as fin:
            while True:
                data = fin.read(buf_size)
                if not data:
                    break
                if not written_total:
                    reached(Reached.WRITING)
                if wrote:
                    wrote(data)
                data = _whole_sectors(data)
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

        if kernel32.FlushFileBuffers(handle) and written_total:
            reached(Reached.FLUSHED)
        on_line(f"[sd] wrote {written_total} bytes to {device}")
    finally:
        kernel32.CloseHandle(handle)

    return 0


def _write_windows(img_path: str, device: str, on_line: Line,
                   on_progress: Optional[Callable[[float], None]] = None,
                   volume_paths: Optional[List[str]] = None, *,
                   expected_disk_id: str, reached: Callable[[Reached], None],
                   wrote: Optional[Callable[[bytes], None]] = None) -> int:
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
        reached(Reached.UNMOUNTED)
        return _write_windows_after_volume_locks(img_path, device, on_line, on_progress,
                                                 expected_disk_id=expected_disk_id,
                                                 reached=reached, wrote=wrote)


def _checked_card(img_path: str, target: DriveTarget, on_line: Line) -> Dict:
    """List the drives again and return the card *target* names, or raise when it is no longer
    that drive, may not be written or does not take the image. Nothing on it is touched."""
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
    return card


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
    card = _checked_card(img_path, target, on_line)
    if before_open is not None:
        before_open()

    def reached(step: Reached) -> None:
        if step == Reached.WRITING and on_open is not None:
            on_open()

    system = platform.system()
    if system == "Windows":
        # The Windows writer reads the disk id from the open handle; this code has no size
        # call for a handle, so the size is checked only against the second listing.
        return _write_windows(img_path, target.device, on_line, on_progress,
                              volume_paths=card.get("volume_paths") or [],
                              expected_disk_id=target.disk_id, reached=reached)
    if system in ("Linux", "Darwin"):
        return _write_posix(img_path, target.device, on_line, on_progress, target=target,
                            reached=reached)
    on_line(f"[error] unsupported platform for SD write: {system}")
    return 1


def _require_the_open_drive(target: DriveTarget, on_line: Line) -> None:
    """Raise unless the drive listed now under the path of *target* is still *target*.

    It is asked while the drive is open. An open drive keeps its path, so the listing is of the
    drive that is open. Another one that came to that path before the open is found here, which
    the size and the disk id read on the handle do not always tell."""
    listed = [c for c in detect_sd_cards(on_line) if c.get("device") == target.device]
    if len(listed) != 1:
        raise ValueError(f"{target.device} was not listed again once it was open; "
                         "nothing was written")
    now = DriveTarget.from_card(listed[0])
    # The volumes are unmounted by now, and the listing may not read them. Their labels are left
    # out for that, and the medium id, which is made of their ids, where they were not read.
    fields_held = ["identity", "disk_id", "size", "bus", "system", "boot", "fixed"]
    if now.labels_known:
        fields_held.append("medium_id")
    for field in fields_held:
        if getattr(now, field) != getattr(target, field):
            raise ValueError(f"the drive that was opened has another {field} than the chosen "
                             "one; nothing was written")


def write_drive(admitted: admission.Admitted, target: DriveTarget, on_line: Line,
                on_progress: Optional[Callable[[float], None]] = None) -> Performed:
    """Write the one image of the pass *admitted* to the drive *target* names, and say how far
    that got. The drive goes through the checks of :func:`write_image`, and is listed once more
    when it is open. The bytes sent to it are hashed on their way, so an image that changed after
    its check is a failed write.

    Raises:
        TypeError: *target* is no ``DriveTarget``.
        NotAdmitted: *admitted* is no pass for a write to this drive now.
        ValueError: the pass names no image, or more than one.
    """
    if not isinstance(target, DriveTarget):
        raise TypeError("write_drive takes the DriveTarget the drive picker returned, "
                        f"not {type(target).__name__}")
    entry = admission.enter(admitted, admission.Door.DRIVE, target.identity)
    if len(entry.files) != 1:
        raise ValueError(f"a drive takes one image, and the pass names {len(entry.files)}")
    image, = entry.files.values()
    digest = hashlib.sha256()
    at = 0

    def reached(step: int) -> None:
        nonlocal at
        if step == Reached.WRITING:
            _require_the_open_drive(target, on_line)
            # Work that has ended stops here, with the drive open and nothing written.
            entry.mark._spend()
        at = step

    def ended(message: str, *, ok: bool = False) -> Performed:
        return Performed(ok, Commit.BEGUN if at >= Reached.WRITING else Commit.NOT_BEGUN,
                         opened=at >= Reached.HANDLE, message=message)

    try:
        if os.path.isfile(image.path) and not os.path.getsize(image.path):
            return ended(_NO_BYTES)
        card = _checked_card(image.path, target, on_line)
        if not target.size:
            return ended(_NO_SIZE)
        reached(Reached.CHECKED)
        system = platform.system()
        if system == "Windows":
            code = _write_windows(image.path, target.device, on_line, on_progress,
                                  volume_paths=card.get("volume_paths") or [],
                                  expected_disk_id=target.disk_id, reached=reached,
                                  wrote=digest.update)
        elif system in ("Linux", "Darwin"):
            code = _write_posix(image.path, target.device, on_line, on_progress, target=target,
                                reached=reached, wrote=digest.update)
        else:
            return ended(f"unsupported platform for SD write: {system}")
    except (OSError, ValueError, StaleMark) as exc:
        if at == Reached.UNMOUNTED:
            return ended(f"{str(exc).rstrip('.')}. {_UNMOUNTED}")
        return ended(str(exc))
    if at == Reached.CHECKED:
        return ended(_NOT_LOCKED)
    if at == Reached.UNMOUNTED:
        return ended(f"{_NO_RIGHTS} {_UNMOUNTED}")
    if code:
        return ended(_PARTWAY)
    if at == Reached.HANDLE:
        return ended(_NO_BYTES)
    if at != Reached.FLUSHED:
        return ended(_NOT_FLUSHED)
    if digest.hexdigest() != image.sha256:
        return ended(_IMAGE_CHANGED)
    return ended("", ok=True)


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


def _image_root() -> Path:
    return paths.cache_root(system=platform.system(), own_home=_own_home)


def cache_dir_if_there(name: str) -> str | None:
    """Check the cache without making a folder, changing rights or announcing its path."""
    app = _image_root()
    if not local_paths.is_local_filename(name) or not local_paths.is_local_path(str(app)):
        raise ValueError("Choose a local folder for the image cache.")
    d = str(app / name)
    if platform.system() in ("Linux", "Darwin"):
        # Everything that exists is checked before anything is made, so nothing is created or
        # changed inside a folder another account controls. Kept.folder() is not used here
        # because it creates and chmods first.
        fix = ""
        if os.geteuid() and paths.chosen_root() is not None:
            fix = _ANOTHER_FOLDER
            # Who can write in any folder above can put another in the place of the one below it.
            # From the top down, what was checked can no longer be moved.
            for path in reversed(app.parents):
                _require_private_dir(str(path), fix=fix, above=True)
        else:
            home = os.path.dirname(app)
            _require_private_dir(home,
                                 fix=f"remove write for group and others: chmod g-w,o-w {home}")
        if not _private_if_there(str(app), fix=fix) or not _private_if_there(d, fix=fix):
            return None
    else:
        folder = paths.kept(name)
        if folder != app / name:
            raise ValueError("The image folder changed.")
        for path in (*reversed(folder.parents), folder):
            try:
                info = path.lstat()
            except FileNotFoundError:
                return None
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError("The image cache needs a local folder without links.")
    return d


def private_cache_dir(name: str, on_line: Optional[Line] = None) -> str:
    """Make the private cache on first use and announce its path once per run."""
    if platform.system() not in ("Linux", "Darwin"):
        d = kept_files.Kept(name, "").folder()
    elif (d := cache_dir_if_there(name)) is None:
        app = _image_root()
        d = str(app / name)
        for path in (str(app), d):
            if not _private_if_there(path):
                os.mkdir(path, 0o700)
                _require_private_dir(path)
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

    with drive_images.work_folder(sd_cache=sd_cache_dir(on_line)) as work:
        on_line(f"[sd] downloading {asset['name']}...")
        result = obtain_image(profile_id, asset, work, on_line, network=True,
                              on_progress=on_progress)
        if isinstance(result, Refused):
            raise ValueError(result.reason)
        img_path = result.path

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
