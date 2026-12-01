"""
RayHunter on the Orbic RC400L: its install, and the adb plumbing around the device.

Uses subprocess for adb and the installer, and urllib for GitHub downloads (SSRF-hardened,
matching flasher.py).

Key facts (RayHunter on Orbic RC400L):
  * The Orbic RC400L is a Qualcomm-based mobile hotspot (USB vendor 0x05c6).
  * RayHunter is installed over the network, from the Orbic card on the Dashboard: the
    project's own installer (:func:`provision_installer`, :func:`install_orbic_network`) logs
    into the Orbic's admin page, pushes the daemon, its config and init scripts, and reboots.
    It needs no adb. The release zip is platform-specific and holds that installer.
  * The installer runs only on an archive held against a SHA-256: the release's ``.sha256``
    file of the archive, else the CC_RAYHUNTER_SHA256 pin (:func:`_checksum_for`). The archive
    is kept in the app's store of downloads, as a firmware's build is (:func:`_kept_archive`).
  * The older install over adb (:func:`install_rayhunter`, :func:`full_install`) is kept and
    holds the archive to the same rule. Nothing in the app starts it, and a flash from the
    firmware list installs nothing.
  * After install, the daemon listens on port 8080. Reachable via WiFi at
    192.168.1.1:8080 or via `adb forward tcp:8080 tcp:8080` at localhost:8080.
  * /api/analysis is the primary health/status endpoint.
  * A deactivated SIM must be inserted for the device to boot its radio stack.
"""

import functools
import inspect
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from contextlib import ExitStack, contextmanager
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import requests

from src.core import downloads, flash_core, kept_files, releases, tool_process

Line = Callable[[str], None]

_UA = {"User-Agent": "universal-flasher"}

# One install of RayHunter at a time, from its start to the end of its installer: two installers
# would sign in to the same hotspot, push to it and restart it at once. The hold is the
# program's own, one for the app and not one for each hotspot, as the app cannot tell two
# hotspots apart before it has signed in to one. It is no file, so a program that ended holds
# nothing.
_INSTALL_HOLD = threading.Lock()


def _one_install_at_a_time(install):
    """Run *install* only where no other install of RayHunter runs. A second one is refused at
    once, with words, and returns 1; the hold is let go on every way out of the first."""
    signature = inspect.signature(install)

    @functools.wraps(install)
    def guarded(*args, **kwargs):
        if not _INSTALL_HOLD.acquire(blocking=False):
            signature.bind(*args, **kwargs).arguments["on_line"](
                "[error] An install of RayHunter is already under way. Try again when it has "
                "ended.")
            return 1
        try:
            return install(*args, **kwargs)
        finally:
            _INSTALL_HOLD.release()

    return guarded

# ---------------------------------------------------------------------------
# SSRF / download hardening (mirrors flasher.py)
# ---------------------------------------------------------------------------

_ALLOWED_HOSTS = frozenset((
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
))
_ALLOWED_HOST_SUFFIX = ".githubusercontent.com"


def _host_allowed(host: Optional[str]) -> bool:
    if not host:
        return False
    h = host.lower().split("@")[-1].split(":")[0]
    return h in _ALLOWED_HOSTS or h.endswith(_ALLOWED_HOST_SUFFIX)


def _require_allowed_url(url: str) -> str:
    if not isinstance(url, str) or not url:
        raise ValueError("refusing empty/invalid download URL")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        raise ValueError(f"refusing non-https URL scheme {parts.scheme!r}: {url!r}")
    if not _host_allowed(parts.hostname):
        raise ValueError(f"refusing URL to non-allowlisted host {parts.hostname!r}: {url!r}")
    return url


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme.lower() != "https" or not _host_allowed(parts.hostname):
            raise urllib.error.HTTPError(
                newurl, code,
                f"refusing redirect to non-allowlisted location: {newurl!r}",
                headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_AllowlistRedirectHandler())


def _open(url: str):
    """The answer to a GET of *url*, for the caller to read in pieces and to close. Only an
    https address of GitHub's is asked, and an answer that sends the request elsewhere is
    refused (``_OPENER``)."""
    _require_allowed_url(url)
    return _OPENER.open(urllib.request.Request(url, headers=_UA), timeout=60)


# ---------------------------------------------------------------------------
# ADB plumbing
# ---------------------------------------------------------------------------

def find_adb() -> Optional[str]:
    # Explicit override first, then PATH, then CC's own tools dir (where a provisioned/hand-dropped
    # platform-tools lives — same convention as the crack tools + qFlipper), then the OS SDK locations.
    override = os.environ.get("CC_ADB")
    if override and os.path.isfile(override):
        return override
    path = shutil.which("adb")
    if path:
        return path
    exe = "adb.exe" if sys.platform == "win32" else "adb"
    tools_dir = os.environ.get("CC_TOOLS_DIR") or os.path.join(
        os.path.expanduser("~"), ".cyber-controller", "tools")
    candidates: List[str] = [
        os.path.join(tools_dir, "platform-tools", exe),
        os.path.join(tools_dir, exe),
    ]
    if sys.platform == "win32":
        for env_key in ("LOCALAPPDATA", "USERPROFILE"):
            base = os.environ.get(env_key, "")
            if base:
                candidates.append(os.path.join(base, "Android", "Sdk", "platform-tools", "adb.exe"))
        candidates.append(r"C:\platform-tools\adb.exe")
    elif sys.platform == "darwin":
        candidates.append(os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"))
    else:
        candidates.append(os.path.expanduser("~/Android/Sdk/platform-tools/adb"))
        candidates.append("/usr/local/bin/adb")
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def adb_available() -> bool:
    return find_adb() is not None


def _adb_argv(*args: str) -> List[str]:
    adb = find_adb()
    if not adb:
        raise FileNotFoundError("adb not found on PATH or in known locations")
    return [adb, *args]


# Argv flags whose immediately-following value is a secret (e.g. a device admin
# password). The value must never be echoed to the on_line sink, which the UI
# surfaces and can export/persist to disk.
_SECRET_ARG_FLAGS = frozenset({"--admin-password"})


def _redacted_cmdline(args: List[str]) -> str:
    """Build the '$ ...' log line for an argv, masking any value that follows a
    known secret flag so cleartext credentials never reach on_line. Only the
    display string is redacted; the real argv is still passed to the subprocess.
    """
    parts: List[str] = []
    mask_next = False
    for a in args:
        if mask_next:
            parts.append("***")
            mask_next = False
        else:
            parts.append(a)
            if a in _SECRET_ARG_FLAGS:
                mask_next = True
    return "$ " + " ".join(parts)


def _run_adb(args: List[str], on_line: Line, timeout: int = 120) -> Tuple[int, str]:
    on_line(_redacted_cmdline(args))
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, bufsize=1)
    except FileNotFoundError as e:
        on_line(f"[error] {e}")
        return 127, ""
    lines: List[str] = []

    # Drain stdout on a separate thread so the wall-clock timeout below is enforced
    # independently of the read loop. A child that stalls without emitting output
    # (e.g. `adb wait-for-device` with nothing attached) never yields EOF; if we read
    # inline, `for line in proc.stdout` blocks forever and proc.wait(timeout=...) is
    # never reached, so the timeout is silently ignored and the child is leaked.
    def _reader() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                stripped = line.rstrip("\n")
                lines.append(stripped)
                on_line(stripped)
        except Exception:
            pass

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)
        reader.join(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        reader.join(timeout=5)
        on_line("[error] adb command timed out")
        return -1, "\n".join(lines)
    except Exception as e:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        reader.join(timeout=5)
        on_line(f"[error] {e}")
        return -1, "\n".join(lines)
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
    on_line(f"[exit {proc.returncode}]")
    return proc.returncode, "\n".join(lines)


def _run_adb_quiet(args: List[str], timeout: int = 30) -> Tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception:
        return -1, ""


# ---------------------------------------------------------------------------
# Device detection
# ---------------------------------------------------------------------------

def list_devices(on_line: Line) -> List[Dict[str, str]]:
    """Return a list of dicts with 'serial' and 'state' for each connected ADB device."""
    try:
        argv = _adb_argv("devices")
    except FileNotFoundError:
        on_line("[error] adb not found")
        return []
    rc, output = _run_adb(argv, on_line)
    if rc != 0:
        return []
    devices = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append({"serial": parts[0], "state": parts[1]})
    return devices


def wait_for_device(on_line: Line, serial: Optional[str] = None, timeout: int = 60) -> bool:
    try:
        args = _adb_argv()
    except FileNotFoundError:
        on_line("[error] adb not found")
        return False
    if serial:
        args += ["-s", serial]
    args += ["wait-for-device"]
    on_line("[adb] waiting for device...")
    rc, _ = _run_adb(args, on_line, timeout=timeout)
    return rc == 0


# ---------------------------------------------------------------------------
# ADB operations
# ---------------------------------------------------------------------------

def adb_shell(command: str, on_line: Line,
              serial: Optional[str] = None) -> Tuple[int, str]:
    args = _adb_argv()
    if serial:
        args += ["-s", serial]
    args += ["shell", command]
    return _run_adb(args, on_line)


def adb_push(local: str, remote: str, on_line: Line,
             serial: Optional[str] = None) -> int:
    args = _adb_argv()
    if serial:
        args += ["-s", serial]
    args += ["push", local, remote]
    rc, _ = _run_adb(args, on_line)
    return rc


def adb_forward(local_port: int, remote_port: int, on_line: Line,
                serial: Optional[str] = None) -> int:
    args = _adb_argv()
    if serial:
        args += ["-s", serial]
    args += ["forward", f"tcp:{local_port}", f"tcp:{remote_port}"]
    rc, _ = _run_adb(args, on_line)
    return rc


def adb_forward_remove(local_port: int, on_line: Line,
                       serial: Optional[str] = None) -> int:
    args = _adb_argv()
    if serial:
        args += ["-s", serial]
    args += ["forward", "--remove", f"tcp:{local_port}"]
    rc, _ = _run_adb(args, on_line)
    return rc


def adb_reboot(on_line: Line, serial: Optional[str] = None) -> int:
    args = _adb_argv()
    if serial:
        args += ["-s", serial]
    args += ["reboot"]
    rc, _ = _run_adb(args, on_line, timeout=30)
    return rc


# ---------------------------------------------------------------------------
# Profile registry
# ---------------------------------------------------------------------------

ADB_PROFILES: Dict[str, Dict] = {
    "rayhunter": {
        "id": "rayhunter",
        "label": "RayHunter IMSI Catcher Detector (EFF)",
        "repo": "EFForg/rayhunter",
        "device": "Orbic RC400L",
        "api_endpoint": "/api/analysis",
        "api_port": 8080,
    },
}


# ---------------------------------------------------------------------------
# GitHub release helpers
# ---------------------------------------------------------------------------

_RELEASE_API_TMPL = "https://api.github.com/repos/{repo}/releases/latest"
#: A release's tag as the name of a folder: both installs unpack into a folder it names.
_FOLDER_TAG = re.compile("[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}")


def _github_latest(repo: str) -> Tuple[str, List[Dict]]:
    """The latest release of *repo*, as (tag, assets), asked for as a flash asks for a
    firmware's (``flash_core._github_latest``). Why GitHub gave none is said in the app's words
    for it, as the reason of a ``RuntimeError``, and so is a tag that cannot name a folder."""
    try:
        tag, assets = flash_core._github_latest(_RELEASE_API_TMPL.format(repo=repo))
    except releases.NotAsked as exc:
        raise RuntimeError(exc.reason("RayHunter")) from exc
    if not _FOLDER_TAG.fullmatch(tag) or kept_files.is_device_name(tag):
        raise RuntimeError(f"The release's name {tag!r} cannot be used as the name of a folder, "
                           "so nothing was downloaded.")
    return tag, assets


def _pick_platform_asset(assets: List[Dict]) -> Optional[Dict]:
    """Select the release zip matching the current OS + arch."""
    system = platform.system().lower()
    machine = platform.machine().lower()

    # map platform.machine() -> rayhunter's naming convention. NOTE macOS assets are named
    # "macos-intel" / "macos-arm" (NOT x86_64/arm64), so an Intel Mac (machine=x86_64) needs
    # "intel" in its token list or it matches no asset; Apple Silicon already matches via "arm".
    arch_map: Dict[str, List[str]] = {
        "x86_64": ["x86_64", "x64", "intel"],
        "amd64": ["x86_64", "x64", "intel"],
        "aarch64": ["aarch64", "arm64", "arm"],
        "arm64": ["aarch64", "arm64", "arm"],
        "armv7l": ["armv7"],
    }

    os_tokens: List[str] = []
    if system == "windows":
        os_tokens = ["windows"]
    elif system == "darwin":
        os_tokens = ["macos"]
    else:
        os_tokens = ["linux"]

    arch_tokens = arch_map.get(machine, [machine])

    # score each asset: must match os AND arch, prefer exact arch match
    best: Optional[Dict] = None
    best_score = -1
    for a in assets:
        name = a.get("name", "").lower()
        if not name.endswith(".zip"):
            continue
        if name.endswith(".sha256"):
            continue
        os_match = any(t in name for t in os_tokens)
        if not os_match:
            continue
        for i, at in enumerate(arch_tokens):
            if at in name:
                score = len(arch_tokens) - i
                if score > best_score:
                    best = a
                    best_score = score
                break
    return best


# ---------------------------------------------------------------------------
# Cache / download
# ---------------------------------------------------------------------------

def cache_dir() -> str:
    """The folder the older install over adb unpacks a release into: ``rayhunter-downloads`` in
    the app's own folder. It is made on first use, for the person's account only."""
    return kept_files.Kept("rayhunter-downloads", "").folder()


@contextmanager
def _kept_archive(asset: Dict, tag: str, sha256: str, on_line: Line) -> Iterator[str]:
    """Keep the archive *asset* of the release *tag* in the app's store of downloads, under its
    own name, and give its path while this lasts.

    It is written as it arrives (``downloads.keep``), with ``downloads.MOST_ARCHIVE_BYTES`` at
    most, and held to the digest the release lists for it and to *sha256*: one that does not
    match either is ``downloads.Refused``, and nothing of it is kept. From before it is asked
    for until this ends it is held as a flash holds the file it uses, so that a delete of it
    is refused (``flash_core.delete_download``). Where it is held already, this one is refused at
    once with a ``RuntimeError`` that says so: a download that trickles keeps its hold for as
    long as it lasts."""
    name = flash_core._safe_cache_name(asset["name"])
    url = asset.get("browser_download_url")
    path = os.path.join(downloads.folder(), name)
    said = downloads.Said(**downloads.what_a_release_lists(asset), pin=sha256, release=tag)
    hold = flash_core._path_lock(path)
    if not hold.acquire(blocking=False):
        raise RuntimeError(f"An install of RayHunter {tag} is already fetching or unpacking "
                           f"{downloads.shown(name)}. Try again when it has ended.")
    try:
        on_line(f"[download] {downloads.shown(name)}")
        kept = downloads.keep(lambda: _open(url), path, url, said, downloads.MOST_ARCHIVE_BYTES,
                              on_line)
        on_line(f"[download] {kept.size} bytes -> {downloads.shown(name)}")
        yield path
    finally:
        hold.release()


# ---------------------------------------------------------------------------
# Version detection
# ---------------------------------------------------------------------------

def installed_version(on_line: Line, serial: Optional[str] = None) -> Optional[str]:
    """Read the installed RayHunter version from the device (daemon --version)."""
    try:
        args = _adb_argv()
    except FileNotFoundError:
        return None
    if serial:
        args += ["-s", serial]
    args += ["shell", "/data/rayhunter/rayhunter-daemon --version 2>/dev/null || echo NOTFOUND"]
    rc, output = _run_adb_quiet(args)
    if rc != 0 or "NOTFOUND" in output:
        return None
    # output is typically "rayhunter-daemon <version>"
    for line in output.strip().splitlines():
        line = line.strip()
        if line and "NOTFOUND" not in line:
            parts = line.split()
            return parts[-1] if parts else line
    return None


def latest_version(profile_id: str = "rayhunter") -> Tuple[Optional[str], Optional[str]]:
    """Return (tag, download_url) for the latest release, or (None, None) on error."""
    profile = ADB_PROFILES.get(profile_id)
    if not profile:
        return None, None
    try:
        tag, assets = _github_latest(profile["repo"])
    except Exception:
        return None, None
    pick = _pick_platform_asset(assets)
    url = pick.get("browser_download_url") if pick else None
    return tag, url


def check_version(on_line: Line, serial: Optional[str] = None,
                  profile_id: str = "rayhunter") -> Dict[str, Optional[str]]:
    """Return {'installed': ..., 'latest': ..., 'update_available': bool}."""
    inst = installed_version(on_line, serial=serial)
    ltag, _ = latest_version(profile_id)
    update = False
    if inst and ltag:
        # strip leading 'v' for comparison
        iv = inst.lstrip("v")
        lv = ltag.lstrip("v")
        update = iv != lv
    return {"installed": inst, "latest": ltag, "update_available": update}


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

def _extract_zip(zip_path: str, dest_dir: str, on_line: Line) -> str:
    """Extract a zip, enforcing path-traversal safety. Returns the extraction directory."""
    on_line(f"[extract] {os.path.basename(zip_path)}")
    real_dest = os.path.realpath(dest_dir)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            # reject absolute paths and path traversal
            if info.filename.startswith("/") or ".." in info.filename.split("/"):
                raise ValueError(f"refusing zip entry with path traversal: {info.filename!r}")
            # On Windows 10 and before, a file written to a device's name is written to the device.
            if any(kept_files.is_device_name(part) for part in info.filename.split("/")):
                raise ValueError(
                    f"refusing zip entry that Windows takes for a device: {info.filename!r}")
            target = os.path.realpath(os.path.join(dest_dir, info.filename))
            if not target.startswith(real_dest + os.sep) and target != real_dest:
                raise ValueError(f"refusing zip entry that escapes dest: {info.filename!r}")
        zf.extractall(dest_dir)
    on_line(f"[extract] done -> {dest_dir}")
    return dest_dir


def _find_installer_binary(extract_dir: str) -> Optional[str]:
    """Locate the installer binary inside the extracted release. Skips in-progress staging dirs
    (``.stage-*``) and backups (``.old-*``) so a half-finished provision is never resolved as usable."""
    for root, dirs, files in os.walk(extract_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            if f.startswith("installer") and not f.endswith((".sha256", ".md")):
                return os.path.join(root, f)
    return None


#: A SHA-256 digest as the first word of a ``.sha256`` file gives it, in small letters.
_DIGEST = re.compile("[0-9a-f]{64}")
#: The most of a ``.sha256`` file that is read: 64 hex digits, two blanks and the archive's
#: name. Those of RayHunter v0.13.0 have 98 to 103 bytes.
_MOST_SHA256_FILE_BYTES = 4096


def _checksum_for(assets: List[Dict], name: str, on_line: Line) -> Optional[str]:
    """The SHA-256 the release's archive *name* has to have: the one in the release's
    ``<name>.sha256`` file where it has one, else the owner's pin in CC_RAYHUNTER_SHA256 where it
    is set, else None.

    A ``.sha256`` file the release lists decides, also over a pin: where it has no address,
    cannot be fetched, is not text or does not begin with 64 hex digits, this raises ValueError
    with the words that say so. A pin that is asked and is not 64 hex digits raises it too."""
    sidecar = next((a for a in assets if a.get("name") == name + ".sha256"), None)
    if not sidecar:
        pinned = os.environ.get("CC_RAYHUNTER_SHA256", "").strip().lower()
        if not pinned:
            return None
        if not _DIGEST.fullmatch(pinned):
            raise ValueError("CC_RAYHUNTER_SHA256 is not a SHA-256 digest (64 hex digits), so "
                             "nothing was downloaded.")
        on_line("[rayhunter] no .sha256 sidecar — using the CC_RAYHUNTER_SHA256 pinned digest")
        return pinned
    file = f"the release's {name}.sha256"
    url = sidecar.get("browser_download_url")
    if not url:
        raise ValueError(f"{file} has no address")
    try:
        body = downloads.whole(lambda: _open(url), file, _MOST_SHA256_FILE_BYTES)
    except downloads.Refused as exc:
        if str(exc) == downloads._ended_early(file):
            raise ValueError(str(exc)) from exc
        # The release lists no length for this file: only the answer's header gave one.
        if str(exc) == downloads._longer_than_listed(file):
            raise ValueError(f"Nothing was written. The answer with {file} was longer than it "
                             "said. Try again.") from exc
        # Longer than the most: the store's words for that count in MB.
        raise ValueError(f"{file} could not be read whole within {_MOST_SHA256_FILE_BYTES} "
                         "bytes, the most the app takes of a .sha256 file") from exc
    except Exception as exc:
        raise ValueError(f"{file} could not be fetched: {exc}") from exc
    try:
        words = body.decode("utf-8").split()
    except UnicodeDecodeError:
        raise ValueError(f"{file} is not text") from None
    if not words or not _DIGEST.fullmatch(words[0].lower()):
        raise ValueError(f"{file} holds no SHA-256 digest")
    return words[0].lower()


def _unverified(exc: Exception, on_line: Line) -> int:
    """End an install whose check could not end, and say so: the installer is never run on an
    archive nobody checked."""
    on_line(f"[error] sha256 verification could not complete: {exc}")
    on_line("[error] refusing to install unverified firmware")
    return 1


@_one_install_at_a_time
def install_rayhunter(on_line: Line, serial: Optional[str] = None,
                      admin_password: Optional[str] = None,
                      admin_ip: str = "192.168.1.1",
                      method: str = "network") -> int:
    """Download and install RayHunter on the connected Orbic RC400L.

    method:
      'network'  -- use the EFF network installer (./installer orbic --admin-password ...).
                    Requires the host to be on the Orbic's WiFi or USB tethered.
      'usb'      -- use the legacy USB+ADB installer (./installer orbic-usb).
                    Windows support is limited; Linux/macOS preferred.

    The archive is held against the SHA-256 :func:`_checksum_for` gives. Where it gives none,
    nothing is downloaded and the installer is not run.

    Returns 0 on success, non-zero on failure.
    """
    # M-4: admin_ip flows into a "--admin-ip" argv element and a "http://{admin_ip}:8080" URL.
    # Validate it as a literal IP so a future caller can't smuggle a host / SSRF target through it.
    try:
        ipaddress.ip_address(admin_ip)
    except ValueError:
        on_line(f"[error] invalid admin_ip {admin_ip!r} (must be a literal IPv4/IPv6 address)")
        return 1

    profile = ADB_PROFILES["rayhunter"]
    on_line(f"[rayhunter] fetching latest release from {profile['repo']}...")

    try:
        tag, assets = _github_latest(profile["repo"])
    except Exception as e:
        on_line(f"[error] failed to fetch release info: {e}")
        return 1

    on_line(f"[rayhunter] latest release: {tag}")
    pick = _pick_platform_asset(assets)
    if not pick:
        on_line("[error] no release asset found for this platform "
                f"({platform.system()} {platform.machine()})")
        return 1

    dl_url = pick.get("browser_download_url")
    if not dl_url:
        on_line("[error] no download URL in release asset")
        return 1

    zip_name = pick["name"]
    try:
        expected_hash = _checksum_for(assets, zip_name, on_line)
    except ValueError as e:
        return _unverified(e, on_line)
    if expected_hash is None:
        on_line(f"[error] The release has no .sha256 file for {zip_name} and no "
                "CC_RAYHUNTER_SHA256 pin is set, so the installer is not run.")
        return 1

    cache = cache_dir()
    with ExitStack() as held:
        try:
            zip_path = held.enter_context(_kept_archive(pick, tag, expected_hash, on_line))
        except Exception as e:
            on_line(f"[error] download failed: {e}")
            return 1
        on_line("[rayhunter] sha256 OK")

        # What an earlier or cut-off download left goes first: an installer of it that stayed
        # would be found and run in place of the one just checked.
        extract_dir = os.path.join(cache, f"rayhunter-{tag}")
        try:
            if os.path.isdir(extract_dir):
                shutil.rmtree(extract_dir)
            os.makedirs(extract_dir, exist_ok=True)
        except OSError as e:
            on_line(f"[error] {extract_dir} could not be emptied or made for the release, so no "
                    f"installer is run. The system said: {e}")
            return 1

        try:
            _extract_zip(zip_path, extract_dir, on_line)
        except Exception as e:
            on_line(f"[error] extraction failed: {e}")
            return 1

    installer_bin = _find_installer_binary(extract_dir)
    if not installer_bin:
        on_line("[error] installer binary not found in release archive")
        return 1

    # make executable on POSIX
    if sys.platform != "win32":
        try:
            os.chmod(installer_bin, 0o755)
        except OSError:
            pass

    on_line(f"[rayhunter] found installer: {os.path.basename(installer_bin)}")
    on_line(f"[rayhunter] install method: {method}")

    # build installer command
    argv: List[str] = [installer_bin]
    if method == "usb":
        argv.append("orbic-usb")
    else:
        argv.append("orbic")
        if admin_password:
            argv += ["--admin-password", admin_password]
        if admin_ip != "192.168.1.1":
            argv += ["--admin-ip", admin_ip]

    on_line("[rayhunter] running installer...")
    rc, _ = _run_adb(argv, on_line, timeout=300)
    if rc == 0:
        on_line("[rayhunter] install complete")
    else:
        on_line(f"[rayhunter] installer exited with code {rc}")
    return rc


# ---------------------------------------------------------------------------
# Manual install (direct ADB push, for when the EFF installer is unavailable)
# ---------------------------------------------------------------------------

# paths on the Orbic device
_DEVICE_BASE = "/data/rayhunter"
_DEVICE_DAEMON = f"{_DEVICE_BASE}/rayhunter-daemon"
_DEVICE_CONFIG = f"{_DEVICE_BASE}/config.toml"
_DEVICE_INIT = "/etc/init.d/rayhunter_daemon"

_DEFAULT_CONFIG = """\
qmdl_store_path = "/data/rayhunter/qmdl"
port = 8080
debug_mode = false
colorblind_mode = false
device = "orbic"
ui_level = 1
key_input_mode = 0
auto_check_updates = false
wifi_enabled = false

[analyzers]
imsi_requested = true
connection_redirect_2g_downgrade = true
lte_sib6_and_7_downgrade = true
null_cipher = true
nas_null_cipher = true
incomplete_sib = true
test_analyzer = false
diagnostic_analyzer = true
"""

_INIT_SCRIPT = """\
#! /bin/sh
set -e
case "$1" in
start)
    echo -n "Starting rayhunter: "
    start-stop-daemon -S -b --make-pidfile --pidfile /tmp/rayhunter.pid \\
    --startas /bin/sh -- -c "RUST_LOG=info exec /data/rayhunter/rayhunter-daemon /data/rayhunter/config.toml > /data/rayhunter/rayhunter.log 2>&1"
    echo "done"
    ;;
stop)
    echo -n "Stopping rayhunter: "
    start-stop-daemon -K -p /tmp/rayhunter.pid
    echo "done"
    ;;
restart)
    $0 stop
    $0 start
    ;;
*)
    echo "Usage rayhunter_daemon { start | stop | restart }" >&2
    exit 1
    ;;
esac
exit 0
"""


def _push_text(text: str, remote: str, suffix: str, on_line: Line,
               serial: Optional[str]) -> int:
    """Push *text* to *remote* from a file of its own in temp, with unix line ends. Another
    install, to another device, has files of its own. The file is removed when the push ends,
    and when it fails."""
    handle, local = tempfile.mkstemp(prefix="cc-rayhunter-", suffix=suffix)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return adb_push(local, remote, on_line, serial=serial)
    finally:
        try:
            os.unlink(local)
        except OSError:
            pass


def install_manual(daemon_binary_path: str, on_line: Line,
                   serial: Optional[str] = None) -> int:
    """Push a pre-built rayhunter-daemon binary + config + init script via ADB.

    For advanced users who have already rooted their device and have the daemon
    binary (e.g. cross-compiled from source). Returns 0 on success.
    """
    if not os.path.isfile(daemon_binary_path):
        on_line(f"[error] daemon binary not found: {daemon_binary_path}")
        return 1

    on_line("[rayhunter] creating directories on device...")
    rc, _ = adb_shell(f"mkdir -p {_DEVICE_BASE}/qmdl {_DEVICE_BASE}/scripts {_DEVICE_BASE}/bin",
                      on_line, serial=serial)
    if rc != 0:
        on_line("[error] failed to create device directories")
        return rc

    on_line("[rayhunter] pushing daemon binary...")
    rc = adb_push(daemon_binary_path, _DEVICE_DAEMON, on_line, serial=serial)
    if rc != 0:
        on_line("[error] failed to push daemon binary")
        return rc

    adb_shell(f"chmod 755 {_DEVICE_DAEMON}", on_line, serial=serial)

    # push config (only if not already present)
    rc, output = adb_shell(f"test -f {_DEVICE_CONFIG} && echo EXISTS || echo MISSING",
                           on_line, serial=serial)
    # The probe always exits 0 shell-side, so a non-zero rc — or output carrying
    # neither token (e.g. "error: device offline" while the transport re-settles
    # right after the big binary push) — means the probe itself failed and the
    # config state is unknown. Only skip the push when the probe *cleanly* reports
    # EXISTS; otherwise treat the config as absent and push it. Skipping on an
    # indeterminate probe ships a daemon with no config.toml, which fails to start —
    # a broken install reported as success.
    if not (rc == 0 and "EXISTS" in output):
        on_line("[rayhunter] pushing default config...")
        config_rc = _push_text(_DEFAULT_CONFIG, _DEVICE_CONFIG, ".toml", on_line, serial)
        if config_rc != 0:
            on_line("[error] failed to push default config")
            return config_rc
    else:
        on_line("[rayhunter] config already exists on device, skipping")

    # push init script
    on_line("[rayhunter] pushing init script...")
    init_rc = _push_text(_INIT_SCRIPT, _DEVICE_INIT, ".sh", on_line, serial)
    if init_rc != 0:
        # The init script is what auto-starts the daemon at boot; without it the
        # install is broken even though the binary landed. Never report success.
        on_line("[error] failed to push init script — RayHunter will not auto-start")
        return init_rc

    adb_shell(f"chmod 755 {_DEVICE_INIT}", on_line, serial=serial)

    on_line("[rayhunter] manual install complete. Reboot the device to start RayHunter.")
    return 0


# ---------------------------------------------------------------------------
# Port forwarding
# ---------------------------------------------------------------------------

def setup_forward(on_line: Line, serial: Optional[str] = None,
                  local_port: int = 8080, remote_port: int = 8080) -> int:
    on_line(f"[rayhunter] forwarding tcp:{local_port} -> tcp:{remote_port}")
    return adb_forward(local_port, remote_port, on_line, serial=serial)


def remove_forward(on_line: Line, serial: Optional[str] = None,
                   local_port: int = 8080) -> int:
    on_line(f"[rayhunter] removing forward on tcp:{local_port}")
    return adb_forward_remove(local_port, on_line, serial=serial)


# ---------------------------------------------------------------------------
# Status check
# ---------------------------------------------------------------------------

def check_status(on_line: Line, profile_id: str = "rayhunter",
                 host: str = "localhost", timeout: float = 5.0) -> Dict:
    """Query the RayHunter API to check if it's running.

    Tries localhost (assumes port forward is active) first.
    Returns a dict with 'running' (bool), 'status_code', 'response', 'error'.
    """
    profile = ADB_PROFILES.get(profile_id)
    if not profile:
        return {"running": False, "error": f"unknown profile: {profile_id}"}

    port = profile["api_port"]
    endpoint = profile["api_endpoint"]
    url = f"http://{host}:{port}{endpoint}"

    on_line(f"[rayhunter] checking {url}")
    r = None
    try:
        # Do NOT follow redirects (a local endpoint must not bounce the probe to another host) and
        # stream the body so an oversized/hostile response can't be read uncapped into memory. Mirrors
        # the orbic_status / rayhunter_monitor bounded-read policy (shared _STATUS_MAX_BYTES cap).
        r = requests.get(url, timeout=timeout, allow_redirects=False, stream=True)
        running = r.status_code == 200
        result: Dict = {
            "running": running,
            "status_code": r.status_code,
            "error": None,
        }
        # Reject early if the server ADVERTISES an oversized body, then enforce the REAL stream size too
        # (Content-Length may be absent or lie) by reading one byte past the cap to detect overflow.
        declared = r.headers.get("Content-Length") if getattr(r, "headers", None) else None
        if declared is not None:
            try:
                over_declared = int(declared) > _STATUS_MAX_BYTES
            except (TypeError, ValueError):
                over_declared = False
            if over_declared:
                on_line(f"[rayhunter] status response too large ({declared} bytes) -- body ignored")
                result["response"] = None
                result["error"] = "response too large"
                return result
        body = r.raw.read(_STATUS_MAX_BYTES + 1, decode_content=True)
        if len(body) > _STATUS_MAX_BYTES:
            on_line("[rayhunter] status response exceeded byte cap -- body ignored")
            result["response"] = None
            result["error"] = "response too large"
            return result
        text = body.decode("utf-8", "replace") if body else ""
        try:
            result["response"] = json.loads(text) if text else None
        except ValueError:
            result["response"] = text[:500] if text else None
        on_line(f"[rayhunter] status: {'running' if running else 'not running'} "
                f"(HTTP {r.status_code})")
        return result
    except requests.ConnectionError:
        on_line("[rayhunter] connection refused -- RayHunter not reachable "
                "(is port forwarding active?)")
        return {"running": False, "status_code": None, "response": None,
                "error": "connection refused"}
    except requests.Timeout:
        on_line("[rayhunter] request timed out")
        return {"running": False, "status_code": None, "response": None,
                "error": "timeout"}
    except Exception as e:
        on_line(f"[rayhunter] status check failed: {e}")
        return {"running": False, "status_code": None, "response": None,
                "error": str(e)}
    finally:
        # Always release the (streamed) connection, including on the redirect/oversize/error paths.
        if r is not None:
            try:
                r.close()
            except Exception:  # noqa: BLE001 - close is best-effort
                pass


def is_running(on_line: Line, serial: Optional[str] = None,
               profile_id: str = "rayhunter") -> bool:
    """Quick check: is the RayHunter daemon process alive on the device?"""
    rc, output = adb_shell("pgrep -f rayhunter-daemon", on_line, serial=serial)
    alive = rc == 0 and output.strip() != ""
    on_line(f"[rayhunter] daemon process: {'alive' if alive else 'not found'}")
    return alive


# ---------------------------------------------------------------------------
# Start / Stop / Restart
# ---------------------------------------------------------------------------

def start_daemon(on_line: Line, serial: Optional[str] = None) -> int:
    on_line("[rayhunter] starting daemon...")
    rc, _ = adb_shell(f"{_DEVICE_INIT} start", on_line, serial=serial)
    return rc


def stop_daemon(on_line: Line, serial: Optional[str] = None) -> int:
    on_line("[rayhunter] stopping daemon...")
    rc, _ = adb_shell(f"{_DEVICE_INIT} stop", on_line, serial=serial)
    return rc


def restart_daemon(on_line: Line, serial: Optional[str] = None) -> int:
    on_line("[rayhunter] restarting daemon...")
    rc, _ = adb_shell(f"{_DEVICE_INIT} restart", on_line, serial=serial)
    return rc


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------

def uninstall_rayhunter(on_line: Line, serial: Optional[str] = None,
                        keep_data: bool = False) -> int:
    """Remove RayHunter from the device. Optionally preserve /data/rayhunter/qmdl."""
    on_line("[rayhunter] stopping daemon...")
    adb_shell(f"{_DEVICE_INIT} stop 2>/dev/null; true", on_line, serial=serial)

    # kill any lingering process
    adb_shell("pkill -f rayhunter-daemon 2>/dev/null; true", on_line, serial=serial)

    on_line("[rayhunter] removing init script...")
    adb_shell(f"rm -f {_DEVICE_INIT}", on_line, serial=serial)

    if keep_data:
        on_line("[rayhunter] preserving recording data, removing binaries + config...")
        adb_shell(f"rm -f {_DEVICE_DAEMON}", on_line, serial=serial)
        adb_shell(f"rm -f {_DEVICE_CONFIG}", on_line, serial=serial)
        adb_shell(f"rm -rf {_DEVICE_BASE}/bin {_DEVICE_BASE}/scripts", on_line, serial=serial)
        adb_shell(f"rm -f {_DEVICE_BASE}/rayhunter.log", on_line, serial=serial)
    else:
        on_line("[rayhunter] removing all RayHunter files...")
        # handle both real dir and symlink
        adb_shell(f"rm -rf {_DEVICE_BASE}", on_line, serial=serial)

    # remove the misc-daemon init script if present (installed by EFF installer)
    adb_shell("rm -f /etc/init.d/misc-daemon 2>/dev/null; true", on_line, serial=serial)

    on_line("[rayhunter] uninstall complete")
    return 0


# ---------------------------------------------------------------------------
# Convenience: full flow (install + forward + verify)
# ---------------------------------------------------------------------------

def full_install(on_line: Line, serial: Optional[str] = None,
                 admin_password: Optional[str] = None,
                 admin_ip: str = "192.168.1.1",
                 method: str = "network",
                 setup_port_forward: bool = True) -> int:
    """Full install flow: download, install, optionally forward, verify."""
    rc = install_rayhunter(on_line, serial=serial, admin_password=admin_password,
                           admin_ip=admin_ip, method=method)
    if rc != 0:
        return rc

    if setup_port_forward:
        fwd_rc = setup_forward(on_line, serial=serial)
        if fwd_rc != 0:
            on_line("[warning] port forwarding failed -- you can still access "
                    f"RayHunter at http://{admin_ip}:8080 via WiFi")

        status = check_status(on_line)
        if status["running"]:
            on_line("[rayhunter] verified: dashboard reachable at http://localhost:8080")
        else:
            on_line("[rayhunter] install finished but dashboard not yet reachable "
                    "(device may still be rebooting)")
    return 0


# ---------------------------------------------------------------------------
# Network installer — the CURRENT rayhunter method (no ADB)
# ---------------------------------------------------------------------------
#
# rayhunter's supported install path is now a NETWORK one: the official installer logs into the
# Orbic's admin over its RNDIS/Wi-Fi link, enables telnet, pushes the daemon + config + init scripts,
# and reboots. There is no ADB and no root shell left behind afterward. CC DRIVES that official
# installer (provisioned like qFlipper) rather than reimplementing the login/telnet/push handshake, so
# it tracks upstream and never claims an install the real tool did not perform. The older install
# over adb above (install_rayhunter) is kept, and nothing in the app starts it.
#
# Note (Orbic reachability): the installer talks to the admin at 192.168.1.1. If the host is also on
# another 192.168.1.0/24 network, that address is contested and the installer reaches the wrong device
# (a classic "scheme is not http" failure when the other .1 forces https). orbic_subnet_conflict()
# surfaces that so the UI can warn instead of failing opaquely. A deactivated SIM must be in the Orbic
# for the radio stack (and thus real capture) to come up; installation itself does not need one.


def installer_tools_dir() -> str:
    """Where CC keeps the provisioned rayhunter installer (~/.cyber-controller/tools/rayhunter)."""
    base = os.environ.get("CC_TOOLS_DIR") or os.path.join(
        os.path.expanduser("~"), ".cyber-controller", "tools")
    return os.path.join(base, "rayhunter")


#: File under the tools dir naming the active promoted version, so discovery resolves EXACTLY that
#: install and can't pick a stale root-level or older installer (R03).
_ACTIVE_POINTER = "ACTIVE"


def _valid_version_dir(tag: str, directory: str) -> bool:
    """True only if *tag* is a safe single directory name that resolves INSIDE *directory* — so a
    corrupt/malicious ACTIVE pointer (``../outside``, a separator, control chars) can never resolve an
    installer outside the tools dir."""
    if not tag or len(tag) > 128 or ".." in tag or "/" in tag or "\\" in tag:
        return False
    if any(ord(c) < 32 for c in tag):
        return False
    resolved = os.path.realpath(os.path.join(directory, tag))
    return resolved == os.path.join(os.path.realpath(directory), tag)


def _write_active_pointer(directory: str, tag: str) -> None:
    """Write the ACTIVE version pointer atomically (temp file → os.replace), so an interrupted write
    never leaves a torn pointer."""
    tmp = os.path.join(directory, _ACTIVE_POINTER + ".tmp-" + os.urandom(4).hex())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(tag)
        os.replace(tmp, os.path.join(directory, _ACTIVE_POINTER))
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def find_installer(directory: Optional[str] = None) -> Optional[str]:
    """Locate the active provisioned rayhunter installer binary, or None. If an ``ACTIVE`` pointer exists
    it is authoritative: the named version dir must be a validated single segment inside the tools dir and
    hold an installer. A pointer that is present but corrupt/invalid returns None — it does NOT silently
    fall back to arbitrary discovery (which could pick a stale/foreign installer). Only when there is NO
    pointer at all does it walk (legacy flat layout)."""
    directory = directory or installer_tools_dir()
    if not os.path.isdir(directory):
        return None
    pointer = os.path.join(directory, _ACTIVE_POINTER)
    if os.path.exists(pointer):
        try:
            with open(pointer, encoding="utf-8") as fh:
                tag = fh.read().strip()
        except (OSError, ValueError):  # ValueError covers a UnicodeDecodeError on a corrupt pointer
            return None
        if not _valid_version_dir(tag, directory):
            return None
        return _find_installer_binary(os.path.join(directory, tag))
    return _find_installer_binary(directory)  # no pointer at all: legacy flat layout


def provision_installer(on_line: Line, directory: Optional[str] = None) -> str:
    """Download the official rayhunter installer for THIS OS, verify its published SHA-256, extract it
    into CC's tools dir, and return the installer path. Fail-closed: a hash mismatch or a missing
    installer raises and installs nothing (mirrors the qFlipper provisioner)."""
    directory = directory or installer_tools_dir()
    os.makedirs(directory, exist_ok=True)
    tag, assets = _github_latest("EFForg/rayhunter")
    asset = _pick_platform_asset(assets)
    if not asset:
        raise RuntimeError("no rayhunter installer for this OS/arch in release " + str(tag))
    name = asset["name"]
    on_line("[rayhunter] " + str(tag) + ": " + name)
    want = _checksum_for(assets, name, on_line)
    if want is None:
        raise RuntimeError(
            "rayhunter release has no .sha256 sidecar and no CC_RAYHUNTER_SHA256 pin set — refusing to "
            "extract an unverified installer")
    with _kept_archive(asset, tag, want, on_line) as zip_path:
        on_line("[rayhunter] SHA-256 verified")

        # Stage → validate → atomically promote. The existing install is only replaced AFTER a good
        # extract, so a failed re-provision never deletes a working installer (the old cleanup wiped
        # the dir first).
        dest = os.path.join(directory, str(tag))
        staging = tempfile.mkdtemp(prefix=".stage-rayhunter-", dir=directory)
        try:
            _extract_zip(zip_path, staging, on_line)
            if not _find_installer_binary(staging):
                raise RuntimeError(
                    "installer binary not found after extract (release layout changed?)")
            _atomic_promote(staging, dest)
            staging = None
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
    # Point ACTIVE at the fresh version FIRST (atomically), so discovery resolves it even if the cleanup
    # below is interrupted; only THEN retire older version dirs. Never delete arbitrary files in the tools
    # dir — a stale root-level artifact is harmless now that ACTIVE is authoritative for discovery.
    _write_active_pointer(directory, str(tag))
    for entry in os.listdir(directory):
        p = os.path.join(directory, entry)
        if entry == _ACTIVE_POINTER or entry.startswith("."):
            continue
        if os.path.isdir(p) and os.path.abspath(p) != os.path.abspath(dest):
            shutil.rmtree(p, ignore_errors=True)
    inst = _find_installer_binary(dest)
    if not inst:
        raise RuntimeError("installer binary not found after install")
    if os.name != "nt":
        try:
            os.chmod(inst, os.stat(inst).st_mode | 0o755)
        except OSError:
            pass
    on_line("[rayhunter] installer ready: " + inst)
    return inst


def _atomic_promote(staging: str, dest: str) -> None:
    """Replace *dest* with the validated *staging* tree, keeping the old *dest* until the swap succeeds
    (Windows can't os.replace onto a non-empty dir): move any existing dest aside, move staging in, drop
    the backup — restoring the backup if the swap fails, so a failure never leaves no install."""
    backup = None
    if os.path.exists(dest):
        backup = dest + ".old-" + os.urandom(4).hex()
        os.replace(dest, backup)
    try:
        os.replace(staging, dest)
    except OSError:
        if backup is not None:
            os.replace(backup, dest)
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _default_installer_runner(argv: List[str], on_line: Line) -> int:
    """Stream the installer's output; the argv is logged with the admin password masked.

    An installer that prints nothing for as long as the app lets any tool is ended with what
    it started, and the run answers -1. One that could not be started answers 1.
    """
    code = tool_process.run(argv, on_line, echo=_redacted_cmdline(argv), name=argv[0],
                            silence=tool_process.TOOL_SILENCE)
    return 1 if code is tool_process.NOT_STARTED else code


@_one_install_at_a_time
def install_orbic_network(admin_password: str, on_line: Line, *, admin_ip: str = "192.168.1.1",
                          admin_username: str = "admin", reset_config: bool = False,
                          allow_provision: bool = True,
                          runner: Optional[Callable[[List[str], Line], int]] = None) -> int:
    """Install rayhunter on the Orbic RC400L via the official NETWORK installer. Returns 0 on success.

    Provisions the installer first if it is not present (allow_provision). The admin password is passed
    to the installer but never echoed (the log line masks it). Never reports success on a no-op: a
    missing installer or a non-zero installer exit returns failure with a clear message."""
    run = runner or _default_installer_runner
    inst = find_installer()
    if not inst and allow_provision:
        try:
            inst = provision_installer(on_line)
        except Exception as exc:  # noqa: BLE001 - surface the honest failure, install nothing
            on_line("[error] could not get the rayhunter installer: " + str(exc))
            return 1
    if not inst:
        on_line("[error] rayhunter installer not available - enable provisioning or install it manually")
        return 1
    argv = [inst, "orbic", "--admin-ip", admin_ip, "--admin-username", admin_username,
            "--admin-password", admin_password]
    if reset_config:
        argv.append("--reset-config")
    rc = run(argv, on_line)
    if rc is tool_process.SILENT:
        on_line("[error] The app ended the install because the installer printed nothing for "
                "too long. What it had already changed on the device is not known.")
    elif rc != 0:
        on_line("[error] rayhunter installer exited " + str(rc) + " - not installed")
    return rc


def _valid_ipv4(value: str) -> bool:
    """True only for a CANONICAL dotted IPv4 — no leading zeros, whitespace, or octal/hex forms. Every
    ``admin_ip`` that reaches a URL or a subprocess is gated on this, so a malformed value can't inject
    AND an ambiguous one (``010.0.0.1``, which a C resolver reads as octal 8.0.0.1) can't be reinterpreted
    downstream. ``ipaddress.IPv4Address`` rejects leading-zero octets; the round-trip check is belt-and-
    suspenders and also rejects trailing junk."""
    try:
        return str(ipaddress.IPv4Address(value)) == value
    except (ipaddress.AddressValueError, ValueError):
        return False


#: The EXACT local-device ranges the Orbic (over RNDIS/Wi-Fi) is ever at — RFC1918 + loopback +
#: link-local. Not Python's broader ``is_private``, which also admits TEST-NET/documentation/reserved
#: ranges (192.0.2/24, 198.51.100/24, 203.0.113/24, 240/4) that are not our local-device policy.
_LOCAL_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8"))


def _is_local_ipv4(value: str) -> bool:
    """True only for an IPv4 in the explicit local-device networks (RFC1918 + loopback + link-local).
    Scopes the status request to the local-device feature so it can't be aimed at an arbitrary host."""
    try:
        a = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, ValueError):
        return False
    return any(a in net for net in _LOCAL_NETS)


#: Cap on the rayhunter status response we'll read into memory (the real payload is a few KB).
_STATUS_MAX_BYTES = 256 * 1024


def orbic_status(admin_ip: str = "192.168.1.1", timeout: float = 6.0) -> Dict:
    """Query the rayhunter web UI on the Orbic. Returns {reachable, running, version, url, stats};
    never raises (offline/unreachable -> reachable False). ``admin_ip`` must be a local/private IPv4
    (the Orbic is always a local device) — anything else is refused without a request, so the status
    probe can't be pointed at an arbitrary host. NOTE: on a host that shares the Orbic's 192.168.1.0/24
    subnet with another network this can hit the wrong device - pair it with orbic_subnet_conflict()."""
    out: Dict = {"reachable": False, "running": False, "version": None, "url": None, "stats": None}
    if not _valid_ipv4(admin_ip) or not _is_local_ipv4(admin_ip):
        out["error"] = "admin_ip must be a local/private IPv4 address"
        return out
    base = "http://" + admin_ip + ":8080"
    out["url"] = base
    try:
        # Do NOT follow redirects — the validated local endpoint must not be able to bounce the probe to
        # another host. Only a real 200 counts as "running"; a 3xx/anything-else stays reachable-only.
        # Cap the body so a hostile/oversized response can't exhaust memory.
        r = requests.get(base + "/api/system-stats", timeout=timeout, allow_redirects=False,
                         stream=True)
        out["reachable"] = True
        if r.status_code == 200:
            body = r.raw.read(_STATUS_MAX_BYTES + 1, decode_content=True)
            if len(body) <= _STATUS_MAX_BYTES:
                j = json.loads(body.decode("utf-8"))
                if isinstance(j, dict):
                    out["running"] = True
                    out["version"] = (j.get("runtime_metadata") or {}).get("rayhunter_version")
                    out["stats"] = j
        r.close()
    except Exception:  # noqa: BLE001 - unreachable is a normal state, not an error
        pass
    return out


def orbic_subnet_conflict(admin_ip: str = "192.168.1.1") -> Dict:
    """Best-effort (Windows) check for the subnet collision that breaks the network install: more than
    one active interface on the Orbic's /24. Returns {conflict, orbic_iface, other_ifaces}; on
    non-Windows or any error it returns conflict=False (unknown) rather than guessing."""
    out: Dict = {"conflict": False, "orbic_iface": None, "other_ifaces": []}
    if os.name != "nt" or not _valid_ipv4(admin_ip):
        return out
    # The /24 prefix to match. admin_ip is validated IPv4, so this never carries a shell metachar — and
    # it is used ONLY in Python below, never interpolated into the PowerShell command, which is a fixed
    # constant string. That removes the command-injection surface entirely.
    prefix = ".".join(admin_ip.split(".")[:3]) + "."
    ps = ("Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { "
          "$ad = Get-NetAdapter -InterfaceIndex $_.InterfaceIndex -ErrorAction SilentlyContinue; "
          "\"$($_.IPAddress)|$($ad.InterfaceDescription)\" }")
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=15)
        for ln in res.stdout.splitlines():
            ln = ln.strip()
            if "|" not in ln:
                continue
            ip, desc = ln.split("|", 1)
            if not ip.startswith(prefix):   # filter to the Orbic's /24 in Python, not in the shell
                continue
            if "remote ndis" in desc.lower() or "rndis" in desc.lower():
                out["orbic_iface"] = desc
            elif desc:
                out["other_ifaces"].append(desc)
        out["conflict"] = bool(out["orbic_iface"]) and bool(out["other_ifaces"])
    except Exception:  # noqa: BLE001
        pass
    return out
