"""Keep drive downloads by release and check a separate copy for each job."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING

import requests
from urllib3.exceptions import HTTPError

from src.core.firmware import fetch
from src.core.firmware.fetch import Purpose
from src.core.firmware.outcome import Refused
from src.core.firmware.schema import Sha256

if TYPE_CHECKING:
    from src.core import downloads
    from src.core.firmware.plan import FileRef

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
_published: dict[str, downloads.Record] = {}
_SD_WORK_PREFIX = "cc-sd-"


def failed_check(*kept: fetch.KeptFile) -> None:
    """Retry these bytes online without disturbing newer downloads at the same paths."""
    rejected = {file.sha256 for file in kept}
    with _guard:
        for path, record in list(_published.items()):
            if record.sha256 in rejected:
                del _published[path]


@contextmanager
def work_folder(*, sd_cache: str | None = None) -> Iterator[str]:
    """Keep the job result even if another program still has the image open."""
    from src.core.backends import sd_backend as sd

    if sd_cache is None:
        root, prefix, kind = sd.private_cache_dir("os_work"), "cc-os-", "OS"
    else:
        root, prefix, kind = sd_cache, _SD_WORK_PREFIX, "SD"
    scratch = tempfile.TemporaryDirectory(prefix=prefix, dir=root)
    try:
        yield scratch.name
    finally:
        try:
            scratch.cleanup()
        except OSError:
            logging.getLogger(__name__).warning(
                "temporary %s image folder could not be removed", kind)


def _key(role: str, purpose: Purpose, address: str, said: downloads.Said | downloads.Record) -> str:
    identity = [purpose.name, role, address, said.firmware, said.release, said.build]
    encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:32]


class _Body:
    def __init__(self, read: Callable[[int], bytes], name: str, size: int | None,
                 on_progress: Callable[[float], None] | None, estimate: int = 0):
        self.headers = {"Content-Length": str(size)} if size is not None else {}
        self._read = read
        self._name = name
        self._total = size or estimate
        self._progress = on_progress
        self._received = 0

    def read(self, count: int) -> bytes:
        from src.core import downloads

        piece = self._read(count)
        if not self._received and not piece:
            raise downloads.Refused(f"The download of {self._name} was empty. Try again.")
        self._received += len(piece)
        if piece and self._progress and self._total:
            self._progress(min(1.0, self._received / self._total))
        return piece


@contextmanager
def _source(address: str, purpose: Purpose, name: str, size: int | None, require_length: bool,
            on_progress: Callable[[float], None] | None):
    from src.core import downloads
    from src.core.backends import sd_backend as sd

    if size == 0:
        raise downloads.Refused(f"The listed size of {name} is zero.")
    headers = {"Accept-Encoding": "identity"}
    if purpose is Purpose.PI:
        headers.update(sd._UA)
    try:
        response = fetch.open_url(address, purpose=purpose, headers=headers,
                                  timeout=120 if purpose is Purpose.OS else 60,
                                  stream=True, max_redirects=10 if purpose is Purpose.PI else 7)
    except ValueError as exc:
        raise _DestinationError from exc
    except OSError as exc:
        raise requests.ConnectionError from exc

    def read(count: int) -> bytes:
        try:
            return response.raw.read(count)
        except OSError as exc:
            raise requests.ConnectionError from exc

    try:
        if response.status_code >= 400:
            raise downloads.Refused("The server refused the download.")
        if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
            raise downloads.Refused(f"The server sent an encoded copy of {name}. Try again.")
        declared = downloads._declared_length(response.headers)
        if size is not None and declared is not None and size != declared:
            raise downloads.Refused(f"The length of {name} differs from the listed size.")
        if require_length and size is None and declared is None:
            raise downloads.Refused(f"The download of {name} has no known length.")
        yield _Body(read, name, size if size is not None else declared, on_progress)
    except BaseException:
        with suppress(OSError, HTTPError, HTTPException):
            response.close()
        raise
    else:
        response.close()


class _DestinationError(Exception):
    """A redirect did not pass the same checks as the first address."""


def _keep_archive(source: Callable, path: str, address: str, facts: downloads.Said, most: int,
                  root: str, name: str, on_line: Callable[[str], None],
                  on_progress: Callable[[float], None] | None) -> downloads.Record:
    from src.core import downloads
    from src.core.backends import sd_backend as sd

    if facts.size is not None:
        downloads._held_to_the_limits(name, facts.size, most, most)
    fd, part = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out:
            length, archive = downloads.read_into(source, out, name, most, on_line)
        if facts.digest and facts.digest != "sha256:" + archive:
            raise downloads.Refused(f"{name} does not match the published SHA-256.")

        @contextmanager
        def image():
            with sd.unpacked(part, name, on_line) as reader:
                yield _Body(reader.read, os.path.basename(path), reader.size, on_progress,
                            estimate=length * 3)

        raw = facts._replace(size=None, digest="", archive=archive)
        return downloads.keep(image, path, address, raw, most, on_line, image_root=root)
    finally:
        os.unlink(part)


def _copy(path: str, destination: str, address: str, facts: downloads.Said, network: bool,
          archived: bool, warn: Callable[[str], None] | None
          ) -> tuple[str, int, Sha256, downloads.Record] | Refused:
    from src.core import downloads

    name = os.path.basename(path)
    digest = hashlib.sha256()
    size = 0
    with ExitStack() as cleanup:
        with open(path, "rb") as source, open(destination, "xb") as out:
            cleanup.callback(fetch._discard_copy, Path(destination))
            while True:
                downloads.check_stop()
                piece = source.read(1024 * 1024)
                if not piece:
                    break
                out.write(piece)
                digest.update(piece)
                size += len(piece)
        downloads.check_stop()
        sha256 = Sha256(digest.hexdigest())
        record = downloads.record_of(path)
        if record is None or (size, sha256) != (record.size, record.sha256):
            return Refused(f"{name} no longer matches its download record. Fetch it again.",
                           "changed")
        if ((record.address, record.firmware, record.release, record.build)
                != (address, facts.firmware, facts.release, facts.build)):
            return Refused(f"The kept copy of {name} is from another source or release.",
                           "not the file")
        if archived:
            from src.core.flash_core import valid_sha256

            matches = valid_sha256(record.archive)
            listed_hash = record.archive
        else:
            matches = not record.archive and (facts.size is None or size == facts.size)
            listed_hash = sha256
        if (not matches or facts.digest and facts.digest != "sha256:" + listed_hash
                or facts.pin and facts.pin != sha256):
            return Refused(f"{name} does not match the requested file.", "not the file")
        if (not network and facts.updated_at and record.updated_at
                and facts.updated_at != record.updated_at):
            return Refused(f"The kept copy of {name} has a different update time.", "not the file")
        if warn and not facts.digest and not facts.pin:
            warn(f"[sd] {name} is unverified. No publisher SHA-256 was available.")
        cleanup.pop_all()
        return destination, size, sha256, record


@contextmanager
def _locked_folder(folder: str, name: str, network: bool, *, wait: bool = True):
    from src.core import downloads

    key = os.path.normcase(os.path.realpath(folder))
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=wait):
        raise BlockingIOError
    try:
        if not wait:
            yield
            return
        downloads.check_stop()
        exists = os.path.lexists(folder)
        if exists and (os.path.islink(folder) or os.path.isjunction(folder)
                       or not os.path.isdir(folder)):
            raise downloads.Refused(f"The folder for {name} is missing or is a link.")
        created = network and not exists
        if created:
            os.mkdir(folder, 0o700)
        try:
            yield
        except BaseException:
            if created:
                with suppress(OSError):
                    os.rmdir(folder)
            raise
    finally:
        lock.release()


def take(ref: FileRef, *, purpose: Purpose, into: str, network: bool,
         said: downloads.Said, on_line: Callable[[str], None], require_length: bool,
         on_progress: Callable[[float], None] | None = None
         ) -> tuple[str, int, Sha256, downloads.Record] | Refused:
    from src.core import downloads, os_catalog
    from src.core.backends import sd_backend as sd

    try:
        name = sd.image_name(ref.name) if purpose is Purpose.PI else ref.name
    except ValueError as exc:
        return Refused(str(exc), "not allowed")
    archived = name != ref.name
    if archived and ref.size == 0:
        return Refused(f"The listed size of {ref.name} is zero.", "not fetched")
    denied = Refused(f"The download source for {name} is not allowed.", "not allowed")
    try:
        address = downloads.Address(fetch.require_url(ref.url, purpose=purpose))
    except (ValueError, requests.RequestException):
        return denied
    facts = said._replace(size=ref.size, digest=ref.digest, pin=ref.expect.sha256 or "", archive="")
    most = sd._MAX_SD_BYTES - 1 if ref.role == "drive image" else downloads.MOST_JSON_BYTES
    try:
        downloads.check_stop()
        if purpose is Purpose.OS:
            if not any(entry.id == said.firmware for entry in os_catalog.load_catalog()):
                return denied
            root = sd.private_cache_dir(f"os_{said.firmware}", on_line)
        elif purpose is Purpose.PI:
            root = sd.sd_cache_dir(on_line)
        else:
            root = sd.private_cache_dir("tails_images", on_line)
        destination = os.path.join(into, name)
        work = os.path.realpath(into)
        scratch = purpose is Purpose.PI and os.path.basename(work).startswith(_SD_WORK_PREFIX)
        if (os.path.islink(into) or os.path.isjunction(into) or not os.path.isdir(into)
                or os.path.samefile(into, root)
                or (not scratch and os.path.samefile(os.path.dirname(work), root))
                or os.path.lexists(destination)):
            return Refused(f"Choose a separate work folder with room for a new copy of {name}.",
                           "not fetched")
        folder = os.path.join(root, _key(ref.role, purpose, address, said))
        path = os.path.join(folder, name)

        def source():
            return _source(address, purpose, ref.name, facts.size, require_length, on_progress)

        warn = on_line if purpose is Purpose.PI else None
        with _locked_folder(folder, name, network):
            if os.path.islink(path) or os.path.islink(path + ".meta"):
                return Refused(f"The kept file or record for {name} is a link.", "not fetched")
            # Recover an interrupted replacement before deciding whether the pair exists.
            record = downloads.record_of(path)
            with _guard:
                this_run = record is not None and _published.get(path) == record
            pair = os.path.isfile(path) and os.path.isfile(path + ".meta")
            if pair and (not network or facts.digest or facts.pin or this_run):
                result = _copy(path, destination, address, facts, network, archived, warn)
                if not network or not isinstance(result, Refused):
                    return result
            if not network:
                return Refused(f"No matching copy of {name} was kept on this computer.", "not kept")
            if archived:
                record = _keep_archive(source, path, address, facts, most, root, ref.name,
                                       on_line, on_progress)
            else:
                record = downloads.keep(source, path, address, facts, most, on_line,
                                        image_root=root)
            with _guard:
                _published[path] = record
            return _copy(path, destination, address, facts, network, archived, warn)
    except _DestinationError:
        return denied
    except downloads.Refused as exc:
        return Refused(str(exc), "not fetched")
    except (requests.RequestException, HTTPError, HTTPException, TimeoutError, ConnectionError):
        return Refused("The download failed. Check the connection.", "not fetched")
    except (OSError, ValueError):
        return Refused(f"{name} could not be saved or read. Check the folder and free space.",
                       "not fetched")
