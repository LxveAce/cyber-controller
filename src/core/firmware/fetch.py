"""Allowed download destinations and the files handed to the firmware image checker."""
from __future__ import annotations

import hashlib
import lzma
import os
import zlib
from collections.abc import Callable, Mapping
from contextlib import ExitStack, nullcontext, suppress
from dataclasses import dataclass
from enum import Enum, auto
from http.client import HTTPException
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from zipfile import BadZipFile

import requests

from src.core.firmware.outcome import Refused
from src.core.firmware.schema import Sha256

if TYPE_CHECKING:
    from src.core import downloads
    from src.core.firmware.plan import FileRef


class Purpose(Enum):
    FIRMWARE = auto()
    ORBIC = auto()
    PI = auto()
    TAILS = auto()
    OS = auto()


@dataclass(frozen=True, slots=True)
class Hosts:
    exact: frozenset[str]
    suffixes: tuple[str, ...]


_GITHUB = Hosts(
    frozenset({"api.github.com", "github.com", "raw.githubusercontent.com",
               "objects.githubusercontent.com"}),
    (".githubusercontent.com",),
)
_TAILS = Hosts(
    frozenset({"tails.net", "download.tails.net", "tails.boum.org", "dl.amnesia.boum.org"}),
    (".tails.net", ".boum.org"),
)
_KALI = "kali.download"

HOSTS: Mapping[Purpose, Hosts] = MappingProxyType({
    Purpose.FIRMWARE: _GITHUB,
    Purpose.ORBIC: _GITHUB,
    Purpose.PI: Hosts(_GITHUB.exact | {_KALI}, _GITHUB.suffixes + (".kali.download",)),
    Purpose.TAILS: _TAILS,
    Purpose.OS: Hosts(
        _TAILS.exact | {"cdimage.kali.org", _KALI, "archlinux.org", "www.archlinux.org",
                        "geo.mirror.pkgbuild.com", "deb.parrot.sh"},
        _TAILS.suffixes + (".kali.org", ".archlinux.org", ".mirror.pkgbuild.com", ".parrot.sh"),
    ),
})


def allowed(host: str | None, *, purpose: Purpose) -> bool:
    if not host:
        return False
    name = host.lower().split("@")[-1].split(":")[0]
    hosts = HOSTS[purpose]
    return name in hosts.exact or name.endswith(hosts.suffixes)


def require_url(url: str, *, purpose: Purpose) -> str:
    """Return the HTTPS address Requests will use if its host is allowed."""
    if not isinstance(url, str) or not url:
        raise ValueError("refusing empty/invalid download URL")
    # Requests and urlsplit can disagree about where the host ends at a backslash.
    prepared = requests.Request("GET", url).prepare().url
    parts = urlsplit(prepared)
    if parts.scheme != "https":
        raise ValueError(f"refusing non-https URL scheme {parts.scheme!r}")
    if not allowed(parts.hostname, purpose=purpose):
        raise ValueError(f"refusing URL to non-allowlisted host {parts.hostname!r}")
    return prepared


def open_url(url: str, *, purpose: Purpose, headers: Mapping[str, str],
             timeout: float, stream: bool = False, max_redirects: int = 10) -> requests.Response:
    """Check each destination before the GET. The caller closes the final response."""
    for _ in range(max_redirects + 1):
        url = require_url(url, purpose=purpose)
        if stream:
            from src.core import downloads

            downloads.check_stop()
        response = requests.get(url, headers=headers, timeout=timeout, allow_redirects=False,
                                stream=stream)
        # Requests' is_redirect is false when a redirect has no Location.
        if response.status_code not in requests.models.REDIRECT_STATI:
            return response
        try:
            location = response.headers.get("Location", "").strip()
            if not location:
                raise ValueError("redirect has no destination")
            url = urljoin(url, location)
        finally:
            response.close()
    raise ValueError(f"too many redirects (>{max_redirects})")


@dataclass(frozen=True, slots=True, init=False)
class KeptFile:
    """The bytes found at a path. Their hash alone proves neither kind nor publisher."""

    path: str
    name: str
    role: str
    sha256: Sha256
    size: int
    release: str
    kept_on: str
    from_kept: bool
    archive: str

    def __new__(cls, *args, **kwargs):
        raise TypeError("Only obtain and staged make a KeptFile.")

    def __setstate__(self, state):
        raise TypeError("A KeptFile cannot be restored without checking its bytes.")


def _measure(path: str) -> tuple[int, Sha256]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as source:
        while piece := source.read(1024 * 1024):
            digest.update(piece)
            size += len(piece)
    return size, Sha256(digest.hexdigest())


def _plain_name(name: str) -> bool:
    from src.core import kept_files

    return (bool(name) and name.rstrip(". ") == name and not any(c in name for c in "/\\:\0")
            and not kept_files.is_device_name(name))


def staged(name: str, sha256: Sha256, *, store: str, role: str) -> KeptFile | Refused:
    """Read the person's original. The pipeline takes its own copy before use."""
    from src.core import backup, firmware_files

    missing = Refused("The selected file could not be read. Choose the file again.", "no file")
    source = {"firmware-files": firmware_files, "backups": backup}.get(store)
    if source is None or not _plain_name(name):
        return missing
    try:
        path = source.path_of(name)
        if path is None:
            return missing
        size, digest = _measure(path)
    except (OSError, ValueError):
        return missing
    if digest != sha256:
        return Refused("The file has changed since you reviewed it. Review it again.", "changed")
    made = object.__new__(KeptFile)
    for field, value in (("path", path), ("name", name), ("role", role), ("sha256", digest),
                         ("size", size), ("release", ""), ("kept_on", ""), ("from_kept", False),
                         ("archive", "")):
        object.__setattr__(made, field, value)
    return made


_CHANGED = Refused("The copy no longer matches its download record. Fetch it again.", "changed")
_NOT_ALLOWED = Refused("This download destination is not allowed for firmware.", "not allowed")


def obtain(ref: FileRef, *, purpose: Purpose, into: str, network: bool, said: downloads.Said,
           on_line: Callable[[str], None], require_length: bool = False,
           on_progress: Callable[[float], None] | None = None) -> KeptFile | Refused:
    """Take a private copy of the planned file, trying another address only for absence."""
    if purpose is not Purpose.FIRMWARE:
        roles = {Purpose.OS: ("drive image", "signature", "checksums", "checksums signature"),
                 Purpose.TAILS: ("drive image",), Purpose.PI: ("drive image",)}
        if ref.role not in roles.get(purpose, ()) or ref.expect.kind != ref.role:
            return _NOT_ALLOWED
        if ref.member or ref.else_from:
            raise ValueError("Drive images and their checks need a single direct address.")
    if said.size is not None or said.digest or said.pin:
        raise ValueError("Only the file reference supplies the size, digest and pin.")

    from src.core import downloads

    if not _plain_name(ref.name):
        if purpose is Purpose.FIRMWARE:
            return Refused("The firmware file needs a plain file name.", "not fetched")
        return Refused("The download needs a plain file name, not a device name.", "not fetched")

    def checked(result):
        if isinstance(result, Refused):
            return result
        path, size, digest, record = result
        made = object.__new__(KeptFile)
        for field, value in (("path", path), ("name", os.path.basename(path)), ("role", ref.role),
                             ("sha256", digest), ("size", size), ("release", record.release),
                             ("kept_on", record.fetched), ("from_kept", not network),
                             ("archive", record.archive)):
            object.__setattr__(made, field, value)
        return made

    if purpose is not Purpose.FIRMWARE:
        from src.core.firmware import drive_images

        return checked(drive_images.take(ref, purpose=purpose, into=into, network=network,
                                         said=said, on_line=on_line, require_length=require_length,
                                         on_progress=on_progress))
    if said.archive and not ref.member:
        return Refused("The plan names an archive but no file inside it.", "not the file")

    # Online, fits() would take the sibling's archive hash for the ZIP's own parent.
    # Offline, kept_for() checks it against the member's record.
    facts = said._replace(size=ref.size, digest=ref.digest,
                          pin="" if ref.member else ref.expect.sha256 or "",
                          archive="" if network else said.archive)
    for candidate in (ref.url, *ref.else_from):
        try:
            address = downloads.Address(require_url(candidate, purpose=purpose))
        except (ValueError, requests.RequestException):
            return _NOT_ALLOWED
        address.said = facts
        try:
            result = _copy(ref, address, into, network, said, on_line)
        except downloads.NotKept as exc:
            if exc.changed:
                return _CHANGED
            continue
        except HTTPError as exc:
            exc.close()
            if exc.code != 404:
                return Refused("The server refused the firmware download.", "not fetched")
            continue
        except downloads.Refused as exc:
            return Refused(str(exc), "not fetched")
        except (URLError, HTTPException, TimeoutError, ConnectionError):
            return Refused("The firmware download failed. Check the connection.", "not fetched")
        except OSError:
            return Refused("The firmware file could not be saved or read.", "not fetched")
        except ValueError:
            return Refused("The firmware file could not be prepared.", "not fetched")
        return checked(result)
    if network:
        return Refused("The firmware file was not found at its source.", "not fetched")
    return Refused("No matching copy was kept on this computer.", "not kept")


def _discard_copy(path: Path) -> None:
    # A busy file must not turn a cancellation into a disk error.
    with suppress(OSError):
        path.unlink()


def _copy(ref: FileRef, address: downloads.Address, into: str, network: bool,
          said: downloads.Said, on_line: Callable[[str], None]
          ) -> tuple[str, int, Sha256, downloads.Record] | Refused:
    from src.core import downloads, flash_core

    if os.path.islink(into) or os.path.isjunction(into) or not os.path.isdir(into):
        return Refused("The work folder is missing or is a link.", "not fetched")
    name = ref.name
    if ref.member:
        archive = urlsplit(address).path.rpartition("/")[2]
        wanted = os.path.basename(ref.member)
        if not _plain_name(archive) or not _plain_name(wanted):
            return Refused("The archive and its file need plain file names.", "not fetched")
        name = flash_core.kept_name({"name": archive, "zip_member": ref.member})
    folder = downloads.folder()
    if os.path.samefile(into, folder):
        return Refused("Use a separate work folder for the firmware copy.", "not fetched")
    if any(os.path.lexists(os.path.join(into, n)) for n in {ref.name, name}):
        return Refused("A file with this name is already in the work folder.", "not fetched")

    # A failed copy or an offline hash failure can leave a file before we get its path.
    with ExitStack() as cleanup:
        cleanup.callback(_discard_copy, Path(into) / name)
        offline = nullcontext() if network else flash_core.only_what_is_kept()
        with offline as taken, flash_core.copies_into(into):
            if ref.member:
                try:
                    path = flash_core.download_and_extract(
                        address, folder, archive, ref.member, on_line)
                except flash_core.NotInTheArchive:
                    return Refused(f"The archive {archive} does not contain {wanted}.",
                                   "not the file")
                except flash_core.UnverifiedMember as exc:
                    return Refused(str(exc), "not the file")
                except flash_core.ArchiveMismatch as exc:
                    return Refused(str(exc), "changed")
                except (BadZipFile, EOFError, RuntimeError, zlib.error, lzma.LZMAError):
                    return Refused("The firmware archive could not be read.", "not fetched")
            else:
                path = flash_core.download_to(address, folder, ref.name, on_line)
        if path != os.path.join(into, ref.name) or os.path.islink(path):
            return Refused("The copy has a different name from the planned file.", "not the file")
        size, digest = _measure(path)
        if network:
            record = downloads.record_of(os.path.join(folder, name))
        else:
            record = taken[-1] if taken else None
        if record is None or (size, digest) != (record.size, record.sha256):
            return _CHANGED
        if ref.expect.sha256 is not None and ref.expect.sha256 != digest:
            return Refused("This file is not the one this firmware pins.", "not the file")
        if ref.member:
            if (not flash_core.valid_sha256(record.archive)
                    or said.archive and record.archive != said.archive
                    or ref.digest and ref.digest != "sha256:" + record.archive):
                return Refused("The file is not from the requested archive.", "not the file")
        elif (ref.size is not None and size != ref.size
              or ref.digest and ref.digest != "sha256:" + digest):
            return Refused("The file does not match the listed size or SHA-256.", "not the file")
        if not network and said.release and record.release != said.release:
            return Refused("The kept file is from a different release.", "not the file")
        cleanup.pop_all()
        return path, size, digest, record
