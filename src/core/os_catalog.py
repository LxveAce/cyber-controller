"""Software-OS flashing catalog: write bootable PC/USB operating systems to a USB stick.

This generalizes the single-purpose Tails flow (:mod:`src.core.tails`) into a *catalog* of operating
systems (Tails, Kali, Arch, ...). Each catalog entry knows two things the firmware flasher does not:

  1. **How to RESOLVE its latest version** so the tool never ships a stale OS:
       * Tails  -> the installer feed / version redirector on tails.net
       * Kali   -> parse ``cdimage.kali.org/current/SHA256SUMS`` (the ``current`` path is always latest)
       * Arch   -> the machine-readable feed ``archlinux.org/releng/releases/json/``
     If the network is unavailable the **pinned** (bundled) version in ``os_catalog.json`` is used, so
     flashing still works fully offline.

  2. **How to VERIFY it** (two upstream models):
       * ``image_sig``     (Tails, Arch): a detached OpenPGP ``.sig`` over the IMAGE itself.
       * ``checksums_sig`` (Kali): an OpenPGP ``.gpg`` over a ``SHA256SUMS`` file that lists the image
         hash. Verify the file's signature, then confirm the image's SHA-256 appears in it.

The destructive device write is NOT reimplemented here — it reuses the hardened removable-only writer
in :mod:`src.core.backends.sd_backend` (``confirmed=True`` required; whole drive erased), exactly like
``tails.py``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import urllib.parse
from dataclasses import dataclass
from shutil import which
from typing import Any, Callable, Dict, List, Optional

import requests

from src.core import flash_core, kept_files, tool_process
from src.core import tails as _tails
from src.core.backends import sd_backend as sd
from src.core.resources import resource_path

log = logging.getLogger(__name__)
Line = Callable[[str], None]
Progress = Optional[Callable[[float], None]]

_CATALOG_PARTS = ("src", "config", "os_catalog.json")

# SSRF allowlist for OS metadata + image downloads. Mirrors the tails.py pattern.
_OS_HOSTS = frozenset((
    "tails.net", "download.tails.net", "tails.boum.org", "dl.amnesia.boum.org",
    "cdimage.kali.org", "kali.download",
    "archlinux.org", "www.archlinux.org", "geo.mirror.pkgbuild.com",
    "deb.parrot.sh",
))
_OS_HOST_SUFFIXES = (".tails.net", ".boum.org", ".kali.org", ".archlinux.org",
                     ".mirror.pkgbuild.com", ".parrot.sh")


def _host_allowed(host: Optional[str]) -> bool:
    if not host:
        return False
    h = host.lower().split("@")[-1].split(":")[0]
    return h in _OS_HOSTS or any(h.endswith(s) for s in _OS_HOST_SUFFIXES)


def _require_os_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        raise ValueError(f"refusing non-https OS URL: {url!r}")
    if not _host_allowed(parts.hostname):
        raise ValueError(f"refusing OS URL to non-allowlisted host {parts.hostname!r}")
    return url


# ── catalog model ────────────────────────────────────────────────────

@dataclass
class OSImage:
    id: str
    name: str
    category: str
    description: str
    homepage: str
    image_type: str            # "img" or "iso" (both raw-written to the device)
    resolver: str              # "tails" | "kali" | "arch"
    verify_model: str          # "image_sig" | "checksums_sig"
    gpg_fingerprint: Optional[str]
    pinned: Dict[str, Any]
    extra: Dict[str, Any]      # resolver-specific keys (kali_variant, arch_feed_url, ...)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "OSImage":
        known = {"id", "name", "category", "description", "homepage", "image_type",
                 "resolver", "verify_model", "gpg_fingerprint", "pinned"}
        return cls(
            id=d["id"], name=d["name"], category=d.get("category", ""),
            description=d.get("description", ""), homepage=d.get("homepage", ""),
            image_type=d.get("image_type", "img"), resolver=d["resolver"],
            verify_model=d.get("verify_model", "image_sig"),
            gpg_fingerprint=d.get("gpg_fingerprint"), pinned=d.get("pinned", {}),
            extra={k: v for k, v in d.items() if k not in known},
        )


@dataclass
class Resolved:
    """A concrete, flashable release for one catalog entry."""
    image_id: str
    version: str
    image_url: str
    image_type: str
    verify_model: str
    sig_url: Optional[str] = None
    checksums_url: Optional[str] = None
    checksums_sig_url: Optional[str] = None
    sha256: Optional[str] = None
    gpg_fingerprint: Optional[str] = None
    source: str = "online"     # "online" or "pinned"


@dataclass
class PreparedImage:
    entry: OSImage
    resolved: Resolved
    image_path: str
    digest: str
    size: int
    verification: str


def load_catalog(path: Optional[str] = None) -> List[OSImage]:
    p = path or str(resource_path(*_CATALOG_PARTS))
    with open(p, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return [OSImage.from_dict(d) for d in data.get("images", [])]


def get_image(image_id: str, path: Optional[str] = None) -> OSImage:
    for img in load_catalog(path):
        if img.id == image_id:
            return img
    raise KeyError(f"no such OS image in catalog: {image_id!r}")


def list_images(path: Optional[str] = None) -> List[Dict[str, str]]:
    return [{"id": i.id, "name": i.name, "category": i.category,
             "description": i.description, "image_type": i.image_type}
            for i in load_catalog(path)]


# ── HTTP helpers (allowlisted; monkeypatched in tests) ───────────────

def _http_get_parsed(url: str, timeout: int, extract: Callable[[Any], Any]) -> Any:
    """GET an allowlisted OS-metadata URL and return ``extract(resp)``, following redirects
    MANUALLY and re-validating every hop with ``_require_os_url`` (mirrors ``download()`` and
    firmware_vault._safe_api_get_json). requests' default redirect following is NOT used: a 302
    on an allowlisted host must not bounce a metadata fetch off-allowlist (SSRF) — otherwise the
    SHA256SUMS/feed these resolvers trust could be served by an attacker-chosen endpoint."""
    _require_os_url(url)
    current = url
    for _ in range(8):
        resp = requests.get(current, timeout=timeout, allow_redirects=False)
        try:
            if resp.is_redirect or resp.is_permanent_redirect:
                current = _require_os_url(resp.headers.get("Location", ""))
                continue
            resp.raise_for_status()
            return extract(resp)
        finally:
            resp.close()
    raise ValueError("too many redirects fetching the OS metadata")


def _http_get_text(url: str, timeout: int = 30) -> str:
    return _http_get_parsed(url, timeout, lambda r: r.text)


def _http_get_json(url: str, timeout: int = 30) -> Any:
    return _http_get_parsed(url, timeout, lambda r: r.json())


# ── resolvers ────────────────────────────────────────────────────────

def parse_sha256sums(text: str, filename: str) -> Optional[str]:
    """Return the SHA-256 listed for *filename* in a ``SHA256SUMS`` body, or None."""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"([0-9a-fA-F]{64})[ \t*]+(.+)$", line)
        if m and os.path.basename(m.group(2).strip()) == filename:
            return m.group(1).lower()
    return None


def _resolve_tails(entry: OSImage, on_line: Line) -> Resolved:
    info = _tails.try_fetch_latest(on_line)  # {version, url, sha256} or None
    if not info or not info.get("url"):
        raise RuntimeError("tails feed unavailable")
    img_url = _require_os_url(info["url"])
    base = os.path.basename(urllib.parse.urlsplit(img_url).path)  # tails-amd64-<v>.img
    sig_url = _require_os_url(f"https://tails.net/torrents/files/{base}.sig")
    version = str(info.get("version") or "").strip()
    if not version or version.lower() == "none":
        m = re.search(r"tails-amd64-([0-9][0-9.]*)\.img", base)
        version = m.group(1) if m else "?"
    return Resolved(image_id=entry.id, version=version,
                    image_url=img_url, image_type=entry.image_type, verify_model="image_sig",
                    sig_url=sig_url, sha256=info.get("sha256"),
                    gpg_fingerprint=entry.gpg_fingerprint)


def _resolve_kali(entry: OSImage, on_line: Line) -> Resolved:
    sums_url = entry.pinned["checksums_url"]
    text = _http_get_text(sums_url)
    variant = entry.extra.get("kali_variant", "live-amd64")
    fname = ver = sha = None
    for line in text.splitlines():
        m = re.match(r"([0-9a-fA-F]{64})[ \t*]+(.+)$", line.strip())
        if not m:
            continue
        name = os.path.basename(m.group(2).strip())
        vm = re.match(rf"kali-linux-(.+?)-{re.escape(variant)}\.iso$", name)
        if vm:
            fname, ver, sha = name, vm.group(1), m.group(1).lower()
            break
    if not fname:
        raise RuntimeError(f"no kali {variant} image found in SHA256SUMS")
    base = sums_url.rsplit("/", 1)[0] + "/"
    img_url = _require_os_url(base + fname)
    return Resolved(image_id=entry.id, version=ver, image_url=img_url,
                    image_type=entry.image_type, verify_model="checksums_sig",
                    checksums_url=sums_url, checksums_sig_url=entry.pinned.get("checksums_sig_url"),
                    sha256=sha, gpg_fingerprint=entry.gpg_fingerprint)


def _resolve_arch(entry: OSImage, on_line: Line) -> Resolved:
    feed = entry.extra.get("arch_feed_url", "https://archlinux.org/releng/releases/json/")
    mirror = entry.extra.get("arch_mirror_base", "https://geo.mirror.pkgbuild.com").rstrip("/")
    data = _http_get_json(feed)
    releases = data.get("releases", []) if isinstance(data, dict) else []
    avail = [r for r in releases if r.get("available") and r.get("iso_url") and r.get("sha256_sum")]
    if not avail:
        raise RuntimeError("no available arch release in feed")
    latest_ver = data.get("latest_version")
    rel = next((r for r in avail if r.get("version") == latest_ver), None) or \
        sorted(avail, key=lambda r: str(r.get("release_date") or ""), reverse=True)[0]
    iso_path = rel["iso_url"]
    img_url = _require_os_url(mirror + iso_path if iso_path.startswith("/") else mirror + "/" + iso_path)
    return Resolved(image_id=entry.id, version=str(rel.get("version") or "?"),
                    image_url=img_url, image_type=entry.image_type, verify_model="image_sig",
                    sig_url=_require_os_url(img_url + ".sig"), sha256=str(rel.get("sha256_sum")).lower(),
                    gpg_fingerprint=rel.get("pgp_fingerprint") or entry.gpg_fingerprint)


def _resolve_parrot(entry: OSImage, on_line: Line) -> Resolved:
    """Resolve Parrot's latest release by scanning the versioned ISO directory index.

    Parrot has no stable ``current``/``latest`` ISO path, so we GET the parent index
    (``deb.parrot.sh/parrot/iso/``), pick the highest-semver version subdir, and build the ISO URL.
    Integrity is the SHA-256 published in that version's ``signed-hashes.txt`` — a single PGP
    *inline-clearsigned* document (md5/sha256/sha512 sections; NO detached per-ISO ``.sig``). The
    existing detached-sig verifier can't check a clearsigned file, so we resolve as ``image_sig``
    with the SHA-256 (from the signed file) as the anchor and no ``sig_url``; on any failure we fall
    back to the pinned release. See the entry's ``verify_note`` in os_catalog.json for the full
    manual PGP-verification path against the pinned fingerprint.
    """
    index_url = entry.extra.get("parrot_index_url", "https://deb.parrot.sh/parrot/iso/")
    edition = entry.extra.get("parrot_edition", "security")
    index = _http_get_text(index_url)
    vers = re.findall(r'href="(\d+\.\d+(?:\.\d+)?)/"', index)
    if not vers:
        raise RuntimeError("no Parrot version directories found in index")
    latest = max(vers, key=lambda v: tuple(int(x) for x in v.split(".")))
    base = index_url.rstrip("/") + "/" + latest + "/"
    fname = f"Parrot-{edition}-{latest}_amd64.iso"
    img_url = _require_os_url(base + fname)
    sums_url = _require_os_url(base + "signed-hashes.txt")
    sha = parse_sha256sums(_http_get_text(sums_url), fname)
    if not sha:
        raise RuntimeError(f"no sha256 for {fname} in Parrot signed-hashes.txt")
    return Resolved(image_id=entry.id, version=latest, image_url=img_url,
                    image_type=entry.image_type, verify_model="image_sig",
                    checksums_url=sums_url, sha256=sha, gpg_fingerprint=entry.gpg_fingerprint)


_RESOLVERS: Dict[str, Callable[[OSImage, Line], Resolved]] = {
    "tails": _resolve_tails, "kali": _resolve_kali, "arch": _resolve_arch,
    "parrot": _resolve_parrot,
}


def _pinned(entry: OSImage) -> Resolved:
    p = entry.pinned
    return Resolved(image_id=entry.id, version=str(p.get("version") or "?"),
                    image_url=p["image_url"], image_type=entry.image_type,
                    verify_model=entry.verify_model, sig_url=p.get("sig_url"),
                    checksums_url=p.get("checksums_url"), checksums_sig_url=p.get("checksums_sig_url"),
                    sha256=(p.get("sha256") or None), gpg_fingerprint=entry.gpg_fingerprint,
                    source="pinned")


def resolve(entry: OSImage, on_line: Line, online: bool = True) -> Resolved:
    """Resolve the live latest release; fall back to the pinned (offline) one on any failure."""
    if online:
        fn = _RESOLVERS.get(entry.resolver)
        if fn is not None:
            try:
                r = fn(entry, on_line)
                on_line(f"[os] {entry.name}: latest is {r.version}")
                return r
            except Exception as exc:  # noqa: BLE001 - any failure -> offline fallback
                on_line(f"[os] {entry.name}: could not resolve latest ({exc}); using bundled "
                        f"version {entry.pinned.get('version','?')} (offline).")
    return _pinned(entry)


# ── verification ─────────────────────────────────────────────────────

def _gpg() -> Optional[str]:
    for cand in ("gpg", "gpg2"):
        if which(cand):
            return cand
    return None


def verify_gpg_detached(target_path: str, sig_path: str, fingerprint: Optional[str],
                        on_line: Line) -> Optional[bool]:
    """Verify a detached OpenPGP *sig_path* over *target_path* against *fingerprint*.

    Returns True (good sig from the pinned key), False (bad/foreign sig), or None if gpg is not
    available (caller falls back to SHA-256). Assumes the signing key is already in the keyring.
    """
    gpg = _gpg()
    if not gpg:
        on_line("[os] gpg not found — skipping signature check (SHA-256 will be used instead).")
        return None
    try:
        proc = tool_process.capture([gpg, "--status-fd", "1", "--verify", sig_path, target_path],
                                    whole=120)
    except OSError as exc:
        on_line(f"[os] gpg verify error: {exc}")
        return None
    if isinstance(proc.code, tool_process.Cut) or not proc.seen_gone:
        end = flash_core.tool_ended(proc.code, gpg, seen_gone=proc.seen_gone,
                                    whole=120, on_port=False, writes_board=False)
        on_line(f"[os] gpg verify error: {end.message}")
        return None
    status = proc.stdout + proc.stderr
    flat = status.replace(" ", "")
    # GOODSIG only, not VALIDSIG: a revoked/expired key still emits VALIDSIG (with the fingerprint),
    # so keying off VALIDSIG would accept a sig that revocation invalidated. (Twin of tails; the
    # explicit revoked/expired refuse is below.)
    have_good = "GOODSIG" in status
    if not fingerprint:
        # A good signature from an UNPINNED key proves nothing about authenticity — ANY key in the local
        # keyring (including one an attacker planted) satisfies VALIDSIG. Don't rubber-stamp it as trusted:
        # report "can't establish" (None) so the caller falls through to the SHA-256 anchor instead of
        # writing an image on the strength of a meaningless signature.
        on_line("[os] no pinned key fingerprint for this image — a GPG signature alone can't prove "
                "authenticity; deferring to the SHA-256 check.")
        return None
    # A pinned key whose signature is REVOKED/EXPIRED is worthless — revocation is how a compromised
    # key is killed. gpg emits REVKEYSIG/EXPKEYSIG/EXPSIG (not GOODSIG) for these, so hard-REFUSE.
    if any(m in flat for m in ("REVKEYSIG", "EXPKEYSIG", "EXPSIG")):
        on_line("[os] GPG sig from a REVOKED or EXPIRED key/signature -- REFUSING to trust it "
                "(re-download the image + a current signature).")
        return False
    if have_good and proc.code != 0:
        end = flash_core.tool_ended(proc.code, gpg, whole=120,
                                    on_port=False, writes_board=False)
        on_line(f"[os] gpg verify error: {end.message}")
        return None
    if not have_good:
        # No good signature came back. Tell apart "can't establish authenticity" from "the signature is
        # bad". The normal case for a fresh box is that the pinned signing key simply isn't in the keyring
        # (we never auto-import one), so gpg emits NO_PUBKEY/ERRSIG with no VALIDSIG. That is NOT a forged
        # signature — treat it like a missing gpg and defer to the SHA-256 anchor (None) so a genuine image
        # still flashes. Only a real bad/forged signature (BADSIG, no missing-key marker) hard-refuses.
        if "NO_PUBKEY" in flat or "ERRSIG" in flat:
            on_line("[os] the pinned signing key isn't in your keyring — can't verify the GPG signature; "
                    "deferring to the SHA-256 check (import the pinned key for full PGP assurance).")
            return None
        on_line("[os] GPG signature NOT valid for the expected key")
        return False
    good = fingerprint.replace(" ", "") in flat
    on_line("[os] GPG signature " + ("VALID" if good else "NOT valid for the expected key"))
    return good


def verify_gpg_clearsigned(clearsigned_path: str, fingerprint: Optional[str],
                           on_line: Line) -> Optional[bool]:
    """Verify an INLINE-clearsigned OpenPGP document (e.g. Parrot's ``signed-hashes.txt``) against
    *fingerprint*.

    Returns True (good clearsign from the pinned key), False (bad/foreign), or None if it can't be
    established (gpg missing, or no pinned fingerprint — an unpinned clearsign proves nothing). Parrot
    ships one clearsigned hashes file instead of a detached per-ISO sig, so this is the ONLY way its
    PGP assurance actually gets checked before the SHA-256 it carries is trusted.
    """
    gpg = _gpg()
    if not gpg:
        on_line("[os] gpg not found — cannot verify the clearsigned hashes (SHA-256 alone will be used).")
        return None
    if not fingerprint:
        on_line("[os] no pinned key fingerprint — a clearsigned hashes file can't establish authenticity.")
        return None
    try:
        proc = tool_process.capture([gpg, "--status-fd", "1", "--verify", clearsigned_path],
                                    whole=120)
    except OSError as exc:
        on_line(f"[os] gpg clearsign verify error: {exc}")
        return None
    if isinstance(proc.code, tool_process.Cut) or not proc.seen_gone:
        end = flash_core.tool_ended(proc.code, gpg, seen_gone=proc.seen_gone,
                                    whole=120, on_port=False, writes_board=False)
        on_line(f"[os] gpg clearsign verify error: {end.message}")
        return None
    status = proc.stdout + proc.stderr
    flat = status.replace(" ", "")
    # GOODSIG only, not VALIDSIG -- and hard-refuse a revoked/expired key or expired sig, which are
    # still cryptographically valid (VALIDSIG) but must never be trusted. (Twin of tails.)
    if any(m in flat for m in ("REVKEYSIG", "EXPKEYSIG", "EXPSIG")):
        on_line("[os] clearsigned hashes from a REVOKED or EXPIRED key/signature -- REFUSING to "
                "trust them (re-download a current clearsigned hashes file).")
        return False
    have_good = "GOODSIG" in status
    if have_good and proc.code != 0:
        end = flash_core.tool_ended(proc.code, gpg, whole=120,
                                    on_port=False, writes_board=False)
        on_line(f"[os] gpg clearsign verify error: {end.message}")
        return None
    if not have_good:
        # Same trichotomy as verify_gpg_detached: a missing pinned key (NO_PUBKEY/ERRSIG) can't establish
        # authenticity and defers to SHA-256 (None); a genuinely bad clearsign hard-refuses (False).
        if "NO_PUBKEY" in flat or "ERRSIG" in flat:
            on_line("[os] the pinned signing key isn't in your keyring — can't verify the clearsigned "
                    "hashes; deferring to the SHA-256 check (import the pinned key for full assurance).")
            return None
        on_line("[os] clearsigned hashes NOT valid for the expected key")
        return False
    good = fingerprint.replace(" ", "") in flat
    on_line("[os] clearsigned hashes " + ("VALID" if good else "NOT valid for the expected key"))
    return good


# expose the shared sha256 check (identical semantics to tails.verify_sha256)
verify_sha256 = _tails.verify_sha256


# ── download (allowlisted, redirect-following) ───────────────────────

def download(url: str, dest_dir: str, on_line: Line, on_progress: Progress = None, *,
             require_length: bool = False,
             cancelled: Optional[Callable[[], bool]] = None) -> str:
    """Download an OS image/sig/checksums file from an allowlisted host (redirects re-validated)."""
    _require_os_url(url)
    name = sd._safe_filename(url.rsplit("/", 1)[-1].split("?")[0]) or "download.bin"
    if kept_files.is_device_name(name):
        raise ValueError("refusing image download with a device name")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, name)
    current = url
    for _ in range(8):
        if cancelled and cancelled():
            raise RuntimeError("OS download cancelled before writing")
        resp = requests.get(current, stream=True, timeout=120, allow_redirects=False)
        # try/finally: the streamed socket is released deterministically even when the
        # redirect-allowlist check or raise_for_status raises (mirrors firmware_vault
        # ._safe_streamed_download) — never leak the connection to GC finalization.
        try:
            if resp.is_redirect or resp.is_permanent_redirect:
                current = _require_os_url(resp.headers.get("Location", ""))
                continue
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", 0) or 0)
            if require_length and total <= 0:
                raise ValueError("image download has no known content length")
            written = 0
            with open(dest, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=1 << 20):
                    if cancelled and cancelled():
                        raise RuntimeError("OS download cancelled before writing")
                    fh.write(chunk)
                    written += len(chunk)
                    if on_progress and total:
                        on_progress(min(written / total, 1.0))
            # Completeness: a truncated stream (server/proxy dropped mid-body) ends iter_content
            # WITHOUT raising, so a short read would be promoted to a "complete" OS file and later
            # flashed/trusted. When Content-Length was declared, require we got all of it (mirrors
            # firmware_vault._safe_streamed_download).
            if total and written != total:
                raise ValueError(f"incomplete download: got {written} of {total} bytes")
            on_line(f"[os] downloaded {written} bytes -> {dest}")
            return dest
        finally:
            resp.close()
    raise ValueError("too many redirects fetching the OS file")


# ── flash pipeline ───────────────────────────────────────────────────

def check_os_image(entry: OSImage, resolved: Resolved, image_path: str, on_line: Line,
                   on_progress: Progress = None, sig_path: Optional[str] = None,
                   checksums_path: Optional[str] = None,
                   checksums_sig_path: Optional[str] = None) -> str:
    """Check image bytes against the available signed source or SHA-256 anchor."""
    if not os.path.isfile(image_path):
        raise FileNotFoundError(f"OS image not found: {image_path}")

    fpr = resolved.gpg_fingerprint or entry.gpg_fingerprint
    verified = False
    signed = False

    if resolved.verify_model == "checksums_sig":
        # Kali: the .gpg signs the SHA256SUMS file; the image hash must appear in that file.
        sums_ok: Optional[bool] = None
        if checksums_path and checksums_sig_path:
            sums_ok = verify_gpg_detached(checksums_path, checksums_sig_path, fpr, on_line)
            if sums_ok is False:
                raise ValueError("SHA256SUMS signature is NOT valid for the expected key — refusing.")
        # The enforced hash MUST come from the bytes the signature authenticated. resolved.sha256
        # was parsed during a SEPARATE, unsigned resolve-time GET of SHA256SUMS, so a mirror could
        # sign one list yet feed the resolver a swapped image's hash — the sig would validate a
        # file we never enforce. So when the sig verified, re-parse the hash from the signed
        # checksums_path and enforce THAT; fall back to resolved.sha256 only as an UNAUTHENTICATED
        # integrity anchor when no signature could be established (disclosed below).
        signed_expected = None
        if checksums_path and os.path.isfile(checksums_path):
            with open(checksums_path, "r", encoding="utf-8", errors="replace") as fh:
                signed_expected = parse_sha256sums(fh.read(), os.path.basename(image_path))
        if sums_ok is True:
            if not signed_expected:
                raise ValueError("SHA256SUMS signature verified but lists no hash for this image "
                                 "— refusing to write.")
            expected = signed_expected
            signed = True
        else:
            expected = resolved.sha256 or signed_expected
        if expected:
            if not verify_sha256(image_path, expected, on_line, on_progress):
                raise ValueError("SHA-256 does not match SHA256SUMS — refusing to write.")
            verified = True
        if verified and sums_ok is not True:
            on_line("[os] NOTE: checksum matched but the SHA256SUMS GPG signature was not verified "
                    "(gpg missing or signature file absent). Verify the signature for full assurance.")
    else:
        # image_sig: a detached sig over the image (Tails, Arch), OR an inline-clearsigned hashes file
        # whose SHA-256 is only trustworthy if that clearsign checks out (Parrot).
        if sig_path:
            result = verify_gpg_detached(image_path, sig_path, fpr, on_line)
            if result is True:
                verified = True
                signed = True
            elif result is False:
                raise ValueError("GPG signature is NOT valid for the expected key — refusing to write.")
        # Parrot-style: the SHA-256 came out of a CLEARSIGNED hashes file. That hash is worthless against a
        # MITM unless the clearsign itself is verified — a swapped image + swapped hashes would match. So
        # verify the clearsign, and only then treat the SHA as authenticated.
        if not verified and checksums_path and os.path.isfile(checksums_path):
            clearsig_ok = verify_gpg_clearsigned(checksums_path, fpr, on_line)
            if clearsig_ok is False:
                raise ValueError("Clearsigned hashes are NOT valid for the expected key — refusing to write.")
            if clearsig_ok is True:
                # Enforce the hash from the CLEARSIGN-VERIFIED file, not resolved.sha256 (which was
                # parsed from a separate unsigned resolve-time GET of the same file — a mirror could
                # sign one copy and feed the resolver another).
                with open(checksums_path, "r", encoding="utf-8", errors="replace") as fh:
                    signed_sha = parse_sha256sums(fh.read(), os.path.basename(image_path))
                if not signed_sha:
                    raise ValueError("Clearsigned hashes verified but list no hash for this image "
                                     "— refusing to write.")
                if not verify_sha256(image_path, signed_sha, on_line, on_progress):
                    raise ValueError("SHA-256 does not match the PGP-signed hashes — refusing to write.")
                verified = True
                signed = True
        if not verified and resolved.sha256:
            if not verify_sha256(image_path, resolved.sha256, on_line, on_progress):
                raise ValueError("SHA-256 does not match — refusing to write an unverified image.")
            verified = True
            # DISCLOSE unconditionally: a bare SHA-256 match is an INTEGRITY check, NOT
            # cryptographic authentication — no GPG signature over this image was verified (gpg
            # missing, or the detached .sig / clearsigned hashes were absent). The old
            # `if checksums_path:` gate stayed SILENT for the detached-sig profiles (Tails/Arch)
            # that carry NO hashes file, so a match against a NETWORK-fetched sha (Tails' hash rides
            # the same fetch as the image) authenticated the write with no note and no warning — a
            # MITM serving a matched image+hash pair passed unseen (verify-never-fake). Always tell
            # the operator the real trust level they got.
            on_line("[os] NOTE: SHA-256 matched but the image's GPG signature was not verified "
                    "(gpg missing, or the signature/hashes file was absent) — this is an integrity "
                    "check only, not cryptographic authentication. Verify the signature against "
                    "the pinned key before trusting it.")

    if not verified:
        on_line(f"[os] WARNING: {entry.name} image is UNVERIFIED (no valid signature/checksum). "
                "Strongly verify against the official source before writing.")

    return "signature" if signed else "sha256" if verified else "unverified"


def flash_os_image(entry: OSImage, resolved: Resolved, image_path: str, device: str, on_line: Line,
                   on_progress: Progress = None, sig_path: Optional[str] = None,
                   checksums_path: Optional[str] = None, checksums_sig_path: Optional[str] = None,
                   confirmed: bool = False) -> int:
    """Check and write a local OS image through the existing CLI and Qt path."""
    if not confirmed:
        raise ValueError("flash requires confirmed=True — the entire target USB will be erased")
    verification = check_os_image(entry, resolved, image_path, on_line, on_progress, sig_path,
                                  checksums_path, checksums_sig_path)
    digest = hashlib.sha256()
    with open(image_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    prepared = PreparedImage(entry, resolved, image_path, digest.hexdigest(),
                             os.path.getsize(image_path), verification)
    return write_prepared_image(prepared, device, on_line, on_progress)


def write_prepared_image(prepared: PreparedImage, device: str, on_line: Line,
                         on_progress: Progress = None, *,
                         expected_target: Optional[Dict] = None,
                         on_phase: Optional[Callable[[str], None]] = None,
                         on_open: Optional[Callable[[], None]] = None) -> int:
    """Write bytes that still match the checked image, then read them back."""
    digest = hashlib.sha256()
    with open(prepared.image_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    if (digest.hexdigest() != prepared.digest
            or os.path.getsize(prepared.image_path) != prepared.size):
        raise ValueError("image changed after verification; prepare it again")
    kwargs = {"confirmed": True}
    if expected_target is not None:
        kwargs["expected_target"] = expected_target
    if on_open is not None:
        kwargs["on_open"] = on_open
    rc = sd.write_image(prepared.image_path, device, on_line, on_progress, **kwargs)
    if rc != 0:
        on_line(f"[os] write FAILED (exit {rc})")
        return rc
    if on_phase:
        on_phase("read-back")
    on_line("[os] verifying write (read-back)...")
    if sd.verify_write(prepared.image_path, device, on_line, on_progress):
        on_line(f"[os] done — {prepared.entry.name} USB is ready. "
                "Boot the target machine from this USB.")
        return 0
    on_line("[os] read-back verification FAILED — the USB may be bad; re-flash.")
    return 1


# ── CLI surfaces ─────────────────────────────────────────────────────

def prepare_os_image(entry: OSImage, dest_dir: str, on_line: Line, *,
                     local_image: Optional[str] = None, sig_path: Optional[str] = None,
                     online: bool = True,
                     on_phase: Optional[Callable[[str], None]] = None,
                     require_complete: bool = False,
                     cancelled: Optional[Callable[[], bool]] = None) -> PreparedImage:
    """Resolve, fetch if needed, and check an image without opening a target disk."""
    if on_phase:
        on_phase("resolve")
    resolved = resolve(entry, on_line, online=online)
    if cancelled and cancelled():
        raise RuntimeError("OS preparation cancelled before writing")
    image_path = local_image
    checksums_path = checksums_sig_path = None
    if not image_path:
        if on_phase:
            on_phase("fetch")
        download_options = {"cancelled": cancelled} if cancelled else {}
        image_path = download(resolved.image_url, dest_dir, on_line,
                              require_length=require_complete, **download_options)
        if resolved.verify_model == "image_sig" and resolved.sig_url and not sig_path:
            try:
                sig_path = download(resolved.sig_url, dest_dir, on_line, **download_options)
            except (requests.RequestException, ValueError, OSError) as exc:
                on_line(f"[os] could not fetch signature ({exc}); will fall back to SHA-256.")
        if resolved.verify_model == "image_sig" and resolved.checksums_url:
            try:
                checksums_path = download(resolved.checksums_url, dest_dir, on_line,
                                          **download_options)
            except (requests.RequestException, ValueError, OSError) as exc:
                on_line(f"[os] could not fetch the signed hashes file ({exc}).")
        if resolved.verify_model == "checksums_sig":
            if resolved.checksums_url:
                checksums_path = download(resolved.checksums_url, dest_dir, on_line,
                                          **download_options)
            if resolved.checksums_sig_url:
                try:
                    checksums_sig_path = download(resolved.checksums_sig_url, dest_dir, on_line,
                                                  **download_options)
                except (requests.RequestException, ValueError, OSError) as exc:
                    on_line(f"[os] could not fetch SHA256SUMS signature ({exc}).")
    if on_phase:
        on_phase("check")
    if cancelled and cancelled():
        raise RuntimeError("OS preparation cancelled before writing")
    verification = check_os_image(entry, resolved, image_path, on_line, sig_path=sig_path,
                                  checksums_path=checksums_path,
                                  checksums_sig_path=checksums_sig_path)
    digest = hashlib.sha256()
    with open(image_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            if cancelled and cancelled():
                raise RuntimeError("OS preparation cancelled before writing")
            digest.update(chunk)
    return PreparedImage(entry, resolved, image_path, digest.hexdigest(),
                         os.path.getsize(image_path), verification)


def list_catalog_cli() -> int:
    print("=== Cyber Controller — Software OS catalog (flash to USB) ===")
    for i in load_catalog():
        print(f"  {i.id:<8} {i.name:<22} [{i.category}] ({i.image_type})")
        print(f"           {i.description}")
    print("\nFlash with:  cyber-controller --flash-os <id> [--os-image <local.iso/.img>] "
          "[--target <device>] [--offline] [--yes]")
    return 0


def build_erase_question(disk: Dict, image_name: str, version: str = "",
                         digest: str = "") -> str:
    kind = ("fixed external disk" if disk.get("fixed") is True else
            "removable drive" if disk.get("fixed") is False else
            "drive whose removability is not known")
    labels = ", ".join(disk.get("labels", [])) or "no named volumes"
    image = " ".join(part for part in (image_name, version) if part)
    check = f" ({digest})" if digest else ""
    return (f"ERASE EVERYTHING on the {kind} {disk['name']} "
            f"({disk['size']} bytes, {disk['device']}; volumes: {labels}) "
            f"and write {image}{check}? This app cannot tell two blank media of the same size "
            "apart, or two media made from the same image apart. "
            "Do not change the card or stick after answering this question.")


def run_os_flash_cli(image_id: str, target: Optional[str] = None, image: Optional[str] = None,
                     sig: Optional[str] = None, assume_yes: bool = False, offline: bool = False) -> int:
    """Interactive CLI for ``cyber-controller --flash-os <id>``. Destructive — erases the target USB."""
    import sys
    import tempfile

    def on(s: str) -> None:
        print(s)

    try:
        entry = get_image(image_id)
    except KeyError:
        avail = ", ".join(i["id"] for i in list_images())
        print(f"Unknown OS id {image_id!r}. Available: {avail}", file=sys.stderr)
        return 2

    print(f"=== Cyber Controller — flash {entry.name} to USB ===")
    print("Writes a verified bootable OS image to a removable USB. The ENTIRE target USB is erased.\n")

    cache = os.path.join(tempfile.gettempdir(), f"cc_os_{entry.id}")
    try:
        prepared = prepare_os_image(entry, cache, on, local_image=image, sig_path=sig,
                                    online=not offline)
    except (requests.RequestException, ValueError, FileNotFoundError, OSError) as exc:
        print(f"Image preparation failed: {exc}\nDownload {entry.name} manually from "
              f"{entry.homepage} (verify it!) and pass --os-image <path>.", file=sys.stderr)
        return 1

    cards = sd.detect_sd_cards(on)
    if not cards:
        print("No removable USB drives detected. Insert a USB stick and retry.", file=sys.stderr)
        return 1
    dev = target
    if not dev:
        print("\n  Removable drives:")
        for i, c in enumerate(cards, 1):
            gb = (c.get("size") or 0) / (1 << 30)
            kind = (" (fixed external disk)" if c.get("fixed") is True else
                    " (removability not known)" if c.get("fixed") is None else "")
            print(f"    {i}) {c['device']}  {c.get('name','')}{kind}  {gb:.1f} GB")
        raw = input("  Pick a drive number (or device path): ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(cards):
            dev = cards[int(raw) - 1]["device"]
        elif raw:
            dev = raw
        else:
            print("No drive chosen — aborted.", file=sys.stderr)
            return 2

    try:
        selected = [card for card in cards if card["device"] == dev]
        if len(selected) != 1:
            raise ValueError("select one drive from the current list")
        card = sd._validate_write_target(dev, sd.detect_sd_cards(on), on, selected[0])
        if card.get("labels_known") is not True:
            raise ValueError("drive or volume labels could not be read")
    except ValueError as exc:
        print(f"Drive selection refused: {exc}", file=sys.stderr)
        return 1

    permission_reason = sd.raw_write_permission_reason()
    if permission_reason:
        print(permission_reason, file=sys.stderr)
        return 1

    if not assume_yes:
        print(f"\n*** {build_erase_question(card, entry.name, prepared.resolved.version,
                                           prepared.digest)} ***")
        if input(f"  Type the device to confirm ({dev}): ").strip() != dev:
            print("Confirmation mismatch — aborted.", file=sys.stderr)
            return 2

    try:
        return write_prepared_image(prepared, dev, on, expected_target=card)
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(f"Flash aborted: {exc}", file=sys.stderr)
        return 1
