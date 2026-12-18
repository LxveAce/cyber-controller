"""Read optional service metadata and select a backend for this desktop session."""

import hashlib
import json
from dataclasses import dataclass, replace

from .helper import LocalHelper, RadioBackend, negotiate
from .service import radio_control


@dataclass(frozen=True)
class Readiness:
    state: str
    backend: RadioBackend
    owner: str = "Unknown"
    installed: bool | None = None
    missing: tuple[str, ...] | None = None


class _Description:
    """Let the existing negotiation check the same description as the access report."""

    def __init__(self, helper, info):
        self.info = info
        self.sweep = getattr(helper, "sweep", None)

    def describe(self):
        return self.info


def inspect_helper(helper: LocalHelper | None) -> Readiness:
    direct = negotiate(None)
    if helper is None:
        return Readiness("absent", direct)
    try:
        info = helper.describe()
        if not isinstance(info, dict):
            return Readiness("invalid", direct)
        backend = negotiate(_Description(helper, info))
    except FileNotFoundError:
        return Readiness("missing", direct, installed=False)
    except PermissionError:
        return Readiness("denied", direct)
    except Exception:
        return Readiness("unavailable", direct)

    owner = info.get("owner")
    if owner not in ("user", "system", "desktop", "root"):
        owner = "Unknown"
    installed = info.get("installed")
    missing = info.get("missing_permissions")
    if missing is not None:
        if not isinstance(missing, (list, tuple)) or len(missing) > 16:
            return Readiness("invalid", direct, owner)
        # Only display known capability names. Diagnostics can contain private paths.
        labels = ("CAP_NET_ADMIN", "CAP_NET_RAW", "radio", "sweep", "socket", "wifi")
        missing = tuple(dict.fromkeys(p if p in labels else "Other" for p in missing))

    if installed is False:
        return Readiness("missing", direct, owner, False)
    if ((installed is not None and installed is not True)
            or type(info.get("authorized", True)) is not bool):
        return Readiness("invalid", direct, owner)
    if missing or info.get("authorized") is False:
        state = "denied"
    elif not backend.version:
        state = "invalid"
    elif not backend.version.startswith("1."):
        state = "incompatible"
    elif backend.helper is None:
        state = "unsupported"
    else:
        state = "ready"
    return Readiness(state, replace(backend, helper=helper if state == "ready" else None),
                     owner, installed, missing)


class SessionChanged(Exception):
    pass


class RadioSession:
    def __init__(self, field):
        self.field = field
        self._detached = None
        self._observed = None
        self._generation = 0

    def _candidate(self, host):
        if host._backend.helper is not None:
            return host._backend.helper
        return getattr(self.field, "hostradio_helper", self._detached)

    def _report(self, host, readiness):
        connected = host._backend.helper is not None
        return dict(state=readiness.state, connected=connected,
                    version=readiness.backend.version, owner=readiness.owner,
                    installed=readiness.installed, missing_permissions=readiness.missing,
                    operations=readiness.backend.status()["operations"],
                    desktop=host._backend.status()["direct_operations"],
                    busy=host.running(), closed=host._closed)

    def check(self, *, connect=None, expected=None):
        """Read status, resolve a proposed switch, or apply it against reviewed subjects."""
        host = self.field.service("hostradio")
        if host is None:
            raise SessionChanged("Desktop radio controls are unavailable.")
        with radio_control, host._lock:
            candidate = self._candidate(host)
            if self._observed is not candidate:
                self._observed = candidate
                self._generation += 1
            generation = self._generation
        readiness = inspect_helper(candidate)
        with radio_control, host._lock:
            if generation != self._generation or candidate is not self._candidate(host):
                raise SessionChanged("The service changed. Check again.")
            report = self._report(host, readiness)
            revision = hashlib.sha256(json.dumps([generation, report]).encode()).hexdigest()
            subjects = ("local-radio-" + revision,)
            if connect is None:
                return report, subjects
            if host._closed or host.running():
                raise SessionChanged("The radio is busy or closing. Check again when idle.")
            if connect == report["connected"]:
                raise SessionChanged("The session already uses that source. Check again.")
            if connect and readiness.state != "ready":
                raise SessionChanged("The helper is not ready. Check service access and version.")
            if expected is None:
                return report, subjects
            if expected != subjects:
                raise SessionChanged("The service changed. Check again.")
            if connect:
                host._backend = readiness.backend
            else:
                self._detached = candidate
                host._backend = RadioBackend(None, reason="Local radio service disconnected.")
            self._generation += 1
            return self._report(host, readiness), subjects
