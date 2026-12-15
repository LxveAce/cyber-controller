"""Select a single published stable release and asset from metadata without I/O. Require an
exact tag, supported system and machine aliases and the exact filename for tag, platform and
build shape. Reject ambiguous candidates, archives and partial matches. Require a positive
plain integer size within an independent limit and one unambiguous digest for the filename.
Executable format checks belong to update_exe_format.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from src.core import install

# The public release artifact name stem. Assets are ``<_STEM>-<tag>-<key>[suffix]``.
_STEM = "cyber-controller"

# An independent plausibility ceiling for a release binary/installer download (bytes). A real onefile build is
# tens–hundreds of MB; anything beyond this is rejected as implausible rather than trusted from metadata.
MAX_ASSET_BYTES = 1024 * 1024 * 1024   # 1 GiB

_X64_ALIASES = frozenset({"x86_64", "amd64", "x64"})
_ARM64_ALIASES = frozenset({"aarch64", "arm64"})

# Prefix matches would accept unsupported systems such as Windows CE.
_WINDOWS_SYSTEMS = frozenset({"windows", "win32"})

# Validate caller-supplied keys too. They can bypass platform detection.
_SUPPORTED_KEYS = frozenset({"windows-x64", "linux-x64", "linux-arm64", "macos-arm64"})


class ReleaseSelectionError(Exception):
    """A finite, user-surfaceable selection/validation failure. Callers stay on the current build."""


class UnsupportedPlatform(ReleaseSelectionError):
    """No release artifact supports this system and machine combination."""


def supported_platform_key(system: str, machine: str) -> str:
    """Return the canonical key for an exact supported alias or raise UnsupportedPlatform. This
    excludes riscv64, armv7l and i686 Linux and Intel macOS.
    """
    sys_l = (system or "").strip().lower()
    mach_l = (machine or "").strip().lower()
    if sys_l in _WINDOWS_SYSTEMS:
        if mach_l in _X64_ALIASES:
            return "windows-x64"
        raise UnsupportedPlatform(f"unsupported Windows machine for update: {machine!r}")
    if sys_l == "darwin":
        if mach_l in _ARM64_ALIASES:
            return "macos-arm64"
        raise UnsupportedPlatform(f"unsupported macOS machine for update: {machine!r} (only arm64 is published)")
    if sys_l == "linux":
        if mach_l in _X64_ALIASES:
            return "linux-x64"
        if mach_l in _ARM64_ALIASES:
            return "linux-arm64"
        raise UnsupportedPlatform(f"unsupported Linux machine for update: {machine!r}")
    raise UnsupportedPlatform(f"unsupported system for update: {system!r}")


def expected_asset_name(tag: str, key: str, *, installer: bool = False) -> str:
    """The EXACT published asset filename for *tag* + platform *key* + build shape.

    Windows portable is ``<stem>-<tag>-windows-x64.exe``; the Windows installer is
    ``<stem>-<tag>-windows-x64-setup.exe``. Linux/macOS onefile builds are extensionless
    (``<stem>-<tag>-<key>``). ``installer`` is only meaningful for the Windows key.
    """
    if not isinstance(tag, str) or not tag:
        raise ReleaseSelectionError("a release tag is required to build the expected asset name")
    if key not in _SUPPORTED_KEYS:
        raise ReleaseSelectionError(f"unsupported asset key {key!r}")
    base = f"{_STEM}-{tag}-{key}"
    if key == "windows-x64":
        return f"{base}-setup.exe" if installer else f"{base}.exe"
    if installer:
        raise ReleaseSelectionError(f"no installer asset shape for non-Windows key {key!r}")
    return base


def select_published_release(releases: Sequence[Mapping[str, Any]], tag: str) -> dict:
    """Require exactly one published stable release with tag_name equal to *tag*. Raise for
    absent or ambiguous matches, drafts and prereleases. Equal parsed digits cannot pin the
    exact release offered.
    """
    if not isinstance(tag, str) or not tag:
        raise ReleaseSelectionError("no target release tag")
    # Coercion would let a numeric tag match a release name.
    exact = [r for r in releases
             if isinstance(r, Mapping) and isinstance(r.get("tag_name"), str) and r.get("tag_name") == tag]
    if not exact:
        raise ReleaseSelectionError(f"no release with exact tag {tag!r}")
    if len(exact) > 1:
        raise ReleaseSelectionError(f"ambiguous release tag {tag!r} ({len(exact)} matches)")
    rel = exact[0]
    # A missing or falsey non-boolean flag cannot prove a stable release was published.
    if not explicitly_published(rel):
        raise ReleaseSelectionError(f"release {tag!r} is not explicitly published (draft flag not False)")
    if not explicitly_stable(rel):
        raise ReleaseSelectionError(f"release {tag!r} is not explicitly stable (prerelease flag not False)")
    return dict(rel)


def explicitly_published(release: Mapping[str, Any]) -> bool:
    """True only when *release* says in so many words that it is not a draft: a missing flag,
    None, [] or 0 is unknown metadata, not proof of a published release. The update check asks
    it of the release it offers, as it asks :func:`explicitly_stable`."""
    return release.get("draft") is False


def explicitly_stable(release: Mapping[str, Any]) -> bool:
    """True only when *release* says in so many words that it is not a pre-release: a missing flag,
    None, [] or 0 is unknown metadata, not proof of a stable release. The update check asks it of
    the release it offers, so that it offers an install only of what a download would take."""
    return release.get("prerelease") is False


def select_release_asset(assets: Sequence[Mapping[str, Any]], tag: str, key: str, *,
                         installer: bool = False) -> dict:
    """Require exactly one asset named by expected_asset_name. Raise for missing or duplicate
    matches. An archive or substring match cannot identify the published binary.
    """
    want = expected_asset_name(tag, key, installer=installer)
    matches = [a for a in assets if isinstance(a, Mapping) and str(a.get("name") or "") == want]
    if not matches:
        raise ReleaseSelectionError(f"release {tag!r} has no exact asset {want!r}")
    if len(matches) > 1:
        raise ReleaseSelectionError(f"ambiguous asset {want!r} ({len(matches)} entries)")
    return dict(matches[0])


def validate_asset_size(asset: Mapping[str, Any], *, maximum: int = MAX_ASSET_BYTES) -> int:
    """Require a positive plain int at most *maximum*. Raise for missing or invalid sizes,
    including booleans and floats. Content-Length alone cannot bound the download.
    """
    # Require a positive built-in integer for the limit too. NaN or infinity could disable it,
    # and bool and int subclasses are outside the contract.
    if type(maximum) is not int or maximum <= 0:
        raise ReleaseSelectionError(f"size maximum must be a positive integer, got {maximum!r}")
    size = asset.get("size")
    if type(size) is not int:
        raise ReleaseSelectionError(f"asset size must be an integer, got {size!r}")
    if size <= 0:
        raise ReleaseSelectionError(f"asset size must be positive, got {size}")
    if size > maximum:
        raise ReleaseSelectionError(f"asset size {size} exceeds the maximum {maximum}")
    return size


def parse_sums_strict(text: str) -> dict[str, str]:
    """Parse a ``sha256sum``-style manifest, raising on a name that carries CONFLICTING digests.

    The permissive ``self_update.parse_sha256sums`` keeps the last line for a repeated name, silently hiding an
    ambiguous manifest. Here a name mapped to two DIFFERENT digests is a hard error; an identical repeat is
    tolerated. Malformed/comment lines are skipped.
    """
    sums: dict[str, str] = {}
    # Split only on LF. splitlines also recognizes characters that can be part of a filename,
    # which could assign the checksum to a different file.
    records = text.split("\n")
    last_index = len(records) - 1
    for index, raw in enumerate(records):
        # Only the single CR before an LF belongs to the terminator. Any other CR, including
        # one at the end of an unterminated record, belongs to the filename.
        line = raw[:-1] if (index != last_index and raw.endswith("\r")) else raw
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # In GNU untagged records the mode byte is a space or an asterisk. Everything after it
        # belongs to the filename, including leading spaces and asterisks.
        if len(line) < 66 or line[64] != " ":
            continue
        digest = line[:64].lower()
        if any(c not in "0123456789abcdef" for c in digest):
            continue
        mode = line[65]
        if mode not in (" ", "*"):
            continue
        name = line[66:]
        if not name:
            continue
        prev = sums.get(name)
        if prev is not None and prev != digest:
            raise ReleaseSelectionError(f"ambiguous checksum for {name!r}: two different digests")
        sums[name] = digest
    return sums


def checksum_for(sums: Mapping[str, str], name: str) -> str:
    """Return the one published digest for *name*, else raise. Pair with :func:`parse_sums_strict`."""
    digest = sums.get(name)
    if not digest:
        raise ReleaseSelectionError(f"no checksum published for {name!r}")
    return digest


def tag_is_newer(current: str, tag: str) -> bool:
    """Compare versions for availability, allowing a v prefix. Applying an update requires the
    exact tag.
    """
    return install._parse(tag) > install._parse(current)
