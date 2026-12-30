"""HTTPS destinations allowed for each kind of download and its metadata."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, auto
from types import MappingProxyType
from urllib.parse import urljoin, urlsplit

import requests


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
             timeout: float) -> requests.Response:
    """Check each destination before the GET. The caller closes the final response."""
    max_redirects = 10
    for _ in range(max_redirects + 1):
        url = require_url(url, purpose=purpose)
        response = requests.get(url, headers=headers, timeout=timeout, allow_redirects=False)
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
