"""Check published release availability without downloading binaries or changing the
installation. No Qt or Flask. Keep last-check state in memory to avoid overwriting concurrent
settings changes.

One scheduler per runtime starts only on explicit start(). Import and construction start no
threads or network activity. stop() retires the runtime. Late fetches cannot change retired
state. Frozen UpdateStatus snapshots advance revision only on visible changes.

Use the injected monotonic clock for intervals, deadlines and cooldowns. Monotonic values are
not portable, so checked_at is a nullable UTC ISO-8601 timestamp. Scheduled requests need
byte, item and transfer limits absent from latest_releases. Keep flash_core's HTTPS and
redirect restrictions. DNS and transport teardown depend on socket timeouts.
"""

from __future__ import annotations

import math
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable, Optional, Sequence
from urllib.parse import urlsplit

from src.core import flash_core, update_select, updater

IDLE = "idle"                 # No check has completed.
CHECKING = "checking"
UP_TO_DATE = "up_to_date"
AVAILABLE = "available"
OFFLINE = "offline"           # the check could not reach/parse GitHub
ERROR = "error"               # an unexpected classification failure (distinct from a clean offline)
_STATES = frozenset({IDLE, CHECKING, UP_TO_DATE, AVAILABLE, OFFLINE, ERROR})

# Expose fixed codes to callers. Exception text can contain private details.
ERR_OFFLINE = "offline"       # DNS, connection or TLS failure
ERR_TIMEOUT = "timeout"
ERR_TOO_LARGE = "too_large"   # the response body exceeded the byte/item ceiling
ERR_PAYLOAD = "payload"       # not valid JSON, or not a releases list
ERR_HTTP = "http_error"
ERR_RATE_LIMITED = "rate_limited"   # GitHub refused the request under its rate limit
ERR_WORKER_EXIT = "worker_exit"   # Unexpected scheduler exit

MAX_JSON_BYTES = 4 * 1024 * 1024     # Maximum buffered response
MAX_RELEASE_ITEMS = updater.MAX_RELEASE_ITEMS
_READ_CHUNK = 1 << 16
MAX_TAG_CHARS = 120
MAX_URL_CHARS = 400

DEFAULT_INTERVAL_SECONDS = 24 * 3600
DEFAULT_MANUAL_COOLDOWN_SECONDS = 60     # runtime-wide floor between manual checks
DEFAULT_FETCH_DEADLINE_SECONDS = 15.0
_STOP_JOIN_TIMEOUT = 5.0
MAX_OPERATION_WAIT_SECONDS = 25.0

# NaN defeats comparisons. Infinite delays can overflow retry calculations or block the
# scheduler.
_MAX_INTERVAL_SECONDS = 30 * 24 * 3600   # 30 days
_MAX_COOLDOWN_SECONDS = 24 * 3600
_MAX_DEADLINE_SECONDS = 300.0

# Restrict release links to this repository's HTTPS releases page and its descendants.
_RELEASE_URL_HOST = "github.com"
_REPO_PATH = "/LxveAce/cyber-controller"
_RELEASES_PATH = _REPO_PATH + "/releases"


def _finite_number(value: object, name: str, *, minimum: float, maximum: float,
                   allow_min: bool = True) -> float:
    """Coerce *value* to a finite float in the range, else raise ValueError. Rejects NaN/inf and bool."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{name} must be finite, got {value!r}")
    low_ok = v >= minimum if allow_min else v > minimum
    if not low_ok or v > maximum:
        bound = "[" if allow_min else "("
        raise ValueError(f"{name} must be in {bound}{minimum}, {maximum}], got {v}")
    return v


def _safe_release_url(url: str) -> Optional[str]:
    """Return the unchanged canonical HTTPS release or tag URL for
    /LxveAce/cyber-controller/releases, else None. Require the exact host and reject
    userinfo, unexpected ports and dot segments that could escape the repository. Never
    truncate a URL to make it valid.
    """
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https":
        return None
    if parts.username or parts.password:
        return None
    try:
        if parts.port not in (None, 443):
            return None
    except ValueError:
        return None
    if parts.hostname is None or parts.hostname.lower() != _RELEASE_URL_HOST:
        return None
    path = parts.path
    lowered = path.lower()
    # Browsers normalize encoded dot segments and treat backslashes as separators in HTTPS
    # URLs. Reject ambiguous paths before checking the repository prefix.
    if "\\" in path or "%2e" in lowered or "%2f" in lowered:
        return None
    segments = path.split("/")
    if any(seg in ("..", ".") for seg in segments):
        return None
    if path != _RELEASES_PATH and not path.startswith(_RELEASES_PATH + "/"):
        return None
    return url


class _FetchError(Exception):
    """A bounded metadata-fetch failure carrying a finite :data:`error_code`."""

    def __init__(self, error_code: str):
        super().__init__(error_code)
        self.error_code = error_code


@dataclass(frozen=True)
class UpdateStatus:
    """An immutable point-in-time view. ``to_dict`` is the schema_version 1 wire shape (explicit nulls)."""

    runtime_id: str
    revision: int
    enabled: bool
    state: str
    current: str
    latest_tag: Optional[str]
    latest_url: Optional[str]
    checked_at: Optional[str]          # nullable UTC ISO-8601 (completion time), never a monotonic value
    retry_after_seconds: int
    error_code: Optional[str]

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "runtime_id": self.runtime_id,
            "revision": self.revision,
            "enabled": self.enabled,
            "state": self.state,
            "current": self.current,
            "latest_tag": self.latest_tag,
            "latest_url": self.latest_url,
            "checked_at": self.checked_at,
            "retry_after_seconds": self.retry_after_seconds,
            "error_code": self.error_code,
        }


@dataclass(frozen=True)
class RequestOutcome:
    """Result of :meth:`UpdateChecker.request_check`.

    ``accepted`` is True when the request will produce (or already shares) an in-flight check. ``reason`` is
    one of: ``started`` (a fresh check was scheduled), ``coalesced`` (joined the in-flight check),
    ``recent`` (inside the cooldown: the answer is the finished check this runtime already has, and
    nothing is fetched), ``cooldown`` (denied, with no finished check to give; retry after
    ``retry_after_seconds``), ``closed`` (the runtime is shutting down)."""

    accepted: bool
    reason: str
    retry_after_seconds: int = 0


@dataclass(frozen=True)
class OperationResult:
    """One classification result; offline/error never carries older availability metadata.

    The configured current version remains available through the unchanged schema-1 snapshot.
    ``behind`` is exact for successful classifications and absent for offline/error.
    """

    state: str
    latest_tag: Optional[str]
    latest_url: Optional[str]
    behind: Optional[int]
    checked_at: str
    error_code: Optional[str]
    # The flag by which a download would refuse the offered release, "draft" or "prerelease",
    # asked by the download's own rules and in their order (update_select.explicitly_published,
    # then explicitly_stable). None when it would take it, and when nothing is offered.
    refused_by: Optional[str] = None


@dataclass(frozen=True)
class OperationView:
    """Exact runtime/operation identity; queued/checking and retired views have no result."""

    runtime_id: str
    operation_id: str
    phase: str
    result: Optional[OperationResult] = None
    retirement_reason: Optional[str] = None


@dataclass(frozen=True)
class CheckWindow:
    runtime_id: str
    active: OperationView | None
    terminal: OperationView | None
    answered: OperationView | None
    selected: OperationView | None
    retry_seconds: int
    ready: bool


@dataclass(frozen=True)
class OperationRequest:
    """Atomic admission outcome and its exact view, or no view when admission was rejected."""

    outcome: RequestOutcome
    view: Optional[OperationView]


def _valid_operation_id(value: object) -> bool:
    return (type(value) is str and len(value) == 32
            and all(char in "0123456789abcdef" for char in value))


def _utc_now_iso(wall_clock: Callable[[], datetime]) -> str:
    return wall_clock().astimezone(timezone.utc).replace(microsecond=0).isoformat()


class _DeadlineSocket:
    """Apply the remaining budget before every recv or recv_into. A single HTTPResponse.read1
    can read chunk headers and body in separate calls. Resetting only at read1 would give a
    slow header and the body a full timeout each. DNS and TLS teardown remain outside this
    bound.
    """

    __slots__ = ("_sock", "_remaining")

    def __init__(self, sock, remaining: Callable[[], float]):
        object.__setattr__(self, "_sock", sock)
        object.__setattr__(self, "_remaining", remaining)

    def _bound(self) -> None:
        rem = object.__getattribute__(self, "_remaining")()
        if rem <= 0:
            raise socket.timeout("update fetch deadline exceeded")
        object.__getattribute__(self, "_sock").settimeout(max(0.001, rem))

    def recv_into(self, *args, **kwargs):
        self._bound()
        return object.__getattribute__(self, "_sock").recv_into(*args, **kwargs)

    def recv(self, *args, **kwargs):
        self._bound()
        return object.__getattribute__(self, "_sock").recv(*args, **kwargs)

    def settimeout(self, _t):
        # The framing layer's own settimeout is superseded by our per-read budget; ignore it.
        return None

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_sock"), name)


def _install_deadline_socket(resp, remaining: Callable[[], float]) -> bool:
    """Best-effort: replace the response's underlying socket with a :class:`_DeadlineSocket` so chunk framing's
    sub-reads are each bounded. Returns True if installed. Only touches ``resp.fp.raw._sock`` (real
    HTTPResponse shape); leaves other response shapes for the per-read1 settimeout fallback."""
    fp = getattr(resp, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if raw is None or sock is None or not hasattr(sock, "recv_into"):
        return False
    try:
        raw._sock = _DeadlineSocket(sock, remaining)
        return True
    except Exception:  # noqa: BLE001 — an unwrappable transport just uses the fallback
        return False


def _response_socket(resp):
    """Return the urllib response's underlying socket with settimeout, or None. Each blocking
    read needs the remaining time budget.
    """
    fp = getattr(resp, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        return sock
    if fp is not None and hasattr(fp, "settimeout"):
        return fp
    if hasattr(resp, "settimeout"):
        return resp
    return None


def _is_timeout(exc: BaseException) -> bool:
    """Check timeout types, including wrapped timeouts in urllib URLError."""
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    reason = getattr(exc, "reason", None)
    return isinstance(reason, (TimeoutError, socket.timeout))


def fetch_releases_bounded(deadline_seconds: float = DEFAULT_FETCH_DEADLINE_SECONDS,
                           *, url: str = updater.RELEASES_API,
                           monotonic: Callable[[], float] = time.monotonic) -> list[dict]:
    """Fetch releases with byte and item limits and a total transfer deadline. Use flash_core's
    opener to restrict redirects to trusted GitHub hosts. Apply remaining time before each
    socket read and use bounded read1. Raise _FetchError with a finite code on failure,
    including when neither socket nor read1 is available. DNS and TLS teardown depend on
    socket limits.
    """
    start = monotonic()

    def remaining() -> float:
        return deadline_seconds - (monotonic() - start)

    def fetch(page_url, budget):
        return _fetch_page(page_url, budget, remaining)

    try:
        return updater.release_pages(url, fetch, MAX_JSON_BYTES, MAX_RELEASE_ITEMS)
    except updater.ReleaseLimitExceeded as exc:
        raise _FetchError(ERR_TOO_LARGE) from exc
    except (ValueError, RecursionError) as exc:
        raise _FetchError(ERR_PAYLOAD) from exc


def _fetch_page(url: str, budget: int, remaining: Callable[[], float]) -> tuple[bytes, str]:
    try:
        flash_core._require_allowed_url(url)
    except Exception as exc:  # noqa: BLE001 — a disallowed URL is an offline/unreachable outcome
        raise _FetchError(ERR_OFFLINE) from exc
    req = urllib.request.Request(url, headers=flash_core._UA)
    try:
        if remaining() <= 0:
            raise _FetchError(ERR_TIMEOUT)
        resp = flash_core._OPENER.open(req, timeout=max(0.1, remaining()))
    except _FetchError:
        raise
    except urllib.error.HTTPError as exc:  # a real HTTP status is distinct from offline
        # GitHub answers 429, or 403 with a spent quota or a Retry-After, when it is rate limiting.
        limited = exc.code == 429 or (exc.code == 403 and (
            exc.headers.get("X-RateLimit-Remaining") == "0" or exc.headers.get("Retry-After")))
        raise _FetchError(ERR_RATE_LIMITED if limited else ERR_HTTP) from exc
    except urllib.error.URLError as exc:   # urllib wraps a connect timeout as URLError(TimeoutError(...))
        raise _FetchError(ERR_TIMEOUT if _is_timeout(exc) else ERR_OFFLINE) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise _FetchError(ERR_TIMEOUT) from exc
    except Exception as exc:  # noqa: BLE001 — connect/DNS/TLS failure => offline
        raise _FetchError(ERR_OFFLINE) from exc
    try:
        buf = bytearray()
        reader = getattr(resp, "read1", None)
        # Chunk framing can make several socket reads per read1. The wrapper bounds each one.
        # Without it, set the timeout on each read1.
        _install_deadline_socket(resp, remaining)
        sock = _response_socket(resp)
        is_closed = getattr(resp, "isclosed", None)
        if reader is None or sock is None:
            # Refuse an unbounded read if the transport cannot enforce the remaining budget.
            raise _FetchError(ERR_OFFLINE)
        while True:
            rem = remaining()
            if rem <= 0:
                raise _FetchError(ERR_TIMEOUT)
            # A complete body can close the socket before the next read. Setting a timeout on
            # that socket would turn a successful download into an offline result.
            if is_closed is not None:
                try:
                    if is_closed():
                        break
                except Exception:  # noqa: BLE001 — a response that can't report closure just skips this hint
                    pass
            try:
                sock.settimeout(max(0.001, rem))
            except (OSError, ValueError) as exc:
                raise _FetchError(ERR_OFFLINE) from exc
            try:
                chunk = reader(_READ_CHUNK)
            except (TimeoutError, socket.timeout) as exc:
                raise _FetchError(ERR_TIMEOUT) from exc
            except Exception as exc:  # noqa: BLE001 — a mid-transfer failure is offline, not a crash
                raise _FetchError(ERR_OFFLINE) from exc
            if remaining() <= 0:
                # Even EOF counts as a timeout if the read finishes past the deadline.
                raise _FetchError(ERR_TIMEOUT)
            if not chunk:
                break
            buf += chunk
            if len(buf) > budget:   # Count actual bytes regardless of Content-Length.
                raise _FetchError(ERR_TOO_LARGE)
        # read1 can reach EOF without raising IncompleteRead. A positive remaining length
        # still means the body is incomplete under RFC 9112 section 6.3.
        declared_remaining = getattr(resp, "length", None)
        if isinstance(declared_remaining, int) and declared_remaining > 0:
            raise _FetchError(ERR_OFFLINE)
        return bytes(buf), getattr(resp, "headers", {}).get("Link", "")
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass


def classify_releases(current_version: str, releases: Sequence[dict]) -> "tuple[str, Optional[str], Optional[str]]":
    """Pure classification of releases eligible for the running version.

    Invalid version data yields ERROR.
    """
    state, tag, url, _, _ = _classify_releases_with_count(current_version, releases)
    return state, tag, url


def _classify_releases_with_count(current_version: str, releases: Sequence[dict]) -> tuple:
    """Shared classification pass; the public classifier keeps its original three-item shape."""
    rels = list(releases)
    try:
        tags = updater.release_tags(rels, current_version)
        behind = updater.behind_count(current_version, tags)
        tag, url = updater._newest(rels, current_version)
        newest = updater._newest_release(rels, current_version)
    except ValueError:
        return ERROR, None, None, 0, None
    tag_out = _cap(tag, MAX_TAG_CHARS) if tag else None
    # Validate the entire URL before applying the length limit. Use the known releases page if
    # the supplied link fails either check.
    safe = _safe_release_url(url) if url else None
    if safe is None and tag_out is not None:
        safe = updater.RELEASES_PAGE
    url_out = _cap(safe, MAX_URL_CHARS) if safe else None
    state = AVAILABLE if behind >= 1 else UP_TO_DATE
    refused_by = (None if newest is None
                  else "draft" if not update_select.explicitly_published(newest)
                  else "prerelease" if not update_select.explicitly_stable(newest)
                  else None)
    return state, tag_out, url_out, behind, refused_by


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit]


class UpdateChecker:
    """One owned availability checker per application runtime. Import- and construction-safe (no thread,
    no network); an explicit :meth:`start` owns a single scheduler thread. All mutable state is in memory."""

    def __init__(self, current_version: str, *,
                 enabled: bool = True,
                 interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
                 manual_cooldown_seconds: float = DEFAULT_MANUAL_COOLDOWN_SECONDS,
                 fetch_deadline_seconds: float = DEFAULT_FETCH_DEADLINE_SECONDS,
                 last_checked_at: Optional[str] = None,
                 fetch: Optional[Callable[[], list[dict]]] = None,
                 monotonic: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._current = str(current_version)
        # A zero cooldown is valid. The interval and deadline must both be positive.
        self._interval = _finite_number(interval_seconds, "interval_seconds",
                                        minimum=0.0, maximum=_MAX_INTERVAL_SECONDS, allow_min=False)
        self._cooldown = _finite_number(manual_cooldown_seconds, "manual_cooldown_seconds",
                                        minimum=0.0, maximum=_MAX_COOLDOWN_SECONDS, allow_min=True)
        self._deadline = _finite_number(fetch_deadline_seconds, "fetch_deadline_seconds",
                                        minimum=0.0, maximum=_MAX_DEADLINE_SECONDS, allow_min=False)
        self._fetch = fetch if fetch is not None else (
            lambda: fetch_releases_bounded(self._deadline, monotonic=monotonic))
        self._monotonic = monotonic
        self._wall = wall_clock

        self._lock = threading.Lock()
        self._operation_changed = threading.Condition(self._lock)
        self._active_operation: Optional[OperationView] = None
        self._terminal_operation: Optional[OperationView] = None
        self._answered_operation: Optional[OperationView] = None
        self._wake = threading.Event()
        self._entered = threading.Event()   # Set on entry to _run.
        self._runtime_id = uuid.uuid4().hex
        self._revision = 0
        self._enabled = bool(enabled)
        self._state = IDLE
        self._latest_tag: Optional[str] = None
        self._latest_url: Optional[str] = None
        self._checked_at: Optional[str] = self._sanitize_persisted_iso(last_checked_at)
        self._error_code: Optional[str] = None
        self._retry_after = 0

        self._in_flight = False
        self._manual_pending = False
        self._closed = False
        self._started = False
        self._thread_launched = False       # Set once the OS thread has started.
        self._thread: Optional[threading.Thread] = None
        # Monotonic timestamps do not survive restarts. Only a recent, valid wall-clock
        # timestamp can postpone the first check.
        self._last_check_mono: Optional[float] = self._seed_last_check_mono(self._checked_at)
        # When GitHub last answered a check, usable or not. The cooldown between manual checks
        # counts from here: it protects GitHub's rate limit, and a check that never reached
        # GitHub used none of it.
        self._answered_mono: Optional[float] = self._last_check_mono
        self._fetching = False

    def _sanitize_persisted_iso(self, raw: Optional[str]) -> Optional[str]:
        """Convert an offset-aware timestamp to UTC ISO-8601 like the completion time. Return
        None for malformed, naive or future values since none proves a recent check.
        """
        parsed = self._parse_iso(raw)
        if parsed is None:
            return None
        return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()

    def _parse_iso(self, raw: Optional[str]) -> Optional[datetime]:
        """Parse a nonfuture ISO-8601 timestamp with offset. Otherwise return None."""
        if not isinstance(raw, str) or not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except (ValueError, TypeError):
            return None
        if dt.tzinfo is None:
            return None        # A naive timestamp gives no UTC offset.
        try:
            if dt > self._wall().astimezone(timezone.utc):
                return None    # a future timestamp is not evidence of a recent check
        except Exception:  # noqa: BLE001
            return None
        return dt

    def _seed_last_check_mono(self, checked_at: Optional[str]) -> Optional[float]:
        dt = self._parse_iso(checked_at)
        if dt is None:
            return None
        try:
            age = (self._wall().astimezone(timezone.utc) - dt).total_seconds()
        except Exception:  # noqa: BLE001
            return None
        if age < 0 or age >= self._interval:
            return None        # stale or implausible -> allow an immediate launch check
        return self._monotonic() - (self._interval - (self._interval - age))

    @property
    def runtime_id(self) -> str:
        return self._runtime_id

    def _snapshot_locked(self) -> UpdateStatus:
        return UpdateStatus(
            runtime_id=self._runtime_id, revision=self._revision, enabled=self._enabled,
            state=self._state, current=self._current, latest_tag=self._latest_tag,
            latest_url=self._latest_url, checked_at=self._checked_at,
            retry_after_seconds=self._retry_after, error_code=self._error_code)

    def snapshot(self) -> UpdateStatus:
        with self._lock:
            return self._snapshot_locked()

    def _visible_locked(self) -> tuple:
        return (self._enabled, self._state, self._latest_tag, self._latest_url,
                self._checked_at, self._retry_after, self._error_code)

    def _bump_if_changed_locked(self, before: tuple) -> None:
        if self._visible_locked() != before:
            self._revision += 1

    def _new_operation_locked(self) -> OperationView:
        operation = OperationView(self._runtime_id, uuid.uuid4().hex, "queued")
        self._active_operation = operation
        self._operation_changed.notify_all()
        return operation

    def _retire_operation_locked(self, reason: str) -> None:
        if self._active_operation is not None:
            self._terminal_operation = replace(
                self._active_operation, phase="retired", result=None, retirement_reason=reason)
            self._active_operation = None
        self._manual_pending = self._in_flight = False
        self._operation_changed.notify_all()

    def _operation_view_locked(self, runtime_id: str, operation_id: str) -> Optional[OperationView]:
        if runtime_id != self._runtime_id:
            return None
        for view in (self._active_operation, self._terminal_operation):
            if view is not None and view.operation_id == operation_id:
                return view
        return None

    def latest_completed(self) -> Optional[OperationView]:
        """The last check that finished in this runtime, or ``None``. A pure read."""
        with self._lock:
            view = self._terminal_operation
            return view if view is not None and view.phase == "completed" else None

    def latest_answered(self) -> Optional[OperationView]:
        """The last check of this runtime that read the list of releases, or ``None``. A check
        that went offline or could not read the list leaves it as it was. A pure read."""
        with self._lock:
            return self._answered_operation

    @property
    def waiting_on_network(self) -> bool:
        """True while the worker is inside the fetch. A stopped checker drops whatever that
        fetch returns, so a close need not wait for it."""
        with self._lock:
            return self._fetching

    def operation_view(self, runtime_id: str, operation_id: str) -> Optional[OperationView]:
        """Pure lookup. Unknown, malformed, foreign or evicted identity never selects another result."""
        if not _valid_operation_id(runtime_id) or not _valid_operation_id(operation_id):
            return None
        with self._lock:
            return self._operation_view_locked(runtime_id, operation_id)

    def wait_operation(self, runtime_id: str, operation_id: str,
                       timeout: float = MAX_OPERATION_WAIT_SECONDS) -> Optional[OperationView]:
        """Wait at most timeout seconds for this identity to settle or disappear.

        A timeout returns its still-pending view; unknown/evicted returns None. The Condition releases
        the checker lock while waiting and uses its real monotonic deadline, independent of an injected
        scheduler clock. This performs no admission, thread creation, fetch or policy work.
        """
        timeout = _finite_number(timeout, "timeout", minimum=0.0,
                                 maximum=MAX_OPERATION_WAIT_SECONDS)
        if not _valid_operation_id(runtime_id) or not _valid_operation_id(operation_id):
            return None
        with self._operation_changed:
            def settled():
                view = self._operation_view_locked(runtime_id, operation_id)
                return view is None or view.phase in {"completed", "retired"}
            self._operation_changed.wait_for(settled, timeout)
            return self._operation_view_locked(runtime_id, operation_id)

    def start(self) -> bool:
        """Return True only if this call owns a launched or entered scheduler. Repeated calls
        and calls after close cannot start another.

        Record ownership before launch. A native thread can start before Python sets
        _started, when is_alive() still returns False. If Thread.start raises, keep ownership
        so stop() can settle the thread later. Mark it launched and re-raise the error.
        Otherwise a retry could run a second scheduler. Only construction failure permits
        a clean retry.
        """
        with self._lock:
            if self._closed or self._started:
                return False
            try:
                thread = threading.Thread(target=self._run, name="update-checker", daemon=True)
            except BaseException:
                # Construction has no ambiguous native owner. Retire any pre-start admission so its
                # waiters settle; a later explicit start/request may safely retry this same checker.
                self._retire_operation_locked("start_failed")
                raise
            self._thread = thread
            self._started = True
        try:
            thread.start()
        except BaseException:
            # A launch error can arrive while the native thread is starting. Keep ownership so
            # stop can join it and a second scheduler cannot start.
            with self._lock:
                self._thread_launched = True
                self._closed = True
                self._retire_operation_locked("start_failed")
            self._wake.set()
            raise
        with self._lock:
            self._thread_launched = True
        return True

    def stop(self, timeout: float = _STOP_JOIN_TIMEOUT) -> bool:
        """Signal retirement, then join a LAUNCHED scheduler. Returns True iff cleanup is confirmed complete.
        A join-before-start error cannot prove there is no native owner. An unresolved launch reports
        incomplete (False) while retaining the
        owner, rather than abandoning ownership or falsely claiming completion. Idempotent."""
        with self._lock:
            self._closed = True
            self._retire_operation_locked("closed")
            thread = self._thread
            launched = self._thread_launched
        self._wake.set()
        if thread is None or thread is threading.current_thread():
            return True
        if not launched and not self._entered.is_set():
            # Joining before start returns can raise. A later stop can confirm cleanup.
            return False
        try:
            thread.join(timeout)
        except RuntimeError:
            # The native thread can be starting while is_alive() still returns false. A failed
            # join cannot prove the worker is gone. Retain ownership for a later stop.
            return not launched
        return not thread.is_alive()

    def close(self, timeout: float = _STOP_JOIN_TIMEOUT) -> bool:
        return self.stop(timeout)

    def set_enabled(self, enabled: bool) -> None:
        """Disabling stops FUTURE automatic scheduling (an already-entered fetch still finishes + publishes);
        manual checks remain available. Re-enabling wakes the same scheduler and respects cadence."""
        with self._lock:
            if self._closed:
                return
            before = self._visible_locked()
            self._enabled = bool(enabled)
            self._bump_if_changed_locked(before)
        self._wake.set()

    def reset_to_defaults(self) -> None:
        """Re-apply defaults to THIS owner (re-enable + clear any launch suppression), waking the scheduler."""
        with self._lock:
            if self._closed:
                return
            before = self._visible_locked()
            self._enabled = True
            self._last_check_mono = None
            self._bump_if_changed_locked(before)
        self._wake.set()

    def request_check(self) -> RequestOutcome:
        """Manual check. Available even while disabled. Coalesces with an in-flight check and enforces a
        runtime-wide cooldown floor between checks."""
        return self.request_operation().outcome

    def _retry_seconds_locked(self) -> int:
        if self._answered_mono is None:
            return 0
        elapsed = self._monotonic() - self._answered_mono
        return max(0, math.ceil(self._cooldown - elapsed))

    def window(self, runtime_id: str | None, operation_id: str | None) -> CheckWindow:
        """Read the requested operation and the session's latest results at the same instant."""
        with self._lock:
            selected = None
            answered = self._answered_operation
            if _valid_operation_id(runtime_id) and _valid_operation_id(operation_id):
                selected = self._operation_view_locked(runtime_id, operation_id)
                if (selected is None and answered is not None and answered.runtime_id == runtime_id
                        and answered.operation_id == operation_id):
                    selected = answered
            ready = (self._thread_launched and not self._closed
                     and self._thread is not None and self._thread.is_alive())
            return CheckWindow(self._runtime_id, self._active_operation, self._terminal_operation,
                               answered, selected, self._retry_seconds_locked(), ready)

    def request_operation(self) -> OperationRequest:
        """Atomically admit/coalesce a manual check and return its identity. Inside the cooldown the
        outcome is ``recent`` and the view is the finished check this runtime already has: it is
        labelled, never passed off as a new check."""
        with self._lock:
            if self._closed:
                return OperationRequest(RequestOutcome(False, "closed"), None)
            if self._active_operation is not None:
                return OperationRequest(RequestOutcome(True, "coalesced"), self._active_operation)
            remaining = self._retry_seconds_locked()
            if remaining:
                recent = self._terminal_operation
                if recent is not None and recent.phase == "completed":
                    return OperationRequest(RequestOutcome(True, "recent"), recent)
                return OperationRequest(RequestOutcome(False, "cooldown", remaining), None)
            operation = self._new_operation_locked()
            self._manual_pending = True
        self._wake.set()
        return OperationRequest(RequestOutcome(True, "started"), operation)

    def _run(self) -> None:
        self._entered.set()
        try:
            while True:
                with self._lock:
                    if self._closed:
                        return
                    now = self._monotonic()
                    do_check, wait_for = self._due_locked(now)
                    if do_check:
                        operation = self._active_operation or self._new_operation_locked()
                        self._active_operation = replace(operation, phase="checking")
                        self._operation_changed.notify_all()
                        self._in_flight = True
                        self._manual_pending = False
                        before = self._visible_locked()
                        self._state = CHECKING
                        self._error_code = None
                        self._bump_if_changed_locked(before)
                if do_check:
                    self._do_check_cycle(operation.operation_id)
                    continue
                self._wake.wait(wait_for)
                self._wake.clear()
        except BaseException:  # noqa: BLE001 — UC-1b: an unexpected worker exit (e.g. a control signal from
            # the injected fetch) must settle pending checks and reject new ones. Preserve the
            # original exception for the thread's exception hook.
            with self._lock:
                self._closed = True
                self._retire_operation_locked(ERR_WORKER_EXIT)
                before = self._visible_locked()
                if self._state not in (UP_TO_DATE, AVAILABLE, OFFLINE, ERROR):
                    self._state = ERROR
                    self._error_code = ERR_WORKER_EXIT
                self._bump_if_changed_locked(before)
            raise

    def _due_locked(self, now: float) -> "tuple[bool, float]":
        """Decide whether a check is due now, else how long to wait. Caller holds the lock."""
        if self._manual_pending:
            return True, 0.0            # cooldown was already enforced at request time
        if not self._enabled:
            return False, self._interval    # parked until enable/manual/stop wakes us
        if self._last_check_mono is None:
            return True, 0.0
        elapsed = now - self._last_check_mono
        if elapsed >= self._interval:
            return True, 0.0
        return False, self._interval - elapsed

    def _do_check_cycle(self, operation_id: str) -> None:
        """Fetch and classify outside the lock. Publish only if the runtime is still active."""
        state, tag, url, error_code, behind, refused_by = self._fetch_and_classify()
        with self._lock:
            self._in_flight = False
            if (self._closed or self._active_operation is None
                    or self._active_operation.operation_id != operation_id):
                return                  # retired runtime: drop the result, do not reschedule or publish
            self._last_check_mono = self._monotonic()
            if error_code not in (ERR_OFFLINE, ERR_TIMEOUT):
                self._answered_mono = self._last_check_mono
            before = self._visible_locked()
            self._state = state
            self._latest_tag = tag
            self._latest_url = url
            self._error_code = error_code
            self._retry_after = 0
            if state in (UP_TO_DATE, AVAILABLE, OFFLINE, ERROR):
                self._checked_at = _utc_now_iso(self._wall)
            self._bump_if_changed_locked(before)
            successful = state in (UP_TO_DATE, AVAILABLE)
            finite_error = error_code if error_code in {
                ERR_OFFLINE, ERR_TIMEOUT, ERR_TOO_LARGE, ERR_PAYLOAD, ERR_HTTP,
                ERR_RATE_LIMITED} else ERR_PAYLOAD
            result = OperationResult(
                state, tag if successful else None, url if successful else None,
                behind if successful else None, self._checked_at,
                None if successful else finite_error, refused_by)
            self._terminal_operation = replace(self._active_operation, phase="completed", result=result)
            if successful:
                self._answered_operation = self._terminal_operation
            self._active_operation = None
            self._operation_changed.notify_all()
        self._wake.clear()

    def _fetch_and_classify(self) -> tuple:
        with self._lock:
            self._fetching = True
        try:
            releases = self._fetch()
        except _FetchError as exc:
            return OFFLINE, self._latest_tag, self._latest_url, exc.error_code, None, None
        except Exception:  # noqa: BLE001 — an unexpected fetch failure is a clean OFFLINE, not a crash
            return OFFLINE, self._latest_tag, self._latest_url, ERR_OFFLINE, None, None
        finally:
            with self._lock:
                self._fetching = False
        try:
            # The injected fetch has the same finite list contract as the default bounded transport.
            if len(releases) > MAX_RELEASE_ITEMS:
                return ERROR, self._latest_tag, self._latest_url, ERR_TOO_LARGE, None, None
            state, tag, url, behind, refused_by = _classify_releases_with_count(self._current,
                                                                                releases)
        except Exception:  # noqa: BLE001 — a classification bug is ERROR, distinct from offline
            return ERROR, self._latest_tag, self._latest_url, ERR_PAYLOAD, None, None
        return state, tag, url, ERR_PAYLOAD if state == ERROR else None, behind, refused_by
